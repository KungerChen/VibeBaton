"""Red-first HTTP contract tests for POST /api/notifications/test."""

from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
import threading
import unittest
from http.client import HTTPMessage
from http.server import ThreadingHTTPServer
from io import StringIO
from pathlib import Path
from typing import Any
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from vibebaton.notifier import AttentionNotifier
from vibebaton.web_server import create_server

DEV_ORIGIN = "http://localhost:5173"
EXAMPLE_CONFIG = Path(__file__).resolve().parents[1] / "baton.example.toml"


def _write_notifications_config(config_path: Path, block: str) -> None:
    text = EXAMPLE_CONFIG.read_text(encoding="utf-8")
    # Strip commented [notifications] template lines before appending an active block.
    cleaned = re.sub(
        r"^# \[notifications\]\r?\n(?:# .*\r?\n)*",
        "",
        text,
        flags=re.MULTILINE,
    )
    config_path.write_text(f"{cleaned.rstrip()}\n\n{block.strip()}\n", encoding="utf-8")


class TestNotificationsTestApi(unittest.TestCase):
    """Verify POST /api/notifications/test behaviour and secret redaction."""

    def _start_server(
        self,
        notifications_block: str,
        notifier: AttentionNotifier | None = None,
    ) -> tuple[str, Path]:
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        repo = Path(temp_dir.name).resolve()
        config_path = repo / ".baton" / "baton.toml"
        config_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(EXAMPLE_CONFIG, config_path)
        _write_notifications_config(config_path, notifications_block)

        credentials_dir = tempfile.TemporaryDirectory()
        self.addCleanup(credentials_dir.cleanup)
        credentials_path = Path(credentials_dir.name) / "credentials.json"
        self.enterContext(patch.dict(os.environ, {"VIBEBATON_DEV_ORIGINS": DEV_ORIGIN}))

        server: ThreadingHTTPServer = create_server(
            repo,
            port=0,
            credentials_path=credentials_path,
            notifier=notifier,
        )
        self.addCleanup(server.server_close)
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        self.addCleanup(thread.join, timeout=5)
        self.addCleanup(server.shutdown)
        return f"http://127.0.0.1:{server.server_address[1]}", config_path

    def _post(
        self,
        base: str,
        payload: bytes,
        content_type: str = "application/json",
    ) -> tuple[int, HTTPMessage, bytes]:
        request = Request(
            f"{base}/api/notifications/test",
            data=payload,
            headers={"Content-Type": content_type, "Origin": DEV_ORIGIN},
            method="POST",
        )
        try:
            response = urlopen(request, timeout=30)
        except HTTPError as exc:
            response = exc
        with response:
            return response.status, response.headers, response.read()

    def test_rejects_non_json_request_with_415(self) -> None:
        notifier = AttentionNotifier(
            http_sender=Mock(),
            toast_runner=Mock(),
            platform="win32",
        )
        base, _ = self._start_server(
            """
            [notifications]
            enabled = true
            desktop_toast = false
            terminal_bell = false
            webhook_url = ""
            """,
            notifier=notifier,
        )
        status, _, _ = self._post(base, b"hello", content_type="text/plain")
        self.assertEqual(status, 415)

    def test_no_channel_configured_when_disabled(self) -> None:
        http_sender = Mock()
        toast_runner = Mock()
        notifier = AttentionNotifier(
            http_sender=http_sender,
            toast_runner=toast_runner,
            platform="win32",
        )
        base, _ = self._start_server(
            """
            [notifications]
            enabled = false
            desktop_toast = true
            terminal_bell = true
            webhook_url = "https://hooks.example.test/services/T000/B000/SECRET_KEY_123"
            """,
            notifier=notifier,
        )
        status, _, raw = self._post(base, b"{}")
        self.assertEqual(status, 200)
        body = json.loads(raw.decode("utf-8"))
        self.assertIs(body["configured"], False)
        self.assertEqual(body["reason"], "disabled")
        self.assertEqual(body["channels"], [])
        http_sender.assert_not_called()
        toast_runner.assert_not_called()

    def test_no_channel_configured_when_all_channels_off(self) -> None:
        http_sender = Mock()
        toast_runner = Mock()
        notifier = AttentionNotifier(
            http_sender=http_sender,
            toast_runner=toast_runner,
            platform="win32",
        )
        base, _ = self._start_server(
            """
            [notifications]
            enabled = true
            desktop_toast = false
            terminal_bell = false
            webhook_url = ""
            """,
            notifier=notifier,
        )
        status, _, raw = self._post(base, b"{}")
        self.assertEqual(status, 200)
        body = json.loads(raw.decode("utf-8"))
        self.assertIs(body["configured"], False)
        self.assertEqual(body["reason"], "no_channels")
        self.assertEqual(body["channels"], [])
        http_sender.assert_not_called()
        toast_runner.assert_not_called()

    def test_all_skipped_channels_report_no_channels_with_reasons(self) -> None:
        http_sender = Mock()
        bell_stream = StringIO()
        with tempfile.TemporaryDirectory() as credentials_dir, patch.dict(os.environ):
            os.environ.pop("VIBEBATON_TEST_MISSING_WEBHOOK_URL", None)
            notifier = AttentionNotifier(
                credentials_path=Path(credentials_dir) / "credentials.json",
                http_sender=http_sender,
                bell_stream=bell_stream,
            )
            base, _ = self._start_server(
                """
                [notifications]
                enabled = true
                desktop_toast = false
                terminal_bell = true
                webhook_url_env = "VIBEBATON_TEST_MISSING_WEBHOOK_URL"
                """,
                notifier=notifier,
            )
            status, _, raw = self._post(base, b"{}")

        self.assertEqual(status, 200)
        self.assertEqual(
            json.loads(raw),
            {
                "configured": False,
                "reason": "no_channels",
                "channels": [
                    {"channel": "webhook", "status": "skipped", "reason": "not_configured"},
                    {"channel": "terminal_bell", "status": "skipped", "reason": "not_a_tty"},
                ],
            },
        )
        http_sender.assert_not_called()
        self.assertEqual(bell_stream.getvalue(), "")

    def test_passing_and_failing_channels_leak_no_secrets_or_addresses(self) -> None:
        http_sender = Mock()
        toast_runner = Mock(
            side_effect=RuntimeError("boom https://hooks.example.test SECRET_KEY_123"),
        )
        notifier = AttentionNotifier(
            http_sender=http_sender,
            toast_runner=toast_runner,
            platform="win32",
        )
        base, _ = self._start_server(
            """
            [notifications]
            enabled = true
            webhook_url = "https://hooks.example.test/services/T000/B000/SECRET_KEY_123?token=TOPSECRET"
            desktop_toast = true
            terminal_bell = false
            """,
            notifier=notifier,
        )

        # Subcase 1: webhook succeeds, desktop_toast raises with URL/secret in exception message.
        status, _, raw = self._post(base, b"{}")
        raw_text = raw.decode("utf-8")
        self.assertEqual(status, 200)
        body = json.loads(raw_text)
        self.assertIs(body["configured"], True)
        self.assertEqual(
            body["channels"],
            [
                {"channel": "webhook", "status": "sent", "reason": None},
                {"channel": "desktop_toast", "status": "failed", "reason": "toast_failed"},
            ],
        )
        for forbidden in ("hooks.example.test", "SECRET_KEY_123", "TOPSECRET", "T000", "http"):
            self.assertNotIn(forbidden.lower(), raw_text.lower())

        # Subcase 2: webhook raises OSError with URL/secret, desktop_toast succeeds.
        http_sender.reset_mock()
        http_sender.side_effect = OSError("connection refused https://hooks.example.test/SECRET_KEY_123")
        toast_runner.reset_mock()
        toast_runner.side_effect = None

        status, _, raw = self._post(base, b"{}")
        raw_text = raw.decode("utf-8")
        self.assertEqual(status, 200)
        body = json.loads(raw_text)
        self.assertIs(body["configured"], True)
        self.assertEqual(len(body["channels"]), 2)
        by_channel: dict[str, dict[str, Any]] = {
            entry["channel"]: entry for entry in body["channels"]
        }
        self.assertEqual(by_channel["webhook"]["status"], "failed")
        self.assertEqual(by_channel["webhook"]["reason"], "delivery_failed")
        self.assertEqual(
            by_channel["desktop_toast"],
            {"channel": "desktop_toast", "status": "sent", "reason": None},
        )
        for forbidden in ("hooks.example.test", "SECRET_KEY_123", "TOPSECRET", "http"):
            self.assertNotIn(forbidden.lower(), raw_text.lower())

    def test_unexpected_notifier_exception_returns_fixed_failure(self) -> None:
        base, _ = self._start_server(
            """
            [notifications]
            enabled = true
            desktop_toast = false
            terminal_bell = false
            """,
        )
        failure = RuntimeError("boom https://hooks.example.test/SECRET_KEY_123")
        with patch.object(AttentionNotifier, "notify", side_effect=failure):
            status, _, raw = self._post(base, b"{}")

        self.assertEqual(status, 200)
        self.assertEqual(json.loads(raw), {"configured": False, "reason": "failed", "channels": []})

    def test_ignores_request_body_webhook_url(self) -> None:
        http_sender = Mock()
        toast_runner = Mock()
        notifier = AttentionNotifier(
            http_sender=http_sender,
            toast_runner=toast_runner,
            platform="win32",
        )
        base, _ = self._start_server(
            """
            [notifications]
            enabled = true
            desktop_toast = false
            terminal_bell = false
            webhook_url = ""
            """,
            notifier=notifier,
        )
        payload = json.dumps({"webhook_url": "https://evil.example.test/steal"}).encode("utf-8")
        status, _, raw = self._post(base, payload)
        self.assertEqual(status, 200)
        body = json.loads(raw.decode("utf-8"))
        self.assertIs(body["configured"], False)
        self.assertEqual(body["channels"], [])
        http_sender.assert_not_called()
        toast_runner.assert_not_called()


if __name__ == "__main__":
    unittest.main()
