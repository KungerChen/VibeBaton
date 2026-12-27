"""Tests for standalone --app desktop window launching, launcher assets, and homepage GIFs."""

from __future__ import annotations

from contextlib import redirect_stdout
import io
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.request import urlopen

from vibebaton import cli, desktop_app, windows_icon
from vibebaton.web_server import VibeBatonWebServer, _CanvasHTTPServer, create_server

REPO_ROOT = Path(__file__).resolve().parents[1]


class TestDesktopAppFinder(unittest.TestCase):
    def test_finds_windows_edge_by_env_dir(self) -> None:
        expected = Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe")
        found = desktop_app.find_app_mode_browser(
            platform="win32",
            env={"ProgramFiles(x86)": r"C:\Program Files (x86)"},
            which=lambda _name: None,
            path_exists=lambda p: str(p) == str(expected),
        )
        self.assertEqual(found, expected)

    def test_finds_macos_chrome_bundle(self) -> None:
        expected = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
        found = desktop_app.find_app_mode_browser(
            platform="darwin",
            env={},
            which=lambda _name: None,
            path_exists=lambda p: p == expected,
        )
        self.assertEqual(found, expected)

    def test_finds_linux_chromium_via_which(self) -> None:
        expected = Path("/usr/bin/chromium")
        found = desktop_app.find_app_mode_browser(
            platform="linux",
            env={},
            which=lambda name: "/usr/bin/chromium" if name == "chromium" else None,
            path_exists=lambda p: p == expected,
        )
        self.assertEqual(found, expected)

    def test_returns_none_when_no_supported_browser_found(self) -> None:
        found = desktop_app.find_app_mode_browser(
            platform="linux",
            env={},
            which=lambda _name: None,
            path_exists=lambda _p: False,
        )
        self.assertIsNone(found)


class TestLaunchStudioWindow(unittest.TestCase):
    def test_browser_mode_opens_default_browser_without_popen(self) -> None:
        opened: list[str] = []
        spawned: list[list[str]] = []
        mode = desktop_app.launch_studio_window(
            "http://127.0.0.1:7860",
            app_mode=False,
            popen=lambda cmd, **_kw: spawned.append(cmd),
            open_browser=lambda url: opened.append(url),
        )
        self.assertEqual(mode, "browser")
        self.assertEqual(opened, ["http://127.0.0.1:7860"])
        self.assertEqual(spawned, [])

    def test_app_mode_launches_chromeless_window_when_browser_available(self) -> None:
        opened: list[str] = []
        spawned: list[tuple[list[str], dict[str, object]]] = []
        browser = Path(r"C:\Edge\msedge.exe")

        mode = desktop_app.launch_studio_window(
            "http://127.0.0.1:7860",
            app_mode=True,
            window_size=(1440, 900),
            browser_path=browser,
            popen=lambda cmd, **kw: spawned.append((cmd, kw)),
            open_browser=lambda url: opened.append(url),
        )
        self.assertEqual(mode, "app")
        self.assertEqual(opened, [])
        self.assertEqual(len(spawned), 1)
        cmd, kw = spawned[0]
        self.assertEqual(
            cmd,
            [
                str(browser),
                "--app=http://127.0.0.1:7860",
                "--window-size=1440,900",
                "--new-window",
            ],
        )
        self.assertEqual(kw["stdout"], subprocess.DEVNULL)
        self.assertEqual(kw["stderr"], subprocess.DEVNULL)

    def test_app_mode_falls_back_when_browser_missing_or_popen_fails(self) -> None:
        opened: list[str] = []
        with patch.object(desktop_app, "find_app_mode_browser", return_value=None):
            mode = desktop_app.launch_studio_window(
                "http://127.0.0.1:7860",
                app_mode=True,
                open_browser=lambda url: opened.append(url),
            )
        self.assertEqual(mode, "browser_fallback")
        self.assertEqual(opened, ["http://127.0.0.1:7860"])

        opened.clear()

        def failing_popen(*_args: object, **_kwargs: object) -> object:
            raise OSError("spawn blocked")

        mode2 = desktop_app.launch_studio_window(
            "http://127.0.0.1:7860",
            app_mode=True,
            browser_path=Path("/usr/bin/google-chrome"),
            popen=failing_popen,
            open_browser=lambda url: opened.append(url),
        )
        self.assertEqual(mode2, "browser_fallback")
        self.assertEqual(opened, ["http://127.0.0.1:7860"])


