"""Windows-hardened async CLI subprocess runner with stall guard & quota 429 detection."""

from __future__ import annotations

import asyncio
import errno
import inspect
import json
import logging
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import time
import uuid
from collections import deque
from collections.abc import Awaitable, Callable, Mapping
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath
from typing import BinaryIO, Literal

from vibebaton import RESOURCE_ROOT
from . import live_output, pricing, quota_parser
from ._windows_job import _CREATE_SUSPENDED, _WindowsJob, _resume_job_child
from .cli_output import (  # output parsing moved out; names re-exported for existing importers
    ParsedCLIOutput, _DSH_USAGE_KEYS, _cli_failure_diagnostics, _encode_stdin_prompt, _event_error_excerpt,
    _json_object, _plain_diagnostics, _parse_opencode_output, _rate_limit_haystack,
    parse_cli_output_and_usage, unique_transport_object,
)
from .config import PricingSettings, ProviderConfig
from .gate_log_io import open_gate_log
from .live_output import MAX_LIVE_OUTPUT_BYTES
from .model_speed import split_speed


# The platform codes specific to executable loading can also identify an old panel rejection.
EXECUTABLE_ERRNOS = (errno.ENOEXEC, errno.ETXTBSY, errno.E2BIG)
EXECUTABLE_WINERRORS = (193, 216, 740)

CLIStatus = Literal["ok", "timeout", "stalled", "rate_limited", "auth_failed", "error"]


@dataclass
class CLIResult:
    status: CLIStatus
    exit_code: int
    stdout: str
    stderr: str
    duration_sec: float
    command: list[str]
    retry_after_sec: float | None = None
    output_file_text: str | None = None
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cached_tokens: int = 0
    cost_usd: float | None = None
    parsed_text: str | None = None
    quota_kind: str = ""
    reset_at: float | None = None
    quota_summary: str = ""
    reliable_reset: bool = False
    failure_kind: str = ""
    call_id: str = ""
    artifact_key: str = ""
    invalid_utf8: bool = False
    output_truncated: bool = False

    @property
    def text(self) -> str:
        """Return the response text selected by the provider's output rules."""
        if self.parsed_text is not None:
            return self.parsed_text
        return self.output_file_text or self.stdout

    def failure_excerpt(self, limit: int | None = 500) -> str:
        """Return a readable diagnostic excerpt from stderr or structured stdout."""
        def clip(value: str) -> str:
            excerpt = value if limit is None else value[:limit]
            return excerpt.encode("utf-8", "backslashreplace").decode("utf-8")

        if self.stderr and self.stderr.strip():
            return clip(self.stderr.strip())
        if not self.stdout or not self.stdout.strip():
            return ""
        raw = self.stdout.strip()
        tail = raw[-262_144:]
        if len(raw) > 262_144 and "\n" in tail:
            # Drop the likely chopped first JSON line when inspecting only the stream tail.
            tail = tail.split("\n", 1)[1]

        doc = _json_object(tail)
        events = [doc] if doc is not None else [
            event for line in tail.splitlines() if (event := _json_object(line)) is not None
        ]
        if not events:
            return clip(raw)

        for event in reversed(events):
            err = _event_error_excerpt(event)
            if err:
                return clip(err)

        if self.parsed_text and self.parsed_text != self.stdout and self.parsed_text.strip():
            return clip(self.parsed_text.strip())

        rendered: list[str] = []
        for event in events:
            piece = live_output.render_line(json.dumps(event, ensure_ascii=False))
            if piece and piece.strip() and piece.strip() != "[done]":
                rendered.append(piece.strip())
        if rendered:
            joined = "\n".join(rendered)
            return joined if limit is None or len(joined) <= limit else joined[-limit:]

        return clip(f"CLI exited with status {self.status} (code {self.exit_code}) before producing a result")


class _TailBuffer:
    """Bounded byte buffer keeping the newest ``limit`` bytes cleanly aligned on UTF-8 lead bytes."""

    def __init__(self, limit: int) -> None:
        self._limit = max(0, limit)
        self._chunks: deque[bytes] = deque()
        self._size = 0
        self.truncated = False

    def append(self, chunk: bytes) -> None:
        if not chunk or self._limit == 0:
            return
        if len(chunk) >= self._limit:
            self._chunks.clear()
            self._chunks.append(chunk[-self._limit:])
            self._size = self._limit
            self.truncated = True
            return
        self._chunks.append(chunk)
        self._size += len(chunk)
        while self._size > self._limit:
            head = self._chunks[0]
            excess = self._size - self._limit
            if len(head) <= excess:
                self._chunks.popleft()
                self._size -= len(head)
            else:
                self._chunks[0] = head[excess:]
                self._size -= excess
            self.truncated = True

    def decode(self, *, errors: str = "replace") -> str:
        if not self._chunks:
            return ""
        data = b"".join(self._chunks)
        if self.truncated:
            drop = 0
            while drop < 3 and drop < len(data) and 0x80 <= data[drop] <= 0xBF:
                drop += 1
            if drop:
                data = data[drop:]
        text = data.decode("utf-8", errors=errors)
        while len(text.encode("utf-8")) > self._limit and text:
            text = text[1:]
        return text


_RETRY_AFTER_RE = re.compile(
    r"(?:retry|try again|wait|reset)\s*(?:after|in)?\s*(\d+)\s*"
    r"(milliseconds?|ms|seconds?|secs?|s|minutes?|mins?|m)\b",
    re.IGNORECASE,
)


def parse_retry_after_seconds(text: str) -> float | None:
    match = _RETRY_AFTER_RE.search(text)
    if not match:
        return None
    if len(match.group(1)) > 18:  # Not representable as a practical reset time.
        return None
    amount = int(match.group(1))
    unit = match.group(2).lower()
    if unit == "ms" or unit.startswith("millisecond"):
        return amount / 1000
    if unit.startswith("m"):
        return float(amount * 60)
    return float(amount)


def subprocess_tree_options() -> dict[str, int | bool]:
    if sys.platform == "win32":
        return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)}
    return {"start_new_session": True}


_TASKKILL_TIMEOUT_SEC = 0.75
_WINDOWS_SYSTEM_BINARIES: dict[str, tuple[str, ...]] = {
    "taskkill": ("System32", "taskkill.exe"),
    "taskkill.exe": ("System32", "taskkill.exe"),
    "powershell": ("System32", "WindowsPowerShell", "v1.0", "powershell.exe"),
    "powershell.exe": ("System32", "WindowsPowerShell", "v1.0", "powershell.exe"),
    "explorer": ("explorer.exe",),
    "explorer.exe": ("explorer.exe",),
}


