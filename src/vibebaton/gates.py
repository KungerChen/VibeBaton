"""Deterministic mechanical gate runner (Lint / Typecheck / Unit Test / Build)."""

from __future__ import annotations

import asyncio
import json
import locale
import logging
import os
import re
import shutil
import subprocess
import sys
import time
from collections import deque
from collections.abc import Callable, Sequence
from contextlib import ExitStack, suppress
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Any
from urllib.parse import urlsplit
from urllib.request import url2pathname

from ._windows_job import _CREATE_SUSPENDED, _WindowsJob, _resume_job_child
from .cli_runner import (
    MAX_CAPTURE_BYTES,
    POST_KILL_WAIT_SEC,
    _which_without_curdir,
    subprocess_tree_options,
    terminate_and_reap_process,
)
from .gate_log_io import open_gate_log
from .git_ops import _matches_any_glob
from .regression_lock import STUDIO_GATE, gate_run_slot
from .regression_proof import verify_regression


# One ``http.server`` / Common Log Format access line, e.g.
# 127.0.0.1 - - [04/Dec/2026 19:00:51] "POST /api/graph/validate HTTP/1.1" 200 -
_ACCESS_LOG_LINE = re.compile(r'\S+ - - \[[^\]]+\] "[A-Z]+ \S+ HTTP/\d(?:\.\d)?" \d{3} (?:-|\d+)')
_UNITTEST_FAILURE = re.compile(r"^(?:FAIL|ERROR): \S+ \(([\w.]+)\)", re.MULTILINE)
_PYTEST_FAILURE = re.compile(r"^(?:FAILED|ERROR) ([^\s:]+\.py)(?:::|\s|$)", re.MULTILINE)
_DISCOVER_START_DIR = re.compile(r"\s(?:-s|--start-directory)\s+[\"']?([^\s\"']+)")
_MAX_OUT_OF_SCOPE_TESTS = 10
# Live gate logs: a copy of a running gate's output that Studio reads while the command runs.
MAX_LIVE_LOG_BYTES = 16 * 1024 * 1024
LIVE_LOG_TAIL_BYTES = 16 * 1024
_LIVE_LOG_FOOTER = re.compile(rb"\n\[vibebaton\] gate exit (-?\d+) after [\d.]+s\n\Z")

_WINDOWS_INLINE_PYTHON_GATE = re.compile(
    r'cmd(?:\.exe)? +/c +"(?P<prefix>(?:set +[a-z_][a-z_0-9]*=[^"&|<>^\r\n]*&& *)+'
    r'python(?:\.exe)? +-c +)\\"(?P<source>[^"\r\n]+)(?<!\\)\\""',
    re.IGNORECASE,
)
_WINDOWS_EXPLICIT_SHELL = re.compile(
    r"^\s*(?:cmd(?:\.exe)?|powershell(?:\.exe)?|pwsh(?:\.exe)?)\b",
    re.IGNORECASE,
)
_INLINE_SOURCE = re.compile(
    r'(?<![\w.-])(?:python(?:\d+(?:\.\d+)?)?|py|node)(?:\.exe)?"?\s+'
    r"""(?:[-\w.]+\s+)*?(?:-c|-e|--eval)\s+(?:"(?:[^"\\]|\\.)*"|'[^']*')""",
    re.IGNORECASE,
)
_CMD_IF_EXIST = re.compile(r'if\s+(?:not\s+)?exist\s+(?:"[^"]+"|[^\s"&|<>^()]+)\s+', re.IGNORECASE)
_CMD_WORD = re.compile(r'"[^"]*"|[^\s"&|<>^()]+')
_CMD_PATH = re.compile(r'(?:[A-Za-z]:)?[\w. -]+(?:[\\/][\w. -]+)+')
_CMD_SWITCH = re.compile(r'(?:cd|chdir|copy|del|dir|echo|erase|exit|for|if|move|rd|rmdir|set|start|type)/', re.IGNORECASE)
_CMD_EXTENSIONS = (".exe", ".cmd", ".bat", ".com")
_CMD_NULL_REDIRECT = re.compile(r'([<>][ \t]*)/dev/null(?=$|[\s&|<>()])')
_POSIX_SHELL_PATTERNS = (
    re.compile(r"(?:^|[;&|()])\s*if\s+\[\[?"),
    re.compile(r"(?:^|;)\s*(?:then|elif|fi)\b"),
    re.compile(r"(?:^|[;&|()])\s*test\s+-[znfderwx]\b"),
    re.compile(r"\$\([^)]+\)"),
    re.compile(r"(?:^|[;&|()])\s*\[\s+-[znfderwx]\s+"),
    re.compile(r"(?:^|[;&|()])\s*\[\[[\s\S]+?\]\]"),
    re.compile(r"\|\s*(?:grep|awk|sed|wc|head|tail|xargs)\b"),
    re.compile(r"^\s*[A-Za-z_][A-Za-z0-9_]*=\S+\s+\S+"),
)


