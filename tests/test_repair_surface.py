"""M7 Studio surface: read-only repair preview (AC08, AC23, AC25–AC27)."""

from __future__ import annotations

import json
import sys
import unittest
from dataclasses import asdict
from pathlib import Path
from typing import Any
from unittest.mock import patch
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from tests import test_cli_run_lineage as lineage_tests
from tests.readiness_fixtures import all_ready_host
from tests.test_guided_api import GuidedApiTestCase
from vibebaton import model_catalog
from vibebaton import review_repair as rr
from vibebaton.config import HotReloadConfig
from vibebaton.db import StateStore
from vibebaton.engine import OrchestrationEngine
from vibebaton.schemas import MilestoneSpec, PlanDAG, RunStatus, TaskSpec, TaskTier

PREVIEW = "/api/runs/repair-preview"
DOMAINS = ("backend", "frontend", "copy")
PLAN_KEYS = {*(f"task:{role}{suffix}" for role in ("bulk_worker", "critical_executor")
               for suffix in ("", *(f":{d}" for d in DOMAINS))), *(f"milestone:{d}" for d in ("", *DOMAINS))}
SLOT_KEYS = {"start", "upgrades", "takeovers", "fallbacks", "highest_effort", "restriction",
             "unavailable_reason", "verified_capability"}


class _RepairSurfaceCase(GuidedApiTestCase):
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

    def _effort_lineup(self) -> dict[str, Any]:
        # Match the provider and model whose effort list _catalog varies.
        lineup = self._lineup()
        lineup["roles"]["bulk_worker"] = "claude_sub"
        lineup["model_overrides"]["bulk_worker"] = "claude_sub:claude-haiku-5-5@high"
        return lineup

    def _workspace(self) -> dict[str, Any]:
        return {"path": str(self.server.repo_path), "generation": self.server.workspace_generation}

    def _preview(self, payload: dict[str, Any], workspace: dict[str, Any] | None = None) -> tuple[int, Any]:
        path = PREVIEW if workspace is None else f"{PREVIEW}?expected_workspace={quote(json.dumps(workspace))}"
        return self._post(path, payload)

    def _engine_plans(self, overrides: dict[str, str], allow: bool) -> dict[str, Any]:
        engine = OrchestrationEngine(self.server.repo_path, self.server.loader, self.store,
                                     credentials_path=self.server.credentials_path)
        plans = {f"task:{role}" + (f":{domain}" if domain else ""): asdict(engine.preview_repair(
            task=TaskSpec(id=f"preview-{role}", title=role, tier=tier, assignee_role=role, domain=domain),
            overrides=overrides, allow_repair_effort_step_up=allow))
            for role, tier in (("bulk_worker", TaskTier.ROUTINE), ("critical_executor", TaskTier.CRITICAL))
            for domain in (None, *DOMAINS)}
        for domain in ("", *DOMAINS):
            plans["milestone:" + domain] = asdict(engine.preview_repair(
                task=None, overrides=overrides, domain=domain, allow_repair_effort_step_up=allow))
        return plans

    def assert_untouched(self) -> None:
        self.assertIsNone(self.store.get_latest_run())
        self.assertFalse((self.repo / ".baton" / "runs").exists())
        self.invoke.assert_not_called()
        self.spawn.assert_not_called()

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


class RepairPreviewApiTests(_RepairSurfaceCase):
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

    def _bulk_slot(self, lineup: dict[str, Any], allow: bool) -> dict[str, Any]:
        status, body = self._preview({"lineup": lineup, "allow_repair_effort_step_up": allow})
        self.assertEqual(status, 200, body)
        slot = body["repair_snapshot"]["plans"]["task:bulk_worker"]["slots"][0]
        self.assertEqual(slot["start"], {"role": "bulk_worker", "provider": "claude_sub",
                                         "model": "claude-haiku-5-5", "effort": "high", "speed": ""})
        return slot

    def test_fixed_lineup_steps_up_effort_only_after_opt_in(self) -> None:
        lineup = self._effort_lineup()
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
        lineup = self._effort_lineup()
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


