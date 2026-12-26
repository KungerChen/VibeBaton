"""Experimental, trusted PTY quota probe for Claude and Codex subscription CLIs.

The probe runs the interactive CLI in an isolated temporary directory, sends the
usage/status slash command through a real pseudo terminal, strips terminal
control sequences, and parses only numeric 5h/weekly quota windows.  It never
reads arbitrary provider commands from the workspace and never returns raw
terminal text.
"""

from __future__ import annotations

import copy
import ctypes
import errno
import math
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Literal, TypedDict, cast

from . import cli_runner, quota_parser

PROVIDER_CLAUDE, PROVIDER_CODEX = "claude_sub", "codex_sub"
PROVIDER_IDS = (PROVIDER_CLAUDE, PROVIDER_CODEX)
SOURCE_PTY_PROBE, SOURCE_NONE = "pty_probe", "none"
PROBE_TIMEOUT_SEC = 10.0
MAX_OUTPUT_BYTES = 64 * 1024
_INPUT_DELAY_SEC = 0.6
_SETTLE_SEC = 0.35
_POLL_INTERVAL_SEC = 0.05
_WINDOWS_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
_WINDOWS_EXTENDED_STARTUPINFO_PRESENT = 0x00080000
_PROC_THREAD_ATTRIBUTE_PSEUDOCONSOLE = 0x00020016
_STARTF_USESTDHANDLES = 0x00000100

WindowName = Literal["5h", "weekly"]
_VALID_WINDOWS: tuple[WindowName, ...] = ("5h", "weekly")
PtyQuotaWindow = TypedDict(
    "PtyQuotaWindow",
    {"window": WindowName, "remaining_percent": float, "reset_at": int | float | None},
)
PtyQuotaGroup = TypedDict("PtyQuotaGroup", {"id": str, "windows": list[PtyQuotaWindow]})
PtyQuotaSnapshot = TypedDict(
    "PtyQuotaSnapshot",
    {
        "provider": str,
        "source": Literal["pty_probe", "none"],
        "remaining_percent": float | None,
        "reset_at": int | float | None,
        "cooldown_until": None,
        "requests": None,
        "monthly_cost_usd": None,
        "unlimited": bool,
        "fetched_at": int | None,
        "sync_failed": bool,
        "probe_timeout": bool,
        "groups": list[PtyQuotaGroup],
    },
)
_PROVIDER_COMMANDS: dict[str, tuple[tuple[str, ...], bytes]] = {
    PROVIDER_CLAUDE: ((), b"/usage\r"),
    PROVIDER_CODEX: ((), b"/status\r"),
}

# ANSI/VT terminal control sequences and unsafe control characters.
_ANSI_OSC_RE = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")
_ANSI_CSI_RE = re.compile(r"(?:\x1b\[|\x9b)[0-?]*[ -/]*[@-~]")
_ANSI_ESC_RE = re.compile(r"\x1b[@-Z\\-_]")
_ANSI_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")

_BLOCKED_PROMPT_RE = re.compile(
    r"(?:do you trust (?:the files|this|the contents)"
    r"|trust (?:this|the) (?:folder|directory|workspace)"
    r"|do you want to trust"
    r"|\bnot logged in\b"
    r"|\bplease (?:log|sign) in\b"
    r"|\b(?:log|sign) in (?:to|with)\b"
    r"|\blogin (?:required|needed)\b"
    r"|\bauthentication (?:required|needed)\b"
    r"|\bselect (?:a )?login method\b"
    r"|\bpress enter to (?:log|sign) in\b)",
    re.IGNORECASE,
)

