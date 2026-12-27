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
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join, timeout=5)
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
                thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
                thread.start()
                self.addCleanup(thread.join, timeout=5)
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

    def test_parse_studio_health_deeply_nested_json_returns_false(self) -> None:
        deep = ("[" * 12000 + "]" * 12000).encode("utf-8")
        self.assertIs(cli._parse_studio_health(200, deep), False)

    # --- Item 1: cmd_resolve unhandled ValueError ---

    def test_resolve_nonexistent_run_returns_error_exit_1(self) -> None:
        code, out, err = self._run_cli(
            "resolve", "--repo", str(self.repo), "--run-id", "nonexistent-run", "--decision", "approve",
        )
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertIn("[error]", err)

    def test_resolve_ready_for_final_gate_run_returns_error_exit_1(self) -> None:
        run_id = self.store.create_run(self.repo, self.rfc)
        with self.store._connect() as conn:
            conn.execute(
                "UPDATE runs SET status = ? WHERE id = ?",
                (RunStatus.READY_FOR_FINAL_GATE.value, run_id),
            )
        code, out, err = self._run_cli(
            "resolve", "--repo", str(self.repo), "--run-id", run_id, "--decision", "approve",
        )
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertIn("[error]", err)

    def test_resolve_resume_run_plain_value_error_returns_error_exit_1(self) -> None:
        run_id = self._create_run(RunStatus.PAUSED)
        with patch.object(StateStore, "resume_run", side_effect=ValueError("cannot resume now")):
            code, out, err = self._run_cli(
                "resolve", "--repo", str(self.repo), "--run-id", run_id, "--decision", "approve", "--resume",
            )
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertIn("[error] cannot resume now", err)

    # --- Item 2: config/store loading error boundaries across 6 subcommands + cmd_run KeyError ---

    def _six_subcommands(self, repo: Path, config_path: Path | None = None) -> list[tuple[str, list[str]]]:
        cfg_args = ["--config", str(config_path)] if config_path is not None else []
        return [
            ("doctor", ["doctor", "--repo", str(repo), *cfg_args]),
            ("status", ["status", "--repo", str(repo), *cfg_args]),
            ("resolve", ["resolve", "--repo", str(repo), *cfg_args, "--run-id", "r1", "--decision", "approve"]),
            ("report", ["report", "--repo", str(repo), *cfg_args]),
            ("export-case", ["export-case", "--repo", str(repo), *cfg_args, "--run-id", "run-1234"]),
            ("daemon", ["daemon", "--repo", str(repo), *cfg_args, "--run-id", "r1"]),
        ]

    def test_six_subcommands_missing_config_malformed_toml_missing_role_key_and_corrupt_db(self) -> None:
        missing_cfg = self.repo / "does-not-exist.toml"
        bad_toml = self.repo / "bad.toml"
        bad_toml.write_text("[roles.broken\nnot valid toml = = =", encoding="utf-8")
        missing_key_cfg = self.repo / "missing_key.toml"
        missing_key_cfg.write_text("[roles.broken]\n# missing provider and model\n", encoding="utf-8")

        for label, cfg_path in (
            ("missing_config", missing_cfg),
            ("malformed_toml", bad_toml),
            ("missing_role_key", missing_key_cfg),
        ):
            for name, argv in self._six_subcommands(self.repo, cfg_path):
                with self.subTest(case=label, cmd=name):
                    code, out, err = self._run_cli(*argv)
                    self.assertEqual(code, 1)
                    self.assertEqual(out, "")
                    self.assertIn("[error]", err)

        # Corrupted SQLite DB in a fresh repo
        corrupt_repo = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        db_file = corrupt_repo / ".baton" / "state.sqlite"
        db_file.parent.mkdir(parents=True, exist_ok=True)
        db_file.write_bytes(b"not a valid sqlite database file")
        for name, argv in self._six_subcommands(corrupt_repo):
            with self.subTest(case="corrupt_db", cmd=name):
                code, out, err = self._run_cli(*argv)
                self.assertEqual(code, 1)
                self.assertEqual(out, "")
                self.assertIn("[error]", err)

    def test_cmd_run_missing_role_key_returns_error_exit_1(self) -> None:
        missing_key_cfg = self.repo / "missing_key.toml"
        missing_key_cfg.write_text("[roles.broken]\n# missing provider and model\n", encoding="utf-8")
        code, out, err = self._run_cli(
            "run", "--repo", str(self.repo), "--config", str(missing_key_cfg), "--rfc", str(self.rfc),
        )
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertTrue(err.strip())

    # --- Item 3: cmd_doctor --role <unknown> ---

    def test_doctor_unknown_role_returns_error_exit_1(self) -> None:
        code, _out, err = self._run_cli("doctor", "--repo", str(self.repo), "--role", "nonexistent_role")
        self.assertEqual(code, 1)
        self.assertIn("[error] Unknown role 'nonexistent_role'", err)

    # --- Item 4: run_notify_test explicit missing --config and malformed TOML ---

    def test_notify_test_missing_explicit_config_and_malformed_config_return_exit_1(self) -> None:
        missing_cfg = self.repo / "missing-notify.toml"
        bad_toml = self.repo / "bad-notify.toml"
        bad_toml.write_text("[notifications\nbroken = =", encoding="utf-8")
        missing_key_cfg = self.repo / "missing-key-notify.toml"
        missing_key_cfg.write_text("[roles.broken]\n", encoding="utf-8")

        for label, cfg_path in (
            ("missing_explicit", missing_cfg),
            ("malformed_toml", bad_toml),
            ("missing_role_key", missing_key_cfg),
        ):
            with self.subTest(case=label):
                code, out, err = self._run_cli(
                    "notify-test", "--repo", str(self.repo), "--config", str(cfg_path),
                )
                self.assertEqual(code, 1)
                self.assertEqual(out, "")
                self.assertIn("[error]", err)

    # --- Item 5: cmd_ui port validation and VibeBatonWebServer error boundary ---

    def test_ui_rejects_out_of_range_ports_and_handles_server_errors(self) -> None:
        for bad_port in ("-1", "70000"):
            with (
                self.subTest(port=bad_port),
                patch.object(web_server, "VibeBatonWebServer") as server_cls,
            ):
                code, out, err = self._run_cli("ui", "--repo", str(self.repo), "--port", bad_port, "--no-open")
                self.assertEqual(code, 1)
                self.assertEqual(out, "")
                self.assertIn("[error]", err)
                server_cls.assert_not_called()

        for exc in (OSError("address in use"), ValueError("bad host"), OverflowError("port overflow")):
            with (
                self.subTest(exc=type(exc).__name__),
                patch.object(web_server, "VibeBatonWebServer", side_effect=exc),
            ):
                code, out, err = self._run_cli("ui", "--repo", str(self.repo), "--port", "0", "--no-open")
                self.assertEqual(code, 1)
                self.assertEqual(out, "")
                self.assertIn(f"[error] {exc}", err)

    # --- Item 6: OSError on output/target paths ---

    def test_init_report_export_case_sandbox_oserror_returns_exit_1(self) -> None:
        blocker_file = self.repo / "not_a_dir"
        blocker_file.write_text("file", encoding="utf-8")

        code, out, err = self._run_cli("init", "--repo", str(blocker_file))
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertIn("[error]", err)

        run_id = self._create_run(RunStatus.COMPLETED)
        out_dir = self.repo / "existing_dir"
        out_dir.mkdir()

        code, out, err = self._run_cli("report", "--repo", str(self.repo), "--run-id", run_id, "--out", str(out_dir))
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertIn("[error]", err)

        code, _out, err = self._run_cli(
            "export-case", "--repo", str(self.repo), "--run-id", run_id, "--out", str(out_dir),
        )
        self.assertEqual(code, 1)
        self.assertIn("[error]", err)

        with patch("vibebaton.sandbox.init_sandbox_files", side_effect=OSError("disk full")):
            code, out, err = self._run_cli("sandbox", "init", "--repo", str(self.repo))
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertIn("[error] disk full", err)

    # --- Item 7: Windows non-UTF-8 console encoding in main() ---

    def test_main_reconfigures_non_utf8_streams_except_mcp(self) -> None:
        stdout_buf = io.TextIOWrapper(io.BytesIO(), encoding="cp1252", errors="strict")
        stderr_buf = io.TextIOWrapper(io.BytesIO(), encoding="cp1252", errors="strict")
        with (
            patch.object(cli.sys, "stdout", stdout_buf),
            patch.object(cli.sys, "stderr", stderr_buf),
        ):
            code = cli.main(["status", "--repo", str(self.repo)])
            self.assertEqual(code, 0)
            self.assertEqual(stdout_buf.errors, "replace")
            self.assertEqual(stderr_buf.errors, "replace")
            # Writing characters outside cp1252 must not raise UnicodeEncodeError.
            stdout_buf.write("status \u2713 \u2014 ok\n")
            stdout_buf.flush()

        mcp_out = io.TextIOWrapper(io.BytesIO(), encoding="cp1252", errors="strict")
        mcp_err = io.TextIOWrapper(io.BytesIO(), encoding="cp1252", errors="strict")
        with (
            patch.object(cli.sys, "stdout", mcp_out),
            patch.object(cli.sys, "stderr", mcp_err),
            patch.object(cli, "VibeBatonMCPServer") as mcp_cls,
        ):
            code = cli.main(["mcp", "--repo", str(self.repo)])
            self.assertEqual(code, 0)
            mcp_cls.return_value.serve_stdio.assert_called_once()
            self.assertEqual(mcp_out.errors, "strict")
            self.assertEqual(mcp_err.errors, "strict")


if __name__ == "__main__":
    unittest.main()
