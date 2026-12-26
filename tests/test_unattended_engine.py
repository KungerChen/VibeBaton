"""Phase 33 §2–4. Real worktrees, scripted providers and injected gate faults."""

import asyncio
import json
from contextlib import nullcontext
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from tests.readiness_fixtures import all_ready_host
from tests.test_failure_actions import PinnedKeysCase, pinned_plan, verdict
from tests.test_unattended_diagnosis import _DiagnosisCase
from vibebaton import diagnosis, web_server
from vibebaton.cli_runner import CLIResult
from vibebaton.db import DecisionConflictError
from vibebaton.gates import GateCommandResult, run_gate_command as REAL_GATE
from vibebaton.git_ops import MergeConflictError, _run_git, resolve_ref_sha
from vibebaton.schemas import RunStatus, SchemaValidationError
from vibebaton.unattended import PhaseLimits


class DiagnosisAttentionTests(_DiagnosisCase):
    def test_diagnosis_stop_explains_how_to_resume(self):
        self.diagnose(calls=1)
        self.assertIn("高于实际用量", self.payloads("human_attention_required")[-1]["action_hint"])


class _EngineCase(PinnedKeysCase):
    def setUp(self):
        super().setUp()
        self.enterContext(all_ready_host())
        self.plan = pinned_plan("check")
        self.config = json.loads(self.config_path.read_text(encoding="utf-8"))
        self.config["unattended"] = {"enabled": True}
        self.config["policies"] = {"max_quota_sleep_sec": 1}
        self.calls = []
        self.faults = {}
        self.enterContext(patch("vibebaton.engine.run_provider_cli", self.dispatch))
        self.enterContext(patch("vibebaton.gates.run_gate_command", self.gate))

    async def gate(self, command, workdir, **kwargs):
        return GateCommandResult(command, True, 0, "", "", 1)

    async def dispatch(self, provider, **kwargs):
        role = kwargs["extra_env"]["VIBEBATON_ROLE"]
        self.calls.append((role, provider.name))
        if failure := self.faults.get((role, provider.name)):
            return failure
        return await self.cli(provider, **kwargs)

    def launch(self, *, gates=None, fixed_writer=False, limit=None):
        self.write_plan(self.plan)
        self.config_path.write_text(json.dumps(self.config), encoding="utf-8")
        engine = self.engine()
        # Tests with exact gate-attempt counts must not depend on the host's upgrade ladder.
        overrides = {"critical_executor": "codex_sub:gpt-6.2-sol@max"} if fixed_writer else None
        self.rid = engine.create_run(".baton/00_RFC.md", plan_path=self.plan_path, model_overrides=overrides)
        if limit is not None:
            self.store.update_phase_limits(self.rid, PhaseLimits(limit, 0, 0, 0))
        if gates is not None:
            self.store.append_policy_baseline(self.rid, gates, None, None)
        return asyncio.run(engine.execute_run(self.rid))

    def waiting(self, status, kind, text):
        self.assertEqual(status, RunStatus.WAITING_HUMAN, self.store.get_run(self.rid)["summary"])
        [decision] = self.store.list_open_decisions(self.rid)
        self.assertEqual(decision["decision_kind"], kind)
        self.assertIn(text, self.store.get_run(self.rid)["human_prompt"])
        self.assertFalse(self.events(self.rid, "failure_retried"))