_FIVE_HOUR_RE = re.compile(r"\b(?:5\s*h|5[\s-]?hour|five[_\s-]?hour|current session|session)\b", re.IGNORECASE)
_WEEKLY_RE = re.compile(r"\b(?:weekly|week|7\s*d|7[\s-]?day|seven[_\s-]?day)\b", re.IGNORECASE)
_PERCENT_RE = re.compile(
    r"(?:(?P<mode1>remaining|left|available|used|consumed)\s*[:=]?\s*(?P<val1>\d+(?:\.\d+)?)\s*%)"
    r"|(?:(?P<val2>\d+(?:\.\d+)?)\s*%\s*(?P<mode2>remaining|left|available|used|consumed)\b)"
    r"|(?:(?P<val3>\d+(?:\.\d+)?)\s*%)",
    re.IGNORECASE,
)
_RESET_WORD = r"\breset(?:s|ting)?\b"
_RELATIVE_RESET_RE = re.compile(
    _RESET_WORD + r".{0,40}?\b(?:in|after)\s+"
    r"((?:(?:\d+(?:\.\d+)?)\s*(?:days?|d|hours?|hrs?|h|minutes?|mins?|m|seconds?|secs?|s)\b[\s,]*)+)",
    re.IGNORECASE | re.DOTALL,
)
_DURATION_RE = re.compile(
    r"(\d+(?:\.\d+)?)\s*(days?|d|hours?|hrs?|h|minutes?|mins?|m|seconds?|secs?|s)\b",
    re.IGNORECASE,
)
_EPOCH_RESET_RE = re.compile(_RESET_WORD + r"[^\d\n]{0,32}(\d{10}(?:\.\d+)?)\b", re.IGNORECASE)
_ISO_TS_RE = re.compile(
    r"\b\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})\b",
    re.IGNORECASE,
)
_CLOCK_RE = re.compile(r"\b(\d{1,2}):(\d{2})(?:\s*(am|pm))?", re.IGNORECASE)
_AMPM_RE = re.compile(r"\b(\d{1,2})\s*(am|pm)\b", re.IGNORECASE)
_DATE_RE = re.compile(
    r"\b(\d{1,2})\s+(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|"
    r"jul(?:y)?|aug(?:ust)?|sep(?:tember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\b"
    r"|\b(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|"
    r"aug(?:ust)?|sep(?:tember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\s+(\d{1,2})\b",
    re.IGNORECASE,
)
_MONTHS = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
}
_UNIT_SECONDS = {
    "d": 86400.0, "day": 86400.0, "days": 86400.0,
    "h": 3600.0, "hr": 3600.0, "hrs": 3600.0, "hour": 3600.0, "hours": 3600.0,
    "m": 60.0, "min": 60.0, "mins": 60.0, "minute": 60.0, "minutes": 60.0,
    "s": 1.0, "sec": 1.0, "secs": 1.0, "second": 1.0, "seconds": 1.0,
}


def _is_windows() -> bool:
    return sys.platform == "win32"


def strip_ansi(text: str) -> str:
    """Remove terminal escape/control sequences and normalize carriage returns."""
    if not isinstance(text, str):
        return ""
    cleaned = _ANSI_OSC_RE.sub("", text)
    cleaned = _ANSI_CSI_RE.sub("", cleaned)
    cleaned = _ANSI_ESC_RE.sub("", cleaned)
    cleaned = cleaned.replace("\r\n", "\n").replace("\r", "\n")
    return _ANSI_CONTROL_RE.sub("", cleaned)


def is_blocked_prompt(text: str) -> bool:
    """Return True when terminal output shows a trust or login prompt."""
    if not isinstance(text, str) or not text:
        return False
    return _BLOCKED_PROMPT_RE.search(strip_ansi(text)) is not None


def _is_within_path(candidate: Path, root: Path) -> bool:
    try:
        candidate.resolve().relative_to(root.resolve())
        return True
    except (OSError, ValueError):
        return False


def resolve_executable(
    provider: str, env: Mapping[str, str] | None = None, *, workspace_root: Path | None = None,
) -> str | None:
    """Resolve the provider binary through trusted absolute PATH entries outside the workspace."""
    if provider not in PROVIDER_IDS:
        return None
    env_map = dict(os.environ if env is None else env)
    try:
        blocked_roots = [Path.cwd().resolve()]
    except OSError:
        blocked_roots = []
    if workspace_root is not None:
        try:
            blocked_roots.append(workspace_root.resolve())
        except OSError:
            pass
    raw_path = env_map.get("PATH", "")
    if raw_path and blocked_roots:
        filtered: list[str] = []
        for entry in raw_path.split(os.pathsep):
            if not entry:
                continue
            entry_path = Path(entry)
            if not entry_path.is_absolute():
                continue
            if any(_is_within_path(entry_path, root) for root in blocked_roots):
                continue
            filtered.append(entry)
        env_map["PATH"] = os.pathsep.join(filtered)
    if _is_windows():
        names = ("claude.exe", "claude") if provider == PROVIDER_CLAUDE else ("codex.exe", "codex")
    else:
        names = ("claude",) if provider == PROVIDER_CLAUDE else ("codex",)
    for name in names:
        found = cli_runner._which_without_curdir(name, env=env_map)
        if found and not any(_is_within_path(Path(found), root) for root in blocked_roots):
            return found
    return None


@dataclass(frozen=True)
class _ProbeResult:
    output: str
    started: bool = True
    timed_out: bool = False
    blocked: bool = False


