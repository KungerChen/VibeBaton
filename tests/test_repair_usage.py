"""Phase 32 M6-T03: run-wide usage, the current metering period and node budgets stay independent.

Extends the M6 recovery fixture: temporary SQLite store, real Git objects, a fixed clock
and scripted ledger transitions. Call events are written the way the engine writes them.
"""
from __future__ import annotations

import unittest

from tests.test_repair_recovery import RecoveryFixture
from vibebaton.db import StateStore
from vibebaton.report import compute_repair_usage, compute_run_limit_state
from vibebaton.review_repair import CycleOpening, NodeKey

AC28_USAGE = (1, 16.0, 0.12)


class UsageFixture(RecoveryFixture):
    def setUp(self) -> None:
        super().setUp()
        self.calls = 0

    def call(self, run: str, purpose: str = "task_review", target: str = "A", *, kind: str = "task",
             completed: dict | None = None, **invoked) -> str:
        """One dispatched call: ``role_invoked`` then ``role_completed`` with the same identity."""
        self.calls += 1
        base = {"purpose": purpose, "call_id": f"call-{self.calls}", "role": "worker", "provider": "p",
                "model": "m", "node_kind": kind, "target_id": target, "cycle": 0, "attempt": 1,
                "artifact_key": f"key-{self.calls}", "candidate_id": "C1", "round": 1, **invoked}
        self.log(run, "role_invoked", base)
        if completed is not None:
            self.log(run, "role_completed", {**base, "status": "ok", **completed})
        return base["call_id"]

    def routed(self, run: str, reason: str, **invoked) -> str:
        """A repair dispatch whose routing plan records why this writer was chosen."""
        call_id = f"call-{self.calls + 1}"
        self.log(run, "repair_routing", {"routing_id": call_id, "phase": "plan", "status": "dispatch",
                                         "reason": reason})
        self.call(run, "task_repair", completed={"cost_usd": 0.01}, **invoked)
        self.log(run, "repair_routing", dict(
            routing_id=call_id, call_id=call_id, phase="result", status="ok", node_kind="task", target_id="A",
            cycle=0, candidate_id="C1", round=invoked.get("round", 1), attempt=invoked.get("attempt", 1),
            actual_target={"model": "m"}, role_takeover=False, capability_upgrade=reason != "minor_fix",
            availability_fallback=invoked.get("attempt", 1) > 1))
        return call_id

    def usage(self, run: str, node: NodeKey | None = None, state=None, store: StateStore | None = None) -> dict:
        events = (store or self.store).get_events(run, limit=-1)
        return compute_repair_usage(events, node=node, state=state)

    @staticmethod
    def triple(usage: dict) -> tuple:
        return usage["invocations"], usage["model_duration_sec"], usage["reported_cost_usd"]


