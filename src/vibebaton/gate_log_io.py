"""Open gate logs without following filesystem redirections."""

from __future__ import annotations

import errno
import os
import stat
import sys
from contextlib import ExitStack
from pathlib import Path
from typing import BinaryIO, Literal


def open_gate_log(path: Path, mode: Literal["rb", "ab"]) -> BinaryIO:
    """Open a single-link regular file and use that same handle for all I/O."""
    path = Path(os.path.abspath(path))
    append = mode == "ab"
    fd = _open_windows(path, append) if sys.platform == "win32" else _open_posix(path, append)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise OSError(errno.EACCES, "Gate log must be a single-link regular file", path)
        return os.fdopen(fd, mode)
    except BaseException:
        os.close(fd)
        raise


def _open_posix(path: Path, append: bool) -> int:
    # Each child is opened relative to the directory we actually opened.
    directory_flags = os.O_DIRECTORY | os.O_NOFOLLOW | getattr(os, "O_PATH", os.O_RDONLY)
    with ExitStack() as handles:
        parent = os.open(path.anchor, directory_flags)
        handles.callback(os.close, parent)
        for name in path.parts[1:-1]:
            try:
                child = os.open(name, directory_flags, dir_fd=parent)
            except FileNotFoundError:
                if not append:
                    raise
                try:
                    os.mkdir(name, mode=0o755, dir_fd=parent)
                except FileExistsError:
                    pass
                child = os.open(name, directory_flags, dir_fd=parent)
            parent = child
            handles.callback(os.close, parent)
        flags = os.O_NOFOLLOW | os.O_NONBLOCK
        flags |= (os.O_WRONLY | os.O_CREAT | os.O_APPEND) if append else os.O_RDONLY
        return os.open(path.name, flags, 0o644, dir_fd=parent)


if sys.platform == "win32":
    import ctypes
    import msvcrt
    from ctypes import wintypes

    class _UnicodeString(ctypes.Structure):
        _fields_ = (("Length", wintypes.USHORT), ("MaximumLength", wintypes.USHORT),
                    ("Buffer", wintypes.LPWSTR))

    class _ObjectAttributes(ctypes.Structure):
        _fields_ = (("Length", wintypes.ULONG), ("RootDirectory", wintypes.HANDLE),
                    ("ObjectName", ctypes.POINTER(_UnicodeString)), ("Attributes", wintypes.ULONG),
                    ("SecurityDescriptor", wintypes.LPVOID), ("SecurityQualityOfService", wintypes.LPVOID))

    class _IoStatusBlock(ctypes.Structure):
        _fields_ = (("StatusOrPointer", wintypes.LPVOID), ("Information", ctypes.c_size_t))

    _ntdll = ctypes.WinDLL("ntdll")
    _kernel32 = ctypes.WinDLL("kernel32")
    _ntdll.NtCreateFile.argtypes = (
        ctypes.POINTER(wintypes.HANDLE), wintypes.ULONG, ctypes.POINTER(_ObjectAttributes),
        ctypes.POINTER(_IoStatusBlock), wintypes.LPVOID, wintypes.ULONG, wintypes.ULONG,
        wintypes.ULONG, wintypes.ULONG, wintypes.LPVOID, wintypes.ULONG,
    )
    _ntdll.NtCreateFile.restype = wintypes.LONG
    _ntdll.RtlNtStatusToDosError.argtypes = (wintypes.LONG,)
    _ntdll.RtlNtStatusToDosError.restype = wintypes.ULONG
    _kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    _kernel32.CloseHandle.restype = wintypes.BOOL

    _OBJ_CASE_INSENSITIVE = 0x40
    _OBJ_DONT_REPARSE = 0x1000
    _FILE_OPEN = 1
    _FILE_OPEN_IF = 3
    _FILE_DIRECTORY_FILE = 0x1
    _FILE_NON_DIRECTORY_FILE = 0x40
    _FILE_SYNCHRONOUS_IO_NONALERT = 0x20
    _FILE_SHARE_ALL = 0x7
    _FILE_READ_DATA = 0x1
    _FILE_APPEND_DATA = 0x4
    _FILE_READ_ATTRIBUTES = 0x80
    _SYNCHRONIZE = 0x100000

    def _open_windows_path(path: Path, *, create: bool, directory: bool) -> int:
        name = str(path).removeprefix("\\\\?\\")
        if name.startswith("\\\\"):
            name = "UNC\\" + name[2:]
        native_name = "\\??\\" + name
        buffer = ctypes.create_unicode_buffer(native_name)
        length = len(native_name.encode("utf-16-le"))  # NT lengths count bytes.
        if length > 65532:
            raise OSError(errno.ENAMETOOLONG, "Gate log path is too long", path)
        text = _UnicodeString(length, length + 2, ctypes.cast(buffer, wintypes.LPWSTR))
        attributes = _ObjectAttributes(
            ctypes.sizeof(_ObjectAttributes), None, ctypes.pointer(text),
            _OBJ_CASE_INSENSITIVE | _OBJ_DONT_REPARSE, None, None,
        )
        access = _FILE_READ_ATTRIBUTES | _SYNCHRONIZE
        if not directory:
            access |= _FILE_APPEND_DATA if create else _FILE_READ_DATA
        handle = wintypes.HANDLE()
        status = _ntdll.NtCreateFile(
            ctypes.byref(handle), access, ctypes.byref(attributes), ctypes.byref(_IoStatusBlock()),
            None, 0, _FILE_SHARE_ALL, _FILE_OPEN_IF if create else _FILE_OPEN,
            _FILE_SYNCHRONOUS_IO_NONALERT | (_FILE_DIRECTORY_FILE if directory else _FILE_NON_DIRECTORY_FILE),
            None, 0,
        )
        if status < 0:
            raise ctypes.WinError(_ntdll.RtlNtStatusToDosError(status))
        assert handle.value is not None
        return handle.value

    def _ensure_windows_directory(path: Path) -> None:
        try:
            handle = _open_windows_path(path, create=False, directory=True)
        except FileNotFoundError:
            if path == path.parent:
                raise
            _ensure_windows_directory(path.parent)
            handle = _open_windows_path(path, create=True, directory=True)
        _kernel32.CloseHandle(handle)

    def _open_windows(path: Path, append: bool) -> int:
        # OBJ_DONT_REPARSE applies to the whole path on each open, including
        # the final component. A directory swap between opens cannot redirect I/O.
        try:
            handle = _open_windows_path(path, create=append, directory=False)
        except FileNotFoundError:
            if not append:
                raise
            _ensure_windows_directory(path.parent)
            handle = _open_windows_path(path, create=True, directory=False)
        try:
            mode = os.O_WRONLY | os.O_APPEND if append else os.O_RDONLY
            return msvcrt.open_osfhandle(handle, os.O_BINARY | os.O_NOINHERIT | mode)
        except BaseException:
            _kernel32.CloseHandle(handle)
            raise