class _ConPtySession:
    """Thin ConPTY process wrapper built purely on kernel32 ctypes APIs."""

    def __init__(
        self, k32: Any, pid: int, process_handle: int, in_write: int, out_read: int, pc_handle: int,
    ) -> None:
        self._k32 = k32
        self.pid = pid
        self._process = process_handle
        self._in_write = in_write
        self._out_read = out_read
        self._pc = pc_handle
        self._closed = False

    def read(self, timeout: float) -> bytes | None:
        from ctypes import wintypes

        if self._closed:
            return b""
        deadline = time.monotonic() + max(0.0, timeout)
        while True:
            available = wintypes.DWORD(0)
            if not self._k32.PeekNamedPipe(
                wintypes.HANDLE(self._out_read), None, 0, None, ctypes.byref(available), None,
            ):
                return b""
            if available.value:
                buffer = ctypes.create_string_buffer(min(int(available.value), 4096))
                read = wintypes.DWORD(0)
                if not self._k32.ReadFile(
                    wintypes.HANDLE(self._out_read), buffer, len(buffer), ctypes.byref(read), None,
                ) or read.value == 0:
                    return b""
                return buffer.raw[:read.value]
            if self.exited():
                return b""
            if time.monotonic() >= deadline:
                return None
            time.sleep(min(0.02, max(0.0, deadline - time.monotonic())))

    def write(self, data: bytes) -> None:
        from ctypes import wintypes

        if self._closed:
            raise OSError("PTY closed")
        written = wintypes.DWORD(0)
        buffer = ctypes.create_string_buffer(data, len(data))
        if not self._k32.WriteFile(
            wintypes.HANDLE(self._in_write), buffer, len(data), ctypes.byref(written), None,
        ):
            raise OSError("PTY write failed")

    def exited(self) -> bool:
        from ctypes import wintypes

        if self._closed or not self._process:
            return True
        return self._k32.WaitForSingleObject(wintypes.HANDLE(self._process), 0) == 0

    def wait_exit(self, timeout: float) -> bool:
        from ctypes import wintypes

        if self._closed or not self._process:
            return True
        return self._k32.WaitForSingleObject(
            wintypes.HANDLE(self._process), max(0, int(timeout * 1000)),
        ) == 0

    def close(self) -> None:
        from ctypes import wintypes

        if self._closed:
            return
        self._closed = True
        if self._process and self._k32.WaitForSingleObject(wintypes.HANDLE(self._process), 0) != 0:
            self._k32.TerminateProcess(wintypes.HANDLE(self._process), 1)
        if self._pc:
            self._k32.ClosePseudoConsole(wintypes.HANDLE(self._pc))
        for handle in (self._in_write, self._out_read, self._process):
            if handle:
                self._k32.CloseHandle(wintypes.HANDLE(handle))


class _PosixPtySession:
    """POSIX pty.fork process wrapper with the same session interface as ConPTY."""

    def __init__(self, pid: int, master_fd: int) -> None:
        self.pid = pid
        self._master_fd = master_fd
        self._closed = False
        self._status: int | None = None

    def read(self, timeout: float) -> bytes | None:
        import select

        if self._closed:
            return b""
        try:
            ready, _, _ = select.select([self._master_fd], [], [], max(0.0, timeout))
        except (OSError, ValueError):
            return b""
        if not ready:
            return None
        try:
            return os.read(self._master_fd, 4096)
        except OSError as exc:
            if exc.errno in (errno.EIO, errno.EBADF):
                return b""
            return b""

    def write(self, data: bytes) -> None:
        if self._closed:
            raise OSError("PTY closed")
        view = memoryview(data)
        while view:
            try:
                written = os.write(self._master_fd, view)
            except OSError as exc:
                raise OSError("PTY write failed") from exc
            if written <= 0:
                raise OSError("PTY write failed")
            view = view[written:]

    def exited(self) -> bool:
        if self._status is not None:
            return True
        try:
            pid, status = os.waitpid(self.pid, os.WNOHANG)
        except ChildProcessError:
            self._status = 0
            return True
        if pid == 0:
            return False
        self._status = status
        return True

    def wait_exit(self, timeout: float) -> bool:
        deadline = time.monotonic() + max(0.0, timeout)
        while not self.exited():
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.02)
        return True

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            os.close(self._master_fd)
        except OSError:
            pass


def _windows_creation_flags() -> int:
    # ConPTY is headless and routes all output through the pseudoconsole, so there
    # is no stderr=PIPE deadlock (WIN-004) and no console window to hide (WIN-005).
    # CREATE_NO_WINDOW cannot be combined with ConPTY: it detaches the console and
    # starves the pseudoconsole output pipe.
    return _WINDOWS_EXTENDED_STARTUPINFO_PRESENT


