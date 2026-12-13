"""Windows subprocess job shared by cancellable assistant rounds and gates."""

from __future__ import annotations

import asyncio
import ctypes
from contextlib import suppress
from ctypes import wintypes

_CREATE_SUSPENDED = 0x00000004


class _WindowsJob:
    """Keep a subprocess tree terminable by handle when taskkill cannot reach it."""

    def __init__(self) -> None:
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.CreateJobObjectW.argtypes = (wintypes.LPVOID, wintypes.LPCWSTR)
        kernel.CreateJobObjectW.restype = wintypes.HANDLE
        kernel.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
        kernel.AssignProcessToJobObject.restype = wintypes.BOOL
        kernel.TerminateJobObject.argtypes = (wintypes.HANDLE, wintypes.UINT)
        kernel.TerminateJobObject.restype = wintypes.BOOL
        kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
        kernel.CloseHandle.restype = wintypes.BOOL
        # Popen keeps the process handle and closes the initial thread handle.
        self._resume = ctypes.WinDLL("ntdll").NtResumeProcess
        self._resume.argtypes = (wintypes.HANDLE,)
        self._resume.restype = wintypes.LONG
        self._kernel = kernel
        self._handle = kernel.CreateJobObjectW(None, None)
        if not self._handle:
            raise ctypes.WinError(ctypes.get_last_error())

    def start(self, child: asyncio.SubprocessTransport, *, allow_unassigned: bool = False) -> bool:
        """Resume the suspended child, returning whether the job owns its tree."""
        process = child.get_extra_info("subprocess")
        handle = int(process._handle)
        assigned = self._kernel.AssignProcessToJobObject(self._handle, handle)
        if not assigned and not allow_unassigned:
            raise ctypes.WinError(ctypes.get_last_error())
        # Joining before resuming covers descendants started immediately by the shell.
        status = self._resume(handle)
        if status:
            raise OSError(f"Could not resume the CLI process (NTSTATUS 0x{status & 0xFFFFFFFF:08x})")
        return bool(assigned)

    def terminate(self) -> None:
        if not self._kernel.TerminateJobObject(self._handle, 1):
            raise ctypes.WinError(ctypes.get_last_error())

    def close(self) -> None:
        try:
            self.terminate()
        finally:
            self.release()

    def release(self) -> None:
        """Close the job handle without stopping intentionally backgrounded processes."""
        self._kernel.CloseHandle(self._handle)


async def _resume_job_child(job: _WindowsJob, proc: asyncio.subprocess.Process, wait_sec: float) -> bool:
    """Resume exactly once, even if a restricted host forbids nested jobs."""
    if getattr(proc, "pid", None) is None or proc.returncode is not None:
        return False
    try:
        return job.start(proc._transport, allow_unassigned=True)
    except BaseException:
        # The initial thread is still suspended. It cannot have descendants yet.
        with suppress(ProcessLookupError):
            proc.kill()
        with suppress(TimeoutError):
            await asyncio.wait_for(proc.wait(), wait_sec)
        raise
