"""CLI error boundary tests for `baton resolve`, `baton status`, and `baton open`."""

from __future__ import annotations

import io
import json
import tempfile
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from vibebaton import cli, desktop_app, mcp_server, web_auth, web_server
from vibebaton.db import ActiveRunError, StateStore
from vibebaton.schemas import RunStatus


class TestCliErrorBoundaries(unittest.TestCase):
    def setUp(self) -> None:
        self.repo = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.rfc = self.repo / "00_RFC.md"
        self.rfc.write_text("# RFC\n", encoding="utf-8")
        self.store = StateStore(self.repo / ".baton" / "state.sqlite")

    def _run_cli(self, *argv: str) -> tuple[int, str, str]:
        out = io.StringIO()
        err = io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = cli.main([*argv])
        return code, out.getvalue(), err.getvalue()

    def _create_run(self, status: RunStatus) -> str:
        run_id = self.store.create_run(self.repo, self.rfc)
        self.store.update_run_status(run_id, status)
        return run_id

    def test_resolve_resume_on_archived_paused_run_returns_error_exit_1(self) -> None:
        run_id = self._create_run(RunStatus.PAUSED)
        self.store.archive_run(run_id, reason="Archived before resume")

        code, out, err = self._run_cli(
            "resolve", "--repo", str(self.repo), "--run-id", run_id, "--decision", "approve", "--resume",
        )
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertIn("[error]", err)
        self.assertIn("ARCHIVED", err)

    def test_resolve_resume_on_paused_run_with_active_executor_returns_error_exit_1(self) -> None:
        run_id = self._create_run(RunStatus.PAUSED)
        token = self.store.claim_run_execution(run_id)
        self.addCleanup(self.store.release_run_execution, run_id, token)

        with patch.object(mcp_server, "_EXECUTOR_EXIT_WAIT_SEC", 0.05):
            code, out, err = self._run_cli(
                "resolve", "--repo", str(self.repo), "--run-id", run_id, "--decision", "approve", "--resume",
            )
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertIn("[error]", err)

    def test_resolve_record_human_decision_on_archived_run_returns_error_exit_1(self) -> None:
        run_id = self._create_run(RunStatus.WAITING_HUMAN)
        self.store.archive_run(run_id, reason="Archived before decision")

        code, out, err = self._run_cli(
            "resolve", "--repo", str(self.repo), "--run-id", run_id, "--decision", "approve",
        )
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertIn("[error]", err)
        self.assertIn("ARCHIVED", err)

    def test_resolve_record_human_decision_on_active_run_error_returns_error_exit_1(self) -> None:
        run_id = self._create_run(RunStatus.WAITING_HUMAN)

        with patch.object(StateStore, "record_human_decision", side_effect=ActiveRunError("Run is locked")):
            code, out, err = self._run_cli(
                "resolve", "--repo", str(self.repo), "--run-id", run_id, "--decision", "reject",
            )
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertIn("[error]", err)
        self.assertIn("Run is locked", err)

    def test_resolve_waiting_human_approve_with_active_executor_returns_error_exit_1(self) -> None:
        run_id = self._create_run(RunStatus.WAITING_HUMAN)
        token = self.store.claim_run_execution(run_id)
        self.addCleanup(self.store.release_run_execution, run_id, token)

        with patch.object(mcp_server, "_EXECUTOR_EXIT_WAIT_SEC", 0.05):
            code, out, err = self._run_cli(
                "resolve", "--repo", str(self.repo), "--run-id", run_id, "--decision", "approve",
            )
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertIn("[error]", err)

    def test_resolve_record_human_decision_plain_value_error_returns_error_exit_1(self) -> None:
        code, out, err = self._run_cli(
            "resolve", "--repo", str(self.repo), "--run-id", "run-does-not-exist", "--decision", "approve",
        )
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertIn("[error]", err)

        run_id = self._create_run(RunStatus.WAITING_HUMAN)
        with patch.object(StateStore, "record_human_decision", side_effect=ValueError("invalid decision state")):
            code, out, err = self._run_cli(
                "resolve", "--repo", str(self.repo), "--run-id", run_id, "--decision", "reject",
            )
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertIn("[error] invalid decision state", err)

    def test_status_missing_explicit_run_id_returns_error_exit_1(self) -> None:
        for extra in ((), ("--json",)):
            with self.subTest(extra=extra):
                code, out, err = self._run_cli(
                    "status", "--repo", str(self.repo), "--run-id", "run-does-not-exist", *extra,
                )
                self.assertEqual(code, 1)
                self.assertEqual(out, "")
                self.assertIn("[error] Run not found: run-does-not-exist", err)

    def test_status_without_runs_keeps_text_and_outputs_valid_json(self) -> None:
        code, out, err = self._run_cli("status", "--repo", str(self.repo))
        self.assertEqual(code, 0)
        self.assertEqual(out.strip(), "No runs recorded yet.")
        self.assertEqual(err, "")

        code_json, out_json, err_json = self._run_cli("status", "--repo", str(self.repo), "--json")
        self.assertEqual(code_json, 0)
        self.assertEqual(err_json, "")
        payload = json.loads(out_json)
        self.assertIsNone(payload["run"])
        self.assertEqual(payload["milestones"], [])
        self.assertEqual(payload["tasks"], [])
        self.assertIsInstance(payload["quotas"], list)

    def _start_dummy_http_server(
        self, status: int, content_type: str, body: bytes, *, headers: dict[str, str] | None = None,
    ) -> tuple[ThreadingHTTPServer, int]:
        extra_headers = headers or {}

        class _Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                for key, value in extra_headers.items():
                    self.send_header(key, value)
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format: str, *args: object) -> None:
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server, server.server_address[1]

    def test_open_rejects_non_studio_http_server_without_issuing_desktop_code(self) -> None:
        cred_dir = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        cred_path = cred_dir / "credentials.json"
        login_path = cred_dir / "desktop_login.json"
        web_auth.RemoteAuthManager(web_auth.resolve_remote_auth_path(cred_path)).update_config(enabled=True)

        cases = (
            ("200_html", 200, "text/html; charset=utf-8", b"<html><body>third-party app</body></html>", None),
            ("404_plain", 404, "text/plain; charset=utf-8", b"Not Found", None),
            ("200_other_json", 200, "application/json", b'{"status":"ok","service":"other"}', None),
            ("302_redirect", 302, "text/plain; charset=utf-8", b"", {"Location": "http://127.0.0.1:7860/api/health"}),
        )
        for label, status, ctype, body, extra_headers in cases:
            with self.subTest(case=label):
                _, dummy_port = self._start_dummy_http_server(status, ctype, body, headers=extra_headers)
                with (
                    patch.object(cli, "default_credentials_path", return_value=cred_path),
                    patch.object(desktop_app, "launch_studio_window") as launch,
                ):
                    code, out, err = self._run_cli("open", "--port", str(dummy_port))
                self.assertEqual(code, 1)
                self.assertEqual(out, "")
                self.assertIn(str(dummy_port), err)
                launch.assert_not_called()
                self.assertFalse(login_path.exists())

    def test_open_rejects_out_of_range_ports_without_overflow_error(self) -> None:
        cred_dir = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        cred_path = cred_dir / "credentials.json"
        login_path = cred_dir / "desktop_login.json"
        for bad_port in ("70000", "0", "-1"):
            with (
                self.subTest(port=bad_port),
                patch.object(cli, "default_credentials_path", return_value=cred_path),
                patch.object(desktop_app, "launch_studio_window") as launch,
            ):
                code, out, err = self._run_cli("open", "--port", bad_port)
            self.assertEqual(code, 1)
            self.assertEqual(out, "")
            self.assertIn("[error]", err)
            launch.assert_not_called()
            self.assertFalse(login_path.exists())

    def test_open_real_studio_server_with_remote_auth_disabled_and_enabled(self) -> None:
        for remote_enabled in (False, True):
            with self.subTest(remote_auth_enabled=remote_enabled):
                cred_dir = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
                cred_path = cred_dir / "credentials.json"
                login_path = cred_dir / "desktop_login.json"
                if remote_enabled:
                    web_auth.RemoteAuthManager(web_auth.resolve_remote_auth_path(cred_path)).update_config(enabled=True)

                server = web_server.VibeBatonWebServer(
                    self.repo, host="127.0.0.1", port=0, credentials_path=cred_path,
                )
                thread = threading.Thread(target=server.serve_forever, daemon=True)
                thread.start()
                self.addCleanup(server.shutdown)
                port = server.server.server_address[1]

                with (
                    patch.object(cli, "default_credentials_path", return_value=cred_path),
                    patch.object(desktop_app, "launch_studio_window", return_value="browser") as launch,
                ):
                    code, out, err = self._run_cli("open", "--port", str(port))
                self.assertEqual(code, 0, msg=err)
                self.assertEqual(out, "")
                self.assertNotIn("Error:", err)
                self.assertNotIn("[error]", err)
                launch.assert_called_once()
                opened_url = launch.call_args.args[0]
                if remote_enabled:
                    prefix = f"http://127.0.0.1:{port}/?desktop="
                    self.assertTrue(opened_url.startswith(prefix), msg=opened_url)
                    desktop_code = opened_url.removeprefix(prefix)
                    saved = json.loads(login_path.read_text(encoding="utf-8"))
                    self.assertEqual(saved["code_sha256"], web_auth.hash_session_token(desktop_code))
                else:
                    self.assertEqual(opened_url, f"http://127.0.0.1:{port}/")
                    self.assertFalse(login_path.exists())


if __name__ == "__main__":
    unittest.main()
