"""职责分离三档策略矩阵、窄反向守卫、身份归一与快照冻结单测。"""

import json
import unittest
from typing import get_args

from vibebaton import model_catalog, review_separation as rs

A = "claude-opus-5-5"
B = "gemini-4-neon"
C = "gpt-6.2-astra"
FIRST = ("claude_sub", "opus@high")
SECOND = ("agy_sub", B)
L0_ONLY = ("codex_sub", C)
MODELS = model_catalog.BUNDLED_MODELS
PROVIDERS = {
    "claude_sub": {"ready": True},
    "agy_sub": {"ok": True},
    "codex_sub": {"ready": True},
}


def launch(second=SECOND, *, providers=PROVIDERS, workers=(FIRST, SECOND), locked=True):
    return rs.compute_activation(
        {"micro_orchestrator": [FIRST], "milestone_reviewer": [second],
         "bulk_worker": workers, "brainstorm_and_final_gate": [SECOND], "human_gate_node": [SECOND]},
        models=MODELS, providers_cfg=providers, subscription_only=locked,
    )


class PolicyMatrixTests(unittest.TestCase):
    def test_policy_source_scope_matrix(self):
        snapshot = launch()
        self.assertTrue(snapshot.active)
        self.assertEqual(rs.POLICY_VALUES, ("relaxed", "default", "strict"))
        sources = get_args(rs.Source)
        self.assertEqual(len(sources), 7)
        for scope, purpose in (("task", "review"), ("milestone", "milestone_reviewer")):
            for source in sources:
                ledger = rs.WriterLedger([rs.WriterRecord(scope, "X", A, source, True)])
                for policy in rs.POLICY_VALUES:
                    with self.subTest(scope=scope, source=source, policy=policy):
                        result = rs.evaluate_reviewer(policy, snapshot, ledger, scope=scope,
                                                      target_id="X", candidate_key=A, purpose=purpose)
                        allowed = policy == "relaxed" or (policy == "default" and scope == "task")
                        self.assertEqual(result.allowed, allowed)
                        self.assertEqual(result.alternatives, [] if allowed else [B])
                        if not allowed:
                            self.assertEqual(result.reason_code, rs.EVENT_PREFIX + "self_review")
                        self.assertTrue(result.reason_text_en.isascii())

    def test_strict_narrow_reverse_guard(self):
        snapshot = launch()
        self.assertEqual(snapshot.exec_models, {A, B})
        for purpose, scope, target in (("takeover", "task", "T"), ("repair", "task", "T"),
                                       ("repair_seat", "milestone", "M")):
            for reviewed in (True, False):
                with self.subTest(purpose=purpose, reviewed=reviewed):
                    ledger = rs.WriterLedger(
                        reviewers={(scope, target): {B}} if reviewed else {})
                    verdict = rs.evaluate_writer("strict", snapshot, ledger, scope=scope,
                                                 target_id=target, candidate_key=B, purpose=purpose)
                    self.assertEqual(verdict.allowed, not reviewed)
                    if reviewed:
                        self.assertEqual(verdict.alternatives, [A])
                        self.assertEqual(verdict.reason_code, rs.EVENT_PREFIX + "prior_reviewer")
                    else:
                        self.assertEqual(verdict.alternatives, [])

    def test_repair_seat_prefers_exec_model_inside_milestone_writers(self):
        snapshot = launch()
        ledger = rs.WriterLedger(
            records=[rs.WriterRecord("milestone", "M", A, "execute", True),
                     rs.WriterRecord("milestone", "M", B, "repair", True)],
            reviewers={("milestone", "M"): {B}},
        )
        for key, allowed in ((A, True), (B, False)):
            with self.subTest(candidate=key):
                verdict = rs.evaluate_writer("strict", snapshot, ledger, scope="milestone",
                                             target_id="M", candidate_key=key, purpose="repair_seat")
                self.assertEqual(verdict.allowed, allowed)
                self.assertEqual(verdict.preferred, [A])
                if not allowed:
                    self.assertEqual(verdict.alternatives, [A])
        predicate = rs.make_candidate_predicate(
            "strict", snapshot, ledger, scope="milestone", target_id="M",
            purpose="repair_seat", models=MODELS)
        self.assertTrue(predicate(*FIRST))
        self.assertFalse(predicate(*SECOND))

        # Both A and B are eligible and unreviewed; only one belongs to W(M).
        for writer, candidate in ((A, A), (A, B), (B, A), (B, B)):
            with self.subTest(sole_writer=writer, unreviewed_candidate=candidate):
                unreviewed = rs.WriterLedger(records=[
                    rs.WriterRecord("milestone", "M", writer, "execute", True),
                ])
                verdict = rs.evaluate_writer(
                    "strict", snapshot, unreviewed, scope="milestone", target_id="M",
                    candidate_key=candidate, purpose="repair_seat")
                self.assertTrue(verdict.allowed)
                self.assertEqual(verdict.preferred, [writer])
                self.assertEqual(verdict.alternatives, [])

    def test_identity_normalization(self):
        expected = rs.identity_key("claude_sub", "claude-opus-5-5", models=MODELS)
        self.assertEqual(expected, A)
        variants = (
            ("claude_sub", "opus"),
            ("claude_sub", "Opus"),
            ("claude_sub", "OPUS@high"),
            ("claude_sub", "opus@high"),
            ("claude_sub", "opus@HIGH"),
            ("claude_sub", "CLAUDE-OPUS-5-5"),
            ("claude_sub", "Claude-Opus-5-5@HIGH"),
            ("claude_sub", "claude_sub:claude-opus-5-5@high"),
            ("claude_sub", "CLAUDE_SUB:CLAUDE-OPUS-5-5@HIGH"),
            ("agy_sub", "claude-opus-5-5"),
            ("agy_sub", "CLAUDE-OPUS-5-5"),
            ("agy_sub", "claude_sub:opus@HIGH"),
            ("agy_sub", "CLAUDE_SUB:OPUS@HIGH"),
        )
        for provider, model in variants:
            with self.subTest(provider=provider, model=model):
                self.assertEqual(model_catalog.canonical_model_key(provider, model, models=MODELS), expected)
                self.assertEqual(rs.identity_key(provider, model, models=MODELS), expected)

        ledger = rs.WriterLedger([rs.WriterRecord("task", "T", A, "execute", True)])
        predicate = rs.make_candidate_predicate(
            "strict", launch(), ledger, scope="task", target_id="T",
            purpose="review", models=MODELS)
        for provider, model in variants:
            with self.subTest(blocked_variant=(provider, model)):
                self.assertFalse(predicate(provider, model))
        self.assertTrue(predicate("agy_sub", B))

    def test_a_claude_short_name_reviews_nothing_of_its_line(self):
        for writer, model, allowed in (("claude-opus-5-6", "opus@high", False), ("claude-opus-5-6", "Opus", False),
                                       ("claude-opus-5-6", FIRST[0] + ":" + A, True), ("claude-sonnet-5-6", "opus", True)):
            with self.subTest(writer=writer, model=model):
                ledger = rs.WriterLedger([rs.WriterRecord("milestone", "M", writer, "execute", True)])
                for purpose, expected in (("milestone_reviewer", allowed), ("repair_seat", True)):
                    predicate = rs.make_candidate_predicate(
                        "default", launch(), ledger, scope="milestone", target_id="M", purpose=purpose)
                    self.assertEqual(predicate("claude_sub", model), expected)

    def test_human_gate_roles_excluded_from_review_and_exec(self):
        for role in ("brainstorm_and_final_gate", "human_gate_node"):
            with self.subTest(role=role):
                self.assertTrue(rs.is_human_gate_role(role))
                snapshot = rs.compute_activation(
                    {role: [L0_ONLY]}, models=MODELS, providers_cfg=PROVIDERS, subscription_only=True)
                self.assertFalse(snapshot.active)
                self.assertEqual(snapshot.review_models, frozenset())
                self.assertEqual(snapshot.exec_models, frozenset())
                self.assertEqual(snapshot.excluded, {})
        lineup = {
            "micro_orchestrator": [FIRST],
            "milestone_reviewer": [SECOND],
            "bulk_worker": [FIRST, SECOND],
            "brainstorm_and_final_gate": [L0_ONLY],
            "human_gate_node": [L0_ONLY],
        }
        snapshot = rs.compute_activation(lineup, models=MODELS, providers_cfg=PROVIDERS,
                                         subscription_only=True)
        self.assertTrue(snapshot.active)
        self.assertEqual(snapshot.review_models, {A, B})
        self.assertEqual(snapshot.exec_models, {A, B})
        self.assertNotIn(C, snapshot.review_models | snapshot.exec_models)
        self.assertEqual(snapshot.excluded, {})
        self.assertFalse(rs.is_human_gate_role("milestone_reviewer"))

    def test_activation_snapshot_freeze_and_roundtrip(self):
        lineup = {
            "micro_orchestrator": [FIRST, ("host_native", B)],
            "milestone_reviewer": [SECOND],
            "bulk_worker": [FIRST, SECOND],
            "brainstorm_and_final_gate": [L0_ONLY],
            "human_gate_node": [L0_ONLY],
        }
        snapshot = rs.compute_activation(lineup, models=MODELS, providers_cfg=PROVIDERS,
                                         subscription_only=True)
        self.assertTrue(snapshot.active)
        self.assertEqual(snapshot.review_models, {A, B})
        self.assertEqual(snapshot.exec_models, {A, B})
        self.assertEqual(snapshot.excluded, {f"host_native:{B}": "host_native"})
        encoded = rs.snapshot_to_dict(snapshot)
        self.assertEqual(encoded, {
            "active": True,
            "review_models": sorted([A, B]),
            "exec_models": sorted([A, B]),
            "excluded": {f"host_native:{B}": "host_native"},
        })
        frozen = json.loads(json.dumps(encoded))
        restored = rs.snapshot_from_dict(frozen)
        self.assertEqual(restored, snapshot)
        self.assertEqual(rs.snapshot_to_dict(restored), encoded)

        cooled_providers = {
            "claude_sub": {"ready": True},
            "agy_sub": {"ready": False},
            "codex_sub": {"ready": True},
        }
        cooled = rs.compute_activation(lineup, models=MODELS, providers_cfg=cooled_providers,
                                       subscription_only=True)
        self.assertFalse(cooled.active)
        self.assertEqual(cooled.review_models, {A})
        self.assertTrue(snapshot.active)
        self.assertTrue(restored.active)
        self.assertEqual(restored.review_models, {A, B})
        self.assertEqual(restored.exec_models, {A, B})
