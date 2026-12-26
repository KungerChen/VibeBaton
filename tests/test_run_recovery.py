"""One mishap must not strand a run: the cut-short call is settled and the user can go on.

Real Git, SQLite and gates with a scripted transport, on the Phase 32 task and milestone fixtures.
"""
from __future__ import annotations

import asyncio
import json
import shutil
import unittest
from pathlib import Path
from unittest.mock import patch

from tests import test_repair_milestones as milestones, test_repair_restart as restarts
from tests.test_repair_scope import FILE
from tests.test_review_separation_engine import freeze
from vibebaton import git_ops, handoff
from vibebaton.cli_runner import CLIResult
from vibebaton.quota_parser import parse_quota_signal
from vibebaton.review_repair import registered_dispatch
from vibebaton.schemas import RunLimitPause, RunStatus, TaskStatus

Crash = restarts.Crash
CRASHED = CLIResult("error", 1, "", "model process crashed", 0, [])
EXHAUSTED = CLIResult("rate_limited", 1, "", "Insufficient Balance", 0, [], quota_kind="billing_exhausted")


def pause_and_resume(store):
    store.pause_run("run")
    store.resume_run("run")


def engine_exits(store):
    """The next reader finds the run locked by a process that is gone, then the user resumes."""
    store.update_run_status("run", RunStatus.RUNNING)
    with store._connect() as conn:
        conn.execute("INSERT INTO run_execution_locks (run_id, token) VALUES ('run', 'pid:999999:1:gone')")
    assert store.get_run("run")["status"] == RunStatus.PAUSED
    store.resume_run("run")


def answer(store, decision="approve"):
    """Settle the only open question and return its text."""
    item, = store.list_open_decisions("run")
    store.resolve_decision("run", decision, decision_id=item["decision_id"])
    return store.waiting_decision_payloads("run")[item["decision_id"]]["prompt"]


def fail_and_retry(store):
    store.update_run_status("run", RunStatus.FAILED)
    store.retry_failed_run("run", resume_message="go")


def commit_on_milestone(case, git, path, text):
    git("switch", "-q", "ms")
    (case.repo / path).parent.mkdir(exist_ok=True)
    (case.repo / path).write_text(text)
    git("add", path)
    git("commit", "-qm", "manual")
    git("switch", "-q", "-")
    return git("rev-parse", "ms")


def hand_back(case, git, path, text):
    """Repair the milestone branch by hand, as in the takeover checkout, and return it."""
    case.store.update_milestone("run", "M1", TaskStatus.FAILED)
    case.store.update_run_status("run", RunStatus.FAILED)
    base = git("rev-parse", "ms")
    head = commit_on_milestone(case, git, path, text)
    case.store.return_handoff_run("run", milestone_id="M1", branch_name="ms", baseline_sha=base, handoff_sha=head,
                                  changed_files=[path], resume_message="go")
    return head


