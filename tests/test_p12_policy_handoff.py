"""Phase 12 after Phase 10: approval policy and failure handling agree.

The draft's hand-off rules for Phase 10 landing first:
- automatic ``retry_with_scope`` needs a policy without ``task_scope_amendment``;
- failure-handling events carry the run's approval policy version;
- retry and ``/resolve`` validate ``idempotency_key`` with one function.
"""

from __future__ import annotations

import json
import unittest

from tests.test_failure_diagnosis import FailedRun, FakeDiagnostician, verdict
from vibebaton import diagnosis
from vibebaton.approval_policy import ApprovalPolicy, validate_idempotency_key
from vibebaton.diagnosis import DiagnosisError

SCOPE = {"task_id": "T1", "add_paths": ["tests/test_api.py"]}


def policy(*gates: str, version: int = 1) -> ApprovalPolicy:
    return ApprovalPolicy(tuple(gates), "custom", version, "run_baseline", "project_default")


class AutoScopeNeedsPolicyTests(unittest.TestCase):
    def decide(self, gates: tuple[str, ...] | None, reply: str):
        run = FailedRun(self)
        result = run.diagnose(FakeDiagnostician(reply))
        return diagnosis.auto_apply_plan(
            run.store, run.run_id, result, policy=None if gates is None else policy(*gates),
        )

    def test_scope_amendment_gate_keeps_the_scope_extension_for_a_person(self) -> None:
        plan, reason = self.decide(("task_scope_amendment", "final_merge"), verdict())
        self.assertEqual((plan, reason), (None, "approval_policy_requires_confirmation"))

    def test_policies_without_that_gate_still_allow_it(self) -> None:
        for gates in ((), ("milestone_amendment", "final_merge"), None):
            with self.subTest(gates=gates):
                plan, reason = self.decide(gates, verdict())
                self.assertIsNone(reason)
                self.assertEqual(plan["scope_extension"], SCOPE)

    def test_the_gate_does_not_hold_back_actions_that_keep_the_scope(self) -> None:
        run = FailedRun(self, exit_codes=(1, 124), out_of_scope=())
        timeout = verdict("transient", {"kind": "retry_with_gate_timeout", "task_id": "T1", "gate_timeout_sec": 3600})
        result = run.diagnose(FakeDiagnostician(timeout))
        plan, reason = diagnosis.auto_apply_plan(run.store, run.run_id, result, policy=policy("task_scope_amendment"))
        self.assertEqual((plan["gate_timeout_sec"], reason), (3600, None))


class PolicyVersionOnFailureEventsTests(unittest.TestCase):
    def test_an_extended_retry_records_the_policy_version(self) -> None:
        run = FailedRun(self)
        run.store.initialize_approval_policy(run.run_id, policy("final_merge", version=1))
        run.diagnose(FakeDiagnostician())

        run.store.retry_failed_run(run.run_id, scope_extension=SCOPE, diagnosis_id="diagnosis_1",
                                   actor="engine", source="auto_apply", setting=diagnosis.AUTO_APPLY_SETTING)

        for kind in ("task_scope_extended", "failure_retried"):
            [payload] = run.payloads(kind)
            self.assertEqual(payload["policy_version"], 1, kind)

    def test_without_a_recorded_policy_or_for_a_plain_retry_nothing_is_added(self) -> None:
        run = FailedRun(self)
        run.diagnose(FakeDiagnostician())
        run.store.retry_failed_run(run.run_id, scope_extension=SCOPE, diagnosis_id="diagnosis_1")
        for kind in ("task_scope_extended", "failure_retried"):
            [payload] = run.payloads(kind)
            self.assertNotIn("policy_version", payload, kind)

        plain = FailedRun(self)
        plain.store.initialize_approval_policy(plain.run_id, policy("final_merge"))
        plain.store.retry_failed_run(plain.run_id)
        self.assertEqual(plain.payloads("failure_retried"), [{"task_ids": ["T1"], "milestone_ids": ["M1"]}])


class SharedIdempotencyKeyTests(unittest.TestCase):
    BAD = ("", " ", "two words", "x" * 129, "semi;colon", 7)
    GOOD = ("k", "approve-milestone_amendment", "auto:run-1:0", "tab-1.2", "x" * 128)

    def test_one_rule(self) -> None:
        for key in self.GOOD:
            with self.subTest(key=key):
                validate_idempotency_key(key)
        for key in self.BAD:
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "idempotency_key"):
                validate_idempotency_key(key)

    def test_retry_and_resolve_both_apply_it(self) -> None:
        run = FailedRun(self)
        run.diagnose(FakeDiagnostician())
        with self.assertRaises(DiagnosisError) as caught:
            run.store.retry_failed_run(run.run_id, scope_extension=SCOPE, idempotency_key="two words")
        self.assertEqual(caught.exception.code, "invalid_idempotency_key")
        with self.assertRaisesRegex(ValueError, "idempotency_key"):
            run.store.resolve_decision(run.run_id, "approve", idempotency_key="two words")


if __name__ == "__main__":
    unittest.main()