def _open_windows_conpty(executable: str, args: tuple[str, ...], cwd: str) -> _ConPtySession:
    from ctypes import wintypes

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)

    class COORD(ctypes.Structure):
        _fields_ = [("X", wintypes.SHORT), ("Y", wintypes.SHORT)]

    class STARTUPINFOW(ctypes.Structure):
        _fields_ = [
            ("cb", wintypes.DWORD), ("lpReserved", wintypes.LPWSTR), ("lpDesktop", wintypes.LPWSTR),
            ("lpTitle", wintypes.LPWSTR), ("dwX", wintypes.DWORD), ("dwY", wintypes.DWORD),
            ("dwXSize", wintypes.DWORD), ("dwYSize", wintypes.DWORD),
            ("dwXCountChars", wintypes.DWORD), ("dwYCountChars", wintypes.DWORD),
            ("dwFillAttribute", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
            ("wShowWindow", wintypes.WORD), ("cbReserved2", wintypes.WORD),
            ("lpReserved2", ctypes.c_void_p), ("hStdInput", wintypes.HANDLE),
            ("hStdOutput", wintypes.HANDLE), ("hStdError", wintypes.HANDLE),
        ]

    class STARTUPINFOEXW(ctypes.Structure):
        _fields_ = [("StartupInfo", STARTUPINFOW), ("lpAttributeList", wintypes.LPVOID)]

    class PROCESS_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("hProcess", wintypes.HANDLE), ("hThread", wintypes.HANDLE),
            ("dwProcessId", wintypes.DWORD), ("dwThreadId", wintypes.DWORD),
        ]

    k32.CreatePipe.argtypes = [
        ctypes.POINTER(wintypes.HANDLE), ctypes.POINTER(wintypes.HANDLE),
        wintypes.LPVOID, wintypes.DWORD,
    ]
    k32.CreatePipe.restype = wintypes.BOOL
    k32.CreatePseudoConsole.argtypes = [
        COORD, wintypes.HANDLE, wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE),
    ]
    k32.CreatePseudoConsole.restype = ctypes.c_long
    k32.ClosePseudoConsole.argtypes = [wintypes.HANDLE]
    k32.ClosePseudoConsole.restype = None
    k32.InitializeProcThreadAttributeList.argtypes = [
        wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(ctypes.c_size_t),
    ]
    k32.InitializeProcThreadAttributeList.restype = wintypes.BOOL
    k32.UpdateProcThreadAttribute.argtypes = [
        wintypes.LPVOID, wintypes.DWORD, ctypes.c_size_t, wintypes.LPVOID,
        ctypes.c_size_t, wintypes.LPVOID, wintypes.LPVOID,
    ]
    k32.UpdateProcThreadAttribute.restype = wintypes.BOOL
    k32.DeleteProcThreadAttributeList.argtypes = [wintypes.LPVOID]
    k32.DeleteProcThreadAttributeList.restype = None
    k32.CreateProcessW.argtypes = [
        wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.LPVOID, wintypes.LPVOID, wintypes.BOOL,
        wintypes.DWORD, wintypes.LPVOID, wintypes.LPCWSTR, wintypes.LPVOID,
        ctypes.POINTER(PROCESS_INFORMATION),
    ]
    k32.CreateProcessW.restype = wintypes.BOOL
    k32.ReadFile.argtypes = [
        wintypes.HANDLE, wintypes.LPVOID, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID,
    ]
    k32.ReadFile.restype = wintypes.BOOL
    k32.WriteFile.argtypes = [
        wintypes.HANDLE, wintypes.LPVOID, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID,
    ]
    k32.WriteFile.restype = wintypes.BOOL
    k32.PeekNamedPipe.argtypes = [
        wintypes.HANDLE, wintypes.LPVOID, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
        ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(wintypes.DWORD),
    ]
    k32.PeekNamedPipe.restype = wintypes.BOOL
    k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    k32.WaitForSingleObject.restype = wintypes.DWORD
    k32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    k32.TerminateProcess.restype = wintypes.BOOL
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    k32.CloseHandle.restype = wintypes.BOOL

    in_read, in_write = wintypes.HANDLE(), wintypes.HANDLE()
    out_read, out_write = wintypes.HANDLE(), wintypes.HANDLE()
    hPC = wintypes.HANDLE()
    attr_buffer: Any = None
    attr_initialized = False
    process_info = PROCESS_INFORMATION()
    process_created = False
    pipe_in_read = pipe_in_write = pipe_out_read = pipe_out_write = False
    pc_created = False

    def close_handles() -> None:
        if process_created:
            if process_info.hThread:
                k32.CloseHandle(wintypes.HANDLE(process_info.hThread))
            if process_info.hProcess:
                k32.CloseHandle(wintypes.HANDLE(process_info.hProcess))
        if pc_created:
            k32.ClosePseudoConsole(hPC)
        for flag, handle in (
            (pipe_in_read, in_read), (pipe_in_write, in_write),
            (pipe_out_read, out_read), (pipe_out_write, out_write),
        ):
            if flag and handle:
                k32.CloseHandle(handle)

    try:
        if not k32.CreatePipe(ctypes.byref(in_read), ctypes.byref(in_write), None, 0):
            raise OSError(ctypes.get_last_error(), "CreatePipe failed")
        pipe_in_read = pipe_in_write = True
        if not k32.CreatePipe(ctypes.byref(out_read), ctypes.byref(out_write), None, 0):
            raise OSError(ctypes.get_last_error(), "CreatePipe failed")
        pipe_out_read = pipe_out_write = True
        hr = k32.CreatePseudoConsole(COORD(120, 30), in_read, out_write, 0, ctypes.byref(hPC))
        if hr != 0:
            raise OSError(f"CreatePseudoConsole failed: 0x{hr & 0xFFFFFFFF:08x}")
        pc_created = True
        k32.CloseHandle(in_read)
        k32.CloseHandle(out_write)
        pipe_in_read = pipe_out_write = False
        in_read = out_write = wintypes.HANDLE()

        attr_size = ctypes.c_size_t(0)
        k32.InitializeProcThreadAttributeList(None, 1, 0, ctypes.byref(attr_size))
        if attr_size.value == 0:
            raise OSError(ctypes.get_last_error(), "InitializeProcThreadAttributeList failed")
        attr_buffer = ctypes.create_string_buffer(attr_size.value)
        attr_ptr = ctypes.cast(attr_buffer, wintypes.LPVOID)
        if not k32.InitializeProcThreadAttributeList(attr_ptr, 1, 0, ctypes.byref(attr_size)):
            raise OSError(ctypes.get_last_error(), "InitializeProcThreadAttributeList failed")
        attr_initialized = True
        if not k32.UpdateProcThreadAttribute(
            attr_ptr, 0, _PROC_THREAD_ATTRIBUTE_PSEUDOCONSOLE,
            ctypes.c_void_p(hPC.value), ctypes.sizeof(wintypes.HANDLE), None, None,
        ):
            raise OSError(ctypes.get_last_error(), "UpdateProcThreadAttribute failed")

        startup = STARTUPINFOEXW()
        startup.StartupInfo.cb = ctypes.sizeof(STARTUPINFOEXW)
        startup.StartupInfo.dwFlags = _STARTF_USESTDHANDLES  # NULL std handles bind to ConPTY.
        startup.lpAttributeList = attr_ptr
        lower = executable.lower()
        if lower.endswith((".cmd", ".bat")):
            comspec = os.environ.get("COMSPEC") or str(
                Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "cmd.exe"
            )
            application = comspec
            inner = subprocess.list2cmdline([executable, *args])
            command_line = f'{subprocess.list2cmdline([comspec])} /d /s /c "{inner}"'
        else:
            application = executable
            command_line = subprocess.list2cmdline([executable, *args])
        command_buffer = ctypes.create_unicode_buffer(command_line)
        if not k32.CreateProcessW(
            application, command_buffer, None, None, False, _windows_creation_flags(),
            None, cwd, ctypes.cast(ctypes.byref(startup), wintypes.LPVOID),
            ctypes.byref(process_info),
        ):
            raise OSError(ctypes.get_last_error(), "CreateProcessW failed")
        process_created = True
        if process_info.hThread:
            k32.CloseHandle(wintypes.HANDLE(process_info.hThread))
            process_info.hThread = None
        pid = int(process_info.dwProcessId)
        process_handle = int(process_info.hProcess or 0)
        in_write_handle = int(in_write.value or 0)
        out_read_handle = int(out_read.value or 0)
        pc_handle = int(hPC.value or 0)
        # Ownership transfers to the session wrapper.
        process_info.hProcess = None
        return _ConPtySession(k32, pid, process_handle, in_write_handle, out_read_handle, pc_handle)
    except BaseException:
        close_handles()
        raise
    finally:
        if attr_initialized:
            k32.DeleteProcThreadAttributeList(attr_ptr)
        # The session wrapper now owns the process and pipe handles.
        if process_created:
            process_info.hProcess = None
            process_info.hThread = None
        pc_created = False
        pipe_in_read = pipe_in_write = pipe_out_read = pipe_out_write = False