def windows_system_binary(name: str) -> str:
    """Resolve a built-in Windows system binary via SystemRoot to avoid CWD hijacking."""
    if os.name != "nt":
        return name
    rel = _WINDOWS_SYSTEM_BINARIES.get(name.lower())
    if rel is None:
        return name
    system_root = os.environ.get("SystemRoot") or r"C:\Windows"
    candidate = os.path.join(system_root, *rel)
    if os.path.isfile(candidate):
        return candidate
    return name


def _is_bare_executable_name(binary: str) -> bool:
    """Return True when ``binary`` has no path separators and is not drive-qualified."""
    return bool(binary) and "/" not in binary and "\\" not in binary and not PureWindowsPath(binary).drive


def _taskkill(pid: int, *, timeout: float | None = None) -> bool:
    result = subprocess.run(
        [windows_system_binary("taskkill"), "/T", "/F", "/PID", str(pid)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
        timeout=timeout,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    return result.returncode == 0


def kill_process_tree(pid: int) -> None:
    """Force-terminate a subprocess and all descendant processes (critical on Windows worktrees)."""
    if pid <= 0:
        return
    if sys.platform == "win32":
        try:
            _taskkill(pid, timeout=_TASKKILL_TIMEOUT_SEC)
        except (OSError, subprocess.TimeoutExpired):
            pass
    else:
        try:
            os.killpg(pid, getattr(signal, "SIGKILL", 9))
        except (ProcessLookupError, PermissionError):
            pass


_SAFE_MODEL_NAME_RE = re.compile(r"[A-Za-z0-9._:/+][A-Za-z0-9._:/+-]*")
_SAFE_EFFORT_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_-]*")
_UNSAFE_WIN_BATCH_CHARS = frozenset("\r\n\x00&|<>^%;!")
MAX_CAPTURE_BYTES = 16 * 1024 * 1024
POST_KILL_WAIT_SEC = 2.0


def _windows_batch_arg_error(cmd: list[str]) -> str | None:
    """Return an error string if ``cmd`` invokes a Windows .cmd/.bat file with unsafe arguments."""
    if sys.platform != "win32" or not cmd or not cmd[0].lower().endswith((".cmd", ".bat")):
        return None
    for arg in cmd[1:]:
        if any(ch in _UNSAFE_WIN_BATCH_CHARS for ch in arg):
            return (
                f"Refusing to pass unsafe batch metacharacter or newline to '{cmd[0]}'; "
                'configure prompt_via = "stdin" instead.'
            )
        if '"' in arg:
            if arg.count('"') % 2 != 0 or any(ch.isspace() or ch in ("(", ")") for ch in arg):
                return (
                    f"Refusing to pass unsafe quoted argument to Windows batch script '{cmd[0]}'; "
                    'configure prompt_via = "stdin" instead.'
                )
        elif ("(" in arg or ")" in arg) and not any(ch in (" ", "\t") for ch in arg):
            return (
                f"Refusing to pass unquoted parenthesis to Windows batch script '{cmd[0]}'; "
                'configure prompt_via = "stdin" instead.'
            )
    return None


def _which_without_curdir(binary: str, env: Mapping[str, str] | None = None) -> str | None:
    """Search absolute PATH directories for ``binary`` without checking the current working directory."""
    if not binary:
        return None
    env_map = env if env is not None else os.environ
    raw_path = env_map.get("PATH", "")
    clean_dirs = [
        cleaned
        for entry in raw_path.split(os.pathsep)
        if (cleaned := entry.strip('"')) and os.path.isabs(cleaned)
    ] if raw_path else []
    if sys.platform != "win32":
        if not clean_dirs:
            return None
        return shutil.which(binary, path=os.pathsep.join(clean_dirs))

    dirname, cmd = os.path.split(binary)
    if dirname:
        search_dirs = [dirname]
    else:
        if not clean_dirs:
            return None
        search_dirs = clean_dirs

    pathext_source = env_map.get("PATHEXT") or os.environ.get("PATHEXT") or ".COM;.EXE;.BAT;.CMD"
    pathext = [ext.rstrip(".") for ext in pathext_source.split(os.pathsep) if ext]
    files = [cmd + ext for ext in pathext]
    normcmd = cmd.upper()
    if any(normcmd.endswith(ext.upper()) for ext in pathext):
        files.insert(0, cmd)
    elif dirname:
        files.append(cmd)

    seen: set[str] = set()
    for directory in search_dirs:
        normdir = os.path.normcase(directory)
        if normdir in seen:
            continue
        seen.add(normdir)
        for name in files:
            candidate = os.path.join(directory, name)
            if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
                return candidate
    return None


def _read_output_file(
    path: Path,
    *,
    max_bytes: int | None = None,
    errors: str = "replace",
) -> tuple[str | None, bool]:
    """Read a regular, non-symlink output file with a bounded byte cap."""
    limit = MAX_CAPTURE_BYTES if max_bytes is None else max(0, max_bytes)
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return None, False
    if (
        stat.S_ISLNK(st.st_mode)
        or bool(getattr(st, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0))
        or not stat.S_ISREG(st.st_mode)
    ):
        err_no = getattr(errno, "ELOOP", errno.EACCES)
        raise OSError(err_no, "Refusing to read symlink or non-regular output file", str(path))

    if sys.platform != "win32" and hasattr(os, "O_NOFOLLOW"):
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        try:
            fh = os.fdopen(fd, "rb")
        except BaseException:
            os.close(fd)
            raise
    else:
        fh = open(path, "rb")

    with fh:
        if not stat.S_ISREG(os.fstat(fh.fileno()).st_mode):
            raise OSError(errno.EACCES, "Refusing to read non-regular output file", str(path))
        raw = fh.read(limit + 1)

    truncated = len(raw) > limit
    if truncated:
        raw = raw[:limit]
        if raw:
            i = len(raw) - 1
            while i >= max(0, len(raw) - 4) and 0x80 <= raw[i] <= 0xBF:
                i -= 1
            if i >= max(0, len(raw) - 4):
                lead = raw[i]
                expected = (
                    1 if lead < 0x80 else
                    2 if lead < 0xE0 else
                    3 if lead < 0xF0 else
                    4 if lead < 0xF8 else 1
                )
                if len(raw) - i < expected:
                    raw = raw[:i]
    return raw.decode("utf-8", errors=errors), truncated


async def terminate_and_reap_process(
    proc: asyncio.subprocess.Process,
    finished: asyncio.Future[object],
    post_kill_wait_sec: float = POST_KILL_WAIT_SEC,
    job: _WindowsJob | None = None,
) -> None:
    """Kill subprocess tree and bound post-kill pipe draining so leaked grandchildren never hang."""
    if job is not None:
        try:
            job.terminate()
        except OSError:
            job = None
    pid = getattr(proc, "pid", None)
    if job is None and isinstance(pid, int) and pid > 0:
        if sys.platform != "win32":
            kill_process_tree(pid)
        elif proc.returncode is not None:
            # taskkill cannot discover descendants after the root exits.
            logging.getLogger(__name__).warning("PID %s exited. Descendant termination could not be verified.", pid)
        else:
            started = time.monotonic()
            try:
                stopped = _taskkill(pid, timeout=min(post_kill_wait_sec, _TASKKILL_TIMEOUT_SEC))
            except (OSError, subprocess.TimeoutExpired):
                stopped = False
            if not stopped:
                # Preserve cancellation, timeout or pipe errors if the fallback tool is unavailable.
                logging.getLogger(__name__).warning(
                    "taskkill failed for PID %s. Descendant termination could not be verified.", pid,
                )
                try:
                    proc.kill()
                except OSError:
                    pass
            # Include taskkill startup and execution in the cleanup budget.
            post_kill_wait_sec = max(0.0, post_kill_wait_sec - (time.monotonic() - started))
    if not finished.done():
        try:
            await asyncio.wait_for(asyncio.shield(finished), timeout=post_kill_wait_sec)
        except (asyncio.TimeoutError, Exception):
            pass
    if not finished.done() or getattr(proc, "returncode", None) is None:
        stdin = getattr(proc, "stdin", None)
        if stdin is not None:
            try:
                stdin.close()
            except OSError:
                pass
        transport = getattr(proc, "_transport", None)
        if transport is not None:
            try:
                transport.close()
            except OSError:
                pass
        if not finished.done():
            finished.cancel()
            try:
                await asyncio.wait_for(asyncio.gather(finished, return_exceptions=True), timeout=0.5)
            except asyncio.TimeoutError:
                pass


def _opencode_model_slot(command: list[str]) -> bool:
    """Only recognise the actual model selector of a direct OpenCode run."""
    if not command or PureWindowsPath(command[0]).stem.lower() not in ("opencode", "opencode-cli"):
        return False
    args = command[:command.index("--")] if "--" in command else command
    if args[1:2] != ["run"]:
        return False
    values = []
    for i, token in enumerate(args):
        name, eq, value = token.partition("=")
        if name in ("-m", "--model"):
            values.append(value if eq else (args[i + 1] if i + 1 < len(args) else ""))
    return values == ["{opencode_model}"]


def format_command_template(
    template: list[str],
    *,
    model: str,
    workdir: Path,
    prompt_file: Path,
    output_file: Path,
    prompt: str = "",
    require_review_target: bool = False,
) -> list[str]:
    model, speed = split_speed(model)
    if speed and not _SAFE_EFFORT_RE.fullmatch(speed):
        raise ValueError(f"Invalid speed '{speed}' in model spec '{model}+{speed}'.")
    if speed and not any("{speed}" in token for token in template):
        raise ValueError(
            f"Model spec '{model}+{speed}' asks for speed '{speed}', but this provider's command has no "
            "{speed} placeholder (Codex: -c service_tier=\"{speed}\")."
        )
    if "@" in model:
        model_name, effort = model.split("@", 1)
        if not effort or not _SAFE_EFFORT_RE.fullmatch(effort):
            raise ValueError(f"Invalid effort '{effort}' in model spec '{model}'.")
    else:
        model_name, effort = model, ""
    if not model_name or not _SAFE_MODEL_NAME_RE.fullmatch(model_name):
        raise ValueError(f"Invalid model name '{model_name}' in model spec '{model}'.")
    opencode_model = model_name
    if "/" not in opencode_model:
        mapped_name = "deepseek-v4.1-flash" if opencode_model == "deepseek-flash" else opencode_model
        use_go = True
        try:
            from . import credentials, studio_settings
            use_go = studio_settings.load_opencode_use_go(credentials.default_credentials_path())
        except (OSError, ValueError, RuntimeError):
            use_go = True
        opencode_model = f"{'opencode-go' if use_go else 'opencode'}/{mapped_name}"
    if effort:
        opencode_model = f"{opencode_model}#{effort}"
    prompt_arg = (
        prompt
        if len(prompt) <= 20_000
        else f"Read and follow the complete instructions in {prompt_file}."
    )
    mapping = {
        "model": model,
        "model_name": model_name,
        "opencode_model": opencode_model,
        "effort": effort,
        "speed": speed,
        "workdir": str(workdir),
        "prompt_file": str(prompt_file),
        "output_file": str(output_file),
        "package_root": str(RESOURCE_ROOT),
        "prompt": prompt_arg,
    }
    placeholder_re = re.compile(r"\{(" + "|".join(re.escape(k) for k in mapping) + r")\}")
    rendered: list[str] = []
    retained: list[str] = []
    for token in template:
        if (not effort and "{effort}" in token) or (not speed and "{speed}" in token):
            if rendered and rendered[-1] in ("--effort", "-c", "--config"):
                rendered.pop()
                retained.pop()
            continue
        retained.append(token)
        rendered.append(placeholder_re.sub(lambda match: mapping[match.group(1)], token))
    if require_review_target:
        fields = {field for token in retained for field in placeholder_re.findall(token)}
        # OpenCode encodes both model and effort in the single provider/model#effort argument.
        if "opencode_model" in fields and _opencode_model_slot(retained):
            fields.add("model")
        if not fields.intersection({"model", "model_name"}):
            raise ValueError("Command template cannot carry model")
        if effort and not fields.intersection({"effort", "model"}):
            raise ValueError("Command template cannot carry effort")
        if speed and "speed" not in fields:
            raise ValueError("Command template cannot carry speed")
    return rendered


def review_template_error(
    provider: ProviderConfig, model: str, *, workdir: Path, prompt_file: Path, output_file: Path, prompt: str,
) -> str | None:
    """Check target-specific arguments before reserving a metered review call."""
    base, speed = split_speed(model)
    name, at, effort = base.partition("@")
    if (not _SAFE_MODEL_NAME_RE.fullmatch(name)
            or at and (not _SAFE_EFFORT_RE.fullmatch(effort) or model.endswith("+"))
            or speed and not _SAFE_EFFORT_RE.fullmatch(speed)):
        return "Invalid review model spec"
    if provider.type == "http":
        if speed:
            return "HTTP review transport cannot carry speed"
        return None
    template = provider.command
    # A reviewer must never inherit tool auto-approval from a worker template.
    write_options = {"--yolo", "-y", "--allow-all-tools", "--allow-all", "--yes", "--yes-always",
                     "--full-auto", "--dangerously-skip-permissions", "--dangerously-bypass-approvals-and-sandbox"}
    write_options.update({"--no-sandbox", "--auto-approve", "--auto-edit", "--allow-all-paths"})
    if any(token.partition("=")[0] in write_options for token in template):
        return "Review target enables unattended writes"
    # Both shipped DSH patches, and those written for local channels, read model and effort from VIBEBATON_MODEL.
    from .dsh_profiles import is_generated_overlay

    dsh_env = bool(template and PureWindowsPath(template[0]).stem.lower() == "dsh" and any(
        token == "--patch" and (is_generated_overlay(path) or path.replace("\\", "/") in (
            "{package_root}/presets/dsh-headless-opencode-go.patch.yml",
            "{package_root}/presets/dsh-headless-deepseek.patch.yml",
        )) for token, path in zip(template, template[1:])
    ))
    if dsh_env and speed:
        return "DSH patch cannot carry speed"
    official = ("dsh-headless-deepseek.patch.yml", "dsh_deepseek.patch.yml", "dsh_account.patch.yml")
    if dsh_env and effort and any(t.endswith(official) for t in template):
        from .model_catalog import _DSH_DEEPSEEK_EFFORTS

        supported = _DSH_DEEPSEEK_EFFORTS.get(name)
        if supported is not None and effort not in supported:
            return "Unsupported DeepSeek review effort"
    allowed = {"model", "model_name", "speed", "effort", "prompt", "prompt_file",
               "output_file", "package_root", "workdir"}
    for token in template:
        value = token.partition("=")[2] if token.startswith("-") and "=" in token else token
        if (token.count("{") != token.count("}") or
                (re.fullmatch(r"\{\s*\}", value) and (token != value or token != "{}"))):
            return "Invalid command placeholder"
        # Nested placeholders would leave a literal pair of braces after rendering.
        if re.search(r"\{\s*\{", token) or re.search(r"\{[a-zA-Z_]+\}\}", token):
            return "Invalid command placeholder"
        # JSON object keys are quoted. Bare fields must close and match exactly.
        for match in re.finditer(r"\{(?=\s*[^{}\s\"'])([^{}]*)(\}?)", token):
            if not match[2] or match[1] not in allowed:
                return "Invalid command placeholder"
    try:
        cmd = format_command_template(template, model=model, workdir=workdir, prompt=prompt,
                                      prompt_file=prompt_file, output_file=output_file, require_review_target=not dsh_env)
    except ValueError as exc:
        return str(exc)
    if not cmd or not cmd[0].strip():
        return "Empty command template"
    read_modes = {
        "--sandbox": {"read-only"}, "-s": {"read-only"},
        "--permission-mode": {"plan", "read-only"}, "--approval-mode": {"plan", "read-only"},
        "--mode": {"plan", "read-only"},
    }
    for i, token in enumerate(cmd):
        option, eq, value = token.partition("=")
        if option in write_options:
            return "Review target enables unattended writes"
        if token.startswith(("-s", "-c")) and len(token) > 2:
            option, eq, value = token[:2], "=", token[2:].lstrip("=")
        if option in ("-c", "--config"):
            cfg = value if eq else (cmd[i + 1] if i + 1 < len(cmd) else "")
            key, _, policy = cfg.partition("=")
            if key.strip().casefold() == "sandbox_mode" and policy.strip(" \"'") != "read-only":
                return "Review target requests write access"
        if option not in read_modes:
            continue
        if not eq:
            value = cmd[i + 1] if i + 1 < len(cmd) else ""
        if option == "--sandbox" and "--mode" in cmd and (not value or value.startswith("-")):
            continue  # AGY uses a standalone --sandbox with --mode plan.
        if value.casefold() not in read_modes[option]:
            return "Review target requests write access"
    cmd[0] = resolve_cli_binary(cmd[0]) or cmd[0]
    return _windows_batch_arg_error(cmd) or dsh_effort_error(provider, model)


def resolve_cli_binary(binary: str) -> str | None:
    """Resolve a CLI binary name/path; on Windows, prefer a newer Codex Desktop bundled CLI over a stale PATH binary."""
    if not binary:
        return None
    is_explicit_path = Path(binary).is_absolute() or "/" in binary or "\\" in binary
    if is_explicit_path:
        explicit = Path(binary)
        if explicit.is_file():
            return str(explicit.resolve())
        found_explicit = shutil.which(binary)
        if found_explicit and Path(found_explicit).is_file():
            return str(Path(found_explicit).resolve())
        return None

    found = _which_without_curdir(binary)
    if sys.platform == "win32" and binary.lower() in ("codex", "codex.exe"):
        local_app = os.environ.get("LOCALAPPDATA")
        if local_app:
            codex_bins = sorted(
                (p for p in Path(local_app).glob("OpenAI/Codex/bin/*/codex.exe") if p.is_file()),
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )
            if codex_bins:
                newest = codex_bins[0]
                if not found or newest.stat().st_mtime > Path(found).stat().st_mtime:
                    return str(newest)
    if found is None and binary.lower() in ("agy", "agy.exe"):
        if sys.platform == "win32":
            candidates = []
            local_app = os.environ.get("LOCALAPPDATA")
            if local_app:
                candidates.append(Path(local_app) / "agy" / "bin" / "agy.exe")
            candidates.append(Path.home() / "AppData" / "Local" / "agy" / "bin" / "agy.exe")
        else:
            candidates = [Path.home() / ".local" / "bin" / "agy"]
        for candidate in candidates:
            if candidate.is_file():
                return str(candidate)
    if found is None and sys.platform == "win32" and binary.lower() in ("opencode", "opencode.exe", "opencode-cli", "opencode-cli.exe"):
        candidates = []
        local_app = os.environ.get("LOCALAPPDATA")
        if local_app:
            candidates.append(Path(local_app) / "Programs" / "ai.opencode.desktop" / "opencode-cli.exe")
            candidates.append(Path(local_app) / "opencode" / "opencode.exe")
        candidates.append(Path.home() / "AppData" / "Local" / "Programs" / "ai.opencode.desktop" / "opencode-cli.exe")
        candidates.append(Path.home() / ".opencode" / "bin" / "opencode.exe")
        for candidate in candidates:
            if candidate.is_file():
                return str(candidate)
    return found


def check_provider_binary(provider: ProviderConfig) -> dict[str, str | bool]:
    """Check whether the provider's configured CLI binary exists in PATH."""
    if not provider.command:
        return {"provider": provider.name, "ok": False, "binary": "", "resolved": "", "detail": "Empty command template"}
    binary = provider.command[0]
    resolved = resolve_cli_binary(binary)
    return {
        "provider": provider.name,
        "ok": resolved is not None,
        "binary": binary,
        "resolved": resolved or "",
        "detail": "Ready" if resolved else f"Binary '{binary}' not found in PATH",
    }


def dsh_effort_error(provider: ProviderConfig, model: str) -> str | None:
    """A clear error when a command that loads a DSH patch file asks for an effort that file does
    not define for the model; None otherwise."""
    from . import model_catalog

    known = model_catalog.dsh_patch_efforts_for_command(provider.command)
    if known is None:
        return None
    model_name, _, effort = split_speed(model)[0].partition("@")
    if not effort or model_name not in known or effort in known[model_name]:
        return None
    allowed = ", ".join(known[model_name]) or "none"
    patch_arg = model_catalog._dsh_patch_arg_for_command(provider.command) or model_catalog.DSH_PATCH_FILE
    patch_ref = f"presets/{model_catalog.DSH_PATCH_FILE}" if model_catalog.DSH_PATCH_FILE in patch_arg else patch_arg
    return (f"DSH model '{model_name}' does not support thinking effort '{effort}' "
            f"(supported: {allowed}; see {patch_ref}).")


async def _start_cli_process(
    cmd: list[str], workdir: Path, env: dict[str, str], use_stdin: bool, managed_job: _WindowsJob | None,
) -> tuple[asyncio.subprocess.Process, _WindowsJob | None]:
    """Return the running process and its job. The assistant owns its own launch and job lifetime."""
    options = subprocess_tree_options()
    job = None
    if sys.platform == "win32" and managed_job is None:
        with suppress(OSError, AttributeError):
            job = _WindowsJob()
    if job is not None:
        options["creationflags"] |= _CREATE_SUSPENDED
    assigned = False
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            cwd=str(workdir),
            env=env,
            stdin=asyncio.subprocess.PIPE if use_stdin else asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            **options,
        )
        if job is not None:
            assigned = await _resume_job_child(job, proc, POST_KILL_WAIT_SEC)
        return proc, job if assigned else managed_job
    finally:
        if job is not None and not assigned:
            job.release()


