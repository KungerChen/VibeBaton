"""Unit tests for PTY quota probe settings persistence and its local-only API."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.request import Request

from tests.test_web_server import WebServerTestCase
from vibebaton import studio_settings, web_server

PATH = "/api/studio-settings/pty-quota"
DEFAULTS = {"enabled": False, "auto_probe": False, "interval_minutes": 15}


class PtyQuotaSettingsTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="baton-pty-quota-settings-")
        self.addCleanup(self._tmp.cleanup)
        self.credentials_path = Path(self._tmp.name) / "credentials.json"
        self.settings_file = studio_settings.settings_path(self.credentials_path)

    def test_defaults_when_missing_or_malformed(self) -> None:
        self.assertEqual(studio_settings.pty_quota_probe_settings(self.credentials_path), DEFAULTS)
        for raw in (
            "not-json",
            "[]",
            json.dumps({"experimental_pty_quota_probe": 1, "experimental_pty_quota_auto": "true",
                        "experimental_pty_quota_interval_min": 0}),
            json.dumps({"experimental_pty_quota_probe": 0, "experimental_pty_quota_auto": 1,
                        "experimental_pty_quota_interval_min": True}),
            json.dumps({"experimental_pty_quota_interval_min": 15.0}),
        ):
            with self.subTest(raw=raw):
                self.settings_file.write_text(raw, encoding="utf-8")
                self.assertEqual(studio_settings.pty_quota_probe_settings(self.credentials_path), DEFAULTS)

    def test_invalid_stored_values_fall_back_individually(self) -> None:
        self.settings_file.write_text(
            json.dumps({
                "experimental_pty_quota_probe": False,
                "experimental_pty_quota_auto": True,
                "experimental_pty_quota_interval_min": 1441,
            }),
            encoding="utf-8",
        )
        self.assertEqual(
            studio_settings.pty_quota_probe_settings(self.credentials_path),
            {"enabled": False, "auto_probe": True, "interval_minutes": 15},
        )

    def test_round_trip_partial_updates_and_bounds(self) -> None:
        saved = studio_settings.save_pty_quota_probe_settings(
            self.credentials_path, enabled=True, auto_probe=True, interval_minutes=1,
        )
        self.assertEqual(saved, {"enabled": True, "auto_probe": True, "interval_minutes": 1})
        self.assertEqual(studio_settings.pty_quota_probe_settings(self.credentials_path), saved)

        updated = studio_settings.save_pty_quota_probe_settings(
            self.credentials_path, auto_probe=False, interval_minutes=1440,
        )
        self.assertEqual(updated, {"enabled": True, "auto_probe": False, "interval_minutes": 1440})

        disabled = studio_settings.save_pty_quota_probe_settings(self.credentials_path, enabled=False)
        self.assertEqual(disabled, {"enabled": False, "auto_probe": False, "interval_minutes": 1440})
        document = json.loads(self.settings_file.read_text(encoding="utf-8"))
        self.assertEqual(document, {
            "experimental_pty_quota_probe": False,
            "experimental_pty_quota_auto": False,
            "experimental_pty_quota_interval_min": 1440,
        })

    def test_invalid_values_raise_and_leave_file_unchanged(self) -> None:
        studio_settings.save_pty_quota_probe_settings(
            self.credentials_path, enabled=True, auto_probe=True, interval_minutes=30,
        )
        before = self.settings_file.read_bytes()
        for kwargs in (
            {},
            {"enabled": 1},
            {"enabled": "true"},
            {"enabled": None},
            {"auto_probe": 0},
            {"auto_probe": "false"},
            {"interval_minutes": 0},
            {"interval_minutes": 1441},
            {"interval_minutes": -1},
            {"interval_minutes": True},
            {"interval_minutes": False},
            {"interval_minutes": 15.0},
            {"interval_minutes": "15"},
            {"interval_minutes": None},
            {"enabled": False, "interval_minutes": 0},
        ):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                studio_settings.save_pty_quota_probe_settings(self.credentials_path, **kwargs)
            self.assertEqual(self.settings_file.read_bytes(), before)

    def test_save_uses_atomic_replace_and_preserves_other_settings(self) -> None:
        studio_settings.save(self.credentials_path, 45, show_console_on_launch=True)
        studio_settings.save_opencode_use_go(self.credentials_path, False)
        replacements: list[tuple[Path, Path, bytes]] = []
        real_replace = studio_settings.os.replace

        def record_replace(source: object, destination: object) -> None:
            replacements.append((Path(source), Path(destination), Path(destination).read_bytes()))
            real_replace(source, destination)

        with patch.object(studio_settings.os, "replace", side_effect=record_replace):
            saved = studio_settings.save_pty_quota_probe_settings(
                self.credentials_path, enabled=True, auto_probe=False, interval_minutes=60,
            )
        self.assertEqual(saved, {"enabled": True, "auto_probe": False, "interval_minutes": 60})
        self.assertEqual(len(replacements), 1)
        source, destination, old_content = replacements[0]
        self.assertEqual(destination, self.settings_file)
        self.assertEqual(source.parent, self.settings_file.parent)
        self.assertFalse(source.exists())
        self.assertNotIn("experimental_pty_quota_probe", json.loads(old_content))
        self.assertEqual(
            studio_settings.load(self.credentials_path),
            {"cli_scan_cache_minutes": 45, "show_console_on_launch": True},
        )
        self.assertIs(studio_settings.load_opencode_use_go(self.credentials_path), False)
        self.assertEqual(studio_settings.pty_quota_probe_settings(self.credentials_path), saved)


class PtyQuotaApiTests(WebServerTestCase):
    def test_get_defaults_put_round_trip_and_bounds(self) -> None:
        self.assertLessEqual(
            {"_get_pty_quota_settings", "_put_pty_quota_settings"},
            web_server._LOCAL_DESKTOP_ONLY_HANDLERS,
        )
        status, _, body = self.get(PATH)
        self.assertEqual((status, body), (200, DEFAULTS))
        for interval in (1, 1440):
            with self.subTest(interval=interval):
                payload = {"enabled": True, "auto_probe": True, "interval_minutes": interval}
                status, _, saved = self.send_json(PATH, payload, method="PUT")
                self.assertEqual((status, saved), (200, payload))
                self.assertEqual(self.get(PATH)[2], payload)
        status, _, saved = self.send_json(PATH, {"auto_probe": False}, method="PUT")
        self.assertEqual((status, saved), (200, {"enabled": True, "auto_probe": False, "interval_minutes": 1440}))
        status, _, saved = self.send_json(PATH, {"enabled": False}, method="PUT")
        self.assertEqual((status, saved), (200, {"enabled": False, "auto_probe": False, "interval_minutes": 1440}))

    def test_put_rejects_invalid_values_without_writing(self) -> None:
        initial = {"enabled": True, "auto_probe": True, "interval_minutes": 45}
        self.assertEqual(self.send_json(PATH, initial, method="PUT")[0], 200)
        settings_file = studio_settings.settings_path(self.credentials_path)
        before = settings_file.read_bytes()
        for payload in (
            {},
            {"unknown": True},
            {"enabled": 1},
            {"enabled": "true"},
            {"auto_probe": 0},
            {"auto_probe": "false"},
            {"interval_minutes": 0},
            {"interval_minutes": 1441},
            {"interval_minutes": True},
            {"interval_minutes": 15.0},
            {"interval_minutes": "15"},
        ):
            with self.subTest(payload=payload):
                self.assertEqual(self.send_json(PATH, payload, method="PUT")[0], 400)
                self.assertEqual(settings_file.read_bytes(), before)

    def test_remote_get_and_put_are_local_desktop_only(self) -> None:
        settings_file = studio_settings.settings_path(self.credentials_path)
        refused = {"error": "This action is restricted to the local desktop Studio.", "code": "LOCAL_DESKTOP_ONLY"}
        for header in ("X-Forwarded-For", "X-Forwarded-Host", "Forwarded", "X-Real-IP"):
            with self.subTest(header=header):
                get_request = Request(self.base + PATH, headers={
                    "Origin": self.DEV_ORIGIN, header: "203.0.113.9",
                })
                status, _, body = self._request(get_request)
                self.assertEqual((status, body), (403, refused))
                put_request = Request(
                    self.base + PATH, method="PUT", data=b'{"enabled": true}',
                    headers={
                        "Content-Type": "application/json", "Origin": self.DEV_ORIGIN, header: "203.0.113.9",
                    },
                )
                status, _, body = self._request(put_request)
                self.assertEqual((status, body), (403, refused))
        self.assertFalse(settings_file.exists())


if __name__ == "__main__":
    unittest.main()