def _open_posix_pty(
    executable: str, args: tuple[str, ...], cwd: str, env: Mapping[str, str] | None = None,
) -> _PosixPtySession:
    import pty

    child_env = dict(os.environ if env is None else env)
    argv = [executable, *args]
    pid, master_fd = pty.fork()
    if pid == 0:
        try:
            os.chdir(cwd)
            os.execve(executable, argv, child_env)
        except BaseException:
            os._exit(127)
    return _PosixPtySession(pid, master_fd)


def _open_pty_session(executable: str, args: tuple[str, ...], cwd: str) -> Any:
    if _is_windows():
        return _open_windows_conpty(executable, args, cwd)
    env = dict(os.environ)
    env.setdefault("TERM", "xterm-256color")
    return _open_posix_pty(executable, args, cwd, env)


def _run_pty_command(
    provider: str, executable: str, cwd: str, *, timeout_sec: float | None = None,
) -> _ProbeResult:
    spec = _PROVIDER_COMMANDS.get(provider)
    if spec is None:
        return _ProbeResult("", started=False)
    args, input_bytes = spec
    limit = PROBE_TIMEOUT_SEC if timeout_sec is None else timeout_sec
    try:
        session = _open_pty_session(executable, args, cwd)
    except (OSError, ValueError):
        return _ProbeResult("", started=False)
    started_at = time.monotonic()
    deadline = started_at + max(0.0, limit)
    output = bytearray()
    sent = False
    timed_out = blocked = had_output = False
    last_output_at = started_at
    windows: list[PtyQuotaWindow] = []
    try:
        while True:
            now = time.monotonic()
            if now >= deadline:
                timed_out = True
                break
            chunk = session.read(min(_POLL_INTERVAL_SEC, max(0.0, deadline - now)))
            if chunk:
                had_output = True
                last_output_at = time.monotonic()
                if len(output) < MAX_OUTPUT_BYTES:
                    output.extend(chunk[:MAX_OUTPUT_BYTES - len(output)])
                text = strip_ansi(output.decode("utf-8", "replace"))
                if is_blocked_prompt(text):
                    blocked = True
                    timed_out = True
                    break
                windows = parse_pty_quota_windows(provider, text, now=time.time())
                if len(windows) >= len(_VALID_WINDOWS):
                    break
            elif chunk == b"":
                break
            now = time.monotonic()
            ready_text = strip_ansi(output.decode("utf-8", "replace"))
            is_ready = bool(re.search(r"(?:\bready\b|[>❯›]\s*$)", ready_text, re.I | re.M))
            if not sent and not blocked and is_ready:
                try:
                    session.write(input_bytes)
                except OSError:
                    pass
                sent = True
            if windows and time.monotonic() - last_output_at >= _SETTLE_SEC:
                break
            if chunk is None and session.exited():
                break
    except (OSError, ValueError):
        pass
    finally:
        exited = False
        try:
            exited = bool(session.exited())
        except Exception:
            pass
        if timed_out or blocked or not exited:
            try:
                cli_runner.kill_process_tree(session.pid)
            except Exception:
                pass
            try:
                session.wait_exit(cli_runner.POST_KILL_WAIT_SEC)
            except Exception:
                pass
        try:
            session.close()
        except Exception:
            pass
    return _ProbeResult(
        output=bytes(output).decode("utf-8", "replace"),
        started=True,
        timed_out=timed_out,
        blocked=blocked,
    )