class _MandatoryStops:
    def test_three_milestones_then_human_merge(self):
        first = self.plan.milestones[0]
        for i in (2, 3):
            self.plan.milestones.append(replace(first, id=f"M{i}", tasks=[replace(first.tasks[0], id=f"T{i}")]))
        self.assertEqual(self.launch(), RunStatus.READY_FOR_FINAL_GATE)
        rid = self.rid
        self.assertEqual(len(self.events(rid, "milestone_passed")), 3)
        self.assertFalse(self.events(rid, "waiting_human_decision"))
        self.assertEqual(len(self.events(rid, "ready_for_final_gate")), 1)
        store = self.store
        run = self.engine().finalize_run(rid)
        self.assertEqual(resolve_ref_sha(self.repo, "main"), run["start_sha"])
        token = store.claim_run_execution(rid)
        try:
            web_server._continue_lineage_approval(
                self.repo, store, [run], run, [], self.repo / ".baton/worktrees", 10, None, token,
                note="approved", base_head=run["start_sha"], result_sha=run["result_sha"], commit_guard=nullcontext())
        finally:
            store.release_run_execution(rid, token)
        self.assertEqual(resolve_ref_sha(self.repo, "main"), run["result_sha"])
        self.assertEqual([e["actor"] for e in self.events(rid, "final_gate_approved")], ["human"])

    def test_auth_expired(self):
        self.faults["critical_executor", "codex_sub"] = CLIResult("auth_failed", 1, "", "", 1, [])
        self.waiting(self.launch(), "general", "认证过期")

    def test_phase_stop_blocks_diagnosis_and_resume(self):
        self.assertEqual(self.launch(limit=1), RunStatus.PAUSED)
        self.assertEqual(len(self.events(self.rid, "limit_reached")), 1)
        self.assertFalse(self.store.list_open_decisions(self.rid))
        self.assertEqual(asyncio.run(self.engine()._after_run_failed(self.rid)), RunStatus.PAUSED)
        self.assertEqual(len(self.calls), 1)

    def test_uncertain_diagnosis(self):
        self.cli.reply = verdict("undetermined", {"kind": "retry"})
        self.faults["critical_executor", "codex_sub"] = CLIResult("error", 1, "", "temporary", 1, [])
        self.assertEqual(self.launch(), RunStatus.FAILED)
        self.assertFalse(self.events(self.rid, "failure_retried"))
        self.assertEqual(self.payloads(self.rid, diagnosis.COMPLETED)[0]["category"], "undetermined")
        self.assertIn("不确定", self.payloads(self.rid, "attention_delivery")[-1]["message"])

    def test_gate_environment(self):
        error = GateCommandResult("check", False, 127, "", "", 1, environment_error="missing binary")
        with patch("vibebaton.gates.run_gate_command", return_value=error):
            self.waiting(self.launch(), "general", "missing binary")

    def test_receipt_error_cannot_be_retried_as_transient(self):
        self.cli.reply = verdict("transient", {"kind": "retry"})
        with patch("vibebaton.evidence.index_gate_suite", side_effect=SchemaValidationError("changed receipt")):
            self.assertEqual(self.launch(), RunStatus.FAILED)
        self.assertFalse(self.events(self.rid, "failure_retried"))
        self.assertEqual(self.payloads(self.rid, "repair_stopped")[0]["reason"], "changed receipt")

    def test_merge_conflict(self):
        conflict = MergeConflictError("source", "target", ["src/api.py"], reason="attempts exhausted")
        with patch("vibebaton.engine.prepare_candidate_merge", side_effect=conflict), patch(
            "vibebaton.engine.merge_branch_with_resolver", side_effect=conflict
        ):
            self.waiting(self.launch(), "merge_conflict", "attempts exhausted")

    def add_fallback(self, role, kind, *, exhaust):
        seat = self.config["roles"][role]
        provider = seat["provider"]
        backup = provider + "_second"
        self.config["providers"][backup] = self.config["providers"][provider]
        seat["fallback"] = [{"provider": backup, "model": seat["model"]}]
        failure = CLIResult("rate_limited", 1, "", "", 1, [], quota_kind=kind, retry_after_sec=600)
        self.faults[role, provider] = failure
        if exhaust:
            self.faults[role, backup] = failure

    def test_execution_and_review_fallback_do_not_spend_retry(self):
        self.add_fallback("critical_executor", "billing_exhausted", exhaust=False)
        self.add_fallback("milestone_reviewer", "window_cooldown", exhaust=False)
        self.assertEqual(self.launch(), RunStatus.READY_FOR_FINAL_GATE)
        self.assertEqual([p for _, p in self.calls], ["codex_sub", "codex_sub_second", "agy_sub", "agy_sub_second"])
        self.assertFalse(self.events(self.rid, "failure_retried"))

    def test_exhausted_execution_fallback(self):
        self.add_fallback("critical_executor", "window_cooldown", exhaust=True)
        self.waiting(self.launch(), "general", "执行席位冷却")
        self.assertEqual(len(self.calls), 2)

    def test_exhausted_review_fallback(self):
        self.add_fallback("milestone_reviewer", "billing_exhausted", exhaust=True)
        self.waiting(self.launch(), "general", "评审席位余额耗尽")
        self.assertEqual(len(self.calls), 3)
        self.assertFalse(self.events(self.rid, "milestone_fix_round"))


