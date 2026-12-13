"""Desktop login codes for baton ui and baton open, without starting a browser."""

from __future__ import annotations

import io
import json
import socket
import tempfile
import time
import unittest
import webbrowser
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from vibebaton import cli, desktop_app, web_auth, web_server


class TestBatonOpen(unittest.TestCase):
    def setUp(self) -> None:
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.credentials = root / "credentials.json"
        self.login = root / "desktop_login.json"
        self.server = SimpleNamespace(
            url="http://127.0.0.1:7860",
            credentials_path=self.credentials,
            remote_auth=SimpleNamespace(is_enabled=Mock(return_value=True)),
        )
        self.enterContext(patch.object(cli, "default_credentials_path", return_value=self.credentials))
        # baton open first checks that a Studio is listening; never depend on this machine's ports.
        self.probe = cli._studio_listening
        self.listening = self.enterContext(patch.object(cli, "_studio_listening", return_value=True))
        self.started = time.time()

    def assert_desktop_url(self, url: str, base: str) -> None:
        prefix = f"{base}/?desktop="
        self.assertTrue(url.startswith(prefix))
        code = url.removeprefix(prefix)
        self.assertRegex(code, r"^[A-Za-z0-9_-]+$")
        saved = json.loads(self.login.read_text(encoding="utf-8"))
        self.assertEqual(set(saved), {"code_sha256", "expires_at"})
        self.assertEqual(saved["code_sha256"], web_auth.hash_session_token(code))
        self.assertGreaterEqual(saved["expires_at"], self.started + web_auth.DESKTOP_CODE_TTL_SEC)
        self.assertLessEqual(saved["expires_at"], time.time() + web_auth.DESKTOP_CODE_TTL_SEC)

    def test_disabled_preserves_url_without_issuing_code(self) -> None:
        self.server.remote_auth.is_enabled.return_value = False
        self.server.url += "/"
        self.assertEqual(cli._studio_window_url(self.server), self.server.url)
        self.assertFalse(self.login.exists())

    def test_enabled_issues_code_with_or_without_trailing_slash(self) -> None:
        base = "http://[::1]:7999"
        for url in (base, base + "/"):
            with self.subTest(url=url):
                self.server.url = url
                self.assert_desktop_url(cli._studio_window_url(self.server), base)

    def test_no_open_hint_only_when_enabled(self) -> None:
        hint = "[info] Remote access is enabled; run 'baton open' on this computer to open Studio.\n"
        for enabled in (False, True):
            self.server.remote_auth.is_enabled.return_value = enabled
            with self.subTest(enabled=enabled), redirect_stdout(io.StringIO()) as output:
                cli._print_no_open_hint(self.server)
                self.assertEqual(output.getvalue(), hint if enabled else "")
                self.assertFalse(self.login.exists())

    def test_ui_no_open_skips_launch_and_code_for_wrapped_server(self) -> None:
        wrapper = Mock(url=self.server.url, server=self.server)
        with (
            patch.object(web_server, "VibeBatonWebServer", return_value=wrapper),
            patch.object(desktop_app, "launch_studio_window") as launch,
            redirect_stdout(io.StringIO()) as output,
        ):
            self.assertEqual(cli.main(["ui", "--no-open"]), 0)
        launch.assert_not_called()
        self.assertIn("baton open", output.getvalue())
        self.assertFalse(self.login.exists())

    def test_lan_binding_never_issues_code_and_explains_loopback_when_enabled(self) -> None:
        host = "192.168.1.25"
        wrapper = Mock(url=f"http://{host}:7860", server=self.server)
        for enabled in (True, False):
            self.server.remote_auth.is_enabled.return_value = enabled
            for flags in ([], ["--no-open"]):
                with (
                    self.subTest(enabled=enabled, flags=flags),
                    patch.object(web_server, "VibeBatonWebServer", return_value=wrapper),
                    patch.object(web_auth, "issue_desktop_code", return_value="unused") as issue,
                    patch.object(desktop_app, "launch_studio_window") as launch,
                    redirect_stdout(io.StringIO()) as output,
                    redirect_stderr(io.StringIO()) as errors,
                ):
                    self.assertEqual(cli.main(["ui", "--host", host, *flags]), 0)
                    issue.assert_not_called()
                    if flags:
                        launch.assert_not_called()
                    else:
                        self.assertEqual(launch.call_args.args[0], wrapper.url)
                    self.assertNotIn("baton open", output.getvalue() + errors.getvalue())
                    if enabled:
                        self.assertIn("--host 127.0.0.1", errors.getvalue())
                    else:
                        self.assertEqual(errors.getvalue(), "")

    def test_wildcard_binding_issues_code_for_loopback_url(self) -> None:
        # Exercise the real URL mapping without exposing a listening socket.
        self.server.server_address = ("0.0.0.0", 7999)
        self.server.repo_path = self.credentials.parent
        with (
            patch.object(web_server, "create_server", return_value=self.server),
            patch.object(web_server, "is_git_repository", return_value=False),
            patch.object(web_auth, "RemoteAuthManager", return_value=self.server.remote_auth),
            redirect_stderr(io.StringIO()),
        ):
            wrapper = web_server.VibeBatonWebServer(self.server.repo_path, host="0.0.0.0", port=7999)
        self.assert_desktop_url(cli._studio_window_url(wrapper), "http://127.0.0.1:7999")

    def test_no_open_hint_uses_custom_port(self) -> None:
        self.server.url = "http://localhost:7999"
        with redirect_stdout(io.StringIO()) as output:
            cli._print_no_open_hint(self.server)
        self.assertIn("'baton open --port 7999'", output.getvalue())
        self.assertFalse(self.login.exists())

    def test_ui_no_open_hint_uses_os_assigned_port(self) -> None:
        with (
            patch.object(web_server.credentials, "default_credentials_path", return_value=self.credentials),
            patch.object(web_auth, "detect_candidate_urls", return_value=[]),
            patch.object(web_server.VibeBatonWebServer, "serve_forever", autospec=True) as serve,
            patch.object(desktop_app, "launch_studio_window") as launch,
            redirect_stdout(io.StringIO()) as output,
        ):
            auth = web_auth.RemoteAuthManager(web_auth.resolve_remote_auth_path(self.credentials))
            auth.update_config(enabled=True)
            self.assertEqual(cli.main(["ui", "--repo", str(self.credentials.parent), "--no-open", "--port", "0"]), 0)
        port = serve.call_args.args[0].server.server_address[1]
        self.assertGreater(port, 0)
        self.assertIn(f"'baton open --port {port}'", output.getvalue())
        launch.assert_not_called()
        self.assertFalse(self.login.exists())

    def test_ui_opens_desktop_url_without_printing_code(self) -> None:
        wrapper = Mock(url=self.server.url, server=self.server)
        with (
            patch.object(web_server, "VibeBatonWebServer", return_value=wrapper),
            patch.object(desktop_app, "launch_studio_window") as launch,
            redirect_stdout(io.StringIO()) as output,
        ):
            self.assertEqual(cli.main(["ui"]), 0)
        launch.assert_called_once()
        self.assert_desktop_url(launch.call_args.args[0], self.server.url)
        self.assertEqual(output.getvalue(), f"Listening on {self.server.url}\n")

    def test_open_injected_launcher_uses_default_port_and_app_flag(self) -> None:
        for flags in ([], ["--app"]):
            with self.subTest(flags=flags):
                args = cli.build_parser().parse_args(["open", *flags])
                launch = Mock()
                self.assertEqual(cli.cmd_open(args, launch=launch), 0)
                launch.assert_called_once()
                self.assert_desktop_url(launch.call_args.args[0], "http://127.0.0.1:7860")
                self.assertEqual(launch.call_args.kwargs, {"app_mode": bool(flags), "open_browser": webbrowser.open})

    def test_open_without_a_running_studio_issues_no_code(self) -> None:
        self.listening.return_value = False
        for flags, start in (([], "baton ui"), (["--port", "7999"], "baton ui --port 7999")):
            port = flags[-1] if flags else "7860"
            with (
                self.subTest(flags=flags),
                patch.object(desktop_app, "launch_studio_window") as launch,
                redirect_stdout(io.StringIO()) as output,
                redirect_stderr(io.StringIO()) as errors,
            ):
                self.assertEqual(cli.main(["open", *flags]), 1)
                launch.assert_not_called()
                self.listening.assert_called_with(int(port))
                self.assertEqual(output.getvalue(), "")
                self.assertEqual(
                    errors.getvalue(),
                    f"Error: no VibeBaton Studio is listening on port {port}. Start it with: {start}\n",
                )
                self.assertFalse(self.login.exists())

    def test_open_reports_an_unwritable_credentials_directory(self) -> None:
        denied = PermissionError(13, "Access is denied", str(self.login))
        with (
            patch.object(web_auth, "issue_desktop_code", side_effect=denied),
            patch.object(desktop_app, "launch_studio_window") as launch,
            redirect_stdout(io.StringIO()) as output,
            redirect_stderr(io.StringIO()) as errors,
        ):
            self.assertEqual(cli.main(["open"]), 2)
        launch.assert_not_called()
        self.assertEqual(output.getvalue(), "")
        self.assertEqual(errors.getvalue(), f"Error: could not write the desktop sign-in code: {denied}\n")

    def test_open_app_fallback_prints_the_ui_notice_without_the_code(self) -> None:
        for mode in ("browser_fallback", "app"):
            with (
                self.subTest(mode=mode),
                patch.object(desktop_app, "launch_studio_window", return_value=mode) as launch,
                redirect_stdout(io.StringIO()) as output,
                redirect_stderr(io.StringIO()) as errors,
            ):
                self.assertEqual(cli.main(["open", "--app"]), 0)
                code = launch.call_args.args[0].rsplit("=", 1)[1]
                expected = f"{cli._APP_FALLBACK_NOTICE}\n" if mode == "browser_fallback" else ""
                self.assertEqual(output.getvalue(), expected)
                self.assertNotIn(code, output.getvalue() + errors.getvalue())
        # baton ui prints the very same notice.
        wrapper = Mock(url=self.server.url, server=self.server)
        with (
            patch.object(web_server, "VibeBatonWebServer", return_value=wrapper),
            patch.object(desktop_app, "launch_studio_window", return_value="browser_fallback"),
            redirect_stdout(io.StringIO()) as output,
        ):
            self.assertEqual(cli.main(["ui", "--app"]), 0)
        self.assertIn(f"{cli._APP_FALLBACK_NOTICE}\n", output.getvalue())

    def test_studio_probe_is_a_short_loopback_connect(self) -> None:
        with socket.create_server(("127.0.0.1", 0)) as listener:
            port = listener.getsockname()[1]
            with patch.object(socket, "create_connection", wraps=socket.create_connection) as connect:
                self.assertTrue(self.probe(port))
            address, = connect.call_args.args
            self.assertEqual(address, ("127.0.0.1", port))
            self.assertLessEqual(connect.call_args.kwargs["timeout"], 1)
        self.assertFalse(self.probe(port))

    def test_main_open_uses_requested_port(self) -> None:
        with patch.object(desktop_app, "launch_studio_window") as launch:
            self.assertEqual(cli.main(["open", "--port", "7999"]), 0)
        launch.assert_called_once()
        self.assert_desktop_url(launch.call_args.args[0], "http://127.0.0.1:7999")


if __name__ == "__main__":
    unittest.main()