class TestCliUiAppFlag(unittest.TestCase):
    def test_parser_app_flag_default_and_enabled(self) -> None:
        default_args = cli.build_parser().parse_args(["ui"])
        self.assertIs(default_args.app, False)

        app_args = cli.build_parser().parse_args(["ui", "--app"])
        self.assertIs(app_args.app, True)

    def test_cmd_ui_app_flag_and_fallback_notice(self) -> None:
        with tempfile.TemporaryDirectory() as repo:
            stdout = io.StringIO()
            with (
                redirect_stdout(stdout),
                patch.object(VibeBatonWebServer, "serve_forever", autospec=True, side_effect=KeyboardInterrupt),
                patch.object(desktop_app, "launch_studio_window", return_value="browser_fallback") as launcher,
            ):
                rc = cli.main(["ui", "--repo", repo, "--port", "0", "--app"])
            self.assertEqual(rc, 0)
            launcher.assert_called_once()
            _, kwargs = launcher.call_args
            self.assertIs(kwargs["app_mode"], True)
            out_text = stdout.getvalue()
            self.assertIn("Listening on http://127.0.0.1:", out_text)
            self.assertIn("opened in default browser", out_text)


class TestLauncherAndGifCollateral(unittest.TestCase):
    def test_launcher_scripts_and_gif_assets_exist_and_are_documented(self) -> None:
        bat = REPO_ROOT / "VibeBaton-Studio.bat"
        ps1 = REPO_ROOT / "scripts" / "launch-studio.ps1"
        gifs = (
            "docs/assets/studio-replay-demo.gif",
            "docs/assets/studio-liquid-theme.gif",
            "docs/assets/studio-dag-redaction.gif",
        )
        self.assertTrue(bat.is_file(), f"missing {bat}")
        self.assertTrue(ps1.is_file(), f"missing {ps1}")
        for rel in gifs:
            path = REPO_ROOT / rel
            self.assertTrue(path.is_file(), f"missing {path}")
            self.assertGreater(path.stat().st_size, 100_000, f"unexpectedly small GIF: {path}")

        readme_en = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
        readme_zh = (REPO_ROOT / "README.zh-CN.md").read_text(encoding="utf-8")
        for doc in (readme_en, readme_zh):
            for needle in (*gifs, "baton ui --app", "VibeBaton-Studio.bat", "launch-studio.ps1"):
                with self.subTest(needle=needle):
                    self.assertIn(needle, doc)

    def test_launch_script_stops_stale_ui_and_rebuilds_outdated_dist(self) -> None:
        ps1_text = (REPO_ROOT / "scripts" / "launch-studio.ps1").read_text(encoding="utf-8")
        pyw_text = (REPO_ROOT / "scripts" / "launch_studio.pyw").read_text(encoding="utf-8")
        launcher_text = (REPO_ROOT / "src" / "vibebaton" / "studio_launcher.py").read_text(encoding="utf-8")
        self.assertIn("launch_studio.pyw", ps1_text)
        self.assertIn("studio_launcher", pyw_text)
        self.assertIn("_stop_existing_studio_on_port", launcher_text)
        self.assertIn("Stop-Process", launcher_text)
        self.assertIn("needs_web_build", launcher_text)