class LimitResumeTests(UsageFixture):
    """AC28 and the existing baseline rules for raising, cancelling and ordinary pauses."""

    def hit_limit(self, run: str):
        node = NodeKey(run, "task", "A")
        state = self.reject(self.start(node))
        self.log(run, "limits_in_force", {"max_invocations": 1})
        self.call(run, completed={"duration_sec": 16, "cost_usd": 0.12})
        reached = compute_run_limit_state(self.store.get_events(run, limit=-1))["reached"]
        self.assertEqual((reached["limit"], reached["measured_value"]), ("max_invocations", 1))
        self.log(run, "limit_reached", {"limit": "max_invocations"})
        return node, state

    def test_explicit_resume_starts_a_new_period_and_keeps_history(self):
        for name, limits, reaches_again in (
            ("same", {"max_invocations": 1}, True),
            ("raised", {"max_invocations": 2}, False),
            ("cancelled", {"max_invocations": 0}, False),
        ):
            with self.subTest(resume=name):
                run = self.create("ac28-" + name)
                node, state = self.hit_limit(run)
                paused = self.usage(run, node, state)
                resumed = self.log(run, "limits_in_force", limits)  # explicit user resume

                for store in (self.store, StateStore(self.db_path)):  # a restart reads the same numbers
                    after = self.usage(run, node, state, store)
                    self.assertEqual(after["period"]["invocations"], 0)
                    self.assertEqual(after["period_baseline_event_id"], resumed)
                    self.assertEqual(self.triple(after["cumulative"]), AC28_USAGE)
                    self.assertEqual(after["node"], paused["node"])
                    self.assertEqual(after["node"], {"cycle": 0, "valid_rejects": 1, "repairs_used": 0,
                                                     "repair_limit": 2})
                    self.assertEqual(after["calls"], paused["calls"])
                if name == "cancelled":
                    self.assertIsNone(after["limits"])

                self.call(run, completed={"duration_sec": 4, "cost_usd": 0.03})
                again = self.usage(run, node, state)
                self.assertEqual(self.triple(again["period"]), (1, 4.0, 0.03))
                self.assertEqual(self.triple(again["cumulative"]), (2, 20.0, 0.15))
                reached = compute_run_limit_state(self.store.get_events(run, limit=-1))["reached"]
                self.assertEqual(reached is not None, reaches_again)

    def test_pause_restart_and_limit_edits_without_a_limit_pause_keep_the_baseline(self):
        run = self.create("no-refresh")
        node, state = self.hit_limit(run)
        self.log(run, "run_paused", {})
        self.log(run, "run_resumed", {})
        for store in (self.store, StateStore(self.db_path)):
            held = self.usage(run, node, state, store)
            self.assertEqual(held["period_baseline_event_id"], 0)
            self.assertEqual(self.triple(held["period"]), AC28_USAGE)
            self.assertEqual(self.triple(held["cumulative"]), AC28_USAGE)

        # Raising the limit later still applies the existing rule for the unresolved limit pause.
        resumed = self.log(run, "limits_in_force", {"max_invocations": 3})
        self.call(run, completed={"duration_sec": 2, "cost_usd": 0.01})
        self.assertEqual(self.usage(run)["period_baseline_event_id"], resumed)

        # Without a limit pause, a limit edit, an ordinary pause and a restart never move it.
        self.log(run, "limits_in_force", {"max_invocations": 9})
        self.log(run, "run_paused", {})
        self.log(run, "run_resumed", {})
        later = self.usage(run, store=StateStore(self.db_path))
        self.assertEqual(later["period_baseline_event_id"], resumed)
        self.assertEqual(self.triple(later["period"]), (1, 2.0, 0.01))
        self.assertEqual(self.triple(later["cumulative"]), (2, 18.0, 0.13))

    def test_period_reading_is_the_unchanged_limit_state_usage(self):
        run = self.create("same-usage")
        self.hit_limit(run)
        self.log(run, "limits_in_force", {"max_invocations": 4})
        self.call(run, completed={"duration_sec": 5})
        events = self.store.get_events(run, limit=-1)
        self.assertEqual(compute_repair_usage(events)["period"], compute_run_limit_state(events)["usage"])
        without_limits = [e for e in events if e["kind"] not in ("limit_reached", "limits_in_force")]
        self.assertEqual(compute_repair_usage(events)["cumulative"],
                         compute_run_limit_state(without_limits)["usage"])


class ReviewerAdmissionTests(unittest.IsolatedAsyncioTestCase):
    async def test_limit_one_still_allows_a_review_after_failed_launch(self):
        from tests.test_repair_review_calls import ReviewCalls, result

        case = ReviewCalls()
        case.enterContext = self.enterContext
        case.setUp()
        self.addCleanup(case.doCleanups)
        case.store.log_event("v1", "limits_in_force", payload={"max_invocations": 1})
        case.cli.side_effect = [result("error", failure_kind="startup_error"), result()]
        await case.call()
        self.assertEqual([e["provider"] for e in case.events()], ["main", "backup"])
        usage = compute_repair_usage(case.store.get_events("v1", limit=-1))
        self.assertEqual(usage["period"]["invocations"], 1)
        self.assertEqual(usage["calls"]["review_fallbacks"], 1)


