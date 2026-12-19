"""AC24. Studio launch -> offline CLI processes -> real gates, reviews and unsigned Git delivery."""

from __future__ import annotations

import asyncio
import inspect
import json
import os
import sqlite3
import sys
import tempfile
from contextlib import closing
from pathlib import Path
from typing import Any
from unittest.mock import patch

from tests.readiness_fixtures import all_ready_host
from tests.test_guided_api import GuidedApiTestCase, _git
from vibebaton import git_ops, model_catalog, review_repair as rr, web_server
from vibebaton.db import StateStore, registered_candidates
from vibebaton.engine import OrchestrationEngine
from vibebaton.report import generate_battle_report
from vibebaton.schemas import RunStatus, SchemaValidationError

SCENE_TARGET = "codex_sub:gpt-6.1-terra@medium"
RFC = "# Greeting\n\n## Verification & Acceptance Criteria\n1. greeting.txt must contain Hello world.\n"
ROLES = {
    "tactical_planner": "gpt-6.2-astra",
    "bulk_worker": "gpt-6-luna",
    "critical_executor": "gpt-6.1-terra",
    "micro_orchestrator": "gpt-6.2-sol",
    "milestone_reviewer": "gpt-6.2-sol",
    "brainstorm_and_final_gate": "gpt-6.2-astra",
}


def provider():
    """Standalone local CLI. Read only the supplied prompt and the checkout, never engine state."""
    import json
    import os
    import sys
    from pathlib import Path

    root = Path(__file__).parent
    scenario = os.environ["WALK"]
    role = os.environ["VIBEBATON_ROLE"]
    prompt = sys.stdin.read()
    data = next((json.loads(line) for line in reversed(prompt.splitlines())
                 if line.startswith("{") and '"candidate_id"' in line), {})
    log = root / "calls.jsonl"
    calls = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
    n = 1 + sum(call["role"] == role for call in calls)
    assert sys.argv[2] == os.environ["VIBEBATON_MODEL"].split("@")[0]
    with log.open("a") as out:
        print(json.dumps(dict(run=os.environ["VIBEBATON_RUN_ID"], role=role, provider=os.environ["VIBEBATON_PROVIDER"],
                              model=os.environ["VIBEBATON_MODEL"], effort=sys.argv[1],
                              task=os.environ["VIBEBATON_TASK_ID"], candidate=data.get("candidate_id"))), file=out)

    if role == "tactical_planner":
        if scenario == "upgrade" and n == 1:
            sys.exit("Error 429: usage limit reached, retry later")
        print((root / "plan.json").read_text())
        return

    path = Path("greeting.txt")
    if role in ("bulk_worker", "critical_executor"):
        if scenario == "upgrade" and n == 1:
            Path("README.md").write_text("Forbidden")
        text = "Hello world"
        if scenario == "upgrade" and n == 2:
            text = "Broken"
        elif scenario in ("upgrade", "handoff") and not data:
            text = "Hello"
        elif data and len([c for c in calls if c["role"] == "micro_orchestrator"]) == 1:
            text = "Hello there"
        path.write_text(text + "\n")
        if data:
            print(json.dumps(dict(candidate_id=data["candidate_id"], repairs=[
                dict(id=item["id"], action="as_suggested", files=[path.name],
                     reason="Correct greeting", verification="Read greeting.txt") for item in data["must_fix"]])))
        else:
            print("Wrote greeting")
        return

    assert role in ("micro_orchestrator", "milestone_reviewer")
    if scenario == "format" and role == "micro_orchestrator" and n <= 2:
        print("{broken")
        return
    good = path.read_text().strip() == "Hello world"
    evidence = data["evidence"]
    refs = [r["id"] for r in evidence["refs"] if r["kind"] == "change"]
    required = data["required_issue_ids"]
    findings = []
    if not good and not required:
        findings.append(dict(file=path.name, line=1, category="content", tier="blocking",
                             criterion=data["criteria"][0]["id"], message="Missing world",
                             suggested_fix="Use Hello world", verification="Inspect greeting.txt"))

    def check(key):
        return dict(id=key, result="resolved" if good else "open", refs=refs[:1] or ["G1"],
                    evidence="Read greeting.txt: " + path.read_text().strip())

    print(json.dumps(dict(
        target_id=data["target_id"], candidate_id=data["candidate_id"],
        verdict="PASS" if good else "MINOR_FIX", summary="Checked greeting against RFC",
        blocking_issues=findings, issue_checks=[check(key) for key in required],
        handoff_checks=[check(item["id"]) for item in data.get("manual_handoffs", [])],
        delta_result="related" if evidence["delta_present"] else "not_applicable",
        change_checks=[dict(id=key, result="related", issue_ids=required, evidence="Greeting changed")
                       for key in evidence["suspicious_ids"]], nitpicks=[])))


