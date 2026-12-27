"""No model that may repair has quota left: the run asks and waits, and an approval goes on with the repair.

Real Git, SQLite and gates with a scripted transport, on the fixtures of test_run_recovery.
"""
from __future__ import annotations

import json
import unittest

from tests import _run_recovery_support as recovery, test_repair_review as reviews
from tests._run_recovery_support import answer
from tests.test_repair_scope import FILE
from vibebaton.cli_runner import CLIResult
from vibebaton.db import DecisionConflictError
from vibebaton.schemas import RunStatus

LIMITED = CLIResult("rate_limited", 1, "", "usage limit reached", 0, [], retry_after_sec=90_000)


def limit_all(case, seconds=90_000):
    """Every provider is limited for longer than the engine would wait. Zero lifts the limit."""
    for name in case.engine.cfg.providers:
        case.store.reset_provider_backoff(name)
        if seconds:
            case.store.trigger_provider_cooldown(name, [seconds], "limit", explicit_wait_sec=seconds)


class LimitedRepairTests(unittest.IsolatedAsyncioTestCase):
    task = recovery.TaskRecoveryBase.task
    write_then = staticmethod(recovery.TaskRecoveryBase.write_then)
    milestone = recovery.MilestoneRecoveryBase.milestone
    finish = recovery.MilestoneRecoveryBase.finish
    writer = recovery.MilestoneRecoveryBase.writer

    async def wait_out(self, case, enter, role, *, unfinished=False):
        """An early approval and a refusal both lead back to the question. Neither spends a call."""
        store, spent = case.store, len(case.events("role_invoked"))
        seat = case.engine.cfg.roles[role]

        async def refuse_and_resume():
            prior = case.events("waiting_human_decision")[-1]
            answer(store, "reject")
            self.assertEqual(store.get_run("run")["status"], RunStatus.PAUSED)
            if prior.get("reason") == "unfinished_write" and prior["task_id"]:
                with self.assertRaises(DecisionConflictError):
                    store.record_human_decision("run", "approve", task_id=prior["task_id"], require_single=True,
                                                preserve_pause=True)
            store.resume_run("run")
            await enter()
            again = case.events("waiting_human_decision")[-1]
            self.assertNotEqual(again["decision_id"], prior["decision_id"])
            self.assertEqual(again["candidate_sha"], prior["candidate_sha"])
            return again

        if unfinished:
            self.assertEqual((await refuse_and_resume()).get("reason"), "unfinished_write")
        self.assertRegex(answer(store), seat.provider + ":" + seat.model.partition("@")[0]
                         + r" 限流，预计 \d\d-\d\d \d\d:\d\d 恢复。")
        await enter()
        await refuse_and_resume()
        self.assertEqual(len(case.events("role_invoked")), spent)
        limit_all(case, 0)
        answer(store)

    async def test_task_repair(self):
        for how in ("cooling", "limited", "unfinished"):
            with self.subTest(how=how):
                fx = self.task()
                limit_at = "task_review" if how == "cooling" else "task_repair"

                def respond(*args, **kw):
                    result = fx.loop.respond(*args, **kw)
                    if fx.loop.calls[-1] == limit_at and fx.loop.calls.count(limit_at) == 1:
                        limit_all(fx.case)
                    return result
                fx.case.cli.side_effect = respond
                repair = dict(limited=[lambda *_: LIMITED], unfinished=[self.write_then(LIMITED)]).get(how, [])
                await fx.scheduled([fx.loop.wrong, "MINOR_FIX", *repair], False)
                await self.wait_out(fx.case, lambda: fx.scheduled([], False), "bulk_worker", unfinished=how == "unfinished")
                done = await fx.scheduled([fx.loop.right, "PASS"])
                # An unfinished draft is never continued. The repair starts again from the sealed commit.
                self.assertEqual([r.failure_key for r in done.rounds],
                                 ["retried", None] if how == "unfinished" else [None])
                fx.assert_merged_once()

    def plain(self, *args, **kw):
        """An ordinary writer fixes the file. The reviewer passes it, or asks for an amendment first."""
        state = self.store.get_repair_state(self.loop.node)
        raw = dict(reviews.initial_pass(), target_id="M1", candidate_id=state.candidate.candidate_id)
        if self.loop.case.events("role_invoked")[-1]["role"] == "critical_executor":
            (kw["workdir"] / FILE).write_text("fixed preset\n")
            return CLIResult("ok", 0, "done", "", 0, [])
        if self.store.open_scope_deferrals("run", "M1"):
            raw.update(resolved_deferral_ids=["D1"])
        elif state.reviews:
            raw.update(delta_result="related")
        else:
            raw.update(verdict="PLAN_AMENDMENT", summary="Amend")
        return CLIResult("ok", 0, json.dumps(raw), "", 0, [])

    async def test_milestone_repair(self):
        for start, how in (("broken", "limited"), ("broken", "unfinished"), ("broken", "heal"), ("bad", "cooling"),
                           ("bad", "unfinished"), ("bad", "retried"), ("amend", "cooling"), ("amend", "limited"),
                           ("amend", "unfinished"), ("deferred", "limited")):
            with self.subTest(start=start, how=how):
                loop = self.milestone("bad" if start == "bad" else "broken")
                case, passed = loop.case, loop.pass_remaining
                if start == "broken":
                    case.cli.side_effect = lambda *a, **kw: (passed if loop.calls else loop.respond)(*a, **kw)
                elif start != "bad":
                    case.cli.side_effect = self.plain
                if start == "deferred":
                    self.store.log_event("run", "scope_deferred", milestone_id="M1", payload=dict(
                        deferral_id="D1", criterion_ref="AC-2", suggested_paths=[FILE]))

                def limited(reply, *args, **kw):
                    if how in ("unfinished", "heal"):
                        (kw["workdir"] / FILE).write_text("half written")
                    limit_all(case)
                    return LIMITED

                def fail_the_gate_first(reply, *args, **kw):
                    result = reply(*args, **kw)
                    self.writer(limited)
                    return result
                if how == "heal":
                    loop.writes = ["bad preset", "fixed preset"]
                    self.writer(fail_the_gate_first)
                elif how in ("limited", "unfinished"):
                    self.writer(limited)
                elif how == "retried":
                    self.writer(lambda reply, *a, **kw: recovery.CRASHED)
                    await self.finish(False)
                    recovery.fail_and_retry(self.store)
                    limit_all(case)
                elif start == "bad":
                    limit_all(case)
                await self.finish(False)
                if start == "amend":
                    if how == "cooling":
                        limit_all(case)
                    self.assertEqual(answer(self.store), "Amend")
                    await self.finish(False)
                await self.wait_out(case, lambda: self.finish(False), "critical_executor", unfinished=how == "unfinished")
                done = await self.finish()
                self.assertFalse(done.unresolved)
                self.assertEqual(loop.git("show", "dev:" + FILE).strip(), "fixed preset")
                again = dict(unfinished="retried", retried="retried", heal="gate_failed").get(how)
                self.assertEqual([r.failure_key for r in done.rounds],
                                 [again, None] if again else [] if start == "deferred" else [None])
                # An approved repair that ran out of quota halfway does not use up one of the two rounds.
                self.assertEqual(len(case.events("milestone_fix_round_voided")),
                                 how in ("unfinished", "heal") or start == "deferred")


if __name__ == "__main__":
    unittest.main()
