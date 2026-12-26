"""AC06: scripted workers and gates, real engine failures, diagnoses and SQLite retries."""

import asyncio
import json
from dataclasses import replace
from unittest.mock import Mock, patch

from tests.readiness_fixtures import all_ready_host
from tests.test_failure_actions import PinnedKeysCase, pinned_plan, verdict
from vibebaton import diagnosis
from vibebaton.cli_runner import CLIResult
from vibebaton.gates import GateCommandResult
from vibebaton.schemas import RunStatus, TaskStatus


class UnattendedRepairTests(PinnedKeysCase):
    def setUp(self):
        super().setUp()
        self.enterContext(all_ready_host())
        self.write_config(auto_on_failure=True, auto_apply=True)
        self.cli.reply = verdict("transient", {"kind": "retry", "note": "untrusted advice"}, narrative="free text")
        self.passed = set()
        self.enterContext(patch("vibebaton.gates.run_gate_command", self.gate))

    async def gate(self, command, workdir, **kwargs):
        ok = command in self.passed and command != "repeat"
        self.passed.add(command)
        return GateCommandResult(command, ok, 0 if ok else 124, "", "", 1.0)

    def pause_after_retry(self, engine):
        retry = engine.store.retry_failed_run

        def pause(run_id, **kwargs):
            result = retry(run_id, **kwargs)
            self.store.pause_run(run_id, manual_request="Pause before retry dispatch")
            return result

        return patch.object(engine.store, "retry_failed_run", pause)

    def execute(self, batches, *, parent=None, marked=True, pause_on_retry=False):
        plan = pinned_plan()
        tasks = plan.milestones[0].tasks
        template = tasks.pop()
        previous = []
        for batch in batches:
            tasks.extend(replace(template, id=name, verify_cmd=name, allowed_paths=[name], depends_on=previous)
                         for name in batch)
            previous = list(batch)
        self.write_plan(plan)
        config = json.loads(self.config_path.read_text(encoding="utf-8"))
        config["unattended"] = {"enabled": marked}
        self.config_path.write_text(json.dumps(config), encoding="utf-8")
        engine = self.engine()

        async def worker(*, run_id, spec, milestone_id, **kwargs):
            events = engine.store.get_events(run_id, limit=-1)
            overlay = diagnosis.task_overlay(events, spec.id, spec.allowed_paths)
            self.cli.prompts.append(engine._build_task_prompt(spec, self.repo, "", overlay=overlay))
            suite = await engine._run_gates(run_id, "task", spec.id, [spec.verify_cmd], self.repo,
                                            task_id=spec.id, milestone_id=milestone_id)
            engine.store.update_task(run_id, spec.id, status=TaskStatus.PASSED if suite.passed else TaskStatus.FAILED)
            return suite.passed

        self.enterContext(patch.object(engine, "_execute_task", worker))
        if pause_on_retry:
            self.enterContext(self.pause_after_retry(engine))
        rid = engine.create_run(self.repo / ".baton/00_RFC.md", plan_path=self.plan_path, parent_run_id=parent)
        self.assertEqual(engine.store.unattended_snapshot(rid) is not None, marked)
        self.passed.clear()
        return rid, asyncio.run(engine.execute_run(rid))

    def test_three_nodes_then_stop_and_replay(self):
        rid, status = self.execute([["T1"], ["T2"], ["T3"], ["T4"]])
        self.assertEqual(status, RunStatus.FAILED)
        retries = self.payloads(rid, "failure_retried")
        self.assertEqual([r["task_ids"] for r in retries], [["T1"], ["T2"], ["T3"]])
        for retry in retries:
            self.assertEqual((retry["milestone_ids"], retry["reopened_milestone_ids"]), ([], ["M1"]))
            self.assertEqual(retry["source"], "auto_apply")
        self.assertEqual(len(self.events(rid, diagnosis.COMPLETED)), 4)
        self.assertEqual(self.payloads(rid, diagnosis.AUTO_APPLY_SKIPPED)[0]["reason"], "auto_apply_chain_limit")
        prompt = self.cli.prompts[1]
        self.assertIn("A pinned test outside allowed_paths.", prompt)
        self.assertIn("tests/test_api.py:3", prompt)
        self.assertEqual(prompt.count(diagnosis.SCOPE_RULE), 1)
        self.assertNotIn("untrusted advice", prompt)
        self.assertNotIn("free text", prompt)
        replay = self.store.retry_failed_run(rid, source="auto_apply", idempotency_key=retries[0]["idempotency_key"])
        self.assertTrue(replay.replayed)
        self.assertEqual(self.payloads(rid, "failure_retried"), retries)

    def test_revision_batch_over_budget_does_not_extend_timeout(self):
        parent, status = self.execute([["T1", "T2"]], pause_on_retry=True)
        self.assertEqual(status, RunStatus.PAUSED)
        self.assertEqual(len(self.cli.prompts), 2)
        [first] = self.payloads(parent, "failure_retried")
        self.assertEqual(first["task_ids"], ["T1", "T2"])
        self.store.resume_run(parent)
        self.assertTrue(self.store.interrupt_retry_for_takeover(parent, "cleanup interrupted"))
        renewed = self.store.retry_failed_run(parent, source="auto_apply", diagnosis_id=first["diagnosis_id"],
                                              idempotency_key=first["idempotency_key"])
        self.assertFalse(renewed.replayed)
        self.store.set_run_result_sha(parent, self.store.get_run(parent)["start_sha"])
        self.cli.reply = verdict("transient", {"kind": "retry_with_gate_timeout", "task_id": "T1",
                                               "gate_timeout_sec": 3600})
        rid, status = self.execute([["T1", "T2"]], parent=parent, pause_on_retry=True)
        self.assertEqual(status, RunStatus.FAILED)
        self.assertEqual({t["status"] for t in self.store.get_tasks(rid)}, {"FAILED"})
        self.assertFalse(self.events(rid, diagnosis.GATE_TIMEOUT_EXTENDED))
        self.assertFalse(self.events(rid, "failure_retried"))
        cleanup = Mock()
        with self.assertRaises(diagnosis.DiagnosisError) as refused:
            self.store.retry_failed_run(rid, source="auto_apply", diagnosis_id="diagnosis_1",
                                        gate_timeout_sec=3600, before_retry=cleanup)
        self.assertEqual(refused.exception.code, "auto_apply_chain_limit")
        cleanup.assert_not_called()

    def test_repeat_after_restart_and_owner_forwarding(self):
        rid, status = self.execute([["repeat"]])
        self.assertEqual(status, RunStatus.FAILED)
        self.assertEqual(len(self.events(rid, "failure_retried")), 1)
        self.assertEqual(self.payloads(rid, diagnosis.AUTO_APPLY_SKIPPED)[0]["reason"], "repeat_after_auto_apply")
        with self.assertRaises(diagnosis.DiagnosisError) as refused:
            self.engine().store.retry_failed_run(rid, source="auto_apply", diagnosis_id="diagnosis_2")
        self.assertEqual(refused.exception.code, "repeat_after_auto_apply")
        retried = self.store.retry_failed_run(rid, diagnosis_id="diagnosis_2", note_source="diagnosis", note="raw")
        self.assertIn(diagnosis.SCOPE_RULE, retried.applied["note"])
        self.assertNotIn("raw", retried.applied["note"])

    def test_unmarked_chain_keeps_single_continuation(self):
        rid, status = self.execute([["T1"], ["T2"]], marked=False)
        self.assertEqual(status, RunStatus.FAILED)
        self.assertEqual(self.payloads(rid, diagnosis.AUTO_APPLY_SKIPPED)[0]["reason"], "auto_apply_chain_limit")
        self.assertIn("untrusted advice", self.cli.prompts[1])

    def test_unmarked_retry_respects_a_new_manual_pause(self):
        rid, status = self.execute([["repeat"]], marked=False, pause_on_retry=True)
        self.assertEqual(status, RunStatus.PAUSED)
        self.assertEqual(self.store.get_task(rid, "repeat")["status"], TaskStatus.PENDING)
        self.assertEqual(len(self.cli.prompts), 1)
        self.assertEqual(len(self.events(rid, "failure_retried")), 1)
        self.assertFalse(self.store.has_run_executor(rid))

    def test_reopened_parent_keeps_its_own_retry(self):
        async def fail_gate(engine, *, run_id, milestone, **kwargs):
            suite = await engine._run_gates(run_id, "milestone", milestone.id, ["repeat"], self.repo,
                                            milestone_id=milestone.id)
            engine.store.update_milestone(run_id, milestone.id, TaskStatus.FAILED)
            return suite.passed

        with patch("vibebaton.engine.OrchestrationEngine._run_milestone_gate_and_review", fail_gate):
            rid, status = self.execute([["T1"]])
        self.assertEqual(status, RunStatus.FAILED)
        task, milestone = self.payloads(rid, "failure_retried")
        self.assertEqual((task["milestone_ids"], task["reopened_milestone_ids"]), ([], ["M1"]))
        self.assertEqual((milestone["task_ids"], milestone["milestone_ids"]), ([], ["M1"]))
        note = diagnosis.milestone_retry_note(self.store.get_events(rid, limit=-1), "M1")
        self.assertIn("tests/test_api.py:3", note)
        self.assertIn(diagnosis.SCOPE_RULE, note)
        self.assertNotIn("untrusted advice", note)
        self.assertEqual(self.payloads(rid, diagnosis.AUTO_APPLY_SKIPPED)[0]["reason"], "repeat_after_auto_apply")

    def test_fallback_and_escalation_leave_last_retry_for_revision(self):
        parent, status = self.execute([["T1", "T2"]], pause_on_retry=True)
        self.assertEqual(status, RunStatus.PAUSED)
        self.assertEqual(self.payloads(parent, "failure_retried")[0]["task_ids"], ["T1", "T2"])
        self.store.set_run_result_sha(parent, self.store.get_run(parent)["start_sha"])

        plan = pinned_plan()
        task = plan.milestones[0].tasks[0]
        plan.milestones[0].tasks[0] = replace(task, assignee_role="bulk_worker")
        plan.milestones[0].tasks.append(replace(task, id="T2", depends_on=["T1"], allowed_paths=["other"]))
        self.passed.add(task.verify_cmd)
        self.write_plan(plan)
        config = json.loads(self.config_path.read_text(encoding="utf-8"))
        config["roles"]["bulk_worker"] = {
            "provider": "agy_sub", "model": "gemini-4-carbon@medium",
            "fallback": [{"provider": "codex_sub", "model": "gpt-6.2-sol@high"}],
        }
        self.config_path.write_text(json.dumps(config), encoding="utf-8")
        engine = self.engine()

        async def offline(provider, **kwargs):
            env = kwargs["extra_env"]
            if env["VIBEBATON_ROLE"] == "bulk_worker" or env.get("VIBEBATON_TASK_ID") == "T2":
                status = "auth_failed" if provider.name == "agy_sub" else "error"
                return CLIResult(status, 1, "", "interrupted", 1, ["offline"])
            return await self.cli(provider, **kwargs)

        rid = engine.create_run(self.repo / ".baton/00_RFC.md", plan_path=self.plan_path, parent_run_id=parent)
        with patch("vibebaton.engine.run_provider_cli", offline), self.pause_after_retry(engine):
            status = asyncio.run(engine.execute_run(rid))
        self.assertTrue(self.events(rid, "role_fallback"))
        self.assertTrue(self.events(rid, "task_escalated"))
        self.assertEqual(status, RunStatus.PAUSED)
        [retry] = self.payloads(rid, "failure_retried")
        self.assertEqual((retry["task_ids"], retry["source"]), (["T2"], "auto_apply"))