def _live_command(template: list[str]) -> list[str]:
    """Select event output before interpolation. Never parse prompt contents as flags."""
    if not template:
        return template
    exe = PureWindowsPath(template[0]).name.lower()
    for suffix in (".exe", ".cmd", ".bat", ".ps1"):
        exe = exe.removesuffix(suffix)
    stop = template.index("--") if "--" in template else len(template)
    args = template[:stop]
    if exe == "codex" and args[1:2] in (["exec"], ["e"]):
        if "--json" not in args and "--experimental-json" not in args:
            args.insert(2, "--json")
    elif exe == "aider" and "--message-file" in args:
        if "--stream" not in args and "--no-stream" not in args:
            args.insert(1, "--stream")
    elif exe == "copilot" and ("-p" in args or "--prompt" in args):
        if not any(arg.partition("=")[0] == "--stream" for arg in args):
            args.insert(1, "--stream=on")
    elif exe == "dsh" and ("--profile=headless" in args or ("--profile", "headless") in zip(args, args[1:])):
        if "--json" not in args:
            args.insert(1, "--json")
    else:
        if exe in ("opencode", "opencode-cli") and args[1:2] == ["run"]:
            names, mode, values = ("--format",), "json", ("default", "json")
        elif exe in ("claude", "gemini", "agy", "qwen") and any(
            arg.partition("=")[0] in ("-p", "--print", "--prompt", "--output-format", "--input-format")
            for arg in args
        ):
            names = ("--output-format", "-o") if exe == "gemini" else ("--output-format",)
            mode, values = "stream-json", ("json", "text", "stream-json")
        else:
            return template
        for i, arg in enumerate(args):
            key, eq, value = arg.partition("=")
            if key not in names:
                continue
            if eq and value in values:
                args[i] = f"{key}={mode}"
            elif not eq and i + 1 < len(args) and args[i + 1] in values:
                args[i + 1] = mode
            else:
                return template  # Leave unsupported or malformed templates to their CLI.
            break
        else:
            pos = 2 if mode == "json" else 1
            args[pos:pos] = [names[0], mode]
        if exe == "claude" and "--verbose" not in args:
            args.append("--verbose")
    return args + template[stop:]


