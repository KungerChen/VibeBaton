"""Keep Windows Studio `--app` taskbar and window icons crisp at native DPI.

In Chromium/Edge `--app=URL` mode on Windows, the browser constructs the window's
`HICON` from a 16-DIP tab favicon and overwrites `WM_SETICON` on page load and
whenever `document.title` changes (i18n load, attention badges, etc.). Windows
then upscales that tiny icon to the taskbar metric, causing visible blur.

`WindowsTaskbarIconGuard` watches for top-level Studio `--app` windows while
`baton ui --app` is running, loads DPI-matched frames from `favicon.ico` via
`LoadImageW`, and repairs `ICON_BIG` / `ICON_SMALL` whenever Chromium resets
them or the window DPI changes.
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from pathlib import Path
import re
import sys
import threading
from typing import Protocol


_STUDIO_TITLE_MARKERS = (
    "Multi-Agent Workflow Canvas",
    "多智能体工作流画布",
    "VibeBaton Studio",
)
_TABBED_BROWSER_SUFFIX_RE = re.compile(
    r"\s[-—]\s(?:Microsoft\s+Edge|Google\s+Chrome|Brave|Chromium)\b",
    re.IGNORECASE,
)

CHROME_WIDGET_CLASS = "Chrome_WidgetWin_1"

IMAGE_ICON = 1
LR_LOADFROMFILE = 0x0010

WM_GETICON = 0x007F
WM_SETICON = 0x0080
ICON_SMALL = 0
ICON_BIG = 1
SMTO_ABORTIFHUNG = 0x0002

GW_OWNER = 4
SM_CXICON = 11
SM_CXSMICON = 49

EVENT_OBJECT_SHOW = 0x8002
EVENT_OBJECT_NAMECHANGE = 0x800C
WINEVENT_OUTOFCONTEXT = 0x0000
OBJID_WINDOW = 0

QS_ALLINPUT = 0x04FF
PM_REMOVE = 0x0001
WAIT_OBJECT_0 = 0x00000000


def resolve_studio_icon_path(repo_root: Path | None = None) -> Path | None:
    """Return the built or source `favicon.ico` path if present on disk."""
    root = Path(__file__).resolve().parents[2] if repo_root is None else Path(repo_root)
    for rel in (Path("web", "dist", "favicon.ico"), Path("web", "public", "favicon.ico")):
        candidate = root / rel
        if candidate.is_file():
            return candidate
    return None


def is_studio_app_window_title(title: str) -> bool:
    """Return True when ``title`` belongs to a Studio `--app` window (not a normal browser tab)."""
    if not isinstance(title, str) or "VibeBaton" not in title:
        return False
    if not any(marker in title for marker in _STUDIO_TITLE_MARKERS):
        return False
    if _TABBED_BROWSER_SUFFIX_RE.search(title):
        return False
    return True


def icon_pixel_sizes_for_dpi(
    dpi: int,
    *,
    big_metric: int | None = None,
    small_metric: int | None = None,
) -> tuple[int, int]:
    """Compute `(ICON_BIG, ICON_SMALL)` pixel sizes for a window's DPI."""
    effective_dpi = dpi if dpi > 0 else 96
    big_px = big_metric if big_metric is not None and big_metric > 0 else round(32 * effective_dpi / 96)
    small_px = small_metric if small_metric is not None and small_metric > 0 else round(16 * effective_dpi / 96)
    return (max(32, int(big_px)), max(16, int(small_px)))


