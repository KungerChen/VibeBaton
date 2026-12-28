"""Tests for silent desktop launcher, splash screen, settings toggle, and restart/auto-exit lifecycle."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, call, patch
from urllib.error import HTTPError
from urllib.request import Request

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from tests.test_web_server import WebServerTestCase, open_loopback_request
from vibebaton import studio_launcher, studio_settings, web_auth
from vibebaton.web_server import VibeBatonWebServer


class StudioLauncherSettingsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.creds = self.tmp / "credentials.json"

    def test_show_console_defaults_false_and_round_trips_preserving_cache(self) -> None:
        self.assertFalse(studio_settings.load_show_console_on_launch(self.creds))
        self.assertEqual(
            studio_settings.load(self.creds),
            {"cli_scan_cache_minutes": 10, "show_console_on_launch": False},
        )

        saved = studio_settings.save(self.creds, show_console_on_launch=True)
        self.assertEqual(saved, {"cli_scan_cache_minutes": 10, "show_console_on_launch": True})
        self.assertTrue(studio_settings.load_show_console_on_launch(self.creds))

        saved2 = studio_settings.save(self.creds, 25)
        self.assertEqual(saved2, {"cli_scan_cache_minutes": 25, "show_console_on_launch": True})

        for bad in ("true", 1, 0, None):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                studio_settings.save(self.creds, show_console_on_launch=bad)

        with self.assertRaises(ValueError):
            studio_settings.save(self.creds)

    def test_motion_preference_defaults_round_trips_and_preserves_other_settings(self) -> None:
        self.assertEqual(studio_settings.load_motion_preference(self.creds), "system")

        studio_settings.save(self.creds, 35, show_console_on_launch=True)
        for pref in ("reduced", "full", "system"):
            self.assertEqual(studio_settings.save_motion_preference(self.creds, pref), pref)
            self.assertEqual(studio_settings.load_motion_preference(self.creds), pref)

        saved = studio_settings.save(self.creds, motion_preference="reduced")
        self.assertEqual(saved, {"cli_scan_cache_minutes": 35, "show_console_on_launch": True})
        self.assertEqual(studio_settings.load_motion_preference(self.creds), "reduced")

        for bad in ("auto", "none", 1, True, None):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                studio_settings.save_motion_preference(self.creds, bad)
            with self.subTest(save_bad=bad), self.assertRaises(ValueError):
                studio_settings.save(self.creds, motion_preference=bad)


class StudioLauncherServerTests(WebServerTestCase):
    def test_put_studio_settings_updates_show_console_and_rejects_bad_values(self) -> None:
        status, _, body = self.get("/api/studio-settings")
        self.assertEqual(status, 200)
        self.assertEqual(body, {"cli_scan_cache_minutes": 10, "show_console_on_launch": False})

        status, _, body = self.send_json("/api/studio-settings", {"show_console_on_launch": True}, method="PUT")
        self.assertEqual(status, 200)
        self.assertEqual(body, {"cli_scan_cache_minutes": 10, "show_console_on_launch": True})

        status, _, _ = self.send_json("/api/studio-settings", {"show_console_on_launch": "yes"}, method="PUT")
        self.assertEqual(status, 400)

    def test_put_studio_settings_updates_motion_preference_and_rejects_bad_values(self) -> None:
        status, _, body = self.send_json("/api/studio-settings", {"motion_preference": "reduced"}, method="PUT")
        self.assertEqual(status, 200)
        self.assertEqual(body, {"cli_scan_cache_minutes": 10, "show_console_on_launch": False})
        self.assertEqual(studio_settings.load_motion_preference(self.server.credentials_path), "reduced")

        status, _, body = self.send_json("/api/studio-settings", {"motion_preference": "full"}, method="PUT")
        self.assertEqual(status, 200)
        self.assertEqual(studio_settings.load_motion_preference(self.server.credentials_path), "full")

        status, _, _ = self.send_json("/api/studio-settings", {"motion_preference": "invalid"}, method="PUT")
        self.assertEqual(status, 400)

    def test_restart_endpoint_requires_local_desktop_and_invokes_spawner(self) -> None:
        spawned: list[tuple[Path, int]] = []
        self.server.restart_spawner = lambda repo, port: spawned.append((repo, port))

        # Proxied requests must be refused by _LOCAL_DESKTOP_ONLY_HANDLERS.
        status, _, _ = self._request(
            Request(
                self.base + "/api/studio/restart",
                data=b"{}",
                headers={"Content-Type": "application/json", "X-Forwarded-For": "10.0.0.8"},
                method="POST",
            )
        )
        self.assertEqual(status, 403)
        self.assertEqual(spawned, [])

        # Shutdown was scheduled shortly after response; wait cleanly in tearDown.
        status, _, body = self.send_json("/api/studio/restart", {})
        self.assertEqual(status, 202)
        self.assertEqual(body["ok"], True)
        self.assertEqual(body["restarting"], True)
        self.assertEqual(len(spawned), 1)
        self.assertEqual(spawned[0][0], self.repo.resolve())
        self.assertEqual(spawned[0][1], body["port"])
        self.assertTrue(self.server.shutdown_event.wait(timeout=2.0))


class StudioDisconnectExitTests(unittest.TestCase):
    @patch.dict(os.environ, VIBEBATON_DISABLE_MODEL_SYNC="1")
    def test_server_exits_after_last_stream_client_disconnects(self) -> None:
        # A real daily CLI scan can keep this isolated test profile open after the SSE client exits.
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        repo = tmp / "repo"
        repo.mkdir()
        creds = tmp / "home" / "credentials.json"
        creds.parent.mkdir(parents=True)
        static_dir = tmp / "dist"
        static_dir.mkdir()
        (static_dir / "index.html").write_text("<html>ok</html>", encoding="utf-8")

        srv = VibeBatonWebServer(
            repo,
            port=0,
            static_dir=static_dir,
            credentials_path=creds,
            assistant_config_path=tmp / "home" / "assistant.json",
            exit_on_disconnect_sec=0.15,
        )
        exited = threading.Event()

        def _serve() -> None:
            try:
                srv.serve_forever()
            finally:
                exited.set()

        t = threading.Thread(target=_serve, daemon=True)
        t.start()
        try:
            with open_loopback_request(Request(f"{srv.url}/api/runs/stream"), timeout=5) as resp:
                self.assertEqual(resp.status, 200)
                line = resp.readline()
                self.assertTrue(line)
            self.assertTrue(exited.wait(timeout=3.0), "Expected server to exit after SSE client disconnected")
        finally:
            srv.shutdown()
            t.join(timeout=2.0)


class StudioLauncherHelperTests(unittest.TestCase):
    def test_port_probe(self) -> None:
        address = ("127.0.0.1", 7860)
        with patch.object(studio_launcher, "socket") as net, patch.object(sys, "platform", "win32"):
            probe = net.socket.return_value
            sock = probe.__enter__.return_value
            for _ in range(2):
                self.assertFalse(studio_launcher._is_port_listening(7860))
            net.create_connection.assert_not_called()
            self.assertEqual(net.socket.call_count, 2)
            net.socket.assert_called_with(net.AF_INET6, net.SOCK_STREAM)
            self.assertEqual(probe.mock_calls, [
                call.__enter__(),
                call.__enter__().setsockopt(net.SOL_SOCKET, net.SO_EXCLUSIVEADDRUSE, 1),
                call.__enter__().setsockopt(net.IPPROTO_IPV6, net.IPV6_V6ONLY, 0),
                call.__enter__().bind(("::", 7860)),
                call.__exit__(None, None, None),
            ] * 2)

            sock.bind.side_effect = OSError()
            net.create_connection.side_effect = [net.create_connection.return_value, OSError()]
            self.assertTrue(studio_launcher._is_port_listening(7860))
            self.assertFalse(studio_launcher._is_port_listening(7860))
            self.assertEqual(probe.__exit__.call_count, 4)
            self.assertEqual(net.create_connection.call_args_list, [call(address, timeout=0.4)] * 2)

            net.create_connection.side_effect = None
            sock.setsockopt.side_effect = OSError()
            self.assertTrue(studio_launcher._is_port_listening(7860))
            self.assertEqual(probe.__exit__.call_count, 5)
            self.assertEqual(sock.bind.call_count, 4)
            net.socket.reset_mock()
            for host, port in [("localhost", 7860), (address[0], 0), (address[0], 65536)]:
                self.assertTrue(studio_launcher._is_port_listening(port, host))
                net.create_connection.assert_called_with((host, port), timeout=0.4)
            with patch.object(sys, "platform", "linux"):
                self.assertTrue(studio_launcher._is_port_listening(7860))
            del net.SO_EXCLUSIVEADDRUSE
            self.assertTrue(studio_launcher._is_port_listening(7860))
            net.socket.assert_not_called()

    def test_needs_web_build_detects_missing_and_stale_dist(self) -> None:
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.assertTrue(studio_launcher.needs_web_build(root))

        dist_index = root / "web" / "dist" / "index.html"
        dist_index.parent.mkdir(parents=True)
        dist_index.write_text("<html></html>", encoding="utf-8")
        src_file = root / "web" / "src" / "App.tsx"
        src_file.parent.mkdir(parents=True)
        src_file.write_text("export {}", encoding="utf-8")

        now = time.time()
        os.utime(src_file, (now - 10, now - 10))
        os.utime(dist_index, (now, now))
        self.assertFalse(studio_launcher.needs_web_build(root))

        os.utime(src_file, (now + 10, now + 10))
        self.assertTrue(studio_launcher.needs_web_build(root))

    def test_resolve_python_executable_prefers_venv_pythonw_on_windows(self) -> None:
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        scripts = root / ".venv" / "Scripts"
        scripts.mkdir(parents=True)
        py = scripts / "python.exe"
        pyw = scripts / "pythonw.exe"
        py.write_bytes(b"")
        pyw.write_bytes(b"")
        with patch.object(studio_launcher.sys, "platform", "win32"):
            self.assertEqual(studio_launcher.resolve_python_executable(root, windowed=True), pyw)
            self.assertEqual(studio_launcher.resolve_python_executable(root, windowed=False), py)

    def test_splash_server_and_launch_orchestration(self) -> None:
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        repo = root / "repo"
        repo.mkdir()
        creds = root / "home" / "credentials.json"
        creds.parent.mkdir(parents=True)
        dist_index = root / "web" / "dist" / "index.html"
        dist_index.parent.mkdir(parents=True)
        dist_index.write_text("<html></html>", encoding="utf-8")

        splash_urls: list[str] = []
        spawn_calls: list[dict[str, object]] = []
        observed_phases: list[str] = []

        def fake_opener(url: str, *, app_mode: bool = False) -> str:
            splash_urls.append(url)
            with open_loopback_request(Request(url), timeout=3) as resp:
                html = resp.read().decode("utf-8")
                self.assertIn("VibeBaton Studio", html)
                # Following the system: Windows animates, whatever the browser reports.
                self.assertIn('data-motion="full"', html)
            with open_loopback_request(Request(f"{url}status"), timeout=3) as resp:
                observed_phases.append(json.loads(resp.read().decode("utf-8"))["phase"])
            return "browser"

        def fake_spawner(**kwargs: object) -> None:
            spawn_calls.append(kwargs)
            return None  # type: ignore[return-value]

        with (patch.object(studio_launcher.time, "sleep"),
              patch.object(studio_launcher, "runtime_snapshot", return_value={"revision": "test"}),
              patch.object(studio_launcher, "system_animates", return_value=True),
              patch.object(studio_launcher, "_is_port_listening", return_value=False)):
            rc = studio_launcher.launch_studio(
                repo_path=repo,
                port=7899,
                install_root=root,
                credentials_path=creds,
                stop_existing=lambda _p: None,
                server_spawner=fake_spawner,
                health_waiter=lambda _p, **kw: self.assertTrue(kw["expected"]),
                window_opener=fake_opener,
            )

        self.assertEqual(rc, 0)
        self.assertEqual(len(splash_urls), 1)
        self.assertTrue(observed_phases)
        self.assertEqual(len(spawn_calls), 1)
        self.assertFalse(spawn_calls[0]["show_console"])
        self.assertTrue(spawn_calls[0]["exit_on_disconnect"])

    def test_splash_server_renders_motion_preference_and_both_layouts(self) -> None:
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        log_path = tmp / "studio.log"
        for pref in ("system", "full", "reduced"):
            with self.subTest(pref=pref):
                state = studio_launcher._SplashState(log_path, motion_preference=pref)
                srv = studio_launcher._SplashHTTPServer(state)
                t = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
                t.start()
                try:
                    with open_loopback_request(Request(srv.url), timeout=3) as resp:
                        html = resp.read().decode("utf-8")
                    self.assertIn(f'data-motion="{pref}"', html)
                    self.assertIn('class="splash-rich"', html)
                    self.assertIn('class="splash-simple"', html)
                    self.assertIn('html[data-motion="reduced"] .splash-rich { display: none; }', html)
                    self.assertIn("@media (prefers-reduced-motion: reduce)", html)
                    with open_loopback_request(Request(f"{srv.url}status"), timeout=3) as resp:
                        snap = json.loads(resp.read().decode("utf-8"))
                    self.assertEqual(snap["motion_preference"], pref)
                finally:
                    srv.shutdown()
                    srv.server_close()
                    t.join(timeout=2.0)

    def test_spawn_studio_server_binds_all_interfaces_only_when_remote_auth_enabled(self) -> None:
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        repo = root / "repo"
        repo.mkdir()
        creds = root / "home" / "credentials.json"
        creds.parent.mkdir(parents=True)
        log_file = root / "home" / "studio.log"
        scripts = root / ".venv" / "Scripts"
        scripts.mkdir(parents=True)
        (scripts / "pythonw.exe").write_bytes(b"")
        (scripts / "python.exe").write_bytes(b"")

        mgr = web_auth.RemoteAuthManager(web_auth.resolve_remote_auth_path(creds))
        for enabled in (None, False, True):
            if enabled is not None:
                mgr.update_config(enabled=enabled)
            expected = "0.0.0.0" if enabled else "127.0.0.1"
            self.assertEqual(studio_launcher._studio_bind_host(creds), expected)
            with patch.object(studio_launcher.subprocess, "Popen") as popen:
                studio_launcher._spawn_studio_server(
                    install_root=root,
                    repo_path=repo,
                    port=7860,
                    show_console=False,
                    exit_on_disconnect=True,
                    log_file=log_file,
                    credentials_path=creds,
                )
            popen.assert_called_once()
            cmd = popen.call_args.args[0]
            if enabled:
                self.assertEqual(cmd[cmd.index("--host") + 1], expected)
            else:
                self.assertNotIn("--host", cmd)

    def test_wait_for_health_accepts_401_when_remote_auth_enabled(self) -> None:
        url = "http://127.0.0.1:7860/api/health"
        with patch.object(
            studio_launcher,
            "urlopen",
            side_effect=HTTPError(url, 401, "Unauthorized", {studio_launcher.LAUNCH_HEADER: "fresh"}, None),
        ):
            studio_launcher._wait_for_health(7860, process=Mock(**{"poll.return_value": None}),
                                             expected="fresh", timeout_sec=1.0)

    def test_old_instance_wrong_port_and_early_exit_never_open_the_window(self):
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        cred = tmp / "credentials.json"
        for occupied, status, exit_code in [(True, 200, None), (False, 200, 1),
                                            (False, 200, None), (False, 401, None)]:
            child = Mock(returncode=exit_code)
            child.poll.return_value = exit_code
            spawn = Mock(return_value=child)
            with (self.subTest(occupied=occupied, status=status, exit=exit_code),
                  patch.object(studio_launcher, "runtime_snapshot", return_value={}),
                  patch.object(studio_launcher, "needs_web_build", return_value=False),
                  patch.object(studio_launcher, "_is_port_listening", return_value=occupied),
                  patch.object(studio_launcher, "_target_studio_url") as login,
                  patch.object(studio_launcher, "urlopen") as request):
                if status == 401:
                    request.side_effect = HTTPError("http://localhost", status, "", {}, None)
                else:
                    request.return_value.__enter__.return_value = Mock(status=200, headers={})
                code = studio_launcher.launch_studio(repo_path=tmp, credentials_path=cred, no_open=True,
                                                      stop_existing=Mock(), server_spawner=spawn)
                self.assertEqual(code, 1)
                login.assert_not_called()
                self.assertEqual(spawn.called, not occupied)
                self.assertEqual(child.terminate.called, not occupied and exit_code is None)

    def test_checkout_precedes_older_pythonpath_entry(self):
        root = Path.cwd()
        src = str((root / "src").resolve())
        with patch.dict(os.environ, PYTHONPATH=os.pathsep.join(["old", src])):
            self.assertEqual(studio_launcher._build_env(root)["PYTHONPATH"].split(os.pathsep), [src, "old"])

    def test_dead_splash_html_constant_removed(self) -> None:
        self.assertFalse(hasattr(studio_launcher, "_SPLASH_HTML"))

    def test_is_pid_alive_sets_win64_ctypes_signatures_and_treats_access_denied_as_alive(self) -> None:
        import ctypes
        from ctypes import wintypes

        class _FakeFn:
            def __init__(self, impl) -> None:
                self._impl = impl
                self.argtypes = None
                self.restype = None
                self.calls: list[tuple[object, ...]] = []

            def __call__(self, *args: object) -> object:
                self.calls.append(args)
                return self._impl(*args)

        handle_val = 0x1_0000_0123
        open_result = [handle_val]
        exit_code_val = [259]
        last_err = [0]

        def fake_open(_access: int, _inherit: bool, _pid: int) -> int:
            return open_result[0]

        def fake_get_exit(_handle: int, code_ptr: object) -> int:
            # ctypes.byref(wintypes.DWORD()) wraps the DWORD in _obj
            code_ptr._obj.value = exit_code_val[0]
            return 1

        def fake_close(_handle: int) -> int:
            return 1

        fake_kernel32 = Mock()
        fake_kernel32.OpenProcess = _FakeFn(fake_open)
        fake_kernel32.GetExitCodeProcess = _FakeFn(fake_get_exit)
        fake_kernel32.CloseHandle = _FakeFn(fake_close)

        with (
            patch.object(studio_launcher.sys, "platform", "win32"),
            patch.object(ctypes, "WinDLL", return_value=fake_kernel32, create=True),
            patch.object(ctypes, "get_last_error", side_effect=lambda: last_err[0], create=True),
        ):
            self.assertTrue(studio_launcher._is_pid_alive(4242))
            self.assertEqual(fake_kernel32.OpenProcess.argtypes, [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD])
            self.assertEqual(fake_kernel32.OpenProcess.restype, wintypes.HANDLE)
            self.assertEqual(
                fake_kernel32.GetExitCodeProcess.argtypes,
                [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)],
            )
            self.assertEqual(fake_kernel32.GetExitCodeProcess.restype, wintypes.BOOL)
            self.assertEqual(fake_kernel32.CloseHandle.argtypes, [wintypes.HANDLE])
            self.assertEqual(fake_kernel32.CloseHandle.restype, wintypes.BOOL)
            self.assertEqual(fake_kernel32.CloseHandle.calls[-1], (handle_val,))

            # ERROR_ACCESS_DENIED (5) means the process exists even though we cannot open it.
            open_result[0] = 0
            last_err[0] = 5
            self.assertTrue(studio_launcher._is_pid_alive(4242))

            # Other errors (e.g. ERROR_INVALID_PARAMETER = 87) mean the process does not exist.
            last_err[0] = 87
            self.assertFalse(studio_launcher._is_pid_alive(4242))

    def test_win32_spawn_helpers_omit_detached_process_with_create_no_window(self) -> None:
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        repo = root / "repo"
        repo.mkdir()
        creds = root / "home" / "credentials.json"
        creds.parent.mkdir(parents=True)
        log_file = root / "home" / "studio.log"

        fake_no_window = 0x08000000
        fake_new_group = 0x00000200
        fake_detached = 0x00000008
        captured_flags: list[int] = []

        def fake_popen(_cmd: list[str], **kwargs: object) -> Mock:
            captured_flags.append(int(kwargs.get("creationflags", 0)))
            return Mock()

        with (
            patch.object(studio_launcher.sys, "platform", "win32"),
            patch.object(studio_launcher.subprocess, "CREATE_NO_WINDOW", fake_no_window, create=True),
            patch.object(studio_launcher.subprocess, "CREATE_NEW_PROCESS_GROUP", fake_new_group, create=True),
            patch.object(studio_launcher.subprocess, "DETACHED_PROCESS", fake_detached, create=True),
            patch.object(studio_launcher.subprocess, "Popen", side_effect=fake_popen),
        ):
            studio_launcher._spawn_studio_server(
                install_root=root,
                repo_path=repo,
                port=7860,
                show_console=False,
                exit_on_disconnect=True,
                log_file=log_file,
                credentials_path=creds,
            )
            studio_launcher.spawn_restart_launcher(
                repo_path=repo,
                port=7860,
                wait_pid=99999,
                credentials_path=creds,
                install_root=root,
            )

        self.assertEqual(len(captured_flags), 2)
        for flags in captured_flags:
            self.assertTrue(flags & fake_no_window)
            self.assertTrue(flags & fake_new_group)
            self.assertFalse(flags & fake_detached)

    def test_urlopen_uses_no_redirect_handler(self) -> None:
        handler = studio_launcher._NoRedirectHandler()
        self.assertIsNone(handler.redirect_request(None, None, 302, "Found", {}, "http://127.0.0.1:9999/other"))
        opener = studio_launcher.urlopen.__self__
        self.assertTrue(any(isinstance(h, studio_launcher._NoRedirectHandler) for h in opener.handlers))

    def test_run_web_build_no_cwd_fallback_uses_cwd_devnull_and_timeouts(self) -> None:
        import subprocess

        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        web_dir = root / "web"
        web_dir.mkdir()
        log_file = root / "build.log"

        # Missing npm from _which_without_curdir must fail even if shutil.which would find it in CWD.
        with (
            patch.object(studio_launcher, "_which_without_curdir", return_value=None),
            self.assertRaisesRegex(RuntimeError, "npm is unavailable"),
        ):
            studio_launcher._run_web_build(root, show_console=False, log_file=log_file)

        # Normal run passes cwd=str(web_dir), stdin=DEVNULL, and explicit timeouts (600 / 300), no --prefix.
        done = Mock(stdout="ok\n", returncode=0)
        with (
            patch.object(studio_launcher, "_which_without_curdir", return_value=r"C:\node\npm.cmd"),
            patch.object(studio_launcher.subprocess, "run", return_value=done) as run_mock,
        ):
            studio_launcher._run_web_build(root, show_console=False, log_file=log_file)

        self.assertEqual(len(run_mock.call_args_list), 2)
        ci_call, build_call = run_mock.call_args_list
        self.assertEqual(ci_call.args[0], [r"C:\node\npm.cmd", "ci"])
        self.assertEqual(ci_call.kwargs["cwd"], str(web_dir))
        self.assertEqual(ci_call.kwargs["stdin"], subprocess.DEVNULL)
        self.assertEqual(ci_call.kwargs["timeout"], 600)
        self.assertEqual(build_call.args[0], [r"C:\node\npm.cmd", "run", "build"])
        self.assertEqual(build_call.kwargs["cwd"], str(web_dir))
        self.assertEqual(build_call.kwargs["stdin"], subprocess.DEVNULL)
        self.assertEqual(build_call.kwargs["timeout"], 300)

        for step, timeout in (("ci", 600), ("build", 300)):
            if step == "build":
                (web_dir / "node_modules").mkdir()
            partial = f"{step} partial"
            error = subprocess.TimeoutExpired(["npm", step], timeout, output=partial.encode())
            with (
                patch.object(studio_launcher, "web_packages_match", return_value=True),
                patch.object(studio_launcher, "_which_without_curdir", return_value="npm"),
                patch.object(studio_launcher.subprocess, "run", side_effect=error),
                self.assertRaisesRegex(RuntimeError, f"timed out after {timeout}s"),
            ):
                studio_launcher._run_web_build(root, show_console=False, log_file=log_file)
            self.assertIn(partial, log_file.read_text(encoding="utf-8"))

    def test_stop_existing_studio_on_port_resolves_system32_powershell(self) -> None:
        fake_sysroot = Path(self.enterContext(tempfile.TemporaryDirectory()))
        ps_exe = fake_sysroot / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
        ps_exe.parent.mkdir(parents=True)
        ps_exe.write_bytes(b"")

        for executable in (str(ps_exe), "powershell"):
            if executable == "powershell":
                ps_exe.unlink()
            with (
                patch.object(studio_launcher.sys, "platform", "win32"),
                patch.dict(os.environ, {"SystemRoot": str(fake_sysroot)}),
                patch.object(studio_launcher, "_is_port_listening", side_effect=[True, False]),
                patch.object(studio_launcher.subprocess, "run") as run_mock,
            ):
                studio_launcher._stop_existing_studio_on_port(7860, timeout_sec=0.1)
            self.assertEqual(run_mock.call_args.args[0][0], executable)

    def test_launch_studio_terminates_and_kills_on_base_exception(self) -> None:
        import subprocess

        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        cred = tmp / "credentials.json"
        child = Mock()
        child.poll.return_value = None
        child.wait.side_effect = [subprocess.TimeoutExpired(["python"], 5), 0]

        with (
            patch.object(studio_launcher, "runtime_snapshot", return_value={}),
            patch.object(studio_launcher, "needs_web_build", return_value=False),
            patch.object(studio_launcher, "_is_port_listening", return_value=False),
            self.assertRaises(KeyboardInterrupt),
        ):
            studio_launcher.launch_studio(
                repo_path=tmp,
                credentials_path=cred,
                no_open=True,
                stop_existing=Mock(),
                server_spawner=Mock(return_value=child),
                health_waiter=Mock(side_effect=KeyboardInterrupt()),
            )
        child.terminate.assert_called_once_with()
        child.kill.assert_called_once_with()
        self.assertEqual(child.wait.call_args_list[0].kwargs, {"timeout": 5})
        self.assertEqual(child.wait.call_args_list[1].kwargs, {"timeout": 2})


if __name__ == "__main__":
    unittest.main()
