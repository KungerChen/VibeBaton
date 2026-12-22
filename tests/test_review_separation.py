"""从发车快照、写入事件到引擎候选筛选的最小示例。"""

import json
import unittest
from typing import get_args

from vibebaton import model_catalog, review_separation as rs
from vibebaton.config import PolicySettings, parse_config_dict
from vibebaton.engine import CandidatePredicate

A = "claude-opus-5-5"
B = "gemini-4-neon"
FIRST = ("claude_sub", "opus@high")
SECOND = ("agy_sub", B)
MODELS = model_catalog.BUNDLED_MODELS
PROVIDERS = {"claude_sub": {"ready": True}, "agy_sub": {"ok": True}}


def launch(second=SECOND, *, providers=PROVIDERS, workers=(FIRST, SECOND), locked=True):
    return rs.compute_activation(
        {"micro_orchestrator": [FIRST], "milestone_reviewer": [second],
         "bulk_worker": workers, "brainstorm_and_final_gate": [SECOND], "human_gate_node": [SECOND]},
        models=MODELS, providers_cfg=providers, subscription_only=locked,
    )


class SeparationTests(unittest.TestCase):
    def setUp(self):
        self.snapshot = launch()
        self.ledger = rs.WriterLedger()

    def test_launch_to_dispatch(self):
        self.assertTrue(self.snapshot.active)
        self.assertEqual(self.snapshot.review_models, {A, B})
        frozen = json.loads(json.dumps(rs.snapshot_to_dict(self.snapshot)))
        snapshot = rs.snapshot_from_dict(frozen)
        self.assertEqual(snapshot, self.snapshot)
        self.ledger.records.append(rs.WriterRecord("task", "T", A, "fallback", False))
        predicate: CandidatePredicate = rs.make_candidate_predicate(
            "strict", snapshot, self.ledger, scope="task", target_id="T", purpose="review", models=MODELS)
        self.assertFalse(predicate(*FIRST))
        self.assertFalse(predicate("agy_sub", A))
        self.assertTrue(predicate(*SECOND))
        self.assertEqual(rs.identity_key(*FIRST, models=MODELS), A)

    def test_activation_filters_and_deduplication(self):
        http = ("gemini_http", B)
        ready = {**PROVIDERS, "gemini_http": {"ready": True}}
        for candidate, providers, reason in [
            (("host_native", B), PROVIDERS, "host_native"),
            (SECOND, {"claude_sub": {"ready": True}}, "provider_not_ready"),
            (SECOND, {**PROVIDERS, "agy_sub": {"ready": False}}, "provider_not_ready"),
            (("agy_sub", "unknown"), PROVIDERS, "unverified_identity"),
            (SECOND, {**PROVIDERS, "agy_sub": {"ready": True, "verified": False}}, "unverified_identity"),
            (http, ready, "blocked_by_subscription_lock"),
            (SECOND, {**PROVIDERS, "agy_sub": {"ok": True, "billing_kind": "metered"}},
             "blocked_by_subscription_lock"),
        ]:
            with self.subTest(candidate=candidate, reason=reason):
                snapshot = launch(candidate, providers=providers)
                self.assertFalse(snapshot.active)
                self.assertEqual(snapshot.excluded[":".join(candidate)], reason)
        self.assertTrue(launch(http, providers=ready, locked=False, workers=[FIRST]).active)
        self.assertFalse(launch(workers=[]).active)
        self.assertFalse(launch(("agy_sub", A)).active)
        for role in ("brainstorm_and_final_gate", "human_gate_node"):
            self.assertTrue(rs.is_human_gate_role(role))
        self.assertFalse(rs.is_human_gate_role("milestone_reviewer"))

    def test_all_sources_and_policies(self):
        for scope, purpose in (("task", "review"), ("milestone", "milestone_reviewer")):
            for source in get_args(rs.Source):
                ledger = rs.WriterLedger([rs.WriterRecord(scope, "X", A, source, True)])
                for policy in rs.POLICY_VALUES:
                    with self.subTest(scope=scope, source=source, policy=policy):
                        result = rs.evaluate_reviewer(policy, self.snapshot, ledger, scope=scope,
                                                      target_id="X", candidate_key=A, purpose=purpose)
                        allowed = policy == "relaxed" or (policy == "default" and scope == "task")
                        self.assertEqual(result.allowed, allowed)
                        self.assertEqual(result.alternatives, [] if allowed else [B])
                        self.assertTrue(result.reason_text_en.isascii())

    def test_latest_integration_and_dormancy(self):
        self.ledger.records.extend([
            rs.WriterRecord("milestone", "M", A, "execute", True),
            rs.WriterRecord("milestone", "M", B, "repair", True),
            rs.WriterRecord("milestone", "M", A, "expert", False),
            rs.WriterRecord("milestone", "other", A, "execute", True),
            rs.WriterRecord("task", "M", A, "execute", True),
        ])
        self.assertEqual(self.ledger.last_integrated_writer("M"), B)
        args = dict(scope="milestone", target_id="M", purpose="milestone_reviewer")
        self.assertTrue(rs.evaluate_reviewer("default", self.snapshot, self.ledger, candidate_key=A, **args).allowed)
        self.assertFalse(rs.evaluate_reviewer("default", self.snapshot, self.ledger, candidate_key=B, **args).allowed)
        for snapshot in (launch(workers=[]), rs.snapshot_from_dict(None)):
            self.assertTrue(rs.evaluate_reviewer("strict", snapshot, self.ledger, candidate_key=B, **args).allowed)

    def test_current_candidate_and_repair_seat(self):
        self.ledger.records.append(rs.WriterRecord("milestone", "M", A, "execute", True))
        self.ledger.reviewers = {("task", "T"): {B}, ("milestone", "M"): {B}}
        for purpose in ("takeover", "repair"):
            args = dict(scope="task", target_id="T", purpose=purpose)
            for policy in rs.POLICY_VALUES:
                verdict = rs.evaluate_writer(policy, self.snapshot, self.ledger, candidate_key=B, **args)
                self.assertEqual(verdict.allowed, policy != "strict")
        predicate = rs.make_candidate_predicate("strict", self.snapshot, self.ledger, **args)
        self.assertFalse(predicate(*SECOND))
        self.ledger.reviewers["task", "T"] = set()
        self.assertTrue(predicate(*SECOND))
        seat = dict(scope="milestone", target_id="M", purpose="repair_seat")
        for key in (A, B):
            verdict = rs.evaluate_writer("strict", self.snapshot, self.ledger, candidate_key=key, **seat)
            self.assertEqual(verdict.allowed, key == A)
            self.assertEqual(verdict.preferred, [A])

    def test_preflight(self):
        assignments = [rs.Assignment("node", "task", "T", A, "review", A),
                       rs.Assignment("gate", "milestone", "M", A, "milestone_reviewer")]
        self.ledger.records.append(rs.WriterRecord("milestone", "M", A, "execute", True))
        conflicts = rs.find_unsatisfiable("strict", self.snapshot, self.ledger, assignments)
        self.assertEqual([(c.node_id, c.kind, c.suggestions) for c in conflicts],
                         [("node", "self_review", [B]), ("gate", "cross_node", [B])])
        self.ledger.records.append(rs.WriterRecord("milestone", "M", B, "repair", False))
        self.assertEqual(rs.find_unsatisfiable("strict", self.snapshot, self.ledger, assignments)[1].kind,
                         "unsatisfiable")
        self.assertEqual(rs.find_unsatisfiable("relaxed", self.snapshot, self.ledger, assignments), [])

    def test_policy_loading(self):
        self.assertEqual(PolicySettings().review_separation, "relaxed")
        self.assertEqual(parse_config_dict({}).policies.review_separation, "relaxed")
        for value in ("relaxed", "default", "strict"):
            self.assertEqual(parse_config_dict({"policies": {"review_separation": value}}).policies.review_separation,
                             value)
        for value in ("STRICT", "", True, []):
            with self.assertRaises(ValueError) as error:
                parse_config_dict({"policies": {"review_separation": value}})
            self.assertEqual(str(error.exception), "Invalid policies.review_separation. Expected relaxed, default or strict.")