class TestUpgradeRefreshSemantics(unittest.TestCase):
    def test_windows_server_disables_reuse_address(self) -> None:
        if sys.platform == "win32":
            self.assertFalse(_CanvasHTTPServer.allow_reuse_address)

    def test_index_html_sets_no_cache_header(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dist = root / "dist"
            dist.mkdir()
            (dist / "index.html").write_text("<html>v1.2.0</html>", encoding="utf-8")
            server = create_server(root, port=0, static_dir=dist)
            import threading

            thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
            thread.start()
            try:
                port = server.server_address[1]
                with urlopen(f"http://127.0.0.1:{port}/", timeout=30) as resp:
                    self.assertEqual(resp.status, 200)
                    self.assertEqual(resp.headers.get("Cache-Control"), "no-cache")
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=2)

    def test_multi_resolution_icons_and_manifest_exist(self) -> None:
        import json
        import struct

        public_dir = REPO_ROOT / "web" / "public"
        ico_data = (public_dir / "favicon.ico").read_bytes()
        reserved, ico_type, count = struct.unpack_from("<HHH", ico_data, 0)
        self.assertEqual((reserved, ico_type), (0, 1))
        self.assertGreaterEqual(count, 6)
        widths = [ico_data[6 + i * 16] for i in range(count)]
        self.assertIn(0, widths)  # 0 denotes 256x256 in ICO headers
        self.assertIn(48, widths)

        for name in ("icon-32.png", "icon-48.png", "icon-64.png", "icon-192.png", "icon-256.png", "icon-512.png"):
            png_bytes = (public_dir / name).read_bytes()
            self.assertTrue(png_bytes.startswith(b"\x89PNG\r\n\x1a\n"))

        manifest = json.loads((public_dir / "manifest.webmanifest").read_text(encoding="utf-8"))
        self.assertGreaterEqual(len(manifest.get("icons", [])), 4)

        index_html = (REPO_ROOT / "web" / "index.html").read_text(encoding="utf-8")
        self.assertIn("./icon-256.png", index_html)
        self.assertIn("./favicon.ico", index_html)
        self.assertIn("./icon-192.png", index_html)
        self.assertIn("./manifest.webmanifest", index_html)



class _FakeIconBackend:
    def __init__(self) -> None:
        self.windows: list[tuple[int, str, str]] = []
        self.dpi_by_hwnd: dict[int, tuple[int, int | None, int | None]] = {}
        self.icons_by_hwnd: dict[int, dict[int, int]] = {}
        self.loaded_sizes: list[int] = []
        self.destroyed_handles: list[int] = []
        self.set_calls: list[tuple[int, int, int]] = []
        self._next_handle = 1000

    def list_windows(self) -> list[tuple[int, str, str]]:
        return list(self.windows)

    def get_window_dpi(self, hwnd: int) -> tuple[int, int | None, int | None]:
        return self.dpi_by_hwnd.get(hwnd, (96, None, None))

    def load_icon(self, icon_path: Path, size_px: int) -> int | None:
        self.loaded_sizes.append(size_px)
        self._next_handle += 1
        return self._next_handle

    def destroy_icon(self, hicon: int) -> None:
        self.destroyed_handles.append(hicon)

    def get_icon(self, hwnd: int, icon_type: int) -> int:
        return self.icons_by_hwnd.get(hwnd, {}).get(icon_type, 0)

    def set_icon(self, hwnd: int, icon_type: int, hicon: int) -> bool:
        self.set_calls.append((hwnd, icon_type, hicon))
        self.icons_by_hwnd.setdefault(hwnd, {})[icon_type] = hicon
        return True


