import os
from unittest import mock
from urllib.request import Request

from tests.test_web_server import WebServerTestCase
from vibebaton.notifier import workspace_key
from vibebaton.web_server import _CanvasRequestHandler

PATH = "/api/notifications/settings"


class NotificationSettingsTests(WebServerTestCase):
    def test_settings_round_trip(self):
        original = self.config_path.read_bytes()
        with self.config_path.open("ab") as stream:
            stream.write(b'\n[notifications]\nwebhook_url = "https://example.org/secret"\nenabled = true # keep\n')
        self.server.loader.reload(force=True)
        info = self.get("/api/workspace/info")[2]
        self.assertEqual(info["workspace_key"], workspace_key(self.repo))
        self.assertNotIn(self.repo.name, info["workspace_key"])
        data = self.get(PATH)[2]
        self.assertNotIn("secret", str(data))
        self.assertEqual(data["webhook_url_masked"], "https://example.org/***")
        self.assertTrue(data["server_timezone"])
        self.assertEqual(data["workspace"], {k: info[k] for k in ("path", "generation")})
        patch = dict(enabled=False, quiet_hours_enabled=True, quiet_hours_start="23:15",
                     quiet_hours_end="07:30", quiet_hours_timezone="UTC", on_long_cooldown_sec=42)
        status, _, saved = self.send_json(PATH, dict(expected_workspace=data["workspace"], **patch), "PUT")
        self.assertEqual(status, 200, saved)
        self.assertEqual(saved, data | patch)
        self.assertEqual(self.get(PATH)[2], saved)
        self.assertTrue(self.config_path.read_bytes().startswith(original))
        self.assertIn(b"# keep", self.config_path.read_bytes())

    def test_invalid_stale_and_remote_writes(self):
        before = self.config_path.read_bytes()
        ws = self.get(PATH)[2]["workspace"]
        self.assertEqual(self.send_json(PATH, {"enabled": False}, "PUT")[0], 400)
        for patch in ({"unknown": True}, {"webhook_url": ""}, {"enabled": 1}, {"on_long_cooldown_sec": True},
                      {"quiet_hours_start": "9:00"}, {"quiet_hours_end": "24:00"},
                      {"quiet_hours_timezone": "Invalid/No_Such_Zone"}, {"expected_workspace": None}):
            self.assertEqual(self.send_json(PATH, {"expected_workspace": ws, **patch}, "PUT")[0], 400)
        stale = dict(expected_workspace=dict(ws, generation=ws["generation"] + 1), enabled=False)
        status, _, body = self.send_json(PATH, stale, "PUT")
        self.assertEqual((status, body["code"]), (409, "WORKSPACE_CHANGED"))
        request = Request(self.base + PATH, method="PUT", data=b"invalid", headers={
            "Content-Type": "application/json", "Origin": self.DEV_ORIGIN, "X-Forwarded-For": "192.0.2.5"})
        discard = _CanvasRequestHandler._discard_request_body
        with mock.patch.object(_CanvasRequestHandler, "_discard_request_body", autospec=True, side_effect=discard) as drain:
            status, _, body = self._request(request)
            drain.assert_called_once()
        self.assertEqual((status, body["code"]), (403, "LOCAL_DESKTOP_ONLY"))
        self.assertEqual(self.config_path.read_bytes(), before)

    def test_malformed_credentials_returns_empty_masked_webhook(self):
        with self.config_path.open("ab") as stream:
            stream.write(b'\n[notifications]\nwebhook_url_env = "VIBEBATON_TEST_WEBHOOK"\n')
        self.server.loader.reload(force=True)
        os.environ.pop("VIBEBATON_TEST_WEBHOOK", None)
        self.credentials_path.write_text("{malformed json", encoding="utf-8")

        status, _, data = self.get(PATH)
        self.assertEqual(status, 200, data)
        self.assertEqual(data["webhook_url_masked"], "")

        status, _, saved = self.send_json(
            PATH, {"expected_workspace": data["workspace"], "enabled": False}, "PUT",
        )
        self.assertEqual(status, 200, saved)
        self.assertEqual(saved["webhook_url_masked"], "")
        self.assertFalse(saved["enabled"])
