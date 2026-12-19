"""HTTP boundaries of assistant telemetry, manual compaction and quota discovery."""

from __future__ import annotations

import json
import time
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from tests.test_assistant_chat_integration import AssistantChatCase, CHAT, completion
from tests.http_mock_server import MockChatCompletionsServer, MockResponse
from vibebaton import opencode_api as oc, studio_settings

QUOTA = "/api/assistant/quota?provider="


class AssistantControlsTests(AssistantChatCase):
    def test_missing_busy_and_changed_workspace(self) -> None:
        self.assertEqual(self.get(f"{CHAT}/missing/telemetry")[0], 404)
        with self.request(f"{CHAT}/missing/compact", {}) as response:
            self.assertEqual(response.status, 404)
        session = self.studio.assistant_sessions.create()
        url = f"{CHAT}/{session.session_id}/compact"
        with self.request(url, {"expected_workspace": {"path": str(self.repo), "generation": 99}}) as response:
            self.assertEqual((response.status, json.load(response)["code"]), (409, "WORKSPACE_CHANGED"))
        session.active = True
        with self.request(url, {}) as response:
            self.assertEqual((response.status, json.load(response)["code"]), (409, "SESSION_BUSY"))
        self.assertTrue(session.active)

    def test_telemetry_does_not_return_transcript(self) -> None:
        with MockChatCompletionsServer([completion("private-answer")]) as endpoint:
            self.api_settings(endpoint)
            done = self.done(self.ask("private-question"), "private-answer")
        status, body = self.get(f"{CHAT}/{done['session_id']}/telemetry")
        self.assertEqual(status, 200)
        self.assertEqual(body["telemetry"], done["telemetry"])
        self.assertNotIn("private-", json.dumps(body))

    def test_assistant_429_does_not_block_engine_or_other_providers(self) -> None:
        reply = MockResponse.from_json(
            {"error": {"message": "private-rate-limit"}}, status=429, headers={"Retry-After": "45"},
        )
        with MockChatCompletionsServer([reply]) as endpoint:
            self.api_settings(endpoint)
            event, body = self.ask("try once")[-1]
        self.assertEqual(event, "error")
        self.assertNotIn("private-rate-limit", json.dumps(body))
        self.assertGreater(self.get(QUOTA + "custom")[1]["cooldown_until"], time.time() + 30)
        self.assertIsNone(self.get(QUOTA + "other")[1]["cooldown_until"])
        self.assertIsNone(self.studio.store.get_provider_quota("custom"))

    def test_provider_quota_isolation_and_redaction(self) -> None:
        self.studio.store.trigger_provider_cooldown("codex_sub", [120], "private-error")
        self.assertEqual(self.get("/api/assistant/quota")[0], 400)
        status, known = self.get(QUOTA + "codex_sub")
        self.assertEqual(status, 200)
        self.assertGreater(known["cooldown_until"], time.time())
        self.assertNotIn("private-error", json.dumps(known))
        self.assertIsNone(known["remaining_percent"])
        status, unknown = self.get(QUOTA + "another")
        self.assertEqual(status, 200)
        self.assertIsNone(unknown["cooldown_until"])
        self.assertFalse(unknown["unlimited"])

    def test_go_uses_lowest_meter_and_latest_active_cooldown(self) -> None:
        soon = datetime.now(timezone.utc) + timedelta(minutes=10)
        later = soon + timedelta(hours=2)
        usage = {"usage": {
            "rolling": {"status": "ok", "percent": 28, "resetsAt": soon.isoformat()},
            "weekly": {"status": "ok", "percent": 78, "resetsAt": later.isoformat()},
            "monthly": {"status": "ok", "percent": 11, "resetsAt": later.isoformat()},
        }}
        url = QUOTA + oc.OPENCODE_PROVIDER_ID
        with (patch.object(oc, "resolve_opencode_api_key", return_value="fake-private-key"),
              patch.object(studio_settings, "load_opencode_use_go", return_value=True),
              patch.object(oc, "_http_get_json", return_value=usage) as fetch):
            status, body = self.get(url)
            self.assertEqual((status, body["remaining_percent"]), (200, 22))
            self.assertEqual(body["reset_at"], later.timestamp())
            self.assertNotIn("fake-private-key", json.dumps(body))
            self.assertTrue(fetch.call_args.args[0].endswith("/go/v1/usage"))
            for meter in ("rolling", "weekly"):
                usage["usage"][meter].update(status="rate-limited", percent=100)
            self.assertEqual(self.get(url)[1]["remaining_percent"], 22)
            refreshed = self.get(url + "&refresh=1")[1]
            self.assertEqual(refreshed["remaining_percent"], 0)
            self.assertEqual(refreshed["cooldown_until"], later.timestamp())
            self.assertEqual(fetch.call_count, 2)

    def test_payg_only_reports_unlimited_after_successful_budget_lookup(self) -> None:
        day = datetime.now(timezone.utc).date().isoformat()
        days = [{"day": "2020-01-01", "requests": 100, "cost_usd": 900},
                {"day": day, "requests": 3, "cost_usd": 14.0}]
        url = QUOTA + oc.OPENCODE_PROVIDER_ID
        with (patch.object(oc, "resolve_opencode_api_key", return_value="dummy"),
              patch.object(studio_settings, "load_opencode_use_go", return_value=False),
              patch.object(oc, "fetch_usage_export", return_value={"by_day": days}),
              patch.object(oc, "fetch_budget_policies", return_value=[]) as policy):
            status, body = self.get(url)
            self.assertEqual(status, 200)
            self.assertEqual((body["monthly_cost_usd"], body["requests"], body["unlimited"]), (14.0, 3, True))
            policy.side_effect = oc.OpenCodeApiError(403, "private")
            status, body = self.get(url + "&refresh=1")
            self.assertFalse(body.get("unlimited"))
            self.assertNotIn("private", json.dumps(body))