def _window_from_line(line: str) -> WindowName | None:
    if re.match(rf"^\s*{_RESET_WORD}\b", line, re.I):
        return None
    cleaned = _RELATIVE_RESET_RE.sub("", line)
    five = _FIVE_HOUR_RE.search(cleaned)
    weekly = _WEEKLY_RE.search(cleaned)
    if five and weekly:
        return "5h" if five.start() <= weekly.start() else "weekly"
    if five:
        return "5h"
    if weekly:
        return "weekly"
    return None


def _parse_percent(text: str) -> float | None:
    for line in text.splitlines():
        if re.search(r"\bcontext\b", line, re.I):
            break
        for match in _PERCENT_RE.finditer(line):
            raw = match.group("val1") or match.group("val2") or match.group("val3")
            if raw is None:
                continue
            try:
                value = float(raw)
            except ValueError:
                continue
            if not math.isfinite(value) or not 0.0 <= value <= 100.0:
                continue
            mode = (match.group("mode1") or match.group("mode2") or "").lower()
            if mode in ("used", "consumed"):
                value = 100.0 - value
            value = round(value, 4)
            return 0.0 if value == 0.0 else value
    return None


def _parse_duration_text(text: str) -> float | None:
    total = 0.0
    count = 0
    for match in _DURATION_RE.finditer(text):
        try:
            amount = float(match.group(1))
        except ValueError:
            return None
        unit = match.group(2).lower()
        if not math.isfinite(amount) or unit not in _UNIT_SECONDS:
            return None
        total += amount * _UNIT_SECONDS[unit]
        count += 1
    if count == 0 or not math.isfinite(total) or total <= 0:
        return None
    return total


def _stamp_value(value: float | None) -> int | float | None:
    if value is None:
        return None
    stamp = float(value)
    if not math.isfinite(stamp) or stamp < 1_000_000_000:
        return None
    return int(stamp) if stamp.is_integer() else round(stamp, 3)