START = "/api/runs/start"
RFC = "# Build feature\n\n## Goals\n- A\n- B\n- C\n"


class RepairLaunchApiTests(_RepairSurfaceCase):
    """M7 formal creation: version marker, launch authorization and replay (AC22, AC23, AC27)."""

    def _start(self, lineup: dict[str, Any], **extra: Any) -> tuple[int, Any]:
        return self._post(START, {"rfc_markdown": RFC, "lineup": lineup, **extra})

    def _snapshot(self, lineup: dict[str, Any], allow: bool) -> dict[str, Any]:
        status, body = self._preview({"lineup": lineup, "allow_repair_effort_step_up": allow})
        self.assertEqual(status, 200, body)
        return body["repair_snapshot"]

    def _events(self, run_id: str, kind: str) -> list[dict[str, Any]]:
        return [json.loads(e["payload_json"]) for e in self.store.get_events(run_id, limit=-1) if e["kind"] == kind]

    def _runs(self) -> list[dict[str, Any]]:
        return self.store.list_runs()

    def test_confirmed_launch_saves_marker_switch_and_snapshot_once(self) -> None:
        lineup = self._lineup()
        with self._catalog(["low", "medium", "high", "xhigh"]):
            shown = self._snapshot(lineup, True)
            status, body = self._start(lineup, allow_repair_effort_step_up=True, repair_snapshot=shown,
                                       launch_request_id="launch-1")
            self.assertEqual(status, 201, body)
            run_id = body["run_id"]
            # A replay of the successful request returns the first result and writes nothing new.
            altered = {**shown, "allow_repair_effort_step_up": False}
            for replay in ({"allow_repair_effort_step_up": True, "repair_snapshot": shown},
                           {"allow_repair_effort_step_up": False, "repair_snapshot": altered}, {}):
                with self.subTest(replay=sorted(replay)):
                    status, again = self._start(lineup, launch_request_id="launch-1", **replay)
                    self.assertEqual((status, again["run_id"], again["reused"]), (200, run_id, True), again)
        self.assertEqual([r["id"] for r in self._runs()], [run_id])
        self.assertEqual(self._events(run_id, "run_created"), [{"repair_contract": 1}])
        self.assertEqual(self.store.repair_contract(run_id), rr.Contract.V1)
        (selection,) = self._events(run_id, "guided_launch_selection")
        self.assertIs(selection["allow_repair_effort_step_up"], True)
        self.assertEqual(selection["repair_snapshot"], shown)
        self.assertEqual(len(self.spawn_calls), 1)

    def test_old_client_without_confirmation_keeps_the_conservative_baseline(self) -> None:
        lineup = self._lineup()
        with self._catalog(["low", "medium", "high", "xhigh"]):
            baseline = self._snapshot(lineup, False)
            for extra in ({}, {"allow_repair_effort_step_up": False}):
                with self.subTest(extra=extra):
                    status, body = self._start(lineup, **extra)
                    self.assertEqual(status, 201, body)
                    (selection,) = self._events(body["run_id"], "guided_launch_selection")
                    self.assertIs(selection["allow_repair_effort_step_up"], False)
                    self.assertEqual(selection["repair_snapshot"], baseline)
                    slot = selection["repair_snapshot"]["plans"]["task:bulk_worker"]["slots"][0]
                    self.assertEqual((slot["upgrades"], slot["restriction"]), ([], "fixed_effort"))
                    self.store.update_run_status(body["run_id"], RunStatus.FAILED)

    def test_invalid_repair_fields_are_400_and_create_nothing(self) -> None:
        lineup = self._lineup()
        shown = self._snapshot(lineup, True)
        plan = shown["plans"]["task:bulk_worker"]
        broken_plan = {**plan, "slots": [{**plan["slots"][0], "start": {"role": "bulk_worker"}}]}
        cases = {
            "string switch": {"lineup": lineup, "allow_repair_effort_step_up": "true", "repair_snapshot": shown},
            "number switch": {"lineup": lineup, "allow_repair_effort_step_up": 1, "repair_snapshot": shown},
            "null switch": {"lineup": lineup, "allow_repair_effort_step_up": None},
            "on without snapshot": {"lineup": lineup, "allow_repair_effort_step_up": True},
            "null snapshot": {"lineup": lineup, "repair_snapshot": None},
            "list snapshot": {"lineup": lineup, "allow_repair_effort_step_up": True, "repair_snapshot": [shown]},
            "extra key": {"lineup": lineup, "allow_repair_effort_step_up": True,
                          "repair_snapshot": {**shown, "generated_at": "now"}},
            "missing plans": {"lineup": lineup, "allow_repair_effort_step_up": True,
                              "repair_snapshot": {k: v for k, v in shown.items() if k != "plans"}},
            "empty plans": {"lineup": lineup, "allow_repair_effort_step_up": True, "repair_snapshot": {**shown, "plans": {}}},
            "bad target": {"lineup": lineup, "allow_repair_effort_step_up": True,
                           "repair_snapshot": {**shown, "plans": {**shown["plans"], "task:bulk_worker": broken_plan}}},
            "bool version": {"lineup": lineup, "allow_repair_effort_step_up": True, "repair_snapshot": {**shown, "version": True}},
            "switch without lineup": {"role_providers": lineup["roles"], "allow_repair_effort_step_up": False},
            "snapshot without lineup": {"role_providers": lineup["roles"], "repair_snapshot": shown},
        }
        for name, payload in cases.items():
            with self.subTest(case=name):
                self.assert_error(self._post(START, {"rfc_markdown": RFC, "launch_request_id": name, **payload}), 400)
        self.assertEqual(self._runs(), [])
        self.assertEqual(self.spawn_calls, [])
        self.assertFalse(any((self.repo / ".baton" / "ui_rfcs").glob("*.md")))

    def test_changed_authorization_is_409_with_a_new_preview_and_no_run(self) -> None:
        lineup = self._effort_lineup()
        with self._catalog(["low", "medium", "high"]):
            shown = self._snapshot(lineup, True)
            off = self._snapshot(lineup, False)
        tampered = json.loads(json.dumps(shown))
        tampered["plans"]["task:bulk_worker"]["slots"][0]["highest_effort"] = "max"
        reordered = json.loads(json.dumps(shown))
        seats = reordered["plans"]["milestone:"]["authorization"]["seats"]
        reordered["plans"]["milestone:"]["authorization"]["seats"] = seats[::-1]
        cases = {
            # The catalog gained XHigh after the user saw High as the ceiling.
            "new effort": (shown, True, ["low", "medium", "high", "xhigh"], "xhigh"),
            # The switch was ticked after an "off" preview, or untick an "on" preview.
            "switch on": (off, True, ["low", "medium", "high"], "high"),
            "switch off": (shown, False, ["low", "medium", "high"], "high"),
            "tampered ceiling": (tampered, True, ["low", "medium", "high"], "high"),
            "workspace": ({**shown, "workspace": {**shown["workspace"], "generation": shown["workspace"]["generation"] + 1}},
                          True, ["low", "medium", "high"], "high"),
            "lineup digest": ({**shown, "lineup_digest": "0" * 64}, True, ["low", "medium", "high"], "high"),
        }
        if seats != seats[::-1]:
            cases["fallback order"] = (reordered, True, ["low", "medium", "high"], "high")
        for name, (snapshot, allow, efforts, highest) in cases.items():
            with self.subTest(case=name), self._catalog(efforts):
                status, body = self._start(lineup, allow_repair_effort_step_up=allow, repair_snapshot=snapshot,
                                           launch_request_id=f"drift-{name}")
                self.assertEqual((status, body.get("code")), (409, "REPAIR_PLAN_CHANGED"), body)
                fresh = body["repair_snapshot"]
                self.assertIs(fresh["allow_repair_effort_step_up"], allow)
                self.assertEqual(fresh, self._snapshot(lineup, allow))
                self.assertEqual(fresh["plans"]["task:bulk_worker"]["slots"][0]["highest_effort"], highest)
        self.assertEqual(self._runs(), [])
        self.assertEqual(self.spawn_calls, [])
        self.invoke.assert_not_called()
        # The same request ID can then launch with the new preview.
        with self._catalog(["low", "medium", "high", "xhigh"]):
            fresh = self._snapshot(lineup, True)
            status, body = self._start(lineup, allow_repair_effort_step_up=True, repair_snapshot=fresh,
                                       launch_request_id="drift-new effort")
        self.assertEqual(status, 201, body)

    def _freeze(self, run_id: str, efforts: list[str]) -> dict[str, Any]:
        plan = PlanDAG("v1", "S", [MilestoneSpec("M1", "Work", tasks=[
            TaskSpec(id="T1", title="Bulk work", tier=TaskTier.ROUTINE, assignee_role="bulk_worker")])])
        self.store.register_plan(run_id, plan)
        engine = OrchestrationEngine(self.server.repo_path, self.server.loader, self.store,
                                     credentials_path=self.server.credentials_path)
        with self._catalog(efforts):
            return engine._repair_snapshots(run_id)

    def test_each_node_freezes_against_its_own_role_and_domain(self) -> None:
        """Scene seats of every domain and custom execution roles survive the freeze (Phase 22, AC08)."""
        lineup = self._lineup()
        bulk = lineup["model_overrides"]["bulk_worker"]
        provider = bulk.partition(":")[0]
        with self.config_path.open("a", encoding="utf-8") as config:
            config.write(f'\n[roles.docs_writer]\nprovider = "{provider}"\nmodel = "{bulk.partition(":")[2]}"\n')
        self.server.loader.reload(force=True)
        lineup = {"roles": {**lineup["roles"], "docs_writer": provider},
                  "model_overrides": {**lineup["model_overrides"], "docs_writer": bulk}}
        _, info = self._get("/api/scene-mode")
        spec = next(f"{o['provider']}:{o['model']}" + (f"@{o['default_effort']}" if o["default_effort"] else "")
                    for o in info["options"] if f"{o['provider']}:{o['model']}" != bulk.partition("@")[0])
        scenes = {"frontend_bulk": {"execute": [spec]}, "copy_core": {"execute": [spec]}}
        status, body = self._preview({"lineup": lineup, "scenes": scenes})
        self.assertEqual(status, 200, body)
        shown = body["repair_snapshot"]

        def scene_models(seats: list[dict[str, Any]]) -> list[str]:
            return [s["target"]["model"] for s in seats if s["source"] == "scene"]

        plans = shown["plans"]
        self.assertIn("task:docs_writer", plans)
        self.assertNotIn("task:tactical_planner", plans)
        model = spec.partition(":")[2].partition("@")[0]
        for key, expected in (("task:bulk_worker:frontend", [model]), ("task:bulk_worker:backend", []),
                              ("task:bulk_worker", []), ("task:critical_executor:copy", [model]),
                              ("task:critical_executor:frontend", [])):
            with self.subTest(plan=key):
                self.assertEqual(scene_models(plans[key]["authorization"]["seats"]), expected)
        status, started = self._start(lineup, scenes=scenes, allow_repair_effort_step_up=False, repair_snapshot=shown)
        self.assertEqual(status, 201, started)
        run_id = started["run_id"]
        plan = PlanDAG("v1", "S", [MilestoneSpec("M1", "Work", tasks=[
            TaskSpec(id="T1", title="UI", tier=TaskTier.ROUTINE, assignee_role="bulk_worker", allowed_paths=["web/**"]),
            TaskSpec(id="T2", title="API", tier=TaskTier.ROUTINE, assignee_role="bulk_worker", allowed_paths=["src/**"]),
            TaskSpec(id="T3", title="Copy", tier=TaskTier.CRITICAL, assignee_role="critical_executor", domain="copy"),
            TaskSpec(id="T4", title="Docs", tier=TaskTier.ROUTINE, assignee_role="docs_writer"),
        ])])
        self.store.register_plan(run_id, plan)
        engine = OrchestrationEngine(self.server.repo_path, self.server.loader, self.store,
                                     credentials_path=self.server.credentials_path)
        frozen = json.loads(json.dumps(engine._repair_snapshots(run_id)))
        self.assertEqual(scene_models(frozen["task:T1"]["authorization"]["seats"]), [model])
        self.assertTrue(any(s["start"]["model"] == model for s in frozen["task:T1"]["slots"]))
        self.assertEqual(scene_models(frozen["task:T2"]["authorization"]["seats"]), [])
        self.assertEqual(scene_models(frozen["task:T3"]["authorization"]["seats"]), [model])
        docs = frozen["task:T4"]["authorization"]["seats"]
        self.assertTrue(docs)
        self.assertEqual({s["target"]["role"] for s in docs if s["purpose"] == "execute"}, {"docs_writer"})
        for key in ("milestone:", "milestone:frontend", "milestone:copy"):
            with self.subTest(milestone=key):
                self.assertEqual(frozen[key]["slots"], plans[key]["slots"])
        # Nothing outside the confirmation of the node's own role and domain is authorized.
        for task, key in (("T1", "task:bulk_worker:frontend"), ("T2", "task:bulk_worker:backend"),
                          ("T3", "task:critical_executor:copy"), ("T4", "task:docs_writer:backend")):
            with self.subTest(task=task):
                confirmed = plans[key]["authorization"]["seats"]
                self.assertTrue(all(s in confirmed for s in frozen["task:" + task]["authorization"]["seats"]))

    def test_runtime_catalog_changes_only_narrow_the_confirmed_path(self) -> None:
        lineup = self._effort_lineup()
        with self._catalog(["low", "medium", "high", "xhigh"]):
            shown = self._snapshot(lineup, True)
            status, body = self._start(lineup, allow_repair_effort_step_up=True, repair_snapshot=shown)
        self.assertEqual(status, 201, body)
        # Max appears after the launch; it was never confirmed.
        frozen = self._freeze(body["run_id"], ["low", "medium", "high", "xhigh", "max"])
        slot = next(s for s in frozen["task:T1"]["slots"] if s["start"]["effort"] == "high")
        self.assertIs(frozen["task:T1"]["authorization"]["allow_repair_effort_step_up"], True)
        self.assertEqual([o["target"]["effort"] for o in slot["upgrades"] if o["capability_upgrade"]
                          and o["target"]["model"] == slot["start"]["model"]], ["xhigh"])
        self.assertEqual(slot["highest_effort"], "xhigh")
        # Removing the confirmed XHigh leaves High as the end of the path.
        self.store.update_run_status(body["run_id"], RunStatus.FAILED)
        with self._catalog(["low", "medium", "high", "xhigh"]):
            shown = self._snapshot(lineup, True)
            status, body = self._start(lineup, allow_repair_effort_step_up=True, repair_snapshot=shown)
        frozen = self._freeze(body["run_id"], ["low", "medium", "high"])
        slot = next(s for s in frozen["task:T1"]["slots"] if s["start"]["effort"] == "high")
        self.assertEqual([o for o in slot["upgrades"] if o["target"]["effort"] == "xhigh"], [])

    def test_new_capability_cannot_borrow_another_seats_authority(self) -> None:
        lineup = self._lineup()
        with self._catalog(["low", "medium", "high", "xhigh"]):
            shown = self._snapshot(lineup, True)
            status, body = self._start(lineup, allow_repair_effort_step_up=True, repair_snapshot=shown)
        self.assertEqual(status, 201, body)
        before = shown["plans"]["task:bulk_worker"]["slots"]
        primary = before[0]
        expert = next(s for s in before if s["start"]["role"] == "critical_executor")
        self.assertFalse(expert["verified_capability"])
        self.assertFalse(primary["takeovers"])
        self.assertNotIn(expert["start"], primary["fallbacks"])

        # The expert existed, but this handoff was not offered when the user confirmed the launch.
        real = model_catalog.get_model_catalog

        def declared(*args: Any, **kwargs: Any) -> dict[str, Any]:
            data = real(*args, **kwargs)
            return {**data, "models": [
                {**m, "effort_sources": {**m["effort_sources"], expert["start"]["provider"]: "cli_declared"}}
                if m["id"] == expert["start"]["model"] else m for m in data["models"]]}

        with patch("vibebaton.model_catalog.get_model_catalog", side_effect=declared):
            live = self._engine_plans(lineup["model_overrides"], True)["task:bulk_worker"]["slots"][0]
            self.assertIn(expert["start"], [o["target"] for o in live["takeovers"]])
            frozen = self._freeze(body["run_id"], ["low", "medium", "high", "xhigh"])
        slots = json.loads(json.dumps(frozen["task:T1"]["slots"]))
        actual = slots[0]
        self.assertFalse(next(s for s in slots if s["start"] == expert["start"])["verified_capability"])
        self.assertEqual(actual["takeovers"], primary["takeovers"])
        self.assertEqual(actual["fallbacks"], primary["fallbacks"])
        self.assertEqual(actual["upgrades"], primary["upgrades"])

    def test_unconfirmed_runs_and_revisions_never_step_up_fixed_seats(self) -> None:
        lineup = self._lineup()
        with self._catalog(["low", "medium", "high", "xhigh"]):
            shown = self._snapshot(lineup, True)
            status, body = self._start(lineup, allow_repair_effort_step_up=True, repair_snapshot=shown)
        self.assertEqual(status, 201, body)
        parent = body["run_id"]
        self.store.update_run_status(parent, RunStatus.PAUSED)
        self.store.set_run_result_sha(parent, self.store.get_run(parent)["start_sha"])
        rfc = self.repo / ".baton" / "revision.md"
        rfc.write_text(RFC, encoding="utf-8")
        engine = OrchestrationEngine(self.server.repo_path, self.server.loader, self.store,
                                     credentials_path=self.server.credentials_path)
        # The revision route builds its own selection without the parent's switch or snapshot.
        child = engine.create_run(rfc, parent_run_id=parent, model_overrides=lineup["model_overrides"],
                                  guided_launch_selection={"lineup": lineup, "preset": None})
        self.assertEqual(self._events(child, "run_created"), [{"repair_contract": 1}])
        self.assertEqual(engine._launch_repair_authorization(child), (False, None))
        frozen = self._freeze(child, ["low", "medium", "high", "xhigh"])
        self.assertIs(frozen["task:T1"]["authorization"]["allow_repair_effort_step_up"], False)
        slot = next(s for s in frozen["task:T1"]["slots"] if s["start"]["role"] == "bulk_worker")
        self.assertEqual((slot["restriction"], [o for o in slot["upgrades"] if o["capability_upgrade"]]),
                         ("fixed_effort", []))
        with self.store._connect() as conn:
            self.assertIsNone(conn.execute("SELECT 1 FROM review_repair_state WHERE run_id=?", (child,)).fetchone())