class IconBackend(Protocol):
    """Abstraction over Win32 window/icon APIs for deterministic unit testing."""

    def list_windows(self) -> list[tuple[int, str, str]]:
        """Return `(hwnd, class_name, title)` for visible, unowned top-level windows."""

    def get_window_dpi(self, hwnd: int) -> tuple[int, int | None, int | None]:
        """Return `(dpi, big_metric, small_metric)` for ``hwnd``."""

    def load_icon(self, icon_path: Path, size_px: int) -> int | None:
        """Load an `HICON` from ``icon_path`` at ``size_px`` x ``size_px``."""

    def destroy_icon(self, hicon: int) -> None:
        """Destroy an `HICON` previously returned by `load_icon`."""

    def get_icon(self, hwnd: int, icon_type: int) -> int:
        """Query `WM_GETICON` on ``hwnd`` for `ICON_BIG` or `ICON_SMALL`."""

    def set_icon(self, hwnd: int, icon_type: int, hicon: int) -> bool:
        """Send `WM_SETICON` on ``hwnd`` for `ICON_BIG` or `ICON_SMALL`."""


class _Win32IconBackend:
    """64-bit-safe ctypes wrapper around user32/kernel32 icon and event APIs."""

    def __init__(self) -> None:
        self._user32 = ctypes.WinDLL("user32", use_last_error=True)
        self._kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

        self._WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, ctypes.c_size_t)
        self._WINEVENTPROC = ctypes.WINFUNCTYPE(
            None,
            wintypes.HANDLE,
            wintypes.DWORD,
            wintypes.HWND,
            wintypes.LONG,
            wintypes.LONG,
            wintypes.DWORD,
            wintypes.DWORD,
        )

        self._configure_signatures()

    def _configure_signatures(self) -> None:
        u32 = self._user32
        k32 = self._kernel32

        u32.EnumWindows.argtypes = [self._WNDENUMPROC, ctypes.c_size_t]
        u32.EnumWindows.restype = wintypes.BOOL

        u32.IsWindowVisible.argtypes = [wintypes.HWND]
        u32.IsWindowVisible.restype = wintypes.BOOL

        u32.GetWindow.argtypes = [wintypes.HWND, wintypes.UINT]
        u32.GetWindow.restype = wintypes.HWND

        u32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        u32.GetClassNameW.restype = ctypes.c_int

        u32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
        u32.GetWindowTextLengthW.restype = ctypes.c_int

        u32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        u32.GetWindowTextW.restype = ctypes.c_int

        u32.LoadImageW.argtypes = [
            wintypes.HINSTANCE,
            wintypes.LPCWSTR,
            wintypes.UINT,
            ctypes.c_int,
            ctypes.c_int,
            wintypes.UINT,
        ]
        u32.LoadImageW.restype = wintypes.HANDLE

        u32.DestroyIcon.argtypes = [wintypes.HICON]
        u32.DestroyIcon.restype = wintypes.BOOL

        u32.SendMessageTimeoutW.argtypes = [
            wintypes.HWND,
            wintypes.UINT,
            ctypes.c_size_t,
            ctypes.c_size_t,
            wintypes.UINT,
            wintypes.UINT,
            ctypes.POINTER(ctypes.c_size_t),
        ]
        u32.SendMessageTimeoutW.restype = ctypes.c_ssize_t

        self._get_dpi_for_window = getattr(u32, "GetDpiForWindow", None)
        if self._get_dpi_for_window is not None:
            self._get_dpi_for_window.argtypes = [wintypes.HWND]
            self._get_dpi_for_window.restype = wintypes.UINT

        self._get_system_metrics_for_dpi = getattr(u32, "GetSystemMetricsForDpi", None)
        if self._get_system_metrics_for_dpi is not None:
            self._get_system_metrics_for_dpi.argtypes = [ctypes.c_int, wintypes.UINT]
            self._get_system_metrics_for_dpi.restype = ctypes.c_int

        u32.SetWinEventHook.argtypes = [
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.HMODULE,
            self._WINEVENTPROC,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.DWORD,
        ]
        u32.SetWinEventHook.restype = wintypes.HANDLE

        u32.UnhookWinEvent.argtypes = [wintypes.HANDLE]
        u32.UnhookWinEvent.restype = wintypes.BOOL

        u32.MsgWaitForMultipleObjects.argtypes = [
            wintypes.DWORD,
            ctypes.POINTER(wintypes.HANDLE),
            wintypes.BOOL,
            wintypes.DWORD,
            wintypes.DWORD,
        ]
        u32.MsgWaitForMultipleObjects.restype = wintypes.DWORD

        u32.PeekMessageW.argtypes = [
            ctypes.POINTER(wintypes.MSG),
            wintypes.HWND,
            wintypes.UINT,
            wintypes.UINT,
            wintypes.UINT,
        ]
        u32.PeekMessageW.restype = wintypes.BOOL

        u32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
        u32.TranslateMessage.restype = wintypes.BOOL

        u32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
        u32.DispatchMessageW.restype = ctypes.c_ssize_t

        k32.CreateEventW.argtypes = [
            ctypes.c_void_p,
            wintypes.BOOL,
            wintypes.BOOL,
            wintypes.LPCWSTR,
        ]
        k32.CreateEventW.restype = wintypes.HANDLE

        k32.SetEvent.argtypes = [wintypes.HANDLE]
        k32.SetEvent.restype = wintypes.BOOL

        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        k32.CloseHandle.restype = wintypes.BOOL

    def list_windows(self) -> list[tuple[int, str, str]]:
        windows: list[tuple[int, str, str]] = []
        class_buf = ctypes.create_unicode_buffer(256)

        def _enum_cb(hwnd: int, _lparam: int) -> bool:
            if not hwnd:
                return True
            if not self._user32.IsWindowVisible(hwnd):
                return True
            if self._user32.GetWindow(hwnd, GW_OWNER):
                return True
            class_len = self._user32.GetClassNameW(hwnd, class_buf, len(class_buf))
            class_name = class_buf.value[:class_len] if class_len > 0 else ""
            if class_name != CHROME_WIDGET_CLASS:
                return True
            title_len = self._user32.GetWindowTextLengthW(hwnd)
            if title_len <= 0:
                return True
            title_buf = ctypes.create_unicode_buffer(title_len + 1)
            copied = self._user32.GetWindowTextW(hwnd, title_buf, title_len + 1)
            title = title_buf.value[:copied] if copied > 0 else ""
            if title:
                windows.append((int(hwnd), class_name, title))
            return True

        cb = self._WNDENUMPROC(_enum_cb)
        self._user32.EnumWindows(cb, 0)
        return windows

    def get_window_dpi(self, hwnd: int) -> tuple[int, int | None, int | None]:
        dpi = 96
        if self._get_dpi_for_window is not None:
            queried = int(self._get_dpi_for_window(hwnd) or 0)
            if queried > 0:
                dpi = queried
        big_metric: int | None = None
        small_metric: int | None = None
        if self._get_system_metrics_for_dpi is not None:
            b = int(self._get_system_metrics_for_dpi(SM_CXICON, dpi))
            s = int(self._get_system_metrics_for_dpi(SM_CXSMICON, dpi))
            if b > 0:
                big_metric = b
            if s > 0:
                small_metric = s
        return (dpi, big_metric, small_metric)

    def load_icon(self, icon_path: Path, size_px: int) -> int | None:
        handle = self._user32.LoadImageW(
            None,
            str(icon_path),
            IMAGE_ICON,
            int(size_px),
            int(size_px),
            LR_LOADFROMFILE,
        )
        return int(handle) if handle else None

    def destroy_icon(self, hicon: int) -> None:
        if hicon:
            self._user32.DestroyIcon(hicon)

    def get_icon(self, hwnd: int, icon_type: int) -> int:
        result = ctypes.c_size_t(0)
        ok = self._user32.SendMessageTimeoutW(
            hwnd,
            WM_GETICON,
            icon_type,
            0,
            SMTO_ABORTIFHUNG,
            500,
            ctypes.byref(result),
        )
        return int(result.value) if ok else 0

    def set_icon(self, hwnd: int, icon_type: int, hicon: int) -> bool:
        result = ctypes.c_size_t(0)
        ok = self._user32.SendMessageTimeoutW(
            hwnd,
            WM_SETICON,
            icon_type,
            hicon,
            SMTO_ABORTIFHUNG,
            500,
            ctypes.byref(result),
        )
        return bool(ok)

    def create_stop_event(self) -> int | None:
        handle = self._kernel32.CreateEventW(None, True, False, None)
        return int(handle) if handle else None

    def signal_stop_event(self, handle: int) -> None:
        if handle:
            self._kernel32.SetEvent(handle)

    def close_handle(self, handle: int) -> None:
        if handle:
            self._kernel32.CloseHandle(handle)

    def make_event_callback(self, handler):
        return self._WINEVENTPROC(handler)

    def set_win_event_hook(self, event_id: int, callback) -> int | None:
        hook = self._user32.SetWinEventHook(
            event_id,
            event_id,
            None,
            callback,
            0,
            0,
            WINEVENT_OUTOFCONTEXT,
        )
        return int(hook) if hook else None

    def unhook_win_event(self, hook: int) -> None:
        if hook:
            self._user32.UnhookWinEvent(hook)

    def wait_and_pump(self, stop_event: int, timeout_ms: int) -> bool:
        handles = (wintypes.HANDLE * 1)(stop_event)
        wait_res = self._user32.MsgWaitForMultipleObjects(1, handles, False, timeout_ms, QS_ALLINPUT)
        if wait_res == WAIT_OBJECT_0:
            return False
        msg = wintypes.MSG()
        while self._user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, PM_REMOVE):
            self._user32.TranslateMessage(ctypes.byref(msg))
            self._user32.DispatchMessageW(ctypes.byref(msg))
        return True