def _is_wsl_bash_stub(path: Path) -> bool:
    norm = str(path).replace("/", "\\").lower()
    return "\\windowsapps\\" in norm or "\\system32\\" in norm


def _find_windows_posix_bash() -> str | None:
    """Locate Git for Windows bash.exe, avoiding WSL bash stubs."""
    candidates: list[Path] = []
    git_path = _which_without_curdir("git")
    if git_path:
        git_root = Path(git_path).resolve().parent.parent
        candidates.extend([git_root / "bin" / "bash.exe", git_root / "usr" / "bin" / "bash.exe"])
    for env_key, sub in (
        ("ProgramFiles", Path("Git") / "bin" / "bash.exe"),
        ("ProgramFiles(x86)", Path("Git") / "bin" / "bash.exe"),
        ("LOCALAPPDATA", Path("Programs") / "Git" / "bin" / "bash.exe"),
    ):
        base = os.environ.get(env_key)
        if base:
            candidates.append(Path(base) / sub)
    for candidate in candidates:
        if candidate.is_file() and not _is_wsl_bash_stub(candidate):
            return str(candidate)
    bash_on_path = _which_without_curdir("bash")
    if bash_on_path:
        resolved = Path(bash_on_path)
        if resolved.is_file() and not _is_wsl_bash_stub(resolved):
            return str(resolved)
    return None


def _looks_like_posix_shell(command: str) -> bool:
    """Return True when a command uses POSIX shell syntax unsupported by cmd.exe."""
    stripped = command.strip()
    if not stripped or _WINDOWS_EXPLICIT_SHELL.match(stripped):
        return False
    # A literal in python -c or node -e is not a request for Bash substitution.
    shell_text = _INLINE_SOURCE.sub('""', stripped)
    shell_text = re.sub(r"\^.", " ", shell_text)
    return any(pattern.search(shell_text) for pattern in _POSIX_SHELL_PATTERNS)


def _cmd_program(word: str, workdir: Path | None) -> str:
    """Distinguish executable paths from compact switches such as dir/b."""
    path = word.strip('"')
    if "/" not in path or not _CMD_PATH.fullmatch(path) or _CMD_SWITCH.match(word):
        return word
    # Explicit paths still work after a directory change, e.g. cd web && node_modules/.bin/vitest.
    if path.lower().endswith(_CMD_EXTENSIONS) or path.startswith(("./", "../")) or path.count("/") > 1:
        return word.replace("/", "\\")
    # cmd also accepts an omitted extension. Only infer it against the gate checkout.
    if workdir is not None and any((workdir / (path + ext)).is_file() for ext in _CMD_EXTENSIONS):
        return word.replace("/", "\\")
    return word


