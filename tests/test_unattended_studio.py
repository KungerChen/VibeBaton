"""Phase 33 Studio contract over loopback, isolated Git and the real event store."""
import json
from unittest.mock import patch
from urllib.parse import urlencode

from tests import test_guided_lineage_api as lineage
from tests.readiness_fixtures import all_ready_host
from tests.test_guided_api import GuidedApiTestCase, _git
from vibebaton.schemas import RunStatus


class StudioTests(GuidedApiTestCase):
    def setUp(self):
        super().setUp()
        self.enterContext(all_ready_host())
        self.enterContext(patch("vibebaton.studio_settings.cli_scan_max_age_sec", return_value=0))
        self.ws = self._get("/api/config/roles")[1]["workspace"]
        self.query = "?" + urlencode({"expected_workspace": json.dumps(self.ws)})
        self.options = {"enabled": True, "confirm_node_budget": False}

    def config(self, **changes):
        fields = dict(enabled=True, confirm_node_budget=True, use_recommended_limits=False, expected_workspace=self.ws)
        status, _, data = self.send_json("/api/config/unattended", fields | changes, "PUT")
        return status, data

    def preview(self, **fields):
        status, result = self._post("/api/unattended/preview", dict(expected_workspace=self.ws, **fields))
        self.assertEqual(status, 200, result)
        return result

    def start(self, preview, **options):
        return self._post("/api/runs/start" + self.query, {
            "rfc_markdown": "# Studio", "launch_request_id": "start",
            "unattended": dict(options, confirmation=preview["confirmation"]),
        })

    def launch(self):
        preview = self.preview(unattended=self.options)
        status, data = self.start(preview, **self.options)
        self.assertEqual(status, 201, data)
        return data["run_id"]

    def test_default_switch_survives_enable_disable_and_refresh(self):
        defaults = dict(enabled=False, confirm_node_budget=True, use_recommended_limits=False)
        for enabled in (None, True, False, True):
            if enabled is not None:
                self.assertEqual(self.config(enabled=enabled)[0], 200)
            response = self._get("/api/config/roles")[1]
            if enabled:
                self.assertEqual(response["unattended"], dict(defaults, enabled=True))
            else:
                self.assertNotIn("unattended", response)  # Keep legacy GET response keys.
                self.assertEqual(self.preview()["settings"], defaults)

    def test_remember_recommendations_only_after_confirmed_launch(self):
        self.assertEqual(self.config()[0], 200)
        self.seed_run(RunStatus.COMPLETED)
        original = self.config_path.read_bytes()
        options = dict(use_recommended_limits=True, limits={"invocations": {"warn": 3, "stop": 7}})
        preview = self.preview(unattended=options)
        self.assertEqual(self.start({"confirmation": "stale"}, **options)[0], 409)
        self.assertEqual(self.config_path.read_bytes(), original)
        status, data = self.start(preview, **options)
        self.assertEqual(status, 201, data)
        self.assertEqual(self.store.unattended_snapshot(data["run_id"]).limits.max_invocations, 7)
        self.assertEqual(self.config_path.read_bytes(), original.replace(
            b"use_recommended_limits = false", b"use_recommended_limits = true"))
        self.assertEqual(self.preview()["settings"], dict(enabled=True, confirm_node_budget=True, use_recommended_limits=True))
        self.assertTrue(self._get("/api/config/roles")[1]["unattended"]["use_recommended_limits"])
        self.assertEqual(self.config(use_recommended_limits=False)[0], 200)
        self.assertEqual(self.start(preview, **options)[1]["run_id"], data["run_id"])
        self.assertFalse(self.preview()["settings"]["use_recommended_limits"])

    def test_disabled_launch_never_changes_project_defaults(self):
        options = dict(enabled=False, use_recommended_limits=True)
        before = self.config_path.read_bytes()
        status, data = self.start(self.preview(unattended=options), **options)
        self.assertEqual(status, 201, data)
        self.assertIsNone(self.store.unattended_snapshot(data["run_id"]))
        self.assertEqual(self.config_path.read_bytes(), before)

    def test_save_failure_reports_warning_without_duplicate_launch(self):
        self.assertEqual(self.config()[0], 200)
        options = dict(use_recommended_limits=True)
        preview = self.preview(unattended=options)
        original = self.config_path.read_bytes()
        with patch("vibebaton.web_server._replace_config_file", side_effect=OSError("read only")):
            status, data = self.start(preview, **options)
        self.assertEqual(status, 201, data)
        self.assertTrue(data["recommendation_not_saved"])
        self.assertEqual(self.config_path.read_bytes(), original)
        self.assertEqual(len(self.spawn_calls), 1)
        self.assertEqual(self.start(preview, **options)[1]["run_id"], data["run_id"])
        self.assertEqual(len(self.spawn_calls), 1)

    def test_mark_outlier_during_signoff_uses_projected_completion_only_for_comparison(self):
        rid = self.launch()
        for _ in range(3):
            self.store.log_event(rid, "role_invoked")
            self.store.log_event(rid, "role_completed")
        lineage.TestGuidedLineageApi.commit_run(self, rid, "ready.txt", "ready")
        path = f"/api/runs/{rid}"
        self.store.archive_run(rid)
        before = self.store.get_events(rid, limit=-1)
        status, error = self._post(path + "/outlier" + self.query)
        self.assertEqual((status, error.get("code")), (409, "RUN_STALE"))
        self.assertEqual(self.store.get_events(rid, limit=-1), before)
        self.store.unarchive_run(rid)
        status, diff = self._post(path + "/outlier" + self.query)
        self.assertEqual(status, 200, diff)
        self.assertEqual(diff["before"]["invocations"]["stop"], 6)
        self.assertIsNone(diff["after"]["invocations"]["stop"])
        self.assertEqual(self.store.get_run(rid)["status"], "READY_FOR_FINAL_GATE")
        self.assertEqual(self._get(path)[1]["unattended"]["outlier"], diff)
        self.assertEqual(self._post(path + "/outlier" + self.query)[1], diff)
        self.store.archive_run(rid)
        before = self.store.get_events(rid, limit=-1)
        self.assertEqual(self._post(path + "/outlier" + self.query), (200, diff))
        self.assertEqual(self.store.get_events(rid, limit=-1), before)

    def test_outlier_handles_null_lineup(self):
        rid = self.launch()
        self.store.log_event(rid, "guided_launch_selection", payload={"lineup": None})
        status, diff = self._post(f"/api/runs/{rid}/outlier" + self.query)
        self.assertEqual(status, 200, diff)
        self.assertIn("before", diff)
        self.assertIn("after", diff)

    def test_outlier_rejects_cross_workspace_run(self):
        rid = self.launch()
        with self.store._connect() as conn:
            conn.execute("UPDATE runs SET repo_path=? WHERE id=?", (str((self.repo / "other").resolve()), rid))
        with patch.object(self.server.store, "workspace", None):
            status, error = self._post(f"/api/runs/{rid}/outlier" + self.query)
        self.assertEqual(status, 400, error)
        self.assertIn("workspace", str(error).lower())

    def test_config_and_reconfirmation(self):
        legacy = dict(max_invocations=2, max_model_minutes=1.5, max_reported_cost_usd=2.0)
        self.assertEqual(self.send_json("/api/config/limits", legacy, "PUT")[2]["limits"], legacy)
        before = self.config_path.read_bytes()
        preview = self.preview(unattended=self.options)
        self.assert_error(self.config(enabled=1), 400)
        self.assert_error(self.config(extra=True), 400)
        self.assert_error(self.config(expected_workspace=dict(self.ws, generation=2)), 409)
        self.assertEqual(before, self.config_path.read_bytes())
        status, saved = self.config(use_recommended_limits=True)
        self.assertEqual(status, 200, saved)
        self.assertEqual(saved, self._get("/api/config/roles")[1]["unattended"])
        self.assertTrue(saved["use_recommended_limits"])
        self.assertEqual(self._get("/api/config/roles")[1]["limits"], legacy)
        for response in (self.start(preview, **self.options),
                         self._post("/api/runs/start" + self.query, {"rfc_markdown": "# Studio"})):
            self.assertEqual((response[0], response[1]["code"]), (409, "UNATTENDED_PREVIEW_CHANGED"))
        self.assertFalse(self.spawn_calls)
        self.assertFalse(self.store.list_runs())
        disabled = self.preview(unattended={"enabled": False})
        self.assertFalse(disabled["settings"]["enabled"])
        status, data = self.start(disabled, enabled=False)
        self.assertEqual(status, 201, data)
        self.assertIsNone(self.store.unattended_snapshot(data["run_id"]))

    def test_history_changed_even_with_explicit_override(self):
        old = self.seed_run(RunStatus.COMPLETED)
        options = dict(self.options, limits={"invocations": {"warn": 4, "stop": 7}})
        first = self.preview(unattended=options)
        for receipt in ({"cost_usd": 0}, {}):
            self.store.log_event(old, "role_invoked")
            self.store.log_event(old, "role_completed", payload=receipt)
        status, data = self.start(first, **options)
        self.assertEqual((status, data["code"]), (409, "UNATTENDED_PREVIEW_CHANGED"))
        fresh = self.preview(unattended=options)
        self.assertEqual(fresh["history_coverage"], {"total": 2, "reported": 1})
        self.assertEqual(fresh["remaining"]["invocations"], 7)
        status, data = self.start(fresh, **options)
        self.assertEqual(status, 201, data)
        marker = self.store.unattended_snapshot(data["run_id"])
        self.assertEqual(marker.limits.max_invocations, 7)
        self.assertFalse(marker.confirm_node_budget)
        self.assertEqual(self.start(first, **options)[1]["run_id"], data["run_id"])
        self.assertEqual(len(self.spawn_calls), 1)

    def test_limit_edit_waits_for_executor_and_keeps_phase_paused(self):
        original = self.config_path.read_bytes()
        rid = self.launch()
        path = f"/api/runs/{rid}/phase-limits" + self.query
        initial = {"limits": {"invocations": {"warn": 1, "stop": 2}}}
        self.assertEqual(self.send_json(path, initial, "PATCH")[0], 200)
        change = {"limits": {"invocations": {"warn": 3, "stop": 4}}}
        token = self.store.claim_run_execution(rid)
        try:
            for _ in range(2):
                self.store.log_event(rid, "role_invoked")
                self.store.log_event(rid, "role_completed")
            self.assertEqual(self.store.get_run(rid)["status"], "PAUSED")
            status, _, busy = self.send_json(path, change, "PATCH")
            self.assertEqual((status, busy.get("code")), (409, "RUN_BUSY"))
        finally:
            self.store.release_run_execution(rid, token)
        status, _, budget = self.send_json(path, change, "PATCH")
        self.assertEqual(status, 200, budget)
        self.assertEqual(budget["remaining"]["invocations"], 2)
        self.assertEqual(self.store.get_run(rid)["status"], "PAUSED")
        self.assertEqual(len(self.spawn_calls), 1)
        self.assertEqual(self.config_path.read_bytes(), original)

    def test_patch_and_revision_chain(self):
        rid = self.launch()
        base = f"/api/runs/{rid}"
        self.assertIsNone(self._get(base)[1]["unattended"]["remaining"]["rework"])
        stale = "?" + urlencode({"expected_workspace": json.dumps(dict(self.ws, generation=2))})
        path = base + "/phase-limits"
        patch = {"invocations": {"warn": 3, "stop": 6}}
        self.assertEqual(self.send_json(path + stale, {"limits": patch}, "PATCH")[0], 409)
        self.assertEqual(self._post(base + "/outlier" + stale)[0], 409)
        for bad in ({}, {"unknown": patch["invocations"]}, {"rework": {"warn": 2}},
                    {"invocations": {"warn": True, "stop": 3}}, {"rework": {"warn": 3, "stop": 3}}):
            self.assertEqual(self.send_json(path + self.query, {"limits": bad}, "PATCH")[0], 400)
        self.store.log_event(rid, "role_invoked")
        self.store.log_event(rid, "role_completed", payload={"cost_usd": 2})
        status, _, result = self.send_json(path + self.query, {"limits": patch}, "PATCH")
        self.assertEqual(status, 200, result)
        self.assertEqual(result["remaining"]["invocations"], 5)
        self.assertEqual(self.send_json(path + self.query, {"limits": {"rework": {"warn": 4, "stop": 8}}},
                                        "PATCH")[2]["limits"]["invocations"], patch["invocations"])
        result = self._get(base)[1]["unattended"]
        result = {key: result[key] for key in ("remaining", "coverage", "limits", "usage")}
        self.assertEqual(result["limits"]["rework"], {"warn": 4, "stop": 8})
        preview = self.preview(parent_run_id=rid)
        self.assertEqual(preview["limits"], result["limits"])
        self.assertTrue(preview["confirmation"])
        lineage.TestGuidedLineageApi.commit_run(self, rid, "parent.txt", "parent")
        fields = {"action": "revise", "note": "Revise"}
        status, conflict = self._post(base + "/finalize" + self.query, fields)
        self.assertEqual((status, conflict["code"]), (409, "UNATTENDED_PREVIEW_CHANGED"))
        fields["unattended"] = {"confirmation": self.preview(parent_run_id=rid)["confirmation"]}
        status, child = self._post(base + "/finalize" + self.query, fields)
        self.assertEqual(status, 200, child)
        self.assertEqual(child["unattended"], result)
        leaf = child["revision_run_id"]
        self.store.update_run_status(leaf, RunStatus.PAUSED)
        self.store.archive_run(leaf)
        before = self.store.get_events(rid, limit=-1)
        self.assertEqual(self._post(f"/api/runs/{leaf}/outlier" + self.query)[0], 409)
        self.assertEqual(self.store.get_events(rid, limit=-1), before)
        self.assertEqual(self.store.unarchive_run(leaf)["status"], "PAUSED")
        self.store.resume_run(leaf)
        self.store.log_event(leaf, "role_invoked")
        self.store.log_event(leaf, "role_completed")
        self.store.update_run_status(leaf, RunStatus.COMPLETED)
        route = f"/api/runs/{leaf}"
        status, diff = self._post(route + "/outlier" + self.query)
        self.assertEqual(status, 200, diff)
        self.assertEqual(diff["before"]["invocations"]["stop"], 4)
        self.assertIsNone(diff["after"]["invocations"]["stop"])
        self.assertEqual(self._post(base + "/outlier" + self.query)[1], diff)
        checklist = self._get(route)[1]["unattended"]
        self.assertEqual(checklist["coverage"], {"total": 2, "reported": 1})
        self.assertEqual(checklist["outlier"], diff)
        self.assertEqual(checklist["usage"]["reported_cost_usd"], 2)

    def test_revision_rechecks_usage_and_parent_inside_creation(self):
        rid = self.launch()
        lineage.TestGuidedLineageApi.commit_run(self, rid, "parent.txt", "parent")
        url = f"/api/runs/{rid}/request-changes" + self.query
        def revise(preview):
            return self._post(url, {"note": "Adjust", "unattended": {"confirmation": preview["confirmation"]}})

        first = self.preview(parent_run_id=rid)
        self.assertTrue(first["confirmation"])
        original = type(self.store).create_lineage_run
        def change_ledger(store, *args, **kwargs):
            self.store.log_event(rid, "role_invoked")
            self.store.log_event(rid, "role_completed", payload={"cost_usd": 0.5})
            return original(store, *args, **kwargs)

        with patch.object(type(self.store), "create_lineage_run", change_ledger):
            status, conflict = revise(first)
        self.assertEqual((status, conflict["code"]), (409, "UNATTENDED_PREVIEW_CHANGED"))
        self.assertEqual(self.store.get_run(rid)["status"], "READY_FOR_FINAL_GATE")
        self.assertEqual(len(self.store.list_runs()), 1)
        self.assertEqual(len(self.spawn_calls), 1)
        fresh = self.preview(parent_run_id=rid)
        self.assertNotEqual(fresh["confirmation"], first["confirmation"])
        self.assertEqual(fresh["usage"]["reported_cost_usd"], 0.5)
        status, child = revise(fresh)
        self.assertEqual(status, 200, child)
        self.assertEqual(child["unattended"]["usage"], fresh["usage"])
        self.assertEqual(child["approval_policy"]["gates"], fresh["approval_policy"]["gates"])
        self.assertEqual(len(self.spawn_calls), 2)

    def test_legacy_revision_preview_stays_disabled(self):
        status, data = self._post("/api/runs/start", {"rfc_markdown": "# Legacy"})
        self.assertEqual(status, 201, data)
        self.assertEqual(self.config()[0], 200)
        self.assertFalse(self.preview(parent_run_id=data["run_id"])["settings"]["enabled"])

    def test_reintegration_requires_review_of_actual_commit(self):
        rid = self.launch()
        source = lineage.TestGuidedLineageApi.commit_run(self, rid, "delivery.txt", "delivered")
        base = lineage.TestGuidedLineageApi.external_commit(self)
        path = f"/api/runs/{rid}"

        def approve(sha):
            return self._post(path + "/finalize" + self.query, {"action": "approve", "reviewed_merge_sha": sha})

        self.assertEqual(self._get(path)[1]["unattended"]["merge_sha"], source)
        status, data = approve(source)
        self.assertEqual((status, data["code"]), (409, "UNATTENDED_CHECKLIST_CHANGED"))
        target = data["unattended"]["merge_sha"]
        self.assertNotEqual(source, target)
        self.assertEqual(self._get(path)[1]["unattended"]["merge_sha"], target)
        self.assertEqual(_git(self.repo, "rev-parse", "main"), base)
        status, data = approve(target)
        self.assertEqual(status, 200, data)
        self.assertEqual(_git(self.repo, "rev-parse", "main"), target)

    def test_checklist_projects_scope_changes_and_intermediate_commits(self):
        rid = self.launch()

        def emit(kind, **payload):
            self.store.log_event(rid, kind, task_id="T", payload=payload)

        emit("role_invoked", role="writer", provider="p", model="a")
        emit("role_completed", cost_usd=0)
        emit("task_scope_extended", task_id="T", added_paths=["tests/a.py"])
        scope = self.store.get_events(rid)[-1]["id"]
        emit("failure_retried", source="auto_apply", task_ids=["T"], milestone_ids=[], note="flaky",
             applied={"scope_extension_event_id": scope})
        emit("role_invoked", role="writer", provider="p", model="b")
        emit("role_completed", cost_usd=0.75)
        # A milestone may share its ID with a task. Its work and retries are independent.
        self.store.log_event(rid, "role_invoked", milestone_id="T", payload=dict(role="writer", provider="p", model="c"))
        self.store.log_event(rid, "role_completed", milestone_id="T", payload=dict(cost_usd=1.25))
        emit("failure_retried", source="human", milestone_ids=["T"])
        emit("auto_retry_audit", after_sha="end", added_paths=["tests/a.py"], plan_commands_changed=True,
             changes=[dict(commit_sha="intermediate", path="tests/a.py", reasons=["test_modified"],
                           tags=["assertion_removed", "skip_added"]),
                      dict(commit_sha="intermediate", path="tests/b.py",
                           reasons=["test_deleted", "out_of_scope"], tags=[]),
                      dict(commit_sha="end", path=".baton/limits.toml", reasons=["config_changed"], tags=[])])
        self.store.log_event(rid, "auto_approved", milestone_id="M",
                             payload=dict(decision_kind="milestone_amendment", note="plan"))
        retry, approval = self._get(f"/api/runs/{rid}")[1]["unattended"]["actions"]
        self.assertEqual((retry["kind"], retry["reason"], retry["cost_usd"]), ("retry_with_scope", "flaky", 0.75))
        self.assertEqual(retry["added_paths"], ["tests/a.py"])
        self.assertEqual(retry["model_changes"], [{"from": "p:a", "to": "p:b"}])
        self.assertEqual([f["kind"] for f in retry["flags"]],
                         ["test_modified", "test_deleted", "out_of_scope", "config", "verify_cmd"])
        self.assertEqual(retry["flags"][0]["tags"], ["assertion_removed", "skip_added"])
        self.assertEqual(retry["flags"][0]["sha"], "intermediate")
        self.assertEqual((approval["node_id"], approval["kind"]), ("M", "milestone_amendment"))
        self.assertIsNone(approval["cost_usd"])