class WindowsTaskbarIconGuard:
    """Background watcher that keeps Studio `--app` window icons crisp on Windows."""

    def __init__(
        self,
        icon_path: Path,
        *,
        backend: IconBackend | None = None,
        poll_interval_ms: int = 300,
    ) -> None:
        self._icon_path = Path(icon_path)
        self._backend: IconBackend = backend if backend is not None else _Win32IconBackend()
        self._poll_interval_ms = max(50, int(poll_interval_ms))
        self._icon_cache: dict[int, int] = {}
        self._stop_event_handle: int | None = None
        self._state_lock = threading.Lock()
        self._stop_flag = threading.Event()
        self._thread: threading.Thread | None = None
        self._hook_callback = None
        self._hooks: list[int] = []

    def _get_or_load_icon(self, size_px: int) -> int | None:
        cached = self._icon_cache.get(size_px)
        if cached:
            return cached
        loaded = self._backend.load_icon(self._icon_path, size_px)
        if loaded:
            self._icon_cache[size_px] = loaded
            return loaded
        return None

    def sync_once(self) -> int:
        """Scan visible Studio `--app` windows and repair any blurry/overwritten icon."""
        repaired = 0
        try:
            windows = self._backend.list_windows()
        except OSError:
            return 0

        for hwnd, class_name, title in windows:
            if class_name != CHROME_WIDGET_CLASS or not is_studio_app_window_title(title):
                continue
            try:
                dpi, big_metric, small_metric = self._backend.get_window_dpi(hwnd)
                big_px, small_px = icon_pixel_sizes_for_dpi(
                    dpi,
                    big_metric=big_metric,
                    small_metric=small_metric,
                )
                hicon_big = self._get_or_load_icon(big_px)
                hicon_small = self._get_or_load_icon(small_px)
                if not hicon_big or not hicon_small:
                    continue

                cur_big = self._backend.get_icon(hwnd, ICON_BIG)
                cur_small = self._backend.get_icon(hwnd, ICON_SMALL)
                updated = False
                if cur_big != hicon_big:
                    if self._backend.set_icon(hwnd, ICON_BIG, hicon_big):
                        updated = True
                if cur_small != hicon_small:
                    if self._backend.set_icon(hwnd, ICON_SMALL, hicon_small):
                        updated = True
                if updated:
                    repaired += 1
            except OSError:
                continue
        return repaired

    def release_icons(self) -> None:
        """Destroy all cached `HICON` handles."""
        for hicon in list(self._icon_cache.values()):
            try:
                self._backend.destroy_icon(hicon)
            except OSError:
                pass
        self._icon_cache.clear()

    def _close_stop_event(self) -> None:
        with self._state_lock:
            handle = self._stop_event_handle
            self._stop_event_handle = None
            if handle and isinstance(self._backend, _Win32IconBackend):
                try:
                    self._backend.close_handle(handle)
                except OSError:
                    pass

    def _run_loop(self) -> None:
        backend = self._backend
        assert isinstance(backend, _Win32IconBackend)
        dirty = False

        def _on_win_event(
            _hook: int,
            _event: int,
            hwnd: int,
            id_object: int,
            _id_child: int,
            _thread: int,
            _time: int,
        ) -> None:
            nonlocal dirty
            if hwnd and id_object == OBJID_WINDOW:
                dirty = True

        try:
            self._hook_callback = backend.make_event_callback(_on_win_event)
            for event_id in (EVENT_OBJECT_SHOW, EVENT_OBJECT_NAMECHANGE):
                hook = backend.set_win_event_hook(event_id, self._hook_callback)
                if hook:
                    self._hooks.append(hook)

            self.sync_once()
            stop_handle = self._stop_event_handle
            while not self._stop_flag.is_set() and stop_handle:
                if not backend.wait_and_pump(stop_handle, self._poll_interval_ms):
                    break
                dirty = False
                self.sync_once()
                if dirty and not self._stop_flag.is_set():
                    self.sync_once()
        finally:
            for hook in self._hooks:
                try:
                    backend.unhook_win_event(hook)
                except OSError:
                    pass
            self._hooks.clear()
            self._hook_callback = None
            self.release_icons()
            self._close_stop_event()

    def start(self) -> None:
        """Start the background Win32 watcher thread (idempotent)."""
        if self._thread is not None and self._thread.is_alive():
            return
        if not isinstance(self._backend, _Win32IconBackend):
            return
        self._stop_flag.clear()
        self._stop_event_handle = self._backend.create_stop_event()
        if not self._stop_event_handle:
            return
        self._thread = threading.Thread(
            target=self._run_loop,
            name="vibebaton-windows-icon-guard",
            daemon=True,
        )
        self._thread.start()

    def stop(self, timeout: float = 2.0) -> None:
        """Stop the watcher thread, unhook Win32 event listeners, and destroy cached icons."""
        self._stop_flag.set()
        with self._state_lock:
            if isinstance(self._backend, _Win32IconBackend) and self._stop_event_handle:
                try:
                    self._backend.signal_stop_event(self._stop_event_handle)
                except OSError:
                    pass
        if self._thread is not None:
            self._thread.join(timeout=timeout)
        still_alive = self._thread is not None and self._thread.is_alive()
        if still_alive:
            return
        self._thread = None
        self._close_stop_event()
        self.release_icons()


def start_windows_taskbar_icon_guard(
    icon_path: Path | None = None,
    *,
    platform: str | None = None,
    repo_root: Path | None = None,
) -> WindowsTaskbarIconGuard | None:
    """Start `WindowsTaskbarIconGuard` when running on Windows and an `.ico` asset exists."""
    plat = (platform if platform is not None else sys.platform).lower()
    if not plat.startswith("win"):
        return None
    resolved = icon_path if icon_path is not None else resolve_studio_icon_path(repo_root)
    if resolved is None or not Path(resolved).is_file():
        return None
    guard = WindowsTaskbarIconGuard(Path(resolved))
    guard.start()
    return guard