def _parse_reset_at(text: str, now_ts: float) -> int | float | None:
    for match in _ISO_TS_RE.finditer(text):
        stamp = quota_parser.parse_iso_or_epoch_timestamp(match.group(0))
        if stamp is not None:
            return _stamp_value(stamp)
    for match in _EPOCH_RESET_RE.finditer(text):
        stamp = quota_parser.parse_iso_or_epoch_timestamp(match.group(1))
        if stamp is not None:
            return _stamp_value(stamp)
    for match in _RELATIVE_RESET_RE.finditer(text):
        seconds = _parse_duration_text(match.group(1))
        if seconds is not None:
            return _stamp_value(now_ts + seconds)
    reset_text = "\n".join(line for line in text.splitlines() if re.search(_RESET_WORD, line, re.I))
    if not reset_text:
        return None
    base = datetime.fromtimestamp(now_ts)
    clock = _CLOCK_RE.search(reset_text) or _AMPM_RE.search(reset_text)
    if clock:
        groups = clock.groups()
        if len(groups) == 3:
            hour, minute, meridian = int(groups[0]), int(groups[1]), groups[2]
        else:
            hour, minute, meridian = int(groups[0]), 0, groups[1]
        if meridian:
            hour = hour % 12 + (12 if meridian.lower() == "pm" else 0)
        if 0 <= hour <= 23 and 0 <= minute <= 59:
            candidate = base.replace(hour=hour, minute=minute, second=0, microsecond=0)
            date_match = _DATE_RE.search(reset_text)
            if date_match:
                day = int(date_match.group(1) or date_match.group(4))
                month_name = (date_match.group(2) or date_match.group(3) or "")[:3].lower()
                month = _MONTHS.get(month_name)
                if month and 1 <= day <= 31:
                    year = base.year
                    try:
                        candidate = candidate.replace(year=year, month=month, day=day)
                    except ValueError:
                        return None
                    if candidate.timestamp() <= now_ts:
                        try:
                            candidate = candidate.replace(year=year + 1)
                        except ValueError:
                            return None
                    return _stamp_value(candidate.timestamp())
            if candidate.timestamp() <= now_ts:
                candidate += timedelta(days=1)
            return _stamp_value(candidate.timestamp())
    return None


def parse_pty_quota_windows(
    provider: str, output: str | bytes, *, now: float | None = None,
) -> list[PtyQuotaWindow]:
    """Whitelist-parse 5h/weekly remaining percent and reset timestamp from terminal text."""
    if provider not in PROVIDER_IDS or not isinstance(output, (str, bytes)):
        return []
    try:
        text = output.decode("utf-8", "replace") if isinstance(output, bytes) else output
    except Exception:
        return []
    clean = strip_ansi(text)
    now_ts = time.time() if now is None else float(now)
    sections: list[tuple[WindowName, list[str]]] = []
    for raw_line in clean.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        hint = _window_from_line(line)
        if hint is not None:
            sections.append((hint, [line]))
        elif sections:
            sections[-1][1].append(line)
    parsed: dict[WindowName, PtyQuotaWindow] = {}
    for window, lines in sections:
        body = "\n".join(lines)
        remaining = _parse_percent(body)
        if remaining is None:
            continue
        reset_at = _parse_reset_at(body, now_ts)
        if reset_at is None and remaining != 100.0:
            continue
        parsed[window] = {
            "window": window,
            "remaining_percent": remaining,
            "reset_at": reset_at,
        }
    return [parsed[name] for name in _VALID_WINDOWS if name in parsed]


def _empty_snapshot(provider: str, *, sync_failed: bool = False, probe_timeout: bool = False) -> PtyQuotaSnapshot:
    return {
        "provider": provider,
        "source": SOURCE_NONE,
        "remaining_percent": None,
        "reset_at": None,
        "cooldown_until": None,
        "requests": None,
        "monthly_cost_usd": None,
        "unlimited": False,
        "fetched_at": None,
        "sync_failed": sync_failed,
        "probe_timeout": probe_timeout,
        "groups": [],
    }


def _snapshot_from_windows(
    provider: str, windows: list[PtyQuotaWindow], fetched_at: int,
) -> PtyQuotaSnapshot:
    lowest = min(windows, key=lambda item: float(item["remaining_percent"]))
    return {
        "provider": provider,
        "source": SOURCE_PTY_PROBE,
        "remaining_percent": lowest["remaining_percent"],
        "reset_at": lowest["reset_at"],
        "cooldown_until": None,
        "requests": None,
        "monthly_cost_usd": None,
        "unlimited": False,
        "fetched_at": fetched_at,
        "sync_failed": False,
        "probe_timeout": False,
        "groups": [{"id": "default", "windows": copy.deepcopy(windows)}],
    }