def _normalize_windows_cmd_executables(command: str, workdir: Path | None = None) -> str:
    """Rewrite program paths and null redirects only at cmd.exe syntax boundaries."""
    explicit_shell = _WINDOWS_EXPLICIT_SHELL.match(command)
    out: list[str] = []
    at_cmd_start = not explicit_shell
    i = 0
    while i < len(command):
        ch = command[i]
        if ch == "^":
            # Outside double quotes, a caret protects the following metacharacter.
            out.append(command[i:i + 2])
            at_cmd_start = False
            i += 2
            continue
        if at_cmd_start:
            if ch.isspace() or ch == "(":
                out.append(ch)
                i += 1
                continue
            if condition := _CMD_IF_EXIST.match(command, i):
                out.append(condition.group())
                i = condition.end()
                continue
        if word := _CMD_WORD.match(command, i):
            value = word.group()
            out.append(_cmd_program(value, workdir) if at_cmd_start else value)
            at_cmd_start = False
            i = word.end()
            continue
        if ch == '"':
            # Leave an unterminated argument to the shell.
            out.append(command[i:])
            break
        if redirect := _CMD_NULL_REDIRECT.match(command, i):
            out.append(redirect[1] + "NUL")
            i = redirect.end()
            continue
        at_cmd_start = not explicit_shell and ch in "&|"
        out.append(ch)
        i += 1
    return "".join(out)


def _decode_process_output(data: bytes) -> str:
    """Decode subprocess bytes as UTF-8, falling back to Windows locale encoding."""
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        if sys.platform == "win32":
            # getpreferredencoding(False) returns UTF-8 again under Studio's -X utf8.
            return data.decode(locale.getencoding(), errors="replace")
        return data.decode("utf-8", errors="replace")


@dataclass
class GateCommandResult:
    command: str
    passed: bool
    exit_code: int
    stdout: str
    stderr: str
    duration_sec: float
    environment_error: str | None = None
    regression: dict | None = None


