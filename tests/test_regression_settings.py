"""The execution host owns the full-test preference, including for old command lines."""
from __future__ import annotations

import json
import os
from pathlib import Path
from unittest.mock import patch
from urllib.request import Request

from tests.test_web_server import WebServerTestCase
from vibebaton import studio_settings, studio_startup

PATH = "/api/studio-settings/regression"


class RegressionSettingTests(WebServerTestCase):
    def test_desktop_launch_binds_identity_and_preserves_checks_with_acceleration_off(self):
        root = Path(__file__).resolve().parents[1]
        protections = studio_startup.check_protections(root)
        self.assertEqual(protections, ["plan", "dispatch", "discovery", "receipt"])
        runtime = dict(revision="abcdef01", fingerprint="1234", protections=protections)
        with (patch.dict(os.environ, {studio_startup.LAUNCH_ENV: "instance"}),
              patch.object(studio_settings, "sys", platform="win32"),
              patch.object(studio_startup, "runtime_snapshot", return_value=runtime)):
            self.base = self.start_server(self._create_server())
            self.assertNotIn(studio_startup.LAUNCH_ENV, os.environ)
            health = self.get("/api/health")[1][studio_startup.LAUNCH_HEADER]
            args = self.repo, self.credentials_path.resolve(), runtime
            self.assertEqual(health, studio_startup.startup_proof("instance", *args))
            self.assertNotEqual(health, studio_startup.startup_proof("old", *args))
            self.assertEqual(self.get(PATH)[2]["runtime"], runtime)
            status, _, saved = self.send_json(PATH, {"enabled": False}, method="PUT")
            self.assertEqual(status, 200)
            self.assertFalse(saved["enabled"])
            self.assertEqual(saved["runtime"], runtime)
            self.assertEqual(self.get(PATH)[2], saved)
            self.assertNotIn("runtime", studio_settings._document(self.credentials_path))

    def test_broken_receipt_guard_fails_the_startup_probe(self):
        for path, value, step in (("evidence._successful", True, "receipt"),
                                  ("regression_lock.targeted_modules", [], "dispatch")):
            with patch("vibebaton." + path, return_value=value), self.assertRaisesRegex(RuntimeError, step):
                studio_startup.check_protections(Path(__file__).resolve().parents[1])

    def test_windows_device_default_persistence_and_validation(self):
        with patch.object(studio_settings, "sys", platform="win32"):
            self.assertEqual(self.get(PATH)[2], {"platform": "windows", "enabled": True, "can_disable": True})
            studio_settings.save(self.credentials_path, 45, show_console_on_launch=True)
            for value in (False, True, False):
                status, _, body = self.send_json(PATH, {"enabled": value}, method="PUT")
                self.assertEqual(status, 200)
                self.assertIs(body["enabled"], value)
                self.assertEqual(self.get(PATH)[2], body)
            for bad in ({"enabled": 0}, {"enabled": "false"}, {}, {"enabled": True, "platform": "windows"}):
                self.assertEqual(self.send_json(PATH, bad, method="PUT")[0], 400)
            self.assertEqual(studio_settings.load(self.credentials_path),
                             {"cli_scan_cache_minutes": 45, "show_console_on_launch": True})
            studio_settings.save(self.credentials_path, 10)
            self.assertIs(self.get(PATH)[2]["enabled"], False)
            path = studio_settings.settings_path(self.credentials_path)
            path.write_text(json.dumps({"regression_acceleration": 0}), encoding="utf8")
            self.assertIs(self.get(PATH)[2]["enabled"], True)

    def test_linux_ignores_stale_false_and_rejects_writes(self):
        path = studio_settings.settings_path(self.credentials_path)
        path.write_text('{"regression_acceleration":false}', encoding="utf8")
        before = path.read_bytes()
        with patch.object(studio_settings, "sys", platform="linux"):
            self.assertEqual(self.get(PATH)[2], {"platform": "linux", "enabled": True, "can_disable": False})
            self.assertEqual(self.send_json(PATH, {"enabled": False}, method="PUT")[0], 400)
        self.assertEqual(path.read_bytes(), before)

    def test_proxied_browser_cannot_read_or_change_host_execution(self):
        for method, data in (("GET", None), ("PUT", b'{"enabled": false}')):
            request = Request(self.base + PATH, method=method, data=data, headers={
                "Content-Type": "application/json", "Origin": self.DEV_ORIGIN, "X-Forwarded-For": "192.0.2.5",
            })
            self.assertEqual(self._request(request)[0], 403)