class TestWindowsTaskbarIconGuard(unittest.TestCase):
    def test_is_studio_app_window_title_matches_app_and_rejects_tabs(self) -> None:
        self.assertTrue(windows_icon.is_studio_app_window_title("VibeBaton — Multi-Agent Workflow Canvas"))
        self.assertTrue(windows_icon.is_studio_app_window_title("VibeBaton - Multi-Agent Workflow Canvas"))
        self.assertTrue(windows_icon.is_studio_app_window_title("VibeBaton — 多智能体工作流画布"))
        self.assertTrue(windows_icon.is_studio_app_window_title("[! 2] VibeBaton - Multi-Agent Workflow Canvas"))
        self.assertTrue(windows_icon.is_studio_app_window_title("[⚠ 提醒 1] VibeBaton — 多智能体工作流画布"))

        self.assertFalse(
            windows_icon.is_studio_app_window_title("VibeBaton — Multi-Agent Workflow Canvas - Microsoft Edge")
        )
        self.assertFalse(windows_icon.is_studio_app_window_title("VibeBaton - Multi-Agent Workflow Canvas - Google Chrome"))
        self.assertFalse(windows_icon.is_studio_app_window_title("VibeBaton - Brave"))
        self.assertFalse(windows_icon.is_studio_app_window_title(""))
        self.assertFalse(windows_icon.is_studio_app_window_title("Visual Studio Code"))

    def test_icon_pixel_sizes_for_dpi(self) -> None:
        self.assertEqual(windows_icon.icon_pixel_sizes_for_dpi(96), (32, 16))
        self.assertEqual(windows_icon.icon_pixel_sizes_for_dpi(144), (48, 24))
        self.assertEqual(windows_icon.icon_pixel_sizes_for_dpi(192), (64, 32))
        self.assertEqual(
            windows_icon.icon_pixel_sizes_for_dpi(144, big_metric=48, small_metric=24),
            (48, 24),
        )
        self.assertEqual(
            windows_icon.icon_pixel_sizes_for_dpi(72, big_metric=16, small_metric=8),
            (32, 16),
        )

    def test_resolve_studio_icon_path_and_non_windows_noop(self) -> None:
        resolved = windows_icon.resolve_studio_icon_path(REPO_ROOT)
        self.assertIsNotNone(resolved)
        self.assertTrue(resolved.is_file())
        self.assertEqual(resolved.name, "favicon.ico")
        self.assertIsNone(windows_icon.start_windows_taskbar_icon_guard(resolved, platform="linux"))

    def test_sync_once_repairs_only_when_needed_and_tracks_dpi_changes(self) -> None:
        backend = _FakeIconBackend()
        hwnd = 4242
        backend.windows = [
            (hwnd, windows_icon.CHROME_WIDGET_CLASS, "VibeBaton — Multi-Agent Workflow Canvas"),
            (9999, windows_icon.CHROME_WIDGET_CLASS, "VibeBaton — Multi-Agent Workflow Canvas - Microsoft Edge"),
            (8888, "CabinetWClass", "VibeBaton — Multi-Agent Workflow Canvas"),
        ]
        backend.dpi_by_hwnd[hwnd] = (144, 48, 24)
        backend.icons_by_hwnd[hwnd] = {
            windows_icon.ICON_BIG: 55,  # stale 16px Chromium icon
            windows_icon.ICON_SMALL: 56,
        }

        guard = windows_icon.WindowsTaskbarIconGuard(
            REPO_ROOT / "web" / "public" / "favicon.ico",
            backend=backend,
        )

        # First sync applies 48px and 24px icons to Studio --app window only.
        self.assertEqual(guard.sync_once(), 1)
        self.assertEqual(backend.loaded_sizes, [48, 24])
        self.assertEqual(len(backend.set_calls), 2)
        h_48 = backend.icons_by_hwnd[hwnd][windows_icon.ICON_BIG]
        h_24 = backend.icons_by_hwnd[hwnd][windows_icon.ICON_SMALL]

        # Second sync when icons already match sends no WM_SETICON.
        backend.set_calls.clear()
        self.assertEqual(guard.sync_once(), 0)
        self.assertEqual(backend.set_calls, [])

        # Chromium overwrites ICON_BIG after a title change -> repaired immediately.
        backend.icons_by_hwnd[hwnd][windows_icon.ICON_BIG] = 77
        self.assertEqual(guard.sync_once(), 1)
        self.assertEqual(backend.set_calls, [(hwnd, windows_icon.ICON_BIG, h_48)])
        self.assertEqual(backend.icons_by_hwnd[hwnd][windows_icon.ICON_BIG], h_48)

        # Window moves to a 192 DPI monitor -> loads 64px/32px icons and updates both.
        backend.set_calls.clear()
        backend.dpi_by_hwnd[hwnd] = (192, 64, 32)
        self.assertEqual(guard.sync_once(), 1)
        self.assertEqual(backend.loaded_sizes, [48, 24, 64, 32])
        self.assertEqual(len(backend.set_calls), 2)
        self.assertNotEqual(backend.icons_by_hwnd[hwnd][windows_icon.ICON_BIG], h_48)
        self.assertNotEqual(backend.icons_by_hwnd[hwnd][windows_icon.ICON_SMALL], h_24)

        guard.release_icons()
        self.assertEqual(len(backend.destroyed_handles), 4)

    def test_stop_timeout_defers_handle_close_and_icon_release_until_thread_exits(self) -> None:
        import threading

        entered_wait = threading.Event()
        release_wait = threading.Event()

        class _BlockingWin32Backend(windows_icon._Win32IconBackend):
            def __init__(self) -> None:
                self.windows = [(4242, windows_icon.CHROME_WIDGET_CLASS, "VibeBaton — Multi-Agent Workflow Canvas")]
                self.loaded_handles: list[int] = []
                self.destroyed_handles: list[int] = []
                self.closed_handles: list[int] = []
                self.signaled_handles: list[int] = []
                self.unhooked: list[int] = []
                self._next_handle = 2000

            def list_windows(self) -> list[tuple[int, str, str]]:
                return list(self.windows)

            def get_window_dpi(self, hwnd: int) -> tuple[int, int | None, int | None]:
                return (96, 32, 16)

            def load_icon(self, icon_path: Path, size_px: int) -> int | None:
                self._next_handle += 1
                self.loaded_handles.append(self._next_handle)
                return self._next_handle

            def destroy_icon(self, hicon: int) -> None:
                self.destroyed_handles.append(hicon)

            def get_icon(self, hwnd: int, icon_type: int) -> int:
                return 0

            def set_icon(self, hwnd: int, icon_type: int, hicon: int) -> bool:
                return True

            def create_stop_event(self) -> int:
                return 9001

            def signal_stop_event(self, handle: int) -> None:
                self.signaled_handles.append(handle)

            def close_handle(self, handle: int) -> None:
                self.closed_handles.append(handle)

            def make_event_callback(self, callback):
                return callback

            def set_win_event_hook(self, event_id: int, callback) -> int | None:
                return 7000 + event_id

            def unhook_win_event(self, hook: int) -> None:
                self.unhooked.append(hook)

            def wait_and_pump(self, stop_event: int, timeout_ms: int) -> bool:
                entered_wait.set()
                release_wait.wait(timeout=5.0)
                return False

        backend = _BlockingWin32Backend()
        guard = windows_icon.WindowsTaskbarIconGuard(
            REPO_ROOT / "web" / "public" / "favicon.ico",
            backend=backend,
        )
        guard.start()
        try:
            self.assertTrue(entered_wait.wait(timeout=2.0))
            self.assertEqual(len(backend.loaded_handles), 2)

            # Join times out while worker thread is still blocked in wait_and_pump.
            guard.stop(timeout=0.01)
            self.assertIsNotNone(guard._thread)
            self.assertTrue(guard._thread.is_alive())
            self.assertEqual(backend.signaled_handles, [9001])
            self.assertEqual(backend.closed_handles, [])
            self.assertEqual(backend.destroyed_handles, [])
        finally:
            release_wait.set()

        # Once the worker exits, its finally block releases icons, unhooks, and closes the handle once.
        guard.stop(timeout=2.0)
        self.assertIsNone(guard._thread)
        self.assertEqual(backend.closed_handles, [9001])
        self.assertEqual(sorted(backend.destroyed_handles), sorted(backend.loaded_handles))
        self.assertEqual(len(backend.unhooked), 2)

    def test_cmd_ui_starts_and_stops_icon_guard_only_in_app_mode(self) -> None:
        class _FakeGuard:
            def __init__(self) -> None:
                self.stopped = False

            def stop(self) -> None:
                self.stopped = True

        fake_guard = _FakeGuard()
        with tempfile.TemporaryDirectory() as repo:
            with (
                redirect_stdout(io.StringIO()),
                patch.object(VibeBatonWebServer, "serve_forever", autospec=True, side_effect=KeyboardInterrupt),
                patch.object(desktop_app, "launch_studio_window", return_value="app"),
                patch.object(windows_icon, "start_windows_taskbar_icon_guard", return_value=fake_guard) as start_guard,
            ):
                rc = cli.main(["ui", "--repo", repo, "--port", "0", "--app"])
            self.assertEqual(rc, 0)
            start_guard.assert_called_once()
            self.assertTrue(fake_guard.stopped)

            with (
                redirect_stdout(io.StringIO()),
                patch.object(VibeBatonWebServer, "serve_forever", autospec=True, side_effect=KeyboardInterrupt),
                patch.object(desktop_app, "launch_studio_window", return_value="browser"),
                patch.object(windows_icon, "start_windows_taskbar_icon_guard") as start_guard_browser,
            ):
                rc_browser = cli.main(["ui", "--repo", repo, "--port", "0"])
            self.assertEqual(rc_browser, 0)
            start_guard_browser.assert_not_called()


if __name__ == "__main__":
    unittest.main()