class MandatoryStopsOffTests(_MandatoryStops, _EngineCase):
    def launch(self, **kwargs):
        self.config["unattended"]["confirm_node_budget"] = False
        return super().launch(gates=["final_merge"], **kwargs)


class EngineTests(_MandatoryStops, _EngineCase):
    def amendment(self, gates, *, follow_up=False, **fields):
        original = self.dispatch

        async def amend(provider, **kwargs):
            result = await original(provider, **kwargs)
            role = kwargs["extra_env"]["VIBEBATON_ROLE"]
            if role == "critical_executor" and len(self.cli.prompts) == 2:
                api = Path(kwargs["workdir"]) / "src/api.py"
                api.write_text(api.read_text(encoding="utf-8") + "# Clarified\n", encoding="utf-8")
            if role == "milestone_reviewer":
                data = json.loads(result.stdout)
                data.update(verdict="PLAN_AMENDMENT", summary="Clarify goal", **fields)
                if follow_up and len(self.cli.prompts) > 1:
                    data.update(changes_rfc=True, summary="Change the RFC")
                return replace(result, stdout=json.dumps(data))
            return result

        with patch("vibebaton.engine.run_provider_cli", amend):
            return self.launch(gates=gates)

    def test_amendment_unknown_requires_human_even_after_policy_change(self):
        self.waiting(self.amendment(["final_merge"]), "milestone_amendment", "Clarify goal")
        with self.assertRaises(ValueError):
            self.store.resolve_decision(self.rid, "approve", source="policy_apply")
        self.assertFalse(self.events(self.rid, "auto_approved"))

    def test_rfc_amendment_cannot_be_exempted(self):
        self.waiting(self.amendment(None, changes_rfc=True), "milestone_amendment", "Clarify goal")
        changed = self.store.append_policy_baseline(self.rid, ["final_merge"], None, None, include_decisions=True)
        self.assertEqual(changed["newly_exempt_decision_ids"], [])
        with self.assertRaises(ValueError):
            self.store.resolve_decision(self.rid, "approve", source="policy_apply")
        self.store.resolve_decision(self.rid, "reject")
        self.waiting(asyncio.run(self.engine().resume_run(self.rid)), "milestone_amendment", "Clarify goal")
        self.assertEqual([p["reason"] for p in self.payloads(self.rid, "waiting_human_decision")], ["rfc_change"] * 2)

    def test_ordinary_amendment_uses_current_policy(self):
        self.waiting(self.amendment(None, changes_rfc=False), "milestone_amendment", "Clarify goal")
        changed = self.store.append_policy_baseline(self.rid, ["final_merge"], None, None, include_decisions=True)
        self.assertEqual(len(changed["newly_exempt_decision_ids"]), 1)
        self.store.resolve_decision(self.rid, "approve", source="policy_apply")
        self.assertEqual(self.payloads(self.rid, "human_decision")[-1]["source"], "policy_apply")

    def test_policy_can_only_approve_the_ordinary_amendment(self):
        status = self.amendment(["final_merge"], changes_rfc=False, follow_up=True)
        self.waiting(status, "milestone_amendment", "Change the RFC")
        [approval] = self.payloads(self.rid, "auto_approved")
        self.assertEqual(approval["decision_kind"], "milestone_amendment")
        self.assertEqual(approval["policy_version"], 2)

    def test_budget_off_stops_before_diagnosed_retry(self):
        self.config["unattended"]["confirm_node_budget"] = False
        self.cli.reply = verdict("transient", {"kind": "retry"})
        with patch("vibebaton.gates.run_gate_command", return_value=GateCommandResult("check", False, 1, "", "", 1)):
            self.assertEqual(self.launch(gates=["final_merge"], fixed_writer=True), RunStatus.FAILED)
        self.assertEqual(len(self.cli.prompts), 1)
        self.assertFalse(self.store.list_open_decisions(self.rid))
        self.assertEqual(self.payloads(self.rid, "repair_stopped")[0]["reason"], "budget_exhausted")
        self.assertFalse(self.events(self.rid, "failure_retried"))

    def check_budget_retry(self, key, target, *, require_idle_executor=False):
        self.assertEqual(len(self.cli.prompts), 1)
        spent = len(self.calls)
        self.store.resolve_decision(self.rid, "reject", require_idle_executor=True)
        with self.assertRaises(DecisionConflictError):
            self.store.record_human_decision(self.rid, "approve", require_single=True, preserve_pause=True,
                                             idempotency_key="outdated")
        self.waiting(asyncio.run(self.engine().resume_run(self.rid)), "general", "修复额度已用完")
        old, new = self.payloads(self.rid, "waiting_human_decision")
        self.assertNotEqual(old["decision_id"], new["decision_id"])
        self.assertEqual(new.get("reason"), "budget_exhausted")
        self.assertEqual(new["candidate_sha"], old["candidate_sha"])
        self.assertEqual(len(self.calls), spent)
        self.store.resolve_decision(self.rid, "approve", require_idle_executor=require_idle_executor)
        self.assertEqual(asyncio.run(self.engine().execute_run(self.rid)), RunStatus.READY_FOR_FINAL_GATE)
        [retry] = self.payloads(self.rid, "failure_retried")
        self.assertEqual(retry["source"], "human")
        self.assertEqual(retry[key], [target])

    def test_task_budget_requires_human_retry_after_lock_release(self):
        with patch("vibebaton.gates.run_gate_command", return_value=GateCommandResult("check", False, 1, "", "", 1)):
            self.waiting(self.launch(fixed_writer=True), "general", "修复额度已用完")
        self.assertFalse(self.store.has_run_executor(self.rid))
        self.check_budget_retry("task_ids", "T1", require_idle_executor=True)

    def test_two_failures_one_retry_then_refused_after_restart(self):
        tasks = self.plan.milestones[0].tasks
        tasks.append(replace(tasks[0], id="T2", allowed_paths=["other.py"]))
        self.cli.reply = verdict("transient", {"kind": "retry"})
        self.faults["critical_executor", "codex_sub"] = CLIResult("error", 1, "", "temporary", 1, [])
        self.config["notifications"]["enabled"] = True
        from vibebaton.notifier import NotificationResult
        with patch("vibebaton.notifier.AttentionNotifier.notify", return_value=NotificationResult(True, None, [])) as send:
            self.assertEqual(self.launch(), RunStatus.FAILED)
        send.assert_called_once()
        self.assertIn("再次失败", send.call_args.args[0].message)
        kinds = [e["kind"] for e in self.store.get_events(self.rid, limit=-1)]
        self.assertEqual([k for k in kinds if k in ("human_attention_required", diagnosis.COMPLETED,
                                                    "failure_retried", diagnosis.AUTO_APPLY_SKIPPED, "attention_delivery")],
                         ["human_attention_required", diagnosis.COMPLETED, "failure_retried",
                          "human_attention_required", diagnosis.COMPLETED, diagnosis.AUTO_APPLY_SKIPPED, "attention_delivery"])
        [retry] = self.payloads(self.rid, "failure_retried")
        self.assertEqual(retry["task_ids"], ["T1", "T2"])
        self.assertEqual(retry["milestone_ids"], [])
        self.assertEqual(len(self.events(self.rid, diagnosis.COMPLETED)), 2)
        [alert] = self.payloads(self.rid, "attention_delivery")
        self.assertIn("再次失败", alert["message"])
        store = self.engine().store
        self.assertTrue(store.retry_failed_run(self.rid, source="auto_apply",
                                               idempotency_key=retry["idempotency_key"]).replayed)
        with self.assertRaises(diagnosis.DiagnosisError) as refused:
            store.retry_failed_run(self.rid, source="auto_apply", diagnosis_id="diagnosis_2")
        self.assertEqual(refused.exception.code, "repeat_after_auto_apply")

    def failure_chain(self, batches, *, marked=True):
        self.config["unattended"]["enabled"] = marked
        self.config["diagnosis"] = {"auto_on_failure": True, "auto_apply": True}
        self.cli.reply = verdict("transient", {"kind": "retry"})
        tasks = self.plan.milestones[0].tasks
        template = tasks.pop()
        previous = []
        for batch in batches:
            tasks.extend(replace(template, id=name, allowed_paths=[name + ".py"], depends_on=previous)
                         for name in batch)
            previous = batch
        seen = set()

        async def intermittent(provider, **kwargs):
            if kwargs["extra_env"]["VIBEBATON_ROLE"] != "critical_executor":
                return await self.dispatch(provider, **kwargs)
            workdir = Path(kwargs["workdir"])
            name = workdir.name.partition("-retry-")[0].upper()
            if name not in seen:
                seen.add(name)
                return CLIResult("error", 1, "", "temporary", 1, [])
            (workdir / (name + ".py")).write_text("ok = True\n", encoding="utf-8")
            return CLIResult("ok", 0, "done", "", 1, [])

        with patch("vibebaton.engine.run_provider_cli", intermittent):
            self.assertEqual(self.launch(), RunStatus.FAILED)
        self.assertEqual([r["task_ids"] for r in self.payloads(self.rid, "failure_retried")], batches[:-1])
        self.assertEqual(len(self.events(self.rid, diagnosis.COMPLETED)), len(batches))
        self.assertEqual(self.payloads(self.rid, diagnosis.AUTO_APPLY_SKIPPED)[0]["reason"], "auto_apply_chain_limit")

    def test_three_continuations(self):
        self.failure_chain([["T1"], ["T2"], ["T3"], ["T4"]])

    def test_insufficient_for_entire_pair(self):
        self.failure_chain([["T1", "T2"], ["T3", "T4"]])

    def test_legacy_single_continuation(self):
        self.failure_chain([["T1"], ["T2"]], marked=False)

    def test_exhausted_milestone_budget(self):
        self.plan.milestones[0].gate_commands = ["broken"]
        self.config["policies"]["max_review_rejects"] = 0
        self.cli.reply = verdict("transient", {"kind": "retry"})

        async def broken(command, workdir, **kwargs):
            ok = command != "broken"
            return GateCommandResult(command, ok, 0 if ok else 1, "", "", 1)

        with patch("vibebaton.gates.run_gate_command", broken):
            self.waiting(self.launch(), "general", "修复额度已用完")
        self.check_budget_retry("milestone_ids", "M1")

    def test_scope_retry_audits_intermediate_commits(self):
        self.plan = pinned_plan()
        original = self.dispatch

        async def change(provider, **kwargs):
            result = await original(provider, **kwargs)
            if kwargs["extra_env"]["VIBEBATON_ROLE"] == "critical_executor" and len(self.cli.prompts) == 2:
                repo = Path(kwargs["workdir"])
                test = repo / "tests/test_api.py"
                restored = test.read_text(encoding="utf-8")
                test.write_text("import unittest\n@unittest.skip('temporary')\nclass T: pass\n", encoding="utf-8")
                (repo / ".baton").mkdir(exist_ok=True)
                (repo / ".baton/limits.toml").write_text("max_invocations = 0", encoding="utf-8")
                (repo / "plan.json").write_text('{"gate_commands":["echo changed"]}', encoding="utf-8")
                _run_git(repo, ["add", "-f", ".baton/limits.toml", "plan.json"])
                _run_git(repo, ["rm", "tests/test_policies.py"])
                _run_git(repo, ["commit", "-am", "temporary changes"])
                _run_git(repo, ["restore", "--source=HEAD^", "--staged", "--worktree", "--",
                                "tests/test_policies.py", ".baton/limits.toml", "plan.json"])
                test.write_text(restored, encoding="utf-8")
                _run_git(repo, ["commit", "-am", "restore tests and configuration"])
            return result

        with patch("vibebaton.engine.run_provider_cli", change), patch(
            "vibebaton.gates.run_gate_command", REAL_GATE
        ):
            self.assertEqual(self.launch(fixed_writer=True), RunStatus.READY_FOR_FINAL_GATE)
        [audit] = self.payloads(self.rid, "auto_retry_audit")
        self.assertTrue(audit["red"])
        self.assertEqual(audit["added_paths"], ["tests/test_api.py"])
        self.assertEqual(len({c["commit_sha"] for c in audit["changes"]}), 2)
        self.assertTrue(audit["plan_commands_changed"])
        reasons = {reason for c in audit["changes"] for reason in c["reasons"]}
        self.assertTrue({"test_deleted", "test_modified", "gate_commands_changed", "config_changed",
                         "out_of_scope"} <= reasons)
        first = next(c for c in audit["changes"] if c["path"] == "tests/test_api.py")
        self.assertIn("skip_added", first["tags"])
        self.assertIn("assertion_removed", first["tags"])