def _fetch_snapshot(provider: str, *, timeout_sec: float | None = None) -> PtyQuotaSnapshot:
    if provider not in PROVIDER_IDS:
        return _empty_snapshot(str(provider), sync_failed=True)
    try:
        executable = resolve_executable(provider)
        if executable is None:
            return _empty_snapshot(provider, sync_failed=True)
        with tempfile.TemporaryDirectory(prefix="baton-pty-quota-") as tmp:
            result = _run_pty_command(provider, executable, tmp, timeout_sec=timeout_sec)
        if not result.started:
            return _empty_snapshot(provider, sync_failed=True)
        if result.timed_out or result.blocked:
            return _empty_snapshot(
                provider, sync_failed=True, probe_timeout=bool(result.timed_out or result.blocked),
            )
        now = time.time()
        windows = parse_pty_quota_windows(provider, result.output, now=now)
        if not windows:
            return _empty_snapshot(provider, sync_failed=True)
        return _snapshot_from_windows(provider, windows, int(now))
    except Exception:
        return _empty_snapshot(str(provider), sync_failed=True)


class PtyQuotaCache:
    """Process-wide, provider-keyed singleflight cache for PTY quota snapshots."""

    def __init__(self) -> None:
        self._condition = threading.Condition(threading.Lock())
        self._snapshots: dict[str, PtyQuotaSnapshot] = {}
        self._last_attempt_at: dict[str, float] = {}
        self._last_failed: dict[str, bool] = {}
        self._last_timeout: dict[str, bool] = {}
        self._inflight: dict[str, dict[str, Any]] = {}

    def _cached_locked(self, provider: str) -> PtyQuotaSnapshot:
        snapshot = self._snapshots.get(provider)
        if snapshot is None:
            result = _empty_snapshot(provider)
        else:
            result = copy.deepcopy(snapshot)
        result["sync_failed"] = self._last_failed.get(provider, False)
        result["probe_timeout"] = self._last_timeout.get(provider, False)
        return result

    def age_seconds(self, provider: str) -> float | None:
        if provider not in PROVIDER_IDS:
            return None
        with self._condition:
            last = self._last_attempt_at.get(provider)
            if last is None:
                return None
            return max(0.0, time.monotonic() - last)

    def is_stale(self, provider: str, max_age_sec: float) -> bool:
        age = self.age_seconds(provider)
        return age is None or age > max_age_sec

    def read(
        self, provider: str, *, refresh: bool = False, allow_spawn: bool = True,
        max_age_sec: float | None = None,
    ) -> PtyQuotaSnapshot:
        if provider not in PROVIDER_IDS:
            return _empty_snapshot(str(provider))
        if not allow_spawn:
            with self._condition:
                return self._cached_locked(provider)
        wait_round: dict[str, Any] | None = None
        with self._condition:
            while True:
                now = time.monotonic()
                if provider in self._inflight:
                    wait_round = self._inflight[provider]
                    break
                last = self._last_attempt_at.get(provider)
                if not refresh and last is not None:
                    if max_age_sec is None or now - last <= max_age_sec:
                        return self._cached_locked(provider)
                state: dict[str, Any] = {"done": threading.Event(), "result": None}
                self._inflight[provider] = state
                break
        if wait_round is not None:
            wait_round["done"].wait()
            return cast(PtyQuotaSnapshot, copy.deepcopy(wait_round["result"]))
        try:
            fetched = _fetch_snapshot(provider)
        except Exception:
            fetched = _empty_snapshot(provider, sync_failed=True)
        except BaseException:
            with self._condition:
                self._last_attempt_at[provider] = time.monotonic()
                self._last_failed[provider] = True
                self._last_timeout[provider] = False
                state["result"] = self._cached_locked(provider)
                self._inflight.pop(provider, None)
                state["done"].set()
                self._condition.notify_all()
            raise
        with self._condition:
            self._last_attempt_at[provider] = time.monotonic()
            if fetched["source"] == SOURCE_PTY_PROBE:
                self._snapshots[provider] = copy.deepcopy(fetched)
                self._last_failed[provider] = False
                self._last_timeout[provider] = False
            else:
                self._last_failed[provider] = True
                self._last_timeout[provider] = bool(fetched.get("probe_timeout"))
            result = self._cached_locked(provider)
            state["result"] = result
            self._inflight.pop(provider, None)
            state["done"].set()
            self._condition.notify_all()
            return copy.deepcopy(result)


PTY_QUOTA_CACHE = PtyQuotaCache()


def read_pty_quota(
    provider: str, refresh: bool = False, allow_spawn: bool = True, max_age_sec: float | None = None,
) -> PtyQuotaSnapshot:
    return PTY_QUOTA_CACHE.read(
        provider, refresh=refresh, allow_spawn=allow_spawn, max_age_sec=max_age_sec,
    )
