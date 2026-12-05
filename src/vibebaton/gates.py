"""Deterministic mechanical gate runner (Lint / Typecheck / Unit Test / Build)."""

from __future__ import annotations

import asyncio
import locale
import os
import re
import shutil
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from .cli_runner import (
    MAX_CAPTURE_BYTES,
    POST_KILL_WAIT_SEC,
    subprocess_tree_options,
    terminate_and_reap_process,
)
from .git_ops import _matches_any_glob


# One ``http.server`` / Common Log Format access line, e.g.
# 127.0.0.1 - - [04/Dec/2026 19:00:51] "POST /api/graph/validate HTTP/1.1" 200 -
_ACCESS_LOG_LINE = re.compile(r'\S+ - - \[[^\]]+\] "[A-Z]+ \S+ HTTP/\d(?:\.\d)?" \d{3} (?:-|\d+)')
_UNITTEST_FAILURE = re.compile(r"^(?:FAIL|ERROR): \S+ \(([\w.]+)\)", re.MULTILINE)
_PYTEST_FAILURE = re.compile(r"^(?:FAILED|ERROR) ([^\s:]+\.py)(?:::|\s|$)", re.MULTILINE)
_DISCOVER_START_DIR = re.compile(r"\s(?:-s|--start-directory)\s+[\"']?([^\s\"']+)")
_MAX_OUT_OF_SCOPE_TESTS = 10

_WINDOWS_INLINE_PYTHON_GATE = re.compile(
    r'cmd(?:\.exe)? +/c +"(?P<prefix>(?:set +[a-z_][a-z_0-9]*=[^"&|<>^\r\n]*&& *)+'
    r'python(?:\.exe)? +-c +)\\"(?P<source>[^"\r\n]+)(?<!\\)\\""',
    re.IGNORECASE,
)
_WINDOWS_EXPLICIT_SHELL = re.compile(
    r"^\s*(?:cmd(?:\.exe)?|powershell(?:\.exe)?|pwsh(?:\.exe)?)\b",
    re.IGNORECASE,
)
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
    git_path = shutil.which("git")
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
    bash_on_path = shutil.which("bash")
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
    return any(pattern.search(stripped) for pattern in _POSIX_SHELL_PATTERNS)


def _decode_process_output(data: bytes) -> str:
    """Decode subprocess bytes as UTF-8, falling back to Windows locale encoding."""
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        if sys.platform == "win32":
            encoding = locale.getpreferredencoding(False) or "mbcs"
            return data.decode(encoding, errors="replace")
        return data.decode("utf-8", errors="replace")


@dataclass
class GateCommandResult:
    command: str
    passed: bool
    exit_code: int
    stdout: str
    stderr: str
    duration_sec: float


@dataclass
class GateSuiteResult:
    passed: bool
    results: list[GateCommandResult]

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


async def _drain_gate_stream(
    stream: asyncio.StreamReader | None,
    max_bytes: int = MAX_CAPTURE_BYTES,
) -> bytes:
    """Read a subprocess stream until EOF while bounding retained memory to ``max_bytes``."""
    if stream is None:
        return b""
    chunks: list[bytes] = []
    captured = 0
    while True:
        chunk = await stream.read(4096)
        if not chunk:
            break
        if captured < max_bytes:
            keep = chunk[: max_bytes - captured]
            chunks.append(keep)
            captured += len(keep)
    return b"".join(chunks)


async def run_gate_command(command: str, workdir: Path, timeout_sec: int = 1800) -> GateCommandResult:
    """Execute a single shell verification command inside a worktree."""
    start = time.monotonic()
    env = os.environ.copy()
    env.setdefault("PYTHONDONTWRITEBYTECODE", "1")
    env.setdefault("PYTHONUTF8", "1")
    src_dir = workdir / "src"
    if src_dir.is_dir():
        existing_pp = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = f"{src_dir}{os.pathsep}{existing_pp}" if existing_pp else str(src_dir)
    exec_cmd = command
    bash_path: str | None = None
    if sys.platform == "win32":
        if _looks_like_posix_shell(command):
            bash_path = _find_windows_posix_bash()
        if bash_path is None:
            exec_cmd = re.sub(r"([<>]\s*)/dev/null\b", r"\1NUL", exec_cmd)
            # The subprocess shell supplies cmd.exe. Quote the Python source for that shell.
            inline_python = _WINDOWS_INLINE_PYTHON_GATE.fullmatch(exec_cmd)
            if inline_python:
                exec_cmd = f'{inline_python["prefix"]}"{inline_python["source"]}"'
    if bash_path is not None:
        proc = await asyncio.create_subprocess_exec(
            bash_path,
            "-c",
            exec_cmd,
            cwd=str(workdir),
            env=env,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            **subprocess_tree_options(),
        )
    else:
        proc = await asyncio.create_subprocess_shell(
            exec_cmd,
            cwd=str(workdir),
            env=env,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            **subprocess_tree_options(),
        )
    finished = asyncio.gather(
        _drain_gate_stream(proc.stdout),
        _drain_gate_stream(proc.stderr),
        proc.wait(),
    )
    try:
        stdout_b, stderr_b, _ = await asyncio.wait_for(asyncio.shield(finished), timeout=timeout_sec)
        exit_code = proc.returncode if proc.returncode is not None else -1
    except asyncio.TimeoutError:
        await terminate_and_reap_process(proc, finished, POST_KILL_WAIT_SEC)
        stdout_b, stderr_b = b"", b""
        # Keep what the killed command printed when its pipes closed in time, so the hang is locatable.
        if finished.done() and not finished.cancelled() and finished.exception() is None:
            stdout_b, stderr_b, _ = finished.result()
        stderr_b += (b"\n" if stderr_b else b"") + f"Gate command timed out after {timeout_sec}s".encode("utf-8")
        exit_code = 124
    except asyncio.CancelledError:
        await terminate_and_reap_process(proc, finished, POST_KILL_WAIT_SEC)
        raise

    duration = time.monotonic() - start
    return GateCommandResult(
        command=command,
        passed=(exit_code == 0),
        exit_code=exit_code,
        stdout=_decode_process_output(stdout_b),
        stderr=_decode_process_output(stderr_b),
        duration_sec=duration,
    )


async def run_gate_suite(commands: list[str], workdir: Path, timeout_sec: int = 1800) -> GateSuiteResult:
    """Run a sequence of deterministic verification commands, stopping on the first failure."""
    results: list[GateCommandResult] = []
    for cmd in commands:
        if not cmd.strip():
            continue
        res = await run_gate_command(cmd, workdir=workdir, timeout_sec=timeout_sec)
        results.append(res)
        if not res.passed:
            return GateSuiteResult(passed=False, results=results)
    return GateSuiteResult(passed=True, results=results)