class TaskRecoveryTests(unittest.IsolatedAsyncioTestCase):
    def task(self, **options):
        return restarts.SchedulerRecoveryTests.task(self, **options)

    @staticmethod
    def write_then(outcome):
        def worker(file, state):
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text("half written", encoding="utf8")
            if isinstance(outcome, BaseException):
                raise outcome
            return outcome
        return worker

    async def stop_in(self, fx, *replies):
        with self.assertRaises((asyncio.CancelledError, Crash)):
            await fx.enter(replies, False)

    @staticmethod
    def go_on(fx, manual):
        if not manual:
            return fail_and_retry(fx.store)
        fx.case.start = hand_back(fx.case, fx.loop.git, fx.loop.path, fx.loop.right)

    async def test_first_write_cut_short_starts_over_beside_its_draft(self):
        for stop, go_on in ((asyncio.CancelledError(), pause_and_resume), (Crash(), engine_exits)):
            with self.subTest(go_on=go_on.__name__):
                fx = self.task()
                await self.stop_in(fx, self.write_then(stop))
                draft = Path(fx.store.get_task("run", "T1")["worktree_path"]) / fx.loop.path
                go_on(fx.store)
                await fx.scheduled([fx.loop.right, "PASS"])
                self.assertEqual(draft.read_text(), "half written")
                self.assertEqual(fx.purposes(), ["task_execute", "task_execute", "task_review"])
                fx.assert_merged_once()

    async def test_retry_moves_past_a_first_write_without_a_result(self):
        fx = self.task()
        await self.stop_in(fx, self.write_then(Crash()))
        await fx.scheduled([], False)  # without proof that the engine is gone nothing is repeated
        self.assertEqual(fx.store.get_task("run", "T1")["last_error"], "unregistered_task_checkout")
        fail_and_retry(fx.store)
        await fx.scheduled([fx.loop.right, "PASS"])
        fx.assert_merged_once()

    async def test_review_cut_short_returns_to_the_same_reviewer(self):
        for stop, go_on in ((asyncio.CancelledError(), pause_and_resume), (Crash(), engine_exits)):
            with self.subTest(go_on=go_on.__name__):
                fx = self.task()
                await self.stop_in(fx, fx.loop.right, self.write_nothing(stop))
                pending = fx.store.get_repair_state(fx.node).pending
                go_on(fx.store)
                done = await fx.scheduled(["PASS"])
                self.assertEqual(done.reviews[-1].review.request, pending.request)
                first, second = [(e["provider"], e["model"]) for e in fx.case.events("role_invoked")
                                 if e["purpose"] == "task_review"]
                self.assertEqual(first, second)
                fx.assert_merged_once()

    @staticmethod
    def write_nothing(stop):
        def reviewer(file, state):
            raise stop
        return reviewer

    async def test_a_mishap_after_a_new_login_does_not_strand_the_review(self):
        def signed_out(*_):
            return CLIResult("auth_failed", 1, "", "login required", 0, [])
        for mishap, go_on in (("invalid", None), (signed_out, answer), (lambda *_: CRASHED, answer),
                              (self.write_nothing(asyncio.CancelledError()), pause_and_resume),
                              (self.write_nothing(Crash()), engine_exits)):
            with self.subTest(mishap=mishap):
                fx = self.task()
                await fx.scheduled([fx.loop.right, signed_out], False)
                answer(fx.store)
                if go_on is answer:
                    await fx.scheduled([mishap], False)
                elif go_on:
                    await self.stop_in(fx, mishap)
                if go_on:
                    go_on(fx.store)
                await fx.scheduled(["PASS"] if go_on else [mishap, "PASS"])
                fx.assert_merged_once()

    async def test_rejected_login_reopens_for_the_same_task_review(self):
        fx = self.task(command=False)
        state = await fx.scheduled([fx.loop.right, lambda *_: CLIResult("auth_failed", 1, "", "login", 0, [])], False)
        answer(fx.store, "reject")
        fx.store.resume_run("run")
        await fx.scheduled([], False)
        old, new = fx.case.events("waiting_human_decision")
        self.assertNotEqual(old["decision_id"], new["decision_id"])
        for key in ("reason", "provider", "model", "candidate_sha", "review_id", "call_id"):
            self.assertEqual(new.get(key), old[key], key)
        answer(fx.store)
        done = await fx.scheduled(["PASS"])
        self.assertEqual(done.reviews[-1].review.request, state.pending.request)
        self.assertEqual(fx.purposes(), ["task_execute", "task_review", "task_review"])
        fx.assert_merged_once()

    async def test_a_scope_question_comes_back_until_it_is_answered(self):
        def amend(file, state):
            return CLIResult("ok", 0, json.dumps(dict(target_id="T1", candidate_id=state.candidate.candidate_id,
                                                      verdict="PLAN_AMENDMENT", summary="Amend")), "", 0, [])

        for left in (None, TaskStatus.PENDING, TaskStatus.FAILED):
            with self.subTest(left=left):
                fx = self.task()
                await fx.scheduled([fx.loop.right, amend], False)
                answer(fx.store, "reject")
                if left:  # the approval of a plain question left PENDING, an error before the question FAILED
                    fx.store.update_task("run", "T1", status=left)
                    fail_and_retry(fx.store)
                else:
                    fx.store.resume_run("run")
                if left != TaskStatus.FAILED:
                    await fx.scheduled([], False)
                    self.assertEqual(answer(fx.store), "Amend")
                await fx.scheduled(["PASS"])
                self.assertEqual(fx.purposes(), ["task_execute", "task_review", "task_review"])
                fx.assert_merged_once()

    async def test_retry_and_handback_replace_an_unfinished_review(self):
        for repaired, manual in ((False, False), (True, False), (False, True)):
            with self.subTest(repaired=repaired, manual=manual):
                fx = self.task()
                before = [fx.loop.wrong, "MINOR_FIX"] if repaired else []
                await self.stop_in(fx, *before, fx.loop.right, self.write_nothing(Crash()))
                await fx.scheduled([], False)
                old = fx.store.get_repair_state(fx.node)
                self.go_on(fx, manual)
                done = await fx.scheduled(["PASS"])
                self.assertFalse(done.unresolved)
                self.assertNotEqual(done.reviews[-1].review.request.review_id, old.pending.request.review_id)
                self.assertEqual(fx.purposes().count("task_execute"), 1)
                # The repeated review still sees what the repair changed.
                self.assertEqual("H2" in {r.id for r in done.reviews[-1].review.request.evidence}, repaired)
                self.assertEqual(fx.store.get_task("run", "T1")["status"], "PASSED")

    async def test_failed_repair_is_settled_and_the_retry_repairs_again(self):
        for outcome in (CRASHED, CLIResult("stalled", -1, "", "", 0, [])):
            with self.subTest(status=outcome.status):
                fx = self.task()
                failed = await fx.enter([fx.loop.wrong, "MINOR_FIX", self.write_then(outcome)], False)
                self.assertIsNone(registered_dispatch(failed))
                self.assertTrue(failed.rounds[-1].failure_key)
                self.assertEqual(failed.repairs_used, 1)  # charged, never refunded
                fail_and_retry(fx.store)
                fx.store.release_run_execution("run", fx.store.claim_run_execution("run"))
                done = await fx.scheduled([fx.loop.right, "PASS"])
                self.assertEqual(done.rounds[0], failed.rounds[0])
                self.assertFalse(done.unresolved)
                fx.assert_merged_once()

    async def test_retry_and_handback_give_up_on_a_repair_without_a_result(self):
        for manual in (False, True):
            with self.subTest(manual=manual):
                fx = self.task()
                await self.stop_in(fx, fx.loop.wrong, "MINOR_FIX", self.write_then(Crash()))
                state = await fx.scheduled([], False)
                self.assertTrue(registered_dispatch(state))  # a restart alone still settles nothing
                self.go_on(fx, manual)
                done = await fx.scheduled(["PASS"] if manual else [fx.loop.right, "PASS"])
                self.assertEqual(done.rounds[0].failure_key, "retried")
                self.assertFalse(done.unresolved)
                self.assertEqual(fx.store.get_task("run", "T1")["status"], "PASSED")

    async def test_a_recorded_merge_that_never_happened_is_made_up_for(self):
        for reviewed, go_on, moved in ((True, "continue", True), (True, "retry", False), (True, "hand back", False),
                                       (False, "continue", False), (False, "retry", True), (False, "hand back", False)):
            with self.subTest(reviewed=reviewed, go_on=go_on, moved=moved):
                fx = self.task(reviewer="milestone_reviewer" if reviewed else None)
                with patch("vibebaton.git_ops.merge_branch_into", side_effect=Crash()):
                    await self.stop_in(fx, fx.loop.right, *["PASS"] * reviewed)
                if moved:  # another task was merged first
                    fx.case.start = commit_on_milestone(fx.case, fx.loop.git, "other.txt", "parallel")
                if go_on == "continue":
                    engine_exits(fx.store)
                else:
                    fx.store.update_task("run", "T1", status=TaskStatus.FAILED)
                    self.go_on(fx, go_on == "hand back")
                await fx.scheduled(["PASS"] if reviewed and go_on != "continue" else [])
                self.assertEqual(fx.purposes().count("task_execute"), 1)
                self.assertEqual(fx.store.get_task("run", "T1")["status"], "PASSED")
                if go_on != "hand back":
                    fx.assert_merged_once()

    async def test_a_merge_git_carried_out_is_recorded_after_all(self):
        """The user pauses, or an error hits, in the seconds between the merge and its record."""
        for reviewed in (True, False):
            for mishap in ("pause", "error"):
                with self.subTest(reviewed=reviewed, mishap=mishap):
                    fx = self.task(reviewer="milestone_reviewer" if reviewed else None)

                    def merge(*args, _real=git_ops.merge_branch_into, **kwargs):
                        facts = _real(*args, **kwargs)
                        if mishap == "error":
                            raise git_ops.GitError("disk full")
                        fx.store.pause_run("run")
                        return facts
                    token = fx.store.claim_run_execution("run")
                    with patch("vibebaton.git_ops.merge_branch_into", merge):
                        await fx.enter([fx.loop.right, *["PASS"] * reviewed], mishap == "pause")
                    fx.store.release_run_execution("run", token)
                    if mishap == "error":
                        fail_and_retry(fx.store)
                        await fx.scheduled([])
                    self.assertEqual(fx.store.get_task("run", "T1")["status"], "PASSED")
                    fx.assert_merged_once()

    async def test_paused_repair_continues_the_same_round(self):
        fx = self.task()
        await self.stop_in(fx, fx.loop.wrong, "MINOR_FIX", self.write_then(asyncio.CancelledError()))
        draft = Path(fx.store.get_task("run", "T1")["worktree_path"]) / fx.loop.path
        pause_and_resume(fx.store)
        done = await fx.scheduled([fx.loop.right, "PASS"])
        self.assertEqual(draft.read_text(), "half written")
        self.assertEqual((done.repairs_used, [a.attempt for a in done.rounds[0].attempts]), (1, [1, 2]))
        fx.assert_merged_once()

    async def test_an_answer_in_the_last_moments_of_the_engine_leaves_a_run_to_resume(self):
        fx = self.task()
        token = fx.store.claim_run_execution("run")
        await fx.scheduled([lambda *_: EXHAUSTED], False)
        decision, = fx.store.list_open_decisions("run")
        self.assertFalse(fx.store.resolve_decision("run", "approve", decision_id=decision["decision_id"])["should_start_daemon"])
        fx.store.release_run_execution("run", token)
        self.assertEqual(fx.store.get_run("run")["status"], RunStatus.PAUSED)
        fx.store.resume_run("run")
        await fx.scheduled([fx.loop.right, "PASS"])

    async def test_restored_balance_is_tried_once_after_an_approval(self):
        fx = self.task()
        await fx.scheduled([lambda *_: EXHAUSTED], False)
        call = fx.case.events("role_invoked")[-1]
        decision, = fx.store.list_open_decisions("run")
        self.assertTrue(fx.case.engine._provider_is_billing_exhausted(call["provider"]))
        fx.store.resolve_decision("run", "approve", decision_id=decision["decision_id"])
        self.assertFalse(fx.case.engine._provider_is_billing_exhausted(call["provider"]))
        await fx.scheduled([fx.loop.right, "PASS"])
        fx.assert_merged_once()
        # A later run in this project starts with a new executor, which also lifts the mark.
        fx.store.trigger_provider_cooldown(call["provider"], [60], "empty", quota_kind="billing_exhausted")
        fx.store.release_run_execution("run", fx.store.claim_run_execution("run"))
        self.assertFalse(fx.case.engine._provider_is_billing_exhausted(call["provider"]))