def _usage_fields(parsed: ParsedCLIOutput, provider: ProviderConfig, model: str,
                  pricing_settings: PricingSettings | None) -> dict[str, int | float]:
    fields: dict[str, int | float] = {}
    if parsed.prompt_tokens or parsed.completion_tokens or parsed.cached_tokens:
        fields.update(prompt_tokens=parsed.prompt_tokens, completion_tokens=parsed.completion_tokens,
                      cached_tokens=parsed.cached_tokens)
    cost_usd = parsed.cost_usd
    if parsed.prompt_tokens + parsed.completion_tokens > 0:
        try:
            cost_usd = pricing.compute_token_cost_usd(
                model, parsed.prompt_tokens, parsed.completion_tokens, parsed.cached_tokens,
                pricing_table=provider.model_pricing,
                custom_pricing=pricing_settings.custom if pricing_settings else None,
                cache_path=pricing_settings.cache_path if pricing_settings else None,
                custom_path=pricing_settings.custom_path if pricing_settings else None,
                reported_usd=parsed.cost_usd,
            )
        except ValueError:
            # Malformed usage may report more cached tokens than prompt tokens.
            pass
    if cost_usd is not None:
        fields["cost_usd"] = cost_usd
    return fields


def _attach_interrupted_usage(exc: BaseException, fields: dict[str, int | float]) -> None:
    """Pass only numeric provider usage to the caller that settles this interruption."""
    exc._vibebaton_cli_usage = fields