class CliAndMcpCreationTests(unittest.TestCase):
    """CLI and MCP keep their parameters; new runs are version 1 with the switch off (AC22, AC23)."""

    def test_cli_and_mcp_create_version_one_runs_without_step_up(self) -> None:
        case = lineage_tests.LaunchLineageTests("test_cli_launch_uses_advanced_main_from_dev_checkout")
        case.enterContext = self.enterContext
        case.setUp()
        case.init_git()
        case.git("commit", "-qm", "Base", "--allow-empty")
        plan = case.write_plan()
        code, stderr = case.cli_run("--plan", plan.name)
        self.assertEqual(code, 0, stderr)
        store = StateStore(case.db_path)
        (first,) = store.list_runs()
        store.update_run_status(first["id"], RunStatus.FAILED)
        is_error, message = case.mcp_start(plan_path=plan.name)
        self.assertFalse(is_error, message)
        second = json.loads(message)["run_id"]
        engine = OrchestrationEngine(case.repo, HotReloadConfig(case.config), store)
        for run_id in (first["id"], second):
            with self.subTest(run_id=run_id):
                created = [json.loads(e["payload_json"]) for e in store.get_events(run_id, limit=-1)
                           if e["kind"] == "run_created"]
                self.assertEqual(created, [{"repair_contract": 1}])
                self.assertEqual(store.repair_contract(run_id), rr.Contract.V1)
                self.assertEqual(engine._launch_repair_authorization(run_id), (False, None))


if __name__ == "__main__":
    unittest.main()