@dataclass
class GateSuiteResult:
    passed: bool
    results: list[GateCommandResult]

    @property
    def environment_error(self) -> str | None:
        return self.results[-1].environment_error if self.results else None

    def summary_text(self, max_chars: int = 8000) -> str:
        sections: list[list[str]] = []  # [fixed prefix, trimmable output tail]
        for r in self.results:
            badge = "PASS" if r.passed else f"FAIL (exit={r.exit_code})"
            sections.append([f"### Gate `{r.command}` -> {badge} ({r.duration_sec:.2f}s)", ""])
            if not r.passed:
                for label, raw in (("STDOUT", r.stdout), ("STDERR", r.stderr)):
                    body = _drop_access_log_lines(raw).strip()
                    if body:
                        sections.append([f"{label}:\n", body])
        budget = max_chars - sum(len(prefix) for prefix, _ in sections) - 2 * (len(sections) - 1)
        # Share the budget fairly; shorter streams go first so their unused share flows to longer ones.
        streams = sorted((s for s in sections if s[1]), key=lambda s: len(s[1]))
        for i, section in enumerate(streams):
            keep = max(min(len(section[1]), budget // (len(streams) - i)), 0)
            section[1] = section[1][len(section[1]) - keep:]
            budget -= keep
        text = "\n\n".join(prefix + body for prefix, body in sections)
        return text[-max_chars:]


def _drop_access_log_lines(text: str) -> str:
    return "\n".join(line for line in text.splitlines() if not _ACCESS_LOG_LINE.fullmatch(line))


def _failing_test_module(dotted: str, roots: list[Path]) -> Path | None:
    """Map a unittest id to the one test file it names, trying the longest dotted prefix first."""
    parts = dotted.split(".")
    found: set[Path] = set()
    for root in roots:
        for end in range(len(parts), 0, -1):
            candidate = root.joinpath(*parts[:end]).with_suffix(".py")
            if candidate.is_file():
                found.add(candidate)
                break
    return found.pop() if len(found) == 1 else None


def out_of_scope_failing_tests(suite: GateSuiteResult, workdir: Path, allowed_paths: list[str]) -> list[str]:
    """Return failing test files under ``workdir`` that ``allowed_paths`` does not let the task edit."""
    if not allowed_paths:
        return []
    found: list[str] = []
    for r in suite.results:
        if r.passed:
            continue
        output = f"{r.stdout}\n{r.stderr}"
        roots = [workdir]
        if "discover" in r.command:
            roots += [workdir / start for start in _DISCOVER_START_DIR.findall(r.command)]
        paths = [_failing_test_module(dotted, roots) for dotted in _UNITTEST_FAILURE.findall(output)]
        paths += [workdir / rel for rel in _PYTEST_FAILURE.findall(output) if (workdir / rel).is_file()]
        for path in paths:
            if path is None or not path.is_relative_to(workdir):
                continue
            rel = path.relative_to(workdir).as_posix()
            if rel not in found and not _matches_any_glob(rel, allowed_paths):
                found.append(rel)
    return found[:_MAX_OUT_OF_SCOPE_TESTS]


class _LiveLog:
    """Append a running gate's output to a file, up to ``MAX_LIVE_LOG_BYTES``."""

    def __init__(self, path: Path) -> None:
        self._file: IO[bytes] = open_gate_log(path, "ab")
        self._written = 0

    def write(self, chunk: bytes) -> None:
        if self._written >= MAX_LIVE_LOG_BYTES:
            return
        keep = chunk[: MAX_LIVE_LOG_BYTES - self._written]
        self._file.write(keep)
        self._file.flush()
        self._written += len(keep)
        if self._written >= MAX_LIVE_LOG_BYTES:
            self._file.write(b"\n[vibebaton] live log limit reached; the receipt keeps the final output\n")
            self._file.flush()

    def close(self, exit_code: int, duration_sec: float) -> None:
        try:
            self._file.write(f"\n[vibebaton] gate exit {exit_code} after {duration_sec:.1f}s\n".encode("utf-8"))
        finally:
            self._file.close()


_REGRESSION_ROW = re.compile(
    rb"(?m)^(?P<platform>WSL2 |Windows |Linux )?\[(?P<index> *[0-9]{1,6})/(?P<total>[0-9]{1,6})\]"
    rb" +(?:ok|FAIL) +test_[^ \r\n]+\.py +[0-9]+ tests +[0-9.]+s"
)


def _studio_progress(data: bytes) -> bytes:
    """Older seeds label rows by dispatch position. Count first results separately per platform."""
    counts: dict[tuple[bytes | None, bytes], int] = {}
    view = bytearray(data)
    for row in _REGRESSION_ROW.finditer(data):
        key = row["platform"], row["total"]
        total = int(row["total"])
        if not 1 <= int(row["index"]) <= total:
            continue
        number = counts.get(key, 0) % total + 1
        counts[key] = number
        start, end = row.span("index")
        label = str(number).encode("ascii").rjust(end - start)
        if len(label) == end - start:
            view[start:end] = label
    return bytes(view)


def read_gate_live_log(
    path: Path, max_bytes: int = LIVE_LOG_TAIL_BYTES, *, studio_progress: bool = False,
) -> dict[str, Any]:
    """Return the tail of a live gate log and whether its command has finished."""
    try:
        with open_gate_log(path, "rb") as fh:
            size = os.fstat(fh.fileno()).st_size
            fh.seek(max(0, size - max_bytes))
            tail = fh.read(max_bytes)
            if studio_progress and _REGRESSION_ROW.search(tail) and size <= MAX_LIVE_LOG_BYTES + 256:
                # Count rows before the visible tail too. Never alter the log or the gate receipt.
                if size > max_bytes:
                    fh.seek(0)
                    tail = fh.read(size - max_bytes) + tail
                tail = _studio_progress(tail)[max(0, size - max_bytes):]
    except FileNotFoundError:
        return {"text": "", "size": 0, "truncated": False, "finished": False, "exit_code": None}
    footer = _LIVE_LOG_FOOTER.search(tail)
    if footer:
        tail = tail[: footer.start()]
    if size > max_bytes:
        drop = 0
        while drop < 3 and drop < len(tail) and 0x80 <= tail[drop] <= 0xBF:
            drop += 1
        if drop:
            tail = tail[drop:]
    return {
        "text": _decode_process_output(tail),
        "size": size,
        "truncated": size > max_bytes,
        "finished": footer is not None,
        "exit_code": int(footer.group(1)) if footer else None,
    }


async def _drain_gate_stream(
    stream: asyncio.StreamReader | None,
    max_bytes: int | None = None,
    live: _LiveLog | None = None,
) -> bytes:
    """Read a subprocess stream until EOF while retaining the newest ``max_bytes`` bytes."""
    if stream is None:
        return b""
    limit = max(0, MAX_CAPTURE_BYTES if max_bytes is None else max_bytes)
    chunks: deque[bytes] = deque()
    captured = 0
    truncated = False
    while True:
        chunk = await stream.read(4096)
        if not chunk:
            break
        if live is not None:
            live.write(chunk)
        if limit == 0:
            truncated = True
            continue
        if len(chunk) >= limit:
            if captured > 0 or len(chunk) > limit:
                truncated = True
            chunks.clear()
            chunks.append(chunk[-limit:])
            captured = limit
            continue
        chunks.append(chunk)
        captured += len(chunk)
        while captured > limit:
            head = chunks[0]
            excess = captured - limit
            if len(head) <= excess:
                chunks.popleft()
                captured -= len(head)
            else:
                chunks[0] = head[excess:]
                captured -= excess
            truncated = True
    data = b"".join(chunks)
    if truncated:
        drop = 0
        while drop < 3 and drop < len(data) and 0x80 <= data[drop] <= 0xBF:
            drop += 1
        if drop:
            data = data[drop:]
    return data


async def run_gate_command(
    command: str, workdir: Path, timeout_sec: int = 1800, live_log: Path | None = None,
) -> GateCommandResult:
    """Execute a single shell verification command inside a worktree.

    With ``live_log``, output is also appended to that file as it arrives, and a footer marks the end.
    """
    live = _LiveLog(live_log) if live_log is not None else None
    start = None
    env = os.environ.copy()

    def report(message: str) -> None:
        if live is not None:
            live.write((message + "\n").encode("utf-8"))
        else:
            logging.getLogger(__name__).info("%s", message)

    try:
        async with gate_run_slot(command, workdir, env, report, live_log=live_log):
            start = time.monotonic()
            result = await _run_gate_command(command, workdir, timeout_sec, live, start, env)
            if result.passed and STUDIO_GATE in env:
                try:
                    result.regression = await asyncio.to_thread(verify_regression, json.loads(env[STUDIO_GATE]))
                    if result.stderr.splitlines()[-1:] != ["VB-REGRESSION " + result.regression["sha256"]]:
                        raise ValueError("missing or mismatched completion digest")
                except (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError) as exc:
                    result.passed, result.exit_code = False, 1
                    message = f"Python regression receipt rejected: {exc}"
                    result.stderr += "\n" + message
                    report(message)
    except BaseException as exc:
        if start is None and isinstance(exc, OSError):
            result = _gate_environment_failure(command, exc, time.monotonic())
        else:
            if live is not None:
                with suppress(OSError):
                    live.close(-1, time.monotonic() - start if start is not None else 0)
            raise
    if live is not None:
        live.close(result.exit_code, result.duration_sec)
    return result


def _gate_environment_failure(command: str, exc: Exception, start: float) -> GateCommandResult:
    error = f"{type(exc).__name__}: {exc}"
    return GateCommandResult(
        command=command,
        passed=False,
        exit_code=126 if isinstance(exc, PermissionError) else 127,
        stdout="",
        stderr=error,
        duration_sec=time.monotonic() - start,
        environment_error=error,
    )


def detect_editable_venv_warnings(repo: Path, extra_dirs: Sequence[str] = ()) -> list[dict[str, str]]:
    """Detect virtual environments under ``repo`` containing editable installs pointing into ``repo``."""
    repo_root = repo.resolve()
    venv_rels = list(dict.fromkeys([".venv", "venv", *(d.strip().replace("\\", "/").strip("/") for d in extra_dirs if d.strip())]))
    warnings: list[dict[str, str]] = []
    seen_venvs: set[str] = set()
    for rel in venv_rels:
        venv_path = repo_root / rel
        if not (venv_path / "pyvenv.cfg").is_file():
            continue
        try:
            venv_resolved = venv_path.resolve()
        except OSError:
            continue
        if not venv_resolved.is_relative_to(repo_root):
            continue
        site_packages: list[Path] = []
        win_sp = venv_resolved / "Lib" / "site-packages"
        if win_sp.is_dir():
            site_packages.append(win_sp)
        lib_dir = venv_resolved / "lib"
        if lib_dir.is_dir():
            for child in lib_dir.iterdir():
                sp = child / "site-packages"
                if child.is_dir() and child.name.startswith("python") and sp.is_dir():
                    site_packages.append(sp)
        for sp in site_packages:
            if rel in seen_venvs:
                break
            for pth in sorted(sp.glob("*.pth")):
                try:
                    lines = pth.read_text(encoding="utf-8", errors="replace").splitlines()
                except OSError:
                    continue
                for line in lines:
                    entry = line.strip()
                    if not entry or entry.startswith(("#", "import ")):
                        continue
                    try:
                        target = Path(entry).resolve()
                    except OSError:
                        continue
                    if target == repo_root or target.is_relative_to(repo_root):
                        warnings.append({"venv_dir": rel, "source": pth.name, "target": str(target)})
                        seen_venvs.add(rel)
                        break
                if rel in seen_venvs:
                    break
            if rel in seen_venvs:
                continue
            for dist_info in sorted(sp.glob("*.dist-info")):
                direct_url = dist_info / "direct_url.json"
                if not direct_url.is_file():
                    continue
                try:
                    payload = json.loads(direct_url.read_text(encoding="utf-8"))
                except (OSError, ValueError, RecursionError):
                    continue
                if not isinstance(payload, dict):
                    continue
                dir_info = payload.get("dir_info")
                url = payload.get("url")
                if not (isinstance(dir_info, dict) and dir_info.get("editable") is True and isinstance(url, str)):
                    continue
                parsed = urlsplit(url)
                if parsed.scheme != "file" or parsed.netloc.lower() not in ("", "localhost"):
                    continue
                try:
                    raw_path = url2pathname(parsed.path)
                    if not raw_path:
                        continue
                    target = Path(raw_path).resolve()
                except OSError:
                    continue
                if target == repo_root or target.is_relative_to(repo_root):
                    warnings.append({"venv_dir": rel, "source": dist_info.name, "target": str(target)})
                    seen_venvs.add(rel)
                    break
    return warnings


async def _run_gate_command(
    command: str, workdir: Path, timeout_sec: int, live: _LiveLog | None, start: float,
    env: dict[str, str],
) -> GateCommandResult:
    env.setdefault("PYTHONDONTWRITEBYTECODE", "1")
    env.setdefault("PYTHONUTF8", "1")
    priority_dirs = [str(p) for p in (workdir / "src", workdir) if p.is_dir()]
    if priority_dirs:
        existing_parts = [p for p in env.get("PYTHONPATH", "").split(os.pathsep) if p]
        env["PYTHONPATH"] = os.pathsep.join(dict.fromkeys([*priority_dirs, *existing_parts]))
    exec_cmd = command
    bash_path: str | None = None
    if sys.platform == "win32":
        if _looks_like_posix_shell(command):
            bash_path = _find_windows_posix_bash()
        if bash_path is None:
            # The subprocess shell supplies cmd.exe. Quote the Python source for that shell.
            inline_python = _WINDOWS_INLINE_PYTHON_GATE.fullmatch(exec_cmd)
            if inline_python:
                exec_cmd = f'{inline_python["prefix"]}"{inline_python["source"]}"'
            else:
                exec_cmd = _normalize_windows_cmd_executables(exec_cmd, workdir)
    cwd = str(workdir)
    tree_options = subprocess_tree_options()
    with ExitStack() as resources:
        job = None
        if sys.platform == "win32":
            # A restricted host may not support jobs or NtResumeProcess.
            with suppress(OSError, AttributeError):
                job = _WindowsJob()
        if job is not None:
            resources.callback(job.release)
            tree_options["creationflags"] |= _CREATE_SUSPENDED
        try:
            if STUDIO_GATE in env:
                # Keep the approved command as the gate identity. Never execute a
                # worker-provided shell string for a registered Python run.
                runner = json.loads(env[STUDIO_GATE])["runner"]
                proc = await asyncio.create_subprocess_exec(
                    sys.executable, "-I", "-B", "-X", "utf8", runner, "--milestone",
                    cwd=cwd, env=env, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                    **tree_options,
                )
            elif bash_path is not None:
                proc = await asyncio.create_subprocess_exec(
                    bash_path, "-c", exec_cmd,
                    cwd=cwd, env=env, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                    **tree_options,
                )
            else:
                proc = await asyncio.create_subprocess_shell(
                    exec_cmd,
                    cwd=cwd, env=env, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                    **tree_options,
                )
            if job is not None and not await _resume_job_child(job, proc, POST_KILL_WAIT_SEC):
                job = None
        except OSError as exc:
            return _gate_environment_failure(command, exc, start)
        return await _wait_for_gate(proc, command, timeout_sec, live, start, job)


async def _wait_for_gate(
    proc: asyncio.subprocess.Process, command: str, timeout_sec: int,
    live: _LiveLog | None, start: float, job: _WindowsJob | None,
) -> GateCommandResult:
    child_tasks = (
        asyncio.create_task(_drain_gate_stream(proc.stdout, live=live)),
        asyncio.create_task(_drain_gate_stream(proc.stderr, live=live)),
        asyncio.create_task(proc.wait()),
    )
    finished = asyncio.gather(*child_tasks)
    deadline = asyncio.timeout(timeout_sec)
    try:
        async with deadline:
            stdout_b, stderr_b, _ = await asyncio.shield(finished)
        exit_code = proc.returncode if proc.returncode is not None else -1
    except BaseException as exc:
        # gather can fail before the other stream and proc.wait() have finished.
        cleanup = asyncio.gather(*child_tasks, return_exceptions=True) if finished.done() else finished
        await terminate_and_reap_process(proc, cleanup, POST_KILL_WAIT_SEC, job)
        if not isinstance(exc, TimeoutError) or not deadline.expired():
            raise
        stdout_b, stderr_b = b"", b""
        # Keep what the killed command printed when its pipes closed in time, so the hang is locatable.
        if finished.done() and not finished.cancelled() and finished.exception() is None:
            stdout_b, stderr_b, _ = finished.result()
        stderr_b += (b"\n" if stderr_b else b"") + f"Gate command timed out after {timeout_sec}s".encode("utf-8")
        exit_code = 124

    duration = time.monotonic() - start
    return GateCommandResult(
        command=command,
        passed=(exit_code == 0),
        exit_code=exit_code,
        stdout=_decode_process_output(stdout_b),
        stderr=_decode_process_output(stderr_b),
        duration_sec=duration,
    )


async def run_gate_suite(
    commands: list[str], workdir: Path, timeout_sec: int = 1800,
    on_command_start: Callable[[int, int, str], Path | None] | None = None,
    *, capture_command_errors: bool = False,
) -> GateSuiteResult:
    """Run a sequence of deterministic verification commands, stopping on the first failure.

    ``on_command_start(index, total, command)`` runs before each command (1-based index) and may return
    the path of a live log for that command.
    Background final approval captures command exceptions to keep earlier results available for receipts.
    """
    results: list[GateCommandResult] = []
    runnable = [cmd for cmd in commands if cmd.strip()]
    for index, cmd in enumerate(runnable, 1):
        start = time.monotonic()
        try:
            live_log = on_command_start(index, len(runnable), cmd) if on_command_start else None
        except Exception as exc:
            if not capture_command_errors:
                raise
            res = _gate_environment_failure(cmd, exc, start)
        else:
            try:
                res = await run_gate_command(cmd, workdir=workdir, timeout_sec=timeout_sec, live_log=live_log)
            except (OSError, subprocess.SubprocessError) as exc:
                if not capture_command_errors:
                    raise
                res = _gate_environment_failure(cmd, exc, start)
        results.append(res)
        if not res.passed:
            return GateSuiteResult(passed=False, results=results)
    return GateSuiteResult(passed=True, results=results)