def interrupted_cli_usage(exc: BaseException | None) -> dict[str, int | float]:
    return getattr(exc, "_vibebaton_cli_usage", {})


async def run_provider_cli(
    provider: ProviderConfig,
    *,
    model: str,
    prompt: str,
    workdir: Path,
    prompt_file: Path,
    output_file: Path,
    default_stall_timeout: int = 300,
    default_hard_timeout: int = 1800,
    extra_env: dict[str, str] | None = None,
    pricing_settings: PricingSettings | None = None,
    recover_startup_errors: bool = False,
    review_startup: bool = False,
    meter_cli: bool = False,
    live_file: Path | None = None,
    on_stdout_chunk: Callable[[bytes], None] | None = None,
    _managed_job: _WindowsJob | None = None,
) -> CLIResult:
    """Execute a local CLI agent asynchronously with stdin prompt passing & stall protection.

    Scene routing can opt in to error results for command preparation and
    executable startup failures so routing can continue to the next target.
    ``live_file`` receives a copy of stdout as it arrives; failing to write it never affects the call.
    """
    effort_error = dsh_effort_error(provider, model)
    if effort_error:
        return CLIResult(status="error", exit_code=2, stdout="", stderr=effort_error, duration_sec=0.0, command=[])

    prompt_file.parent.mkdir(parents=True, exist_ok=True)
    output_file.parent.mkdir(parents=True, exist_ok=True)
    prompt_file.write_text(prompt, encoding="utf-8")
    if output_file.exists():
        output_file.unlink()

    try:
        cmd = format_command_template(
            _live_command(provider.command) if live_file is not None or on_stdout_chunk is not None else provider.command,
            model=model,
            workdir=workdir,
            prompt_file=prompt_file,
            output_file=output_file,
            prompt=prompt,
        )
    except ValueError as exc:
        if not recover_startup_errors:
            raise
        return CLIResult(status="error", exit_code=2, stdout="", stderr=str(exc), duration_sec=0.0, command=[])
    if not cmd:
        return CLIResult(
            status="error",
            exit_code=-1,
            stdout="",
            stderr=f"Provider '{provider.name}' has an empty command template",
            duration_sec=0.0,
            command=[],
        )

    # Resolve Windows .cmd / .bat shims (or newer bundled Codex Desktop binary) cleanly
    exe = cmd[0]
    resolved_exe = resolve_cli_binary(exe)
    if resolved_exe:
        cmd[0] = resolved_exe

    batch_err = _windows_batch_arg_error(cmd)
    if batch_err:
        return CLIResult(
            status="error",
            exit_code=2,
            stdout="",
            stderr=batch_err, failure_kind="template_error",
            duration_sec=0.0,
            command=cmd,
        )

    env = os.environ.copy()
    env.update(provider.env)
    if extra_env:
        env.update(extra_env)
    env["VIBEBATON_PROMPT_FILE"] = str(prompt_file)
    env["VIBEBATON_OUTPUT_FILE"] = str(output_file)
    env["VIBEBATON_MODEL"] = model
    env["VIBEBATON_PROVIDER"] = provider.name
    env.setdefault("VIBEBATON_SESSION_ID", str(uuid.uuid4()))

    stall_limit = provider.stall_timeout_sec or default_stall_timeout
    hard_limit = provider.hard_timeout_sec or default_hard_timeout
    start = time.monotonic()

    try:
        if resolved_exe is None and os.name == "nt" and _is_bare_executable_name(exe):
            raise FileNotFoundError(errno.ENOENT, os.strerror(errno.ENOENT), exe)
        proc, job = await _start_cli_process(cmd, workdir, env, provider.prompt_via == "stdin", _managed_job)
    except OSError as exc:
        if recover_startup_errors and (
            not os.path.isdir(workdir)
            or exc.filename == str(workdir)
            or exc.errno in (errno.ENOMEM, errno.EAGAIN, errno.EMFILE, errno.ENFILE)
        ):
            raise
        winerror = getattr(exc, "winerror", None)
        if (review_startup and not isinstance(exc, (FileNotFoundError, PermissionError, IsADirectoryError))
                and exc.errno not in (*EXECUTABLE_ERRNOS, errno.ENAMETOOLONG, errno.ENOTDIR)
                and winerror not in (*EXECUTABLE_WINERRORS, 2, 3, 5, 206)):
            raise
        if exc.errno in (errno.E2BIG, errno.ENAMETOOLONG) or winerror == 206:
            exit_code = 126
            detail = f'CLI command line or filename is too long (recommend prompt_via = "stdin"): {exc}'
        elif isinstance(exc, FileNotFoundError):
            exit_code = 127
            detail = f"CLI executable not found: {cmd[0]} ({exc})"
        elif recover_startup_errors:
            exit_code = 126
            detail = f"CLI executable could not start: {cmd[0]} ({exc})"
        else:
            raise
        return CLIResult(
            status="error",
            exit_code=exit_code,
            stdout="",
            stderr=detail, failure_kind="startup_error",
            duration_sec=time.monotonic() - start,
            command=cmd,
        )
    except ValueError as exc:
        if not recover_startup_errors or (review_startup and not any(
            marker in str(exc).lower() for marker in ("illegal environment", "embedded nul")
        )):
            raise
        return CLIResult(
            status="error",
            exit_code=126,
            stdout="",
            stderr=f"CLI executable could not start: {cmd[0]} ({exc})", failure_kind="startup_error",
            duration_sec=time.monotonic() - start,
            command=cmd,
        )

    async def send_prompt() -> None:
        if provider.prompt_via != "stdin" or proc.stdin is None:
            return
        stdin_payload = _encode_stdin_prompt(cmd, provider.name, prompt)
        try:
            proc.stdin.write(stdin_payload.encode("utf-8"))
            await proc.stdin.drain()
        except OSError:
            pass
        finally:
            try:
                proc.stdin.close()
            except OSError:
                pass

    stdout_chunks = _TailBuffer(MAX_CAPTURE_BYTES)
    stderr_chunks = _TailBuffer(MAX_CAPTURE_BYTES)
    last_activity = time.monotonic()
    live: BinaryIO | None = None
    live_bytes = 0

    def _close_live() -> None:
        nonlocal live
        if live is not None:
            stream, live = live, None
            try:
                stream.close()
            except OSError:
                pass

    def _write_live(chunk: bytes) -> None:
        nonlocal live_bytes
        keep = chunk[: max(MAX_LIVE_OUTPUT_BYTES - live_bytes, 0)]
        if live is None or not keep:
            return
        try:
            live.write(keep)
            live.flush()
            live_bytes += len(keep)
        except OSError:
            # The copy is best effort: stop writing it and let the call go on.
            _close_live()

    if live_file is not None:
        try:
            live_file.parent.mkdir(parents=True, exist_ok=True)
            live = open_gate_log(live_file, "ab")
            # Count what an undeleted earlier file already holds toward the limit.
            live_bytes = os.fstat(live.fileno()).st_size
        except OSError:
            _close_live()

    async def _drain(stream: asyncio.StreamReader | None, bucket: _TailBuffer) -> None:
        nonlocal last_activity
        if stream is None:
            return
        while True:
            chunk = await stream.read(4096)
            if not chunk:
                break
            bucket.append(chunk)
            last_activity = time.monotonic()
            if bucket is stdout_chunks:
                _write_live(chunk)
                if on_stdout_chunk is not None:
                    try:
                        on_stdout_chunk(chunk)
                    except Exception:
                        pass

    finished = asyncio.gather(send_prompt(), _drain(proc.stdout, stdout_chunks),
                              _drain(proc.stderr, stderr_chunks), proc.wait())

    timed_out = False
    stalled = False
    owns_job = job is not None and job is not _managed_job

    def preserve_usage(exc: BaseException) -> None:
        # A complete stdout receipt may precede cancellation or a local output-file error.
        # Parsing must never replace the original exception.
        if meter_cli:
            with suppress(Exception):
                parsed = parse_cli_output_and_usage(
                    stdout_chunks.decode(), "", None, review=True, truncated=stdout_chunks.truncated,
                    provider_type=provider.type, command=cmd, provider_name=provider.name,
                )
                _attach_interrupted_usage(exc, _usage_fields(parsed, provider, model, pricing_settings))

    try:
        while not finished.done():
            now = time.monotonic()
            if now - start >= hard_limit:
                timed_out = True
                break
            if now - last_activity >= stall_limit:
                stalled = True
                break
            wait_sec = min(
                0.1,
                hard_limit - (now - start),
                stall_limit - (now - last_activity),
            )
            await asyncio.wait({finished}, timeout=wait_sec)
        if not timed_out and not stalled:
            await asyncio.shield(finished)
    except BaseException as exc:
        # The pipes may have closed while we were polling. A background descendant can still be alive.
        if owns_job or not finished.done() or proc.returncode is None:
            await terminate_and_reap_process(proc, finished, job=job)
        if isinstance(exc, (asyncio.CancelledError, OSError)):
            preserve_usage(exc)
        raise
    else:
        if timed_out or stalled:
            await terminate_and_reap_process(proc, finished, job=job)
    finally:
        # Only after the child is reaped, so nothing it printed is lost and the file can be deleted.
        _close_live()
        if owns_job:
            job.release()

    out_file_truncated = False

    def read_output(errors: str) -> str | None:
        nonlocal out_file_truncated
        try:
            text, truncated = _read_output_file(output_file, errors=errors)
            out_file_truncated = truncated
            return text
        except OSError as exc:
            preserve_usage(exc)
            raise

    duration = time.monotonic() - start
    invalid_utf8 = False
    errors = "strict" if review_startup else "replace"
    try:
        stdout_text = stdout_chunks.decode(errors=errors)
        out_file_text = read_output(errors)
    except UnicodeDecodeError:
        # Preserve the distinction between corrupt transport and a real U+FFFD in user text.
        invalid_utf8 = True
        stdout_text = stdout_chunks.decode()
        out_file_text = read_output("replace")
    stderr_text = stderr_chunks.decode()
    exit_code = proc.returncode if proc.returncode is not None else -1

    parsed = parse_cli_output_and_usage(
        stdout_text, stderr_text, out_file_text,
        truncated=review_startup and (stdout_chunks.truncated or out_file_truncated),
        provider_type=provider.type, command=cmd, provider_name=provider.name, review=review_startup,
    )
    status: CLIStatus = "ok" if exit_code == 0 else "error"
    retry_after_sec = None
    quota_kind = ""
    reset_at: float | None = None
    quota_summary = ""
    reliable_reset = False
    plain = ""
    auth_text = None
    classify_failure = exit_code != 0 or bool(parsed.error)
    if timed_out:
        status = "timeout"
    elif stalled:
        status = "stalled"
    elif classify_failure:
        if review_startup:
            # Do not rescan tool logs, review text or model-authored usage fields.
            plain, quota_text = _plain_diagnostics(stdout_text) if not parsed.structured else ("", "")
            haystack = "\n".join(filter(None, (stderr_text, parsed.error, plain)))
            quota_text = "\n".join(filter(None, (stderr_text, parsed.error, quota_text)))
        else:
            haystack, service_errors = _cli_failure_diagnostics(stdout_text, stderr_text, meter_cli=meter_cli)
            if meter_cli:
                # Capture only the real stderr tail before copying the raw parsed error into it for display.
                auth_text = "\n".join(filter(None, (stderr_text[-4096:], service_errors)))
            # Parsing the raw stream a second time could turn a tool echo into a billing block.
            quota_text = haystack if meter_cli else stdout_text
        billing_signal = quota_parser.has_billing_exhaustion_signal(haystack)
        # Service messages and structured reset fields occupy separate diagnostic lines.
        flags = re.IGNORECASE | (re.MULTILINE if meter_cli and not review_startup else 0)
        rate_matched = bool(provider.rate_limit_regex and re.search(provider.rate_limit_regex, haystack, flags))
        if review_startup and any(key in haystack for key in (
            "usage_limit_exceeded", "retry_after_timestamp", "rate_limit_info", "RetryInfo", "RESOURCE_EXHAUSTED"
        )):
            rate_matched = True
        if billing_signal or rate_matched:
            status = "rate_limited"
            quota_info = quota_parser.parse_quota_signal(
                provider.name,
                provider_type=provider.type,
                base_url=provider.base_url,
                stdout=quota_text,
                stderr="" if review_startup or meter_cli else stderr_text,
            )
            quota_kind = ("billing_exhausted" if review_startup and billing_signal
                          else quota_info.quota_kind or "window_cooldown")
            reset_at = quota_info.reset_at
            quota_summary = quota_info.summary.encode("utf-8", "backslashreplace").decode("utf-8")
            reliable_reset = quota_info.reliable_reset
            retry_after_sec = (
                quota_info.retry_after_sec
                if quota_info.retry_after_sec is not None
                else parse_retry_after_seconds(haystack)
            )

    if status == "ok" and parsed.error:
        status = "error"
        if parsed.error not in stderr_text:
            stderr_text = f"{stderr_text}\n{parsed.error}" if stderr_text else parsed.error
    if classify_failure and status == "error" and provider.auth_error_regex:
        if auth_text is None:
            auth_text = "\n".join(filter(None, (stderr_text[-4096:], parsed.error, plain[-4096:])))
        if re.search(provider.auth_error_regex, auth_text, flags):
            status = "auth_failed"
    return CLIResult(
        status=status,
        exit_code=exit_code,
        stdout=stdout_text,
        stderr=stderr_text,
        duration_sec=duration,
        command=cmd,
        retry_after_sec=retry_after_sec,
        output_file_text=out_file_text,
        **_usage_fields(parsed, provider, model, pricing_settings),
        parsed_text=parsed.text if parsed.structured else None,
        invalid_utf8=invalid_utf8,
        output_truncated=(review_startup and stdout_chunks.truncated) or out_file_truncated,
        quota_kind=quota_kind,
        reset_at=reset_at,
        quota_summary=quota_summary,
        reliable_reset=reliable_reset,
    )


