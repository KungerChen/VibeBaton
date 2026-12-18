"""M7 Studio surface: read-only repair preview (AC08, AC23, AC25–AC27)."""

from __future__ import annotations

import json
import sys
from dataclasses import asdict
from pathlib import Path
from typing import Any
from unittest.mock import patch
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from tests.readiness_fixtures import all_ready_host
from tests.test_guided_api import GuidedApiTestCase
from vibebaton import model_catalog
from vibebaton.engine import OrchestrationEngine
from vibebaton.schemas import TaskSpec, TaskTier

PREVIEW = "/api/runs/repair-preview"
PLAN_KEYS = {"task:bulk_worker", "task:critical_executor", "milestone:"}
SLOT_KEYS = {"start", "upgrades", "takeovers", "fallbacks", "highest_effort", "restriction",
             "unavailable_reason", "verified_capability"}


class RepairPreviewApiTests(GuidedApiTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.enterContext(all_ready_host())
        # Any model or daemon call during a preview is a defect.
        self.invoke = self.enterContext(patch("vibebaton.cli_runner.invoke_provider",
                                              side_effect=AssertionError("preview must not call a model")))
        self.spawn = self.enterContext(patch("vibebaton.web_server._spawn_detached_daemon",
                                             side_effect=AssertionError("preview must not start a daemon")))

    def _lineup(self) -> dict[str, Any]:
        status, body = self._post("/api/guided/recommend", {"rfc_markdown": "# Build feature\n\n## Goals\n- A\n- B\n- C\n"})
        self.assertEqual(status, 200, body)
        return body["recommendation"]["lineup"]

    def _workspace(self) -> dict[str, Any]:
        return {"path": str(self.server.repo_path), "generation": self.server.workspace_generation}

    def _preview(self, payload: dict[str, Any], workspace: dict[str, Any] | None = None) -> tuple[int, Any]:
        path = PREVIEW if workspace is None else f"{PREVIEW}?expected_workspace={quote(json.dumps(workspace))}"
        return self._post(path, payload)

    def _engine_plans(self, overrides: dict[str, str], allow: bool) -> dict[str, Any]:
        engine = OrchestrationEngine(self.server.repo_path, self.server.loader, self.store,
                                     credentials_path=self.server.credentials_path)
        plans = {f"task:{role}": asdict(engine.preview_repair(
            task=TaskSpec(id=f"preview-{role}", title=role, tier=tier, assignee_role=role),
            overrides=overrides, allow_repair_effort_step_up=allow))
            for role, tier in (("bulk_worker", TaskTier.ROUTINE), ("critical_executor", TaskTier.CRITICAL))}
        plans["milestone:"] = asdict(engine.preview_repair(task=None, overrides=overrides,
                                                           allow_repair_effort_step_up=allow))
        return plans

    def assert_untouched(self) -> None:
        self.assertIsNone(self.store.get_latest_run())
        self.assertFalse((self.repo / ".baton" / "runs").exists())
        self.invoke.assert_not_called()
        self.spawn.assert_not_called()

    def test_preview_matches_engine_authorization_for_the_real_workspace(self) -> None:
        lineup = self._lineup()
        for allow in (False, True):
            with self.subTest(allow=allow):
                status, body = self._preview({"lineup": lineup, "allow_repair_effort_step_up": allow},
                                             self._workspace())
                self.assertEqual(status, 200, body)
                self.assertEqual(set(body), {"repair_snapshot"})
                snap = body["repair_snapshot"]
                self.assertEqual(snap["version"], 1)
                self.assertEqual(snap["workspace"], self._workspace())
                self.assertIs(snap["allow_repair_effort_step_up"], allow)
                self.assertEqual(set(snap["plans"]), PLAN_KEYS)
                # The dispatch-time computation, on the same normalized lineup, gives the same plans.
                expected = self._engine_plans(lineup["model_overrides"], allow)
                self.assertEqual(snap["plans"], json.loads(json.dumps(expected)))
                for key, plan in snap["plans"].items():
                    auth = plan["authorization"]
                    self.assertEqual(auth["workspace"], str(self.repo.resolve()))
                    self.assertIs(auth["allow_repair_effort_step_up"], allow)
                    self.assertEqual((auth["lineup_digest"], auth["scenes_digest"]),
                                     (snap["lineup_digest"], snap["scenes_digest"]))
                    self.assertTrue(plan["slots"], key)
                    for slot in plan["slots"]:
                        self.assertEqual(set(slot), SLOT_KEYS)
        self.assert_untouched()

    def _catalog(self, efforts: list[str], source: str = "cli_models"):
        """The workspace catalog with one provider-declared effort list for the lineup's bulk worker."""
        real = model_catalog.get_model_catalog

        def patched(*args: Any, **kwargs: Any) -> dict[str, Any]:
            data = real(*args, **kwargs)
            return {**data, "models": [
                {**m, "provider_efforts": {**m["provider_efforts"], "claude_sub": efforts},
                 "effort_sources": {**m.get("effort_sources", {}), "claude_sub": source}}
                if m["id"] == "claude-haiku-5-5" else m for m in data["models"]]}
        return patch("vibebaton.model_catalog.get_model_catalog", side_effect=patched)

    def _bulk_slot(self, lineup: dict[str, Any], allow: bool) -> dict[str, Any]:
        status, body = self._preview({"lineup": lineup, "allow_repair_effort_step_up": allow})
        self.assertEqual(status, 200, body)
        slot = body["repair_snapshot"]["plans"]["task:bulk_worker"]["slots"][0]
        self.assertEqual(slot["start"], {"role": "bulk_worker", "provider": "claude_sub",
                                         "model": "claude-haiku-5-5", "effort": "high", "speed": ""})
        return slot

    def test_fixed_lineup_steps_up_effort_only_after_opt_in(self) -> None:
        lineup = self._lineup()
        self.assertEqual(lineup["model_overrides"]["bulk_worker"], "claude_sub:claude-haiku-5-5@high")
        with self._catalog(["low", "medium", "high", "xhigh", "max"]):
            off, on = self._bulk_slot(lineup, False), self._bulk_slot(lineup, True)
        self.assertEqual((off["upgrades"], off["highest_effort"], off["restriction"]), ([], "high", "fixed_effort"))
        self.assertEqual([(o["target"]["effort"], o["capability_upgrade"], o["role_takeover"]) for o in on["upgrades"]],
                         [("xhigh", True, False), ("max", True, False)])
        self.assertEqual((on["highest_effort"], on["restriction"], on["verified_capability"]), ("max", "", True))
        # Drift of the catalog changes the confirmed content, so an old snapshot no longer matches.
        with self._catalog(["low", "medium", "high", "xhigh"]):
            self.assertEqual(self._bulk_slot(lineup, True)["highest_effort"], "xhigh")
        self.assert_untouched()

    def test_unverified_effort_sources_never_step_up(self) -> None:
        lineup = self._lineup()
        for source in ("default", "feed", "unverifiable", ""):
            with self.subTest(source=source), self._catalog(["low", "medium", "high", "xhigh", "max"], source):
                slot = self._bulk_slot(lineup, True)
                self.assertEqual((slot["upgrades"], slot["highest_effort"]), ([], "high"), slot)
                self.assertNotEqual(slot["restriction"], "")
        self.assert_untouched()

    def test_scenes_are_normalized_like_a_launch(self) -> None:
        lineup = self._lineup()
        _, info = self._get("/api/scene-mode")
        opt = info["options"][0]
        spec = f"{opt['provider']}:{opt['model']}" + (f"@{opt['default_effort']}" if opt["default_effort"] else "")
        _, plain = self._preview({"lineup": lineup})
        status, body = self._preview({"lineup": lineup, "scenes": {"backend_bulk": {"execute": [spec]}}})
        self.assertEqual(status, 200, body)
        self.assertNotEqual(body["repair_snapshot"]["scenes_digest"], plain["repair_snapshot"]["scenes_digest"])
        sources = [s["source"] for s in body["repair_snapshot"]["plans"]["task:bulk_worker"]["authorization"]["seats"]]
        self.assertIn("scene", sources)
        # A table without any target is the same as no table.
        _, empty = self._preview({"lineup": lineup, "scenes": {"backend_bulk": {"execute": []}}})
        self.assertEqual(empty["repair_snapshot"], plain["repair_snapshot"])
        self.assert_untouched()

    def test_rejects_malformed_requests_with_explicit_errors(self) -> None:
        lineup = self._lineup()
        cases = (
            ({}, 400),
            ({"lineup": lineup, "allow_repair_effort_step_up": "true"}, 400),
            ({"lineup": lineup, "allow_repair_effort_step_up": 1}, 400),
            ({"lineup": lineup, "allow_repair_effort_step_up": None}, 400),
            ({"lineup": lineup, "mode": "overnight"}, 400),
            ({"lineup": lineup, "repair_snapshot": {}}, 400),
            ({"lineup": {"roles": {}}}, 400),
            ({"lineup": {**lineup, "roles": {**lineup["roles"], "bulk_worker": 3}}}, 400),
            ({"lineup": lineup, "scenes": {"not_a_scene": {}}}, 400),
            ({"lineup": lineup, "scenes": {"backend_core": {"execute": ["bad-spec"]}}}, 400),
        )
        for payload, expected in cases:
            with self.subTest(payload=sorted(payload)):
                self.assert_error(self._preview(payload), expected)
        self.assert_untouched()

    def test_workspace_guard_rejects_a_switched_workspace(self) -> None:
        lineup = self._lineup()
        for workspace in ({**self._workspace(), "generation": self.server.workspace_generation + 1},
                          {**self._workspace(), "path": str(self.repo / "other")}):
            status, body = self._preview({"lineup": lineup}, workspace)
            self.assertEqual((status, body.get("code")), (409, "WORKSPACE_CHANGED"), body)
        self.assert_error(self._post(f"{PREVIEW}?expected_workspace=%7B%7D", {"lineup": lineup}), 400)
        self.assert_untouched()

    def test_unready_lineup_is_refused_by_the_launch_preflight(self) -> None:
        lineup = self._lineup()
        role = next(iter(lineup["roles"]))
        bad = {**lineup, "roles": {**lineup["roles"], role: "no_such_provider"},
               "model_overrides": {**lineup["model_overrides"], role: "no_such_provider:model"}}
        status, body = self._preview({"lineup": bad})
        self.assertIn(status, (400, 409), body)
        self.assertIsInstance(body.get("error"), str)
        self.assert_untouched()

    def test_existing_run_routes_keep_their_fixed_top_level_keys(self) -> None:
        run_id = self.seed_run()
        status, body = self._get(f"/api/runs/{run_id}")
        self.assertEqual(status, 200, body)
        self.assertEqual(set(body), {"run", "milestones", "tasks", "events", "quotas", "telemetry",
                                     "human_interventions", "approval_policy", "open_decisions", "decision_blocking"})
        _, preview = self._preview({"lineup": self._lineup()})
        self.assertEqual(set(preview), {"repair_snapshot"})
        # The preview route does not shadow a run with that ID, nor add to its history.
        events = self.store.get_events(run_id, limit=-1)
        self.assertEqual(self._get(f"/api/runs/{run_id}")[1]["events"], json.loads(json.dumps(events)))
        self.assertEqual(self._get("/api/runs/repair-preview")[0], 404)

    def test_response_never_contains_credentials(self) -> None:
        secret = "sk-test-repair-preview-0123456789abcdef"
        creds = self.server.credentials_path
        assert creds is not None
        creds.parent.mkdir(parents=True, exist_ok=True)
        with patch.dict("os.environ", {"OPENAI_API_KEY": secret, "ANTHROPIC_API_KEY": secret}):
            status, body = self._preview({"lineup": self._lineup()})
        self.assertEqual(status, 200, body)
        text = json.dumps(body)
        self.assertNotIn(secret, text)
        self.assertNotIn("api_key", text.lower())
        self.assert_untouched()


if __name__ == "__main__":
    import unittest

    unittest.main()