class MilestoneRecoveryTests(unittest.IsolatedAsyncioTestCase):
    def milestone(self, initial="broken"):
        loop = milestones.MilestoneLoopTests()
        loop.enterContext = self.enterContext
        loop.prepare(initial)
        self.loop, self.store = loop, loop.store
        loop.case.cli.side_effect = loop.pass_remaining
        loop.writes = ["fixed preset"]
        return loop

    async def finish(self, success=True):
        result = await self.loop.execute()
        self.assertEqual(result, success, [e["message"] for e in self.store.get_events("run", limit=-1)
                                           if e["kind"] == "milestone_blocked"])
        return self.store.get_repair_state(self.loop.node)

    async def test_rejected_login_reopens_for_the_same_milestone_review(self):
        loop = self.milestone()
        loop.case.cli.side_effect = [CLIResult("auth_failed", 1, "", "login", 0, [])]
        state = await self.finish(False)
        question = answer(self.store, "reject")
        self.store.resume_run("run")
        self.store.update_milestone("run", "M1", TaskStatus.RUNNING)
        await self.finish(False)
        self.assertEqual(answer(self.store), question)
        loop.case.cli.side_effect = loop.pass_remaining
        done = await self.finish()
        self.assertEqual(done.reviews[-1].review.request, state.pending.request)
        self.assertEqual(loop.case.cli.call_count, 2)

    async def test_retry_reopens_an_aborted_milestone_review_without_resetting_its_budget(self):
        loop = self.milestone("bad")
        freeze(self.store, "run")
        writer = loop.case.engine.cfg.roles["critical_executor"]
        self.store.log_event("run", "node_model_updated", milestone_id="M1", payload=dict(
            node_kind="milestone", target_id="M1", review_model=f"{writer.provider}:{writer.model}"))
        with self.assertRaises(RunLimitPause):
            await loop.execute()
        state = self.store.get_repair_state(loop.node)
        gates = loop.case.events("gate_receipt")
        answer(self.store, "abort")
        self.store.retry_failed_run("run", resume_message="go")
        self.store.update_milestone("run", "M1", TaskStatus.RUNNING)
        resumed = await self.finish(False)
        self.assertEqual(self.store.get_run("run")["status"], RunStatus.WAITING_HUMAN)
        self.assertEqual(resumed.pending.request, state.pending.request)
        self.assertNotEqual(resumed.pending.decision_id, state.pending.decision_id)
        opening = self.store.waiting_decision_payloads("run")[resumed.pending.decision_id]
        self.assertEqual(opening["previous_decision_id"], state.pending.decision_id)
        self.assertEqual((resumed.repairs_used, resumed.cycle), (1, state.cycle))
        self.assertEqual(loop.case.events("gate_receipt"), gates)
        self.assertEqual(loop.case.cli.call_count, 1)
        self.store.resolve_decision("run", "waive_once", decision_id=resumed.pending.decision_id, source="human")
        done = await self.finish()
        self.assertEqual((done.candidate, done.repairs_used), (state.candidate, 1))
        self.assertEqual(loop.case.cli.call_count, 2)

    def writer(self, act):
        """Let ``act`` answer the next writer. Every other call keeps its scripted reply."""
        reply = self.loop.case.cli.side_effect

        def respond(*args, **kw):
            if self.loop.case.events("role_invoked")[-1]["role"] != "critical_executor":
                return reply(*args, **kw)
            self.loop.case.cli.side_effect = reply
            return act(reply, *args, **kw)
        self.loop.case.cli.side_effect = respond

    def go_on(self, manual):
        if not manual:
            return fail_and_retry(self.store)
        hand_back(self.loop.case, self.loop.git, FILE, "fixed by owner\n")

    async def test_failed_gate_repair_can_be_retried(self):
        self.milestone("bad")
        self.writer(lambda reply, *a, **kw: CRASHED)
        self.assertTrue(registered_dispatch(await self.finish(False)))
        fail_and_retry(self.store)
        done = await self.finish()
        self.assertEqual([bool(r.failure_key) for r in done.rounds], [True, False])
        self.assertEqual(self.loop.git("show", "dev:" + FILE).strip(), "fixed preset")

    async def test_gate_repair_goes_on_in_its_round_after_an_approved_quota_stop(self):
        self.milestone("bad")
        self.writer(lambda reply, *a, **kw: EXHAUSTED)
        await self.finish(False)
        decision, = self.store.list_open_decisions("run")
        self.store.resolve_decision("run", "approve", decision_id=decision["decision_id"])
        done = await self.finish()
        self.assertEqual((len(done.rounds), done.repairs_used), (1, 1))

    async def ask_amendment(self, repaired):
        """The review asks for a change of the plan, if ``repaired`` with B001 still open after its repair."""
        loop = self.milestone()
        loop.writes = ["fixed preset"] * repaired + ["amended preset"]
        left = ["minor"] * repaired + ["amend", "pass"]

        def respond(*args, **kw):
            verdict = "write" if loop.case.events("role_invoked")[-1]["role"] == "critical_executor" else left.pop(0)
            if verdict != "amend":
                return (loop.pass_remaining if verdict == "pass" else loop.respond)(*args, **kw)
            raw = dict(target_id="M1", candidate_id=self.store.get_repair_state(loop.node).candidate.candidate_id,
                       verdict="PLAN_AMENDMENT", summary="Amend")
            return CLIResult("ok", 0, json.dumps(raw), "", 0, [])
        loop.case.cli.side_effect = respond
        await self.finish(False)

    async def assert_amended(self, repaired):
        done = await self.finish()
        self.assertEqual(self.loop.git("show", "dev:" + FILE).strip(), "amended preset")
        self.assertFalse(done.unresolved)
        if repaired:  # the amendment closed nothing: its writer and the next review get the open issue too
            prompt = self.loop.case.cli.call_args_list[-2].kwargs["prompt"]
            self.assertTrue("Amend" in prompt and "Missing cross review" in prompt)
            self.assertEqual(done.reviews[-1].review.request.required_issue_ids, ("milestone/M1/B001",))

    def change_policy(self):
        self.store.append_policy_baseline("run", ["milestone_amendment", "final_merge"], None, None)

    async def test_an_amendment_without_a_valid_answer_is_asked_again(self):
        def refused():
            answer(self.store, "reject")
            self.store.resume_run("run")

        def refused_before_the_policy_was_relaxed():
            refused()
            self.store.append_policy_baseline("run", ["final_merge"], None, None)

        def failed():  # where earlier versions ended after the resume
            self.store.update_milestone("run", "M1", TaskStatus.RUNNING)
            fail_and_retry(self.store)

        def refused_and_failed():
            answer(self.store, "reject")
            failed()

        def approved_under_an_older_policy():
            answer(self.store)
            self.change_policy()

        def approved_another_request():
            answer(self.store)
            with self.store._connect() as conn:
                conn.execute("UPDATE events SET message='Other change' WHERE kind='waiting_human_decision'")
            failed()
        for repaired, before in ((True, refused), (False, refused_before_the_policy_was_relaxed),
                                 (False, refused_and_failed), (False, approved_under_an_older_policy),
                                 (False, approved_another_request)):
            with self.subTest(before=before.__name__):
                await self.ask_amendment(repaired)
                before()
                await self.finish(False)
                self.assertEqual(answer(self.store), "Amend")
                await self.assert_amended(repaired)

    async def test_an_approved_amendment_outlives_a_writer_cut_short(self):
        signed_out = CLIResult("auth_failed", 1, "", "login required", 0, [])
        for repaired, stop, go_on in ((True, EXHAUSTED, answer), (False, signed_out, answer),
                                      (False, CRASHED, fail_and_retry), (False, Crash(), fail_and_retry)):
            with self.subTest(stop=stop):
                await self.ask_amendment(repaired)
                answer(self.store)

                def cut_short(reply, *args, **kw):
                    if isinstance(stop, Crash):
                        raise stop
                    return stop
                self.writer(cut_short)
                if isinstance(stop, Crash):
                    with self.assertRaises(Crash):
                        await self.loop.execute()
                await self.finish(False)
                if stop is EXHAUSTED:
                    self.change_policy()
                go_on(self.store)
                await self.assert_amended(repaired)

    async def test_retry_and_handback_give_up_on_a_milestone_repair_without_a_result(self):
        for initial, manual, failed_on in (("bad", False, False), ("broken", False, False),
                                           ("broken", True, False), ("broken", True, True)):
            with self.subTest(initial=initial, manual=manual, failed_on=failed_on):
                loop = self.milestone(initial)
                if initial == "broken":
                    loop.case.cli.side_effect = lambda *a, **kw: (
                        loop.respond if not loop.calls else loop.pass_remaining)(*a, **kw)

                def die(reply, *args, **kw):
                    raise Crash()
                self.writer(die)
                with self.assertRaises(Crash):
                    await loop.execute()
                before = await self.finish(False)
                self.go_on(manual)
                if failed_on:  # v1.4.0 failed on every hand-back here, and the user retries after the upgrade
                    self.store.update_milestone("run", "M1", TaskStatus.FAILED)
                    fail_and_retry(self.store)
                done = await self.finish()
                if manual:
                    self.assertEqual(loop.git("show", "ms:" + FILE), "fixed by owner")
                self.assertEqual((before.rounds[0].failure_key, done.rounds[0].failure_key), (None, "retried"))
                self.assertFalse(done.unresolved)

    async def die_in_the_gate_after_a_repair(self, *writes):
        from vibebaton import engine
        suite = engine.run_gate_suite
        loop = self.milestone()
        loop.writes = list(writes)
        loop.case.cli.side_effect = loop.respond

        async def die(*args, **kw):
            if loop.calls == ["review", "medium"]:
                raise Crash()
            return await suite(*args, **kw)
        with patch("vibebaton.engine.run_gate_suite", side_effect=die):
            with self.assertRaises(Crash):
                await loop.execute()
        self.store.update_milestone("run", "M1", TaskStatus.FAILED)
        return loop

    async def test_retry_repairs_a_kept_commit_again_when_its_gates_fail(self):
        loop = await self.die_in_the_gate_after_a_repair("bad preset", "fixed preset")
        fail_and_retry(self.store)
        loop.case.cli.side_effect = loop.pass_remaining
        done = await self.finish()
        self.assertEqual([r.failure_key for r in done.rounds], ["gate_failed", None])
        self.assertIn("mechanical gate FAILED", loop.case.cli.call_args_list[-2].kwargs["prompt"])
        self.assertFalse(done.unresolved)

    async def test_retry_and_handback_keep_a_repair_that_was_integrated_before_the_engine_died(self):
        for manual in (False, True):
            with self.subTest(manual=manual):
                loop = await self.die_in_the_gate_after_a_repair("fixed preset")
                self.go_on(manual)
                head = loop.git("rev-parse", "ms")
                loop.case.cli.side_effect = loop.pass_remaining
                done = await self.finish()  # its gates and its review are due, not another repair
                self.assertEqual([e["purpose"] for e in loop.case.events("role_invoked")],
                                 ["milestone_review", "milestone_repair", "milestone_review"])
                self.assertEqual((len(done.rounds), done.candidate.candidate_sha), (1, head))
                self.assertIn("H2", {r.id for r in done.reviews[-1].review.request.evidence})
                self.assertFalse(done.unresolved)

    async def test_a_recorded_merge_that_never_happened_is_made_up_for(self):
        for repair in (False, True):
            for go_on in ("continue", "retry", "hand back"):
                with self.subTest(repair=repair, go_on=go_on):
                    loop = self.milestone()
                    if repair:
                        loop.writes *= 2  # a retry repairs again
                        loop.case.cli.side_effect = lambda *a, **kw: (
                            loop.respond if not loop.calls else loop.pass_remaining)(*a, **kw)
                    with patch("vibebaton.git_ops.merge_branch_into", side_effect=Crash()), self.assertRaises(Crash):
                        await loop.execute()
                    if not repair:  # a killed engine leaves its checkout on the milestone branch
                        checkout, = loop.case.engine._worktree_root().glob("*/_ms_m1")
                        loop.git("-C", str(checkout), "switch", "-q", "ms")
                    calls = len(loop.calls)
                    if go_on == "continue":
                        engine_exits(self.store)
                    else:
                        self.store.update_milestone("run", "M1", TaskStatus.FAILED)
                        self.store.update_run_status("run", RunStatus.FAILED)
                        if go_on == "hand back":
                            taken = handoff.prepare_takeover_worktree(
                                self.store, loop.case.repo, loop.case.engine.cfg, "run")
                            loop.git("worktree", "remove", "--force", taken["worktree_path"])
                        self.go_on(go_on == "hand back")
                    done = await self.finish()
                    self.assertFalse(done.unresolved)
                    if go_on == "continue":  # only the review of a repair is still due
                        self.assertEqual(loop.calls[calls:], ["review"] * repair)
                        self.assertEqual(len(done.rounds), int(repair))

    def test_amending_the_takeover_baseline_cannot_be_handed_back(self):
        loop = self.milestone()
        self.store.update_milestone("run", "M1", TaskStatus.FAILED)
        self.store.update_run_status("run", RunStatus.FAILED)
        args = (self.store, loop.case.repo, loop.case.engine.cfg, "run")
        root = handoff.prepare_takeover_worktree(*args, actor="human")["worktree_path"]
        loop.git("-C", root, "commit", "--amend", "-qm", "replacement")
        info = handoff.inspect_handoff(*args)
        self.assertEqual((info["valid_base"], info["can_return"], info["ahead_commits"]), (False, False, 0))

    async def test_a_commit_in_the_takeover_folder_can_still_be_handed_back_after_a_retry(self):
        loop = self.milestone("bad")
        self.writer(lambda reply, *a, **kw: CRASHED)
        await self.finish(False)
        args = (self.store, loop.case.repo, loop.case.engine.cfg, "run")
        self.store.update_milestone("run", "M1", TaskStatus.FAILED)
        self.store.update_run_status("run", RunStatus.FAILED)
        first = handoff.prepare_takeover_worktree(*args, actor="human")
        tree = Path(first["worktree_path"])
        (tree / FILE).write_text("fixed by owner\n")
        loop.git("-C", str(tree), "add", FILE)
        loop.git("-C", str(tree), "commit", "-qm", "manual")
        self.store.retry_failed_run("run", cfg=loop.case.engine.cfg, resume_message="go")
        await self.finish(False)
        self.store.update_milestone("run", "M1", TaskStatus.FAILED)
        self.store.update_run_status("run", RunStatus.FAILED)
        handoff.prepare_takeover_worktree(*args)
        again = handoff.prepare_takeover_worktree(*args, actor="human")
        self.assertEqual((again["baseline_sha"], again["can_return"]), (first["baseline_sha"], True))
        handoff.cleanup_takeover_worktrees(*args)
        self.store.return_handoff_run("run", milestone_id="M1", branch_name="ms", baseline_sha=again["baseline_sha"],
                                      handoff_sha=again["head_sha"], changed_files=[FILE], resume_message="go")
        done = await self.finish()
        self.assertFalse(done.unresolved)
        self.assertEqual(loop.git("show", "dev:" + FILE).strip(), "fixed by owner")

    async def test_a_recorded_repair_merge_restores_a_deleted_checkout(self):
        loop = self.milestone()
        loop.case.cli.side_effect = lambda *a, **kw: (
            loop.respond if not loop.calls else loop.pass_remaining)(*a, **kw)
        with patch("vibebaton.git_ops.merge_branch_into", side_effect=Crash()), self.assertRaises(Crash):
            await loop.execute()
        checkout, = loop.case.engine._worktree_root().glob("*/_ms_m1")
        shutil.rmtree(checkout)
        engine_exits(self.store)
        done = await self.finish()
        self.assertFalse(done.unresolved)

    async def test_retry_after_git_integrated_a_repair_but_before_its_ledger_write(self):
        for prior, action in (("initial", "retry"), ("retry", "handoff"), ("handoff", "retry"), ("initial", "drift")):
            with self.subTest(prior=prior, action=action):
                loop = self.milestone()
                if prior == "handoff":
                    hand_back(loop.case, loop.git, FILE, "bad owner edit\n")  # gate repair in the -h checkout
                else:
                    if prior == "retry":
                        self.store.update_milestone("run", "M1", TaskStatus.FAILED)
                        fail_and_retry(self.store)
                    loop.case.cli.side_effect = lambda *a, **kw: (
                        loop.respond if not loop.calls else loop.pass_remaining)(*a, **kw)
                with patch.object(self.store, "finish_internal_merge", side_effect=Crash()), self.assertRaises(Crash):
                    await loop.execute()
                original = loop.git("rev-parse", "ms")
                calls, gates = len(loop.calls), len(loop.case.events("gate_receipt"))
                self.store.update_milestone("run", "M1", TaskStatus.FAILED)
                self.go_on(action != "retry")
                if action == "drift":
                    commit_on_milestone(loop.case, loop.git, FILE, "not handed back\n")
                    await self.finish(False)
                    self.assertFalse(loop.case.events("milestone_fix_applied"))
                    self.assertEqual((len(loop.calls), loop.git("show", "ms:" + FILE)), (calls, "not handed back"))
                    continue
                head = loop.git("rev-parse", "ms")
                done = await self.finish()
                self.assertEqual(loop.calls[calls:], ["review"])
                self.assertEqual(len(loop.case.events("gate_receipt")), gates + 2)
                self.assertEqual([e["commit_sha"] for e in loop.case.events("milestone_fix_applied")], [original])
                self.assertEqual(done.candidate.candidate_sha, head)
                self.assertEqual((done.repairs_used, loop.case.engine._milestone_limit(done)), (0, 1))
                self.assertFalse(done.unresolved)

    async def test_takeover_counts_only_commits_after_an_interrupted_integration(self):
        for stop in ("ledger", "gates"):
            with self.subTest(stop=stop):
                if stop == "ledger":
                    loop = self.milestone("bad")
                    with patch.object(self.store, "finish_internal_merge", side_effect=Crash()), self.assertRaises(Crash):
                        await loop.execute()
                    self.store.update_milestone("run", "M1", TaskStatus.FAILED)
                else:
                    loop = await self.die_in_the_gate_after_a_repair("fixed preset")
                self.store.update_run_status("run", RunStatus.FAILED)
                args = (self.store, loop.case.repo, loop.case.engine.cfg, "run")
                base = loop.git("rev-parse", "ms")
                first = handoff.prepare_takeover_worktree(*args)
                self.assertEqual(loop.case.events("handoff_worktree_prepared")[-1]["baseline_sha"], base)
                self.assertEqual((first["baseline_sha"], first["ahead_commits"], first["can_return"]), (base, 0, False))
                root = Path(first["worktree_path"])
                (root / FILE).write_text("by owner\n")
                loop.git("-C", str(root), "commit", "-qam", "manual")
                self.store.retry_failed_run("run", before_retry=lambda: handoff.cleanup_takeover_worktrees(*args))
                self.store.update_milestone("run", "M1", TaskStatus.FAILED)
                self.store.update_run_status("run", RunStatus.FAILED)
                again = handoff.prepare_takeover_worktree(*args)
                self.assertEqual((again["baseline_sha"], again["ahead_commits"], again["can_return"]), (base, 1, True))

    async def test_pause_integrates_a_finished_repair_and_stops_before_its_gates(self):
        for initial in ("broken", "bad"):
            with self.subTest(initial=initial):
                loop = self.milestone(initial)
                if initial == "broken":
                    loop.case.cli.side_effect = lambda *a, **kw: (
                        loop.respond if not loop.calls else loop.pass_remaining)(*a, **kw)

                def pause(reply, *args, **kw):
                    self.store.pause_run("run")
                    return reply(*args, **kw)
                self.writer(pause)
                token = self.store.claim_run_execution("run")
                with self.assertRaises(RunLimitPause):
                    await loop.execute()
                self.store.release_run_execution("run", token)
                self.assertEqual(loop.git("show", "ms:" + FILE).strip(), "fixed preset")
                self.assertEqual(len(loop.case.events("gate_receipt")), 2 if initial == "broken" else 1)
                self.store.resume_run("run")
                done = await self.finish()
                self.assertEqual(loop.calls.count("medium"), 1)  # the paid write is not repeated
                self.assertEqual((len(done.rounds), done.repairs_used), (1, 1))

    async def test_paused_heal_goes_on_after_its_gate_failed(self):
        loop = self.milestone()
        loop.case.cli.side_effect = lambda *a, **kw: (
            loop.respond if not loop.calls else loop.pass_remaining)(*a, **kw)
        loop.writes = ["bad preset", "fixed preset"]
        log = self.store.log_event

        def pause_after_failure(run, kind, *args, **kw):
            log(run, kind, *args, **kw)
            if kind == "repair_scope_checked" and kw["payload"]["result"] == "gate_failed":
                self.store.pause_run("run")
        with patch.object(self.store, "log_event", side_effect=pause_after_failure):
            with self.assertRaises(RunLimitPause):
                await loop.execute()
        self.store.resume_run("run")
        done = await self.finish()
        self.assertEqual((len(done.rounds), done.repairs_used, loop.writes), (1, 2, []))


class QuotaSignalTests(unittest.TestCase):
    def test_a_per_minute_quota_with_a_retry_delay_is_a_cooldown(self):
        text = "You exceeded your current quota, please check your plan and billing details. Please retry in 36.5s."
        structured = json.dumps({"error": {"code": 429, "message": text, "status": "RESOURCE_EXHAUSTED"}})
        for signal in (text, structured):
            info = parse_quota_signal("gemini_http", provider_type="http", stderr=signal, http_status=429)
            self.assertEqual((info.quota_kind, info.retry_after_sec), ("window_cooldown", 36.5))
        for signal, status in ((text.partition(" Please retry")[0], 429), ("Insufficient Balance, retry in 5s", None),
                               (text, 402)):
            info = parse_quota_signal("gemini_http", provider_type="http", stderr=signal, http_status=status)
            self.assertEqual(info.quota_kind, "billing_exhausted")


if __name__ == "__main__":
    unittest.main()
