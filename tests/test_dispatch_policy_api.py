"""HTTP integration tests for subscription_only freezing and lineup blocking."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

# The editable install may point to the main checkout, not this worktree.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from tests.readiness_fixtures import all_ready_host
from tests.test_guided_api import GuidedApiTestCase
from vibebaton.engine import OrchestrationEngine

RFC = "# Subscription lock\n\nOnly confirmed subscription providers.\n"
OPENAI_PROVIDER = """
[providers.openai_http]
type = "http"
base_url = "https://api.openai.com/v1"
api_key_env = "OPENAI_API_KEY"
"""


class DispatchPolicyApiTests(GuidedApiTestCase):
    start_path = "/api/runs/start"

    def setUp(self) -> None:
        super().setUp()
        self.enterContext(all_ready_host())
        self._append_config(OPENAI_PROVIDER)

    def _append_config(self, text: str) -> None:
        self.config_path.write_text(
            self.config_path.read_text(encoding="utf-8") + text, encoding="utf-8",
        )
        self.server.loader.reload(force=True)

    def _set_policy(self, enabled: bool) -> None:
        text = self.config_path.read_text(encoding="utf-8")
        marker = "[policies]\n"
        self.assertIn(marker, text)
        value = "true" if enabled else "false"
        existing = next(
            (line for line in text.splitlines() if line.startswith("subscription_only = ")), None,
        )
        if existing is None:
            text = text.replace(marker, f"{marker}subscription_only = {value}\n", 1)
        else:
            text = text.replace(existing, f"subscription_only = {value}", 1)
        self.config_path.write_text(text, encoding="utf-8")
        self.server.loader.reload(force=True)

    def _lineup(self, *, metered_role: str | None = None) -> dict[str, Any]:
        roles: dict[str, str] = {}
        overrides: dict[str, str] = {}
        for role in self.server.loader.current.roles:
            if role == metered_role:
                roles[role] = "openai_http"
                overrides[role] = "openai_http:gpt-4o-mini"
            else:
                roles[role] = "codex_sub"
                overrides[role] = "codex_sub:gpt-6.2-sol@high"
        return {"roles": roles, "model_overrides": overrides}

    def _start(self, **options: Any) -> tuple[int, Any]:
        return self._post(self.start_path, {"rfc_markdown": RFC, **options})

    def _selections(self, run_id: str) -> list[dict[str, Any]]:
        return [
            json.loads(event["payload_json"])
            for event in self.store.get_events(run_id, limit=-1)
            if event["kind"] == "guided_launch_selection"
        ]

    def _assert_no_run(self) -> None:
        self.assertEqual(self._get("/api/runs")[1]["runs"], [])
        self.assertEqual(self.spawn_calls, [])

    def test_project_lock_and_billing_override_reach_launch(self) -> None:
        self._set_policy(True)
        status, config = self._get("/api/config/roles")
        self.assertEqual(status, 200)
        self.assertIs(config["policies"]["subscription_only"], True)
        marker = "[providers.codex_sub]\n"
        text = self.config_path.read_text(encoding="utf-8")
        self.assertIn(marker, text)
        self.config_path.write_text(text.replace(marker, marker + 'billing_kind = "metered"\n', 1), encoding="utf-8")
        self.server.loader.reload(force=True)
        status, body = self._start(lineup=self._lineup())
        self.assertEqual(status, 400, body)
        self.assertEqual(body["blocked_providers"], ["codex_sub"])
        self._assert_no_run()

    def test_start_with_subscription_only_freezes_true_in_the_run_snapshot(self) -> None:
        status, body = self._start(lineup=self._lineup(), subscription_only=True)
        self.assertEqual(status, 201, body)
        run_id = body["run_id"]
        selections = self._selections(run_id)
        self.assertEqual(len(selections), 1, selections)
        self.assertIs(selections[0]["subscription_only"], True)
        engine = OrchestrationEngine(
            self.repo, self.server.loader, self.store,
            credentials_path=self.server.credentials_path,
        )
        self.assertIs(engine._guided_launch_selection(run_id)["subscription_only"], True)
        status, snapshot = self._get(f"/api/runs/{run_id}")
        self.assertEqual(status, 200, snapshot)
        self.assertEqual(set(snapshot), {
            "run", "milestones", "tasks", "events", "quotas", "telemetry",
            "approval_policy", "open_decisions", "human_interventions", "decision_blocking",
        })

    def test_start_blocks_a_structured_lineup_with_metered_provider(self) -> None:
        status, body = self._start(
            lineup=self._lineup(metered_role="bulk_worker"), subscription_only=True,
        )
        self.assertEqual(status, 400, body)
        self.assertEqual(body["blocked_providers"], ["openai_http"])
        self.assertIsInstance(body["error"], str)
        self._assert_no_run()

    def test_start_blocks_configured_role_fallbacks_under_the_lock(self) -> None:
        marker = '[roles.tactical_planner]\nprovider = "claude_sub"\nmodel = "opus@high"\n'
        replacement = marker + 'fallback = [{ provider = "openai_http", model = "gpt-4o-mini" }]\n'
        text = self.config_path.read_text(encoding="utf-8")
        self.assertIn(marker, text)
        self.config_path.write_text(text.replace(marker, replacement, 1), encoding="utf-8")
        self.server.loader.reload(force=True)

        status, body = self._start(lineup=self._lineup(), subscription_only=True)
        self.assertEqual(status, 400, body)
        self.assertEqual(body["blocked_providers"], ["openai_http"])
        self._assert_no_run()

        status, body = self._start(lineup=self._lineup(), subscription_only=False)
        self.assertEqual(status, 201, body)
        self.assertIs(self._selections(body["run_id"])[0]["subscription_only"], False)

    def test_missing_key_uses_project_policy_subscription_only(self) -> None:
        self._set_policy(True)
        status, body = self._start(lineup=self._lineup(metered_role="bulk_worker"))
        self.assertEqual(status, 400, body)
        self.assertEqual(body["blocked_providers"], ["openai_http"])
        self._assert_no_run()

        status, body = self._start(lineup=self._lineup())
        self.assertEqual(status, 201, body)
        self.assertIs(self._selections(body["run_id"])[0]["subscription_only"], True)

    def test_explicit_subscription_only_overrides_the_project_policy(self) -> None:
        self._set_policy(True)
        status, body = self._start(
            lineup=self._lineup(metered_role="bulk_worker"), subscription_only=False,
        )
        self.assertEqual(status, 201, body)
        self.assertIs(self._selections(body["run_id"])[0]["subscription_only"], False)

    def test_missing_key_defaults_to_project_policy_false(self) -> None:
        status, body = self._start(lineup=self._lineup(metered_role="bulk_worker"))
        self.assertEqual(status, 201, body)
        self.assertIs(self._selections(body["run_id"])[0]["subscription_only"], False)

    def test_start_without_lineup_skips_server_precheck_and_records_flag(self) -> None:
        self._set_policy(True)
        status, body = self._start(subscription_only=True)
        self.assertEqual(status, 201, body)
        selection = self._selections(body["run_id"])[0]
        self.assertIs(selection["subscription_only"], True)
        self.assertNotIn("lineup", selection)

    def test_non_boolean_subscription_only_returns_400(self) -> None:
        for value in ("true", 1, 0, None, [], {}):
            with self.subTest(value=value):
                status, body = self._start(lineup=self._lineup(), subscription_only=value)
                self.assertEqual(status, 400, body)
                self.assertEqual(body.get("error"), "subscription_only must be a boolean")
        self._assert_no_run()

    def test_launch_retry_reuses_the_frozen_selection_across_both_routes(self) -> None:
        payload = dict(launch_request_id="locked-retry", lineup=self._lineup(), subscription_only=True)
        status, first = self._start(**payload)
        self.assertEqual(status, 201, first)
        for path in ("/api/runs", "/api/runs/start"):
            status, retry = self._post(path, {"rfc_markdown": RFC, **payload})
            self.assertEqual(status, 200, retry)
            self.assertTrue(retry["reused"])
            self.assertEqual(retry["run_id"], first["run_id"])
        self.assertEqual(len(self.spawn_calls), 1)
        self.assertEqual([s["subscription_only"] for s in self._selections(first["run_id"])], [True])


class RunsCollectionPolicyTests(DispatchPolicyApiTests):
    start_path = "/api/runs"


if __name__ == "__main__":
    import unittest

    unittest.main()
