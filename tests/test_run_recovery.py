"""One mishap must not strand a run: the cut-short call is settled and the user can go on.

Real Git, SQLite and gates with a scripted transport, on the Phase 32 task and milestone fixtures.
"""
from __future__ import annotations

import asyncio
import json
import unittest
from pathlib import Path
from unittest.mock import patch

from tests._run_recovery_support import (
    CRASHED,
    EXHAUSTED,
    Crash,
    TaskRecoveryBase,
    answer,
    commit_on_milestone,
    engine_exits,
    fail_and_retry,
    hand_back,
    pause_and_resume,
)
from vibebaton import git_ops
from vibebaton.cli_runner import CLIResult
from vibebaton.db import DecisionConflictError
from vibebaton.review_repair import registered_dispatch
from vibebaton.schemas import RunStatus, TaskStatus


class TaskRecoveryTests(TaskRecoveryBase, unittest.IsolatedAsyncioTestCase):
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
        before = fx.store.get_events("run", limit=-1)
        with self.assertRaises(DecisionConflictError):
            fx.store.record_human_decision("run", "approve", require_single=True, preserve_pause=True)
        self.assertEqual(fx.store.get_events("run", limit=-1), before)
        self.assertEqual(fx.store.get_task("run", "T1")["status"], TaskStatus.WAITING_HUMAN)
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

    async def test_failed_takeover_worktree_rolls_back_fresh_branch_for_retry(self):
        fx = self.task()
        with patch.object(git_ops, "create_takeover_worktree", side_effect=git_ops.GitError("worktree boom")):
            await fx.scheduled([], False)
        self.assertEqual(fx.store.get_task("run", "T1")["status"], TaskStatus.FAILED)
        self.assertFalse(git_ops._branch_exists(fx.case.repo, "baton/run/T1"))
        fail_and_retry(fx.store)
        await fx.scheduled([fx.loop.right, "PASS"])
        fx.assert_merged_once()

    async def test_provider_auth_expired_at_attempt_zero_clamps_attempts_to_zero(self):
        from vibebaton.engine import _ProviderAuthExpired

        fx = self.task()
        auth_err = _ProviderAuthExpired("codex", login_cmd="codex login", api_key_env=None)
        with patch.object(fx.case.engine, "_create_fresh_takeover", side_effect=auth_err):
            await fx.scheduled([], False)
        self.assertEqual(fx.store.get_task("run", "T1")["attempts"], 0)
        self.assertTrue(fx.store.list_open_decisions("run"))

    async def test_execute_locked_awaits_cancelled_children_before_releasing_lock(self):
        from vibebaton.engine import FailureDelivery

        fx = self.task()
        order: list[str] = []
        child_started = asyncio.Event()
        child_unblock = asyncio.Event()

        async def slow_child():
            child_started.set()
            try:
                await child_unblock.wait()
            except asyncio.CancelledError:
                await asyncio.sleep(0.02)
                order.append("child_cleaned")
                raise

        async def fake_claimed(run_id: str) -> RunStatus:
            fx.case.engine._run_children[run_id].add(asyncio.create_task(slow_child()))
            await child_started.wait()
            return RunStatus.COMPLETED

        real_release = fx.store.release_run_execution

        def tracking_release(run_id: str, token: str, *, cancelled: bool = False):
            order.append("lock_released")
            return real_release(run_id, token, cancelled=cancelled)

        token = fx.store.claim_run_execution("run")
        fx.case.engine._failures["run"] = FailureDelivery()
        with patch.object(fx.case.engine, "_execute_run_claimed", side_effect=fake_claimed), patch.object(
                fx.store, "release_run_execution", side_effect=tracking_release):
            outer = asyncio.create_task(fx.case.engine._execute_locked("run", token))
            await child_started.wait()
            await asyncio.sleep(0)
            outer.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await outer
        self.assertEqual(order, ["child_cleaned", "lock_released"])


if __name__ == "__main__":
    unittest.main()