class CallKindTests(UsageFixture):
    """AC18: actual calls count once each, non-starts never, and missing cost stays unknown."""

    def test_call_kinds_are_counted_separately(self):
        run = self.create("kinds")
        node = NodeKey(run, "task", "A")
        self.call(run, completed={"cost_usd": 0.02})                                # review
        self.call(run, attempt=2, completed={"cost_usd": 0.02})                     # review fallback seat
        self.call(run, correction=1, completed={})                                  # correction, no cost
        self.routed(run, "minor_fix")                                               # original writer
        self.routed(run, "repeated_rejection", round=2)                             # escalation
        self.routed(run, "major_rework", round=3, attempt=2)                        # escalation via fallback
        self.call(run, "task_repair", round=3, attempt=3, self_heal=True, completed={"cost_usd": 0.0})
        self.call(run, "task_repair", round=4, completed={"status": "error", "failure_kind": "startup_error"})
        self.call(run, "task_repair", round=5)                                      # in flight
        self.call(run, target="B", completed={"cost_usd": 0.5})                     # sibling node
        self.log(run, "limit_reached", {"limit": "max_invocations"})                # no effect without limits

        usage = self.usage(run, node)
        self.assertEqual(usage["calls"], {
            "invocations": 8, "reviews": 3, "review_fallbacks": 1, "corrections": 1, "repairs": 5,
            "repair_fallbacks": 1, "escalations": 2, "role_takeovers": 0, "unreported_cost": 1,
        })
        whole = self.usage(run)
        self.assertEqual(whole["calls"]["invocations"], 9)
        self.assertEqual(whole["cumulative"]["invocations"], 9)  # proven non-start released once
        self.assertEqual(whole["cumulative"]["unreported_cost_invocations"], 1)
        self.assertEqual(whole["cumulative"]["reported_cost_usd"], 0.57)
        self.assertEqual(whole["cumulative"], whole["period"])

    def test_review_startup_failure_leaves_capacity_for_real_fallback(self):
        run = self.create("review-cap")
        self.log(run, "limits_in_force", {"max_invocations": 1})
        identity = dict(review_id="R1", review_kind="task", correction=0, candidate_sha="a" * 40,
                        tree_sha="b" * 40, base_sha="c" * 40, template_sha256="d" * 64, context_hash="e" * 64)
        self.call(run, completed={"status": "error", "failure_kind": "startup_error"}, **identity)
        self.assertIsNone(compute_run_limit_state(self.events(run))["reached"])
        self.call(run, attempt=2, completed={"cost_usd": 0.1}, **identity)
        usage = self.usage(run)
        self.assertEqual((usage["calls"]["invocations"], usage["calls"]["review_fallbacks"]), (1, 1))
        self.assertEqual(usage["cumulative"]["invocations"], 1)
        for changed in ({"model": "other"}, {"review_id": "other"}, {"context_hash": "f" * 64}, {"cached_tokens": 1}):
            self.call(run, completed={"status": "error", "failure_kind": "startup_error", **changed}, **identity)
        self.assertEqual(self.usage(run)["cumulative"]["invocations"], 5)

    def test_execution_identity_and_actual_routing_result(self):
        run = self.create("actual")
        node = NodeKey(run, "task", "A")
        worker = dict(call_id="worker-1", purpose="task_execute", artifact_key="t", target_id="A",
                      selection_source="lineup", cycle=0, role="worker", provider="p", model="m")
        self.log(run, "role_invoked", worker)
        self.log(run, "role_completed", dict(worker, status="ok"))
        for index, (status, takeover, upgrade) in enumerate([("auth_failed", False, False),
                                                              ("ok", True, False), ("ok", False, True)], 1):
            call_id = f"call-{index}"
            plan = dict(routing_id=call_id, node_kind="task", target_id="A", cycle=0,
                        candidate_id="C1", round=index, attempt=1, reason="major_rework")
            self.log(run, "repair_routing", dict(plan, phase="plan", status="dispatch"))
            self.call(run, "task_repair", round=index, completed={"status": status})
            self.log(run, "repair_routing", dict(plan, phase="result", status=status, call_id=call_id,
                                                  actual_target={"model": "m"} if status == "ok" else None,
                                                  capability_upgrade=upgrade, role_takeover=takeover))
        calls = self.usage(run, node)["calls"]
        self.assertEqual((calls["invocations"], calls["escalations"], calls["role_takeovers"]), (4, 1, 1))

    def test_missing_cost_is_never_reported_as_zero(self):
        for completed, reported, unknown in (({"cost_usd": 0}, 0.0, 0), ({}, 0.0, 1), ({"cost_usd": None}, 0.0, 1),
                                             ({"cost_usd": "0.1"}, 0.0, 1), ({"cost_usd": -1}, 0.0, 1),
                                             ({"cost_usd": 0.25}, 0.25, 0)):
            with self.subTest(completed=completed):
                run = self.create(f"cost-{self.calls}")
                self.call(run, completed=completed)
                usage = self.usage(run, NodeKey(run, "task", "A"))
                self.assertEqual(usage["cumulative"]["reported_cost_usd"], reported)
                self.assertEqual(usage["cumulative"]["unreported_cost_invocations"], unknown)
                self.assertEqual(usage["calls"]["unreported_cost"], unknown)

    def test_released_call_needs_a_matching_identity(self):
        run = self.create("release")
        call = self.call(run, "task_repair")
        self.log(run, "role_completed", {"purpose": "task_repair", "call_id": call, "role": "worker",
                                         "provider": "p", "model": "OTHER", "node_kind": "task", "target_id": "A",
                                         "cycle": 0, "attempt": 1, "artifact_key": "key-1", "candidate_id": "C1",
                                         "round": 1, "status": "error", "failure_kind": "startup_error"})
        usage = self.usage(run, NodeKey(run, "task", "A"))
        self.assertEqual((usage["calls"]["repairs"], usage["cumulative"]["invocations"]), (1, 1))


