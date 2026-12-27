"""Milestone recovery and quota-signal tests split from test_run_recovery."""
from __future__ import annotations

import json
import shutil
import unittest
from pathlib import Path
from unittest.mock import patch

from tests._run_recovery_support import (
    CRASHED,
    EXHAUSTED,
    Crash,
    MilestoneRecoveryBase,
    answer,
    commit_on_milestone,
    engine_exits,
    fail_and_retry,
    hand_back,
)
from tests.test_repair_scope import FILE
from tests.test_review_separation_engine import freeze
from vibebaton import handoff
from vibebaton.cli_runner import CLIResult
from vibebaton.quota_parser import parse_quota_signal
from vibebaton.review_repair import registered_dispatch
from vibebaton.schemas import RunLimitPause, RunStatus, TaskStatus


class MilestoneRecoveryTests(MilestoneRecoveryBase, unittest.IsolatedAsyncioTestCase):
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
                loop = self.milestone(initial, reject_first=initial == "broken")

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
                    loop = self.milestone(reject_first=repair)
                    if repair:
                        loop.writes *= 2  # a retry repairs again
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
        loop = self.milestone(reject_first=True)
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
                loop = self.milestone(reject_first=prior != "handoff")
                if prior == "handoff":
                    hand_back(loop.case, loop.git, FILE, "bad owner edit\n")  # gate repair in the -h checkout
                elif prior == "retry":
                    self.store.update_milestone("run", "M1", TaskStatus.FAILED)
                    fail_and_retry(self.store)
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
                loop = self.milestone(initial, reject_first=initial == "broken")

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
        loop = self.milestone(reject_first=True)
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