async def invoke_provider(
    provider: ProviderConfig,
    *,
    prompt: str,
    model: str,
    effort: str | None,
    output_file: Path | None,
    cwd: Path,
    credentials_path: Path | None = None,
    cli_executor: Callable[..., Awaitable[CLIResult]] | None = None,
    pricing_settings: PricingSettings | None = None,
    live_file: Path | None = None,
    on_stdout_chunk: Callable[[bytes], None] | None = None,
    **kwargs,
) -> CLIResult:
    """Dispatch HTTP with explicit effort or CLI with the original model spec.

    CLI calls require an output path and pass ``prompt_file`` in ``kwargs``.
    ``cli_executor`` preserves caller-supplied CLI execution hooks.
    ``pricing_settings`` supplies CLI rate overrides and pricing file paths.
    HTTP uses the explicit timeout, provider timeout, or caller default in that order.
    ``live_file`` is passed to the CLI executor only; HTTP calls have no live output.
    """
    if provider.type == "http":
        from . import http_provider

        hard_timeout_sec = kwargs.get("hard_timeout_sec")
        if hard_timeout_sec is None:
            hard_timeout_sec = provider.hard_timeout_sec or kwargs.get("default_hard_timeout")
        http_kwargs: dict[str, object] = {
            "prompt": prompt,
            "model": model,
            "effort": effort,
            "output_file": output_file,
            "cwd": cwd,
            "credentials_path": credentials_path,
            "hard_timeout_sec": hard_timeout_sec,
        }
        # Legacy transports/mocks receive the original arguments when pricing overrides are absent.
        if pricing_settings and (pricing_settings.custom or pricing_settings.cache_path or pricing_settings.custom_path):
            http_kwargs["pricing_settings"] = pricing_settings
        if kwargs.get("review_startup"):
            http_kwargs["review"] = True
        if kwargs.get("meter_http"):
            http_kwargs["metered"] = True
        return await http_provider.run_http_provider(provider, **http_kwargs)

    if output_file is None:
        raise ValueError("CLI providers require an output file.")
    execute_cli = run_provider_cli if cli_executor is None else cli_executor
    if execute_cli is not run_provider_cli:
        kwargs.pop("recover_startup_errors", None)
        kwargs.pop("review_startup", None)
        kwargs.pop("meter_cli", None)
    from .credentials import (  # credentials imports this module
        is_dsh_credential_provider, optional_env_for_provider, read_dsh_credential_refs, resolve_env_for_provider,
    )

    # Required keys only when nothing else supplies them: not in the environment, not set in the provider's
    # configured env (extra_env would override it), and not registered in DSH's own credential store for a
    # provider that reads it. An unreadable store means no key.
    try:
        required_env = resolve_env_for_provider(provider.name, credentials_path)
    except (OSError, ValueError, RuntimeError):  # RuntimeError: no home directory can be determined
        required_env = {}
    required_env = {key: value for key, value in required_env.items() if not provider.env.get(key)}
    if required_env and is_dsh_credential_provider(provider.name):
        refs = read_dsh_credential_refs()
        required_env = {key: value for key, value in required_env.items() if key not in refs}
    optional_env = optional_env_for_provider(provider.name, credentials_path)
    injected_env = {**required_env, **optional_env}
    # Only executors that take extra_env (the real one, or callers already passing it) receive the key.
    if injected_env and ("extra_env" in kwargs or execute_cli is run_provider_cli):
        kwargs["extra_env"] = {**injected_env, **(kwargs.get("extra_env") or {})}
    # Legacy executors receive their original keyword arguments with default pricing.
    if pricing_settings and (pricing_settings.custom or pricing_settings.cache_path or pricing_settings.custom_path):
        kwargs["pricing_settings"] = pricing_settings
    # Executors written before live output existed are called exactly as before when none is asked for.
    if live_file is not None:
        kwargs["live_file"] = live_file
    if on_stdout_chunk is not None:
        if execute_cli is run_provider_cli:
            kwargs["on_stdout_chunk"] = on_stdout_chunk
        else:
            try:
                params = inspect.signature(execute_cli).parameters
            except (TypeError, ValueError):
                params = {}
            if "on_stdout_chunk" in params or any(
                param.kind == inspect.Parameter.VAR_KEYWORD for param in params.values()
            ):
                kwargs["on_stdout_chunk"] = on_stdout_chunk
    return await execute_cli(
        provider,
        prompt=prompt,
        model=model,
        output_file=output_file,
        workdir=cwd,
        **kwargs,
    )