class NodeBudgetTests(UsageFixture):
    """Retries, escalation, approvals and corrections never reset the wrong counter."""

    def test_undispatched_repair_is_not_charged(self):
        run = self.create("undispatched")
        node = NodeKey(run, "task", "A")
        state = self.reject(self.start(node))
        self.log(run, "limits_in_force", {"max_invocations": 1})
        self.call(run, completed={"duration_sec": 16, "cost_usd": 0.12})
        self.log(run, "limit_reached", {"limit": "max_invocations"})
        self.log(run, "repair_routing", {"routing_id": "planned", "phase": "plan", "status": "dispatch",
                                         "reason": "repeated_rejection"})
        usage = self.usage(run, node, self.store.read_recovery(node).state)
        self.assertEqual((usage["node"]["valid_rejects"], usage["node"]["repairs_used"]), (1, 0))
        self.assertEqual((usage["calls"]["repairs"], usage["calls"]["escalations"]), (0, 0))
        self.assertEqual(self.store.read_recovery(node).state, state)

    def test_ledger_steps_keep_cumulative_and_only_retry_opens_a_cycle(self):
        run = self.create("ledger")
        a, b = NodeKey(run, "task", "A"), NodeKey(run, "task", "B")
        state = self.two_rejects(a)
        sibling = self.two_rejects(b)
        self.call(run, completed={"duration_sec": 16, "cost_usd": 0.12})
        self.routed(run, "repeated_rejection", round=2)
        self.call(run, correction=1, completed={"cost_usd": 0.01})
        self.log(run, "approval_resolved", {"purpose": "review_retry", "target_id": "A"})
        before = self.usage(run, a, state)
        self.assertEqual((before["node"]["valid_rejects"], before["node"]["repairs_used"]), (2, 1))

        # A sibling retry, then this node's own explicit retry.
        scope_b = self.retry(run, tasks=["B"], reopened=["M1"])
        self.commit(sibling, CycleOpening(scope_b, self.candidate(b, scope_b.event_id)), "open-B")
        unchanged = self.usage(run, a, self.store.read_recovery(a).state)
        self.assertEqual(unchanged["node"], before["node"])

        scope_a = self.retry(run, tasks=["A"], reopened=["M1"])
        opened = self.commit(state, CycleOpening(scope_a, self.candidate(a, scope_a.event_id)), "open-A")
        for store in (self.store, StateStore(self.db_path)):
            after = self.usage(run, a, store.read_recovery(a).state, store)
            self.assertEqual(after["node"], {"cycle": scope_a.event_id, "valid_rejects": 0, "repairs_used": 0,
                                             "repair_limit": 2})
            self.assertEqual(after["cumulative"], before["cumulative"])
            self.assertEqual(after["calls"], before["calls"])
        self.assertEqual(opened.issues, state.issues)

    def test_state_for_another_node_is_rejected(self):
        run = self.create("mismatch")
        state = self.start(NodeKey(run, "task", "A"))
        with self.assertRaises(ValueError):
            compute_repair_usage([], node=NodeKey(run, "task", "B"), state=state)


if __name__ == "__main__":
    unittest.main()
