"""Shared fixtures and helpers for run-recovery tests."""
from __future__ import annotations

import asyncio
import json
from unittest.mock import patch

from tests import test_repair_milestones as milestones, test_repair_restart as restarts
from tests.test_repair_scope import FILE
from vibebaton.cli_runner import CLIResult
from vibebaton.schemas import RunStatus, TaskStatus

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


class TaskRecoveryBase:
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

    @staticmethod
    def write_nothing(stop):
        def reviewer(file, state):
            raise stop
        return reviewer


class MilestoneRecoveryBase:
    def milestone(self, initial="broken", *, reject_first=False):
        loop = milestones.MilestoneLoopTests()
        loop.enterContext = self.enterContext
        loop.prepare(initial)
        self.loop, self.store = loop, loop.store
        if reject_first:
            def review_then_pass(*args, **kw):
                reply = loop.respond if not loop.calls else loop.pass_remaining
                return reply(*args, **kw)
            loop.case.cli.side_effect = review_then_pass
        else:
            loop.case.cli.side_effect = loop.pass_remaining
        loop.writes = ["fixed preset"]
        return loop

    async def finish(self, success=True):
        result = await self.loop.execute()
        self.assertEqual(result, success, [e["message"] for e in self.store.get_events("run", limit=-1)
                                           if e["kind"] == "milestone_blocked"])
        return self.store.get_repair_state(self.loop.node)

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