class RepairWalkthroughTests(GuidedApiTestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, {
            "GIT_CONFIG_COUNT": "0", "HOME": str(self.home), "USERPROFILE": str(self.home), "APPDATA": str(self.home),
            "LOCALAPPDATA": str(self.home), "VIBEBATON_DSH_CREDENTIALS": str(self.home / "missing"),
        }))
        # Sign-Off can request a plain-language explanation on mount. Keep that outside the CLI ledger.
        os.environ["VIBEBATON_OFFLINE_BRAINSTORM"] = "1"
        for key in ("VIBEBATON_ROLE", "VIBEBATON_TASK_ID", "VIBEBATON_MILESTONE_ID", "VIBEBATON_RUN_ID"):
            os.environ.pop(key, None)
        self.enterContext(all_ready_host())
        super().setUp()
        self.start = _git(self.repo, "rev-parse", "main")
        original = model_catalog.get_model_catalog

        def catalog(*args, **kwargs):
            result = original(*args, **kwargs)
            return {**result, "models": [
                {**m, "status": "synced", "provider_listed": ["codex_sub"],
                 "provider_efforts": {"codex_sub": ["medium", "high"]},
                 "effort_sources": {"codex_sub": "cli_models"}}
                if m["id"] in ROLES.values() else m for m in result["models"]]}

        self.enterContext(patch.object(model_catalog, "get_model_catalog", side_effect=catalog))

    def _create_server(self):
        script = self.home / "provider.py"
        script.write_text(inspect.getsource(provider) + "\nprovider()\n", encoding="utf8")
        self.config_path = self.config_path.with_suffix(".json")
        self.config_path.write_text(json.dumps({
            "daemon": {"prevent_sleep_windows": False, "default_hard_timeout_sec": 30},
            "notifications": {"enabled": False}, "pricing": {"auto_sync": False},
            "diagnosis": {"auto_on_failure": False, "auto_apply": False},
            "policies": {"max_review_rejects": 2, "max_self_heal_attempts": 2},
            "providers": {"codex_sub": {"command": [sys.executable, str(script), "{effort}", "{model_name}"],
                                        "prompt_via": "stdin", "cooldown_backoff_sec": [1]}},
            "roles": {k: {"provider": "codex_sub", "model": v + "@medium"} for k, v in ROLES.items()},
        }))
        return web_server.create_server(
            self.repo, port=0, config_path=self.config_path, daemon_spawner=self.fake_spawner,
            credentials_path=self.credentials_path, assistant_config_path=self.assistant_config_path,
            provider_probe=self.provider_probe)

    def launch(self, scenario: str):
        os.environ["WALK"] = scenario
        expert = scenario == "handoff"
        gate = f'''"{sys.executable}" -c "from pathlib import Path; assert Path('greeting.txt').read_text().startswith('Hello')"'''
        task = dict(id="T1", title="Write greeting", tier="critical" if expert else "routine",
                    assignee_role="critical_executor" if expert else "bulk_worker",
                    reviewer_role="micro_orchestrator", allowed_paths=["greeting.txt"],
                    acceptance_criteria=["Use Hello world"], verify_cmd=gate)
        if scenario == "scene":
            task["domain"] = "frontend"
        plan = dict(rfc_version="1", complexity_tier="M", summary="Greeting",
                    milestones=[dict(id="M1", title="Greet", tasks=[task], gate_commands=[gate],
                                     reviewer_role="milestone_reviewer")])
        (self.home / "plan.json").write_text(json.dumps(plan))
        lineup = dict(roles={role: "codex_sub" for role in ROLES},
                      model_overrides={k: f"codex_sub:{v}@medium" for k, v in ROLES.items()})
        if expert:
            lineup["model_overrides"]["critical_executor"] = "codex_sub:gpt-6.1-terra@high"
        selection = dict(lineup=lineup, allow_repair_effort_step_up=scenario in ("upgrade", "handoff"))
        if scenario == "scene":
            # Only the frontend bulk scene has a target, and it differs from the lineup's bulk worker.
            selection["scenes"] = {"backend_bulk": {"execute": []}, "frontend_bulk": {"execute": [SCENE_TARGET]}}
        status, shown = self._post("/api/runs/repair-preview", selection)
        self.assertEqual(status, 200, shown)
        snap = shown["repair_snapshot"]
        payload = dict(**selection, repair_snapshot=snap, rfc_markdown=RFC, launch_request_id=scenario)
        if scenario == "upgrade":
            status, stale = self._post("/api/runs/start", {**payload, "allow_repair_effort_step_up": False})
            self.assertEqual(status, 409, stale)
            self.assertEqual(stale["code"], "REPAIR_PLAN_CHANGED")
        self.assertEqual(self.store.list_runs(), [])
        self.assertFalse(self.spawn_calls)
        status, created = self._post("/api/runs/start", payload)
        self.assertEqual(status, 201, created)
        self.rid = created["run_id"]
        self.url = "/api/runs/" + self.rid
        status, again = self._post("/api/runs/start", payload)
        self.assertEqual((status, again["run_id"], again["reused"]), (200, self.rid, True))
        self.assertEqual(len(self.spawn_calls), 1)
        self.assertEqual(self.events("run_created"), [{"repair_contract": 1}])
        self.assertEqual(self.events("guided_launch_selection")[0]["repair_snapshot"], snap)
        self.assertFalse(self.calls())
        self.node = rr.NodeKey(self.rid, "task", "T1")
        self.assertEqual(self.store.get_run(self.rid)["start_sha"], self.start)
        self.assertEqual(_git(self.repo, "rev-parse", "baton/runs/" + self.rid), self.start)
        self.unsigned()

    def calls(self) -> list[dict[str, Any]]:
        log = self.home / "calls.jsonl"
        return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []

    def events(self, kind):
        return [json.loads(e["payload_json"]) for e in self.store.get_events(self.rid, limit=-1)
                if e["kind"] == kind]

    def unsigned(self):
        self.assertEqual(_git(self.repo, "rev-parse", "main"), self.start)

    def execute(self, expected):
        engine = OrchestrationEngine(self.repo, self.server.loader, self.store,
                                     credentials_path=self.credentials_path)
        actual = asyncio.run(engine.execute_run(self.rid))
        self.unsigned()
        if actual in (RunStatus.FAILED, RunStatus.WAITING_HUMAN):
            self.assertEqual(_git(self.repo, "rev-parse", "baton/runs/" + self.rid), self.start)
            self.assertFalse(self.events("milestone_passed"))
        self.assertEqual(actual, expected, [(e["kind"], e["message"][:250])
                         for e in self.store.get_events(self.rid, limit=-1)[-15:]])
        self.assertEqual(self.store.get_run(self.rid)["status"], expected)
        return self.store.get_repair_state(self.node)

    def archive_and_restore(self, state: rr.NodeState) -> None:
        calls = self.calls()
        pending = self.store.list_open_decisions(self.rid)
        receipts = self.events("gate_receipt")
        self.assertTrue(receipts)
        status, body = self._post(self.url + "/archive")
        self.assertEqual(status, 200, body)
        self.assertTrue(self.store.get_run(self.rid)["archived_at"])
        backup = self.home / "archived.sqlite"
        with self.store._connect() as src, closing(sqlite3.connect(backup)) as dst:
            src.backup(dst)
        copy = StateStore(backup)
        self.assertEqual(copy.get_repair_state(self.node), state)
        for candidate in registered_candidates(state):
            git_ops.check_candidate_ref(self.repo, candidate)
        # Archived decisions remain durable but cannot be acted on until explicit restoration.
        self.assertEqual(copy.list_open_decisions(self.rid), [])
        with copy._connect() as conn:
            saved = conn.execute("SELECT * FROM run_decisions WHERE run_id=? AND status='open'", (self.rid,))
            self.assertEqual([dict(row) for row in saved], pending)
        self.assertEqual([json.loads(e["payload_json"]) for e in copy.get_events(self.rid, limit=-1)
                          if e["kind"] == "gate_receipt"], receipts)
        # Try incompatible markers only on a disposable copy, with the real ledger still present.
        for marker in ({}, {"repair_contract": 2}):
            with self.subTest(marker=marker):
                with copy._connect() as conn:
                    conn.execute("UPDATE events SET payload_json=? WHERE kind='run_created' AND run_id=?",
                                 (json.dumps(marker), self.rid))
                with self.assertRaisesRegex(SchemaValidationError, "repair_contract"):
                    copy.claim_run_execution(self.rid)
                with copy._connect() as conn:
                    self.assertEqual(conn.execute("SELECT count(*) FROM run_execution_locks").fetchone()[0], 0)
        status, body = self._post(self.url + "/unarchive")
        self.assertEqual(status, 200, body)
        self.assertIsNone(self.store.get_run(self.rid)["archived_at"])
        self.assertEqual(self.store.get_repair_state(self.node), state)
        self.assertEqual(self.store.list_open_decisions(self.rid), pending)
        self.assertEqual(self.events("gate_receipt"), receipts)
        self.assertEqual(self.calls(), calls)
        self.assertEqual(len(self.spawn_calls), 1)
        self.unsigned()

    def assert_dispatch(self, purposes: list[str]) -> None:
        calls = self.calls()
        invoked = self.events("role_invoked")
        self.assertEqual(len(calls), len(invoked))
        self.assertEqual(len(calls), len(self.events("role_completed")))
        self.assertEqual([e.get("purpose", "plan") for e in invoked], purposes)
        ids = [e["call_id"] for e in invoked if "purpose" in e]
        self.assertEqual(len(ids), len(set(ids)))
        for call, event in zip(calls, invoked, strict=True):
            with self.subTest(artifact=event["artifact_key"]):
                self.assertEqual(call["run"], self.rid)
                if "purpose" not in event:
                    self.assertTrue(event["artifact_key"].startswith("plan_attempt_"))
                    self.assertEqual((call["role"], call["task"]), ("tactical_planner", ""))
                    continue
                for field in ("role", "model", "provider"):
                    self.assertEqual(call[field], event[field])
                self.assertEqual(call["candidate"], event.get("candidate_id"))
                self.assertEqual(call["model"], ROLES[call["role"]] + "@" + call["effort"])
                if event["purpose"] in ("task_execute", "task_repair"):
                    self.assertIn(call["role"], ("bulk_worker", "critical_executor"))
                    self.assertEqual(call["task"], "T1")
                    self.assertNotEqual(call["model"].split("@")[0], ROLES["tactical_planner"])

    def delivered(self):
        state = self.execute(RunStatus.READY_FOR_FINAL_GATE)
        result = self.store.get_run(self.rid)["result_sha"]
        self.store.require_final_delivery(self.rid, result)
        with self.assertRaises(SchemaValidationError):
            self.store.require_final_delivery(self.rid, self.start)
        milestone = self.store.get_repair_state(rr.NodeKey(self.rid, "milestone", "M1"))
        for node in (state, milestone):
            self.assertFalse(node.unresolved)
            self.assertTrue(node.gate_suite.passed)
            self.assertEqual(node.gate_suite.candidate, node.candidate)
            self.assertEqual(node.reviews[-1].review.request.candidate, node.candidate)
            self.assertEqual(node.reviews[-1].effective_verdict, "PASS")
            self.assertEqual(node.candidate.tree_sha, _git(self.repo, "rev-parse", result + "^{tree}"))
        self.assertEqual(self.calls()[-1]["candidate"], milestone.candidate.candidate_id)
        self.assertEqual(self.calls()[-2]["candidate"], state.candidate.candidate_id)
        self.assertEqual(result, _git(self.repo, "rev-parse", "baton/runs/" + self.rid))
        self.assertEqual(_git(self.repo, "diff", "--name-only", "main", result), "greeting.txt")
        self.assertEqual(_git(self.repo, "show", result + ":greeting.txt"), "Hello world")
        status, detail = self._get(self.url + "/tasks/T1")
        self.assertEqual(status, 200)
        self.assertEqual(detail["status"], "PASSED")
        self.assertEqual(len(self.events("milestone_passed")), 1)
        return state

    def assert_report_counts(self, first_pass: str, rejects: int) -> None:
        """AC23: the battle report counts every accepted rejection, not the reset streak in tasks.review_reject_count."""
        rows = {"en": ("| Bulk Worker First-Pass Rate | **{}** |", "| `T1` Write greeting | routine | "),
                "zh": ("| 常规执行器首次通过率 | **{}** |", "| `T1` Write greeting | 常规 | ")}
        for lang, (rate, task) in rows.items():
            with self.subTest(lang=lang):
                report = generate_battle_report(self.store, self.rid, lang)
                self.assertIn(rate.format(first_pass), report)
                row = next(line for line in report.splitlines() if line.startswith(task))
                self.assertEqual(int(row.split("|")[6].strip()), rejects, row)

    def test_normal(self):
        self.launch("normal")
        state = self.delivered()
        self.assert_dispatch(["plan", "task_execute", "task_review", "milestone_review"])
        self.assertEqual((state.repairs_used, state.valid_rejects), (0, 0))
        self.assertFalse(self.events("task_step_up"))
        self.assert_report_counts("100.0%", 0)
        self.archive_and_restore(state)

    def test_upgrade(self):
        self.launch("upgrade")
        state = self.delivered()
        self.assert_dispatch(["plan"] * 2 + ["task_execute"] * 3 + ["task_review", "task_repair"] * 2
                             + ["task_review", "milestone_review"])
        sequence = ["quota_rate_limited", "whitelist_violation", "mechanical_gate_caught",
                    "task_review_rejected", "task_review_rejected", "task_step_up", "task_review_passed",
                    "task_passed", "milestone_passed", "ready_for_final_gate"]
        self.assertEqual([e["kind"] for e in self.store.get_events(self.rid, limit=-1)
                          if e["kind"] in sequence], sequence)
        self.assertEqual((state.repairs_used, len(state.rounds)), (2, 2))
        issue, = state.issues
        self.assertEqual([h.disposition for h in issue.history], ["new_finding", "persistent", "resolved"])
        step, = self.events("task_step_up")
        self.assertEqual((step["from"], step["to"]),
                         ("codex_sub:gpt-6-luna@medium", "codex_sub:gpt-6-luna@high"))
        fixes = [e for e in self.events("role_invoked") if e.get("purpose") == "task_repair"]
        self.assertEqual(step["call_id"], fixes[-1]["call_id"])
        self.assertEqual([e["model"] for e in fixes], ["gpt-6-luna@medium", "gpt-6-luna@high"])
        # The stored streak resets on the pass; the report must still show both rejections.
        self.assertEqual(self.store.get_tasks(self.rid)[0]["review_reject_count"], 0)
        self.assert_report_counts("0.0%", 2)

    def test_scene(self):
        # Phase 22 routing on a formal v1 launch: a frontend task writes with its confirmed frontend_bulk target.
        self.launch("scene")
        plans = self.events("guided_launch_selection")[0]["repair_snapshot"]["plans"]
        self.assertIn("task:bulk_worker:frontend", plans)
        self.assertIn("scene", [s["source"] for s in plans["task:bulk_worker:frontend"]["authorization"]["seats"]])
        self.assertNotIn("scene", [s["source"] for s in plans["task:bulk_worker"]["authorization"]["seats"]])
        self.delivered()
        execute = [e for e in self.events("role_invoked") if e.get("purpose") == "task_execute"]
        self.assertEqual([(e["role"], e["provider"], e["model"]) for e in execute],
                         [("bulk_worker", "codex_sub", "gpt-6.1-terra@medium")])
        self.assertFalse(self.events("scene_fallback"))
        frozen = next(json.loads(e["payload_json"]) for e in self.store.get_events(self.rid, limit=-1)
                      if e["kind"] == "repair_authorization")
        seats = frozen["task:T1"]["authorization"]["seats"]
        self.assertEqual([(s["source"], s["target"]["model"]) for s in seats if s["source"] == "scene"],
                         [("scene", "gpt-6.1-terra")])
        # Nothing beyond what the launch confirmed for this role and domain is authorized.
        shown = plans["task:bulk_worker:frontend"]["authorization"]["seats"]
        self.assertTrue(all(seat in shown for seat in seats), (seats, shown))

    def test_handoff(self):
        self.launch("handoff")
        state = self.execute(RunStatus.FAILED)
        self.assertEqual([i.id for i in state.unresolved], ["B001"])
        self.assertEqual((state.valid_rejects, state.repairs_used), (2, 1))
        stop = self.events("repair_routing")[-1]
        self.assertEqual((stop["status"], stop["reason"], stop["actual_target"]),
                         ("stopped", "no_eligible_upgrade", None))
        self.assertFalse(self.events("task_step_up"))
        self.assertFalse(self.events("task_passed"))
        self.assert_dispatch(["plan", "task_execute", "task_review", "task_repair", "task_review"])
        self.archive_and_restore(state)
        status, body = self._post(self.url + "/handoff", {"action": "prepare"})
        self.assertEqual(status, 200, body)
        checkout = Path(body["handoff"]["worktree_path"])
        (checkout / "greeting.txt").write_text("Hello world\n")
        _git(checkout, "add", "greeting.txt")
        _git(checkout, "commit", "-qm", "Manual correction")
        manual = _git(checkout, "rev-parse", "HEAD")
        status, body = self._post(self.url + "/handoff", {"action": "return", "rerun_failed_tasks": False})
        self.assertEqual(status, 200, body)
        self.assertEqual(body["handoff_sha"], manual)
        self.assertFalse(self.events("task_passed"))
        self.unsigned()
        verified = self.delivered()
        self.assertEqual(verified.candidate.candidate_sha, manual)
        self.assertEqual(verified.reviews[-1].review.issue_checks[0].id, "B001")
        self.assert_dispatch(["plan", "task_execute", "task_review", "task_repair", "task_review",
                              "task_review", "milestone_review"])

    def test_format(self):
        self.launch("format")
        state = self.execute(RunStatus.WAITING_HUMAN)
        self.assertEqual(state.approval.purpose, rr.ApprovalPurpose.REVIEW_RETRY)
        self.assertEqual([e["action"] for e in self.events("review_invalid")], ["correct", "wait"])
        self.assertEqual((state.repairs_used, state.valid_rejects, len(state.rounds)), (0, 0, 0))
        self.assertFalse(self.events("task_review_rejected"))
        self.assert_dispatch(["plan", "task_execute", "task_review", "task_review"])
        self.archive_and_restore(state)
        decision, = self.store.list_open_decisions(self.rid)
        status, body = self._post(self.url + "/resolve", dict(
            decision="approve", decision_id=decision["decision_id"],
            expected_policy_version=decision["policy_version"], idempotency_key="retry-review"))
        self.assertEqual(status, 200, body)
        restored = self.delivered()
        self.assertEqual(restored.candidate, state.candidate)
        self.assertEqual(len(restored.reviews), 1)
        self.assert_dispatch(["plan", "task_execute"] + ["task_review"] * 3 + ["milestone_review"])
        self.assertEqual({c["candidate"] for c in self.calls() if c["role"] == "micro_orchestrator"},
                         {state.candidate.candidate_id})
        # Invalid review outputs and their correction are not rejections.
        self.assert_report_counts("100.0%", 0)
