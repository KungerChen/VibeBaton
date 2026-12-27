"""Golden example for building a confirmed plan and parsing numbered peer reviews.

Implementation record 20261204-044300-m3-t1-cross-review-contract
2026-12-04 04:43 PST, branch baton/b2b3ff/m3-t1, baseline 2d3e76c.
M3-T1 adds the typed plan and evidence contract, per-run config defaults,
the resolved synthesizer recommendation, and three contradiction fixtures.
Consent binds the ordered lineup and recomputed calls. The evidence parser
uses a repository location checker for CLI and supplied text for HTTP.
The specified gate passed 15 contract, 36 recommendation, and 2 stdlib tests.
The panel suite passed 146 tests and skipped one symlink case (WinError 1314).
The model catalog and built Studio regressions passed 37 and 5 tests.
Self-tested, awaiting user acceptance. M3-T3 integrates launch and dispatch.
"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch

from vibebaton.config import PanelMemberConfig, PanelSettings, parse_config_dict
from vibebaton.model_catalog import BUNDLED_MODELS
from vibebaton.panel import (
    _is_recorded_file,
    _render,
    format_report_for_synthesizer,
    parse_specialist_report,
    repo_path_checker,
)
from vibebaton.panel_cross_review import (
    ProposalOwner,
    ReviewSources,
    build_confirmation_snapshot,
    canonical_model_key,
    distinct_models,
    eligibility,
    pair_reviewers,
    parse_cross_review,
    planned_calls,
    reviewer_model_key,
    validate_snapshot,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
FIXTURES = Path(__file__).with_name("fixtures") / "panel_cross_review"
A = ("claude_sub", "opus@high")
A_OTHER_CHANNEL = ("agy_sub", "claude-opus-5-5@low")
B = ("gemini_http", "gemini-4-neon-high")
C = ("codex_sub", "gpt-6.2-sol@max")
D = ("dsh_opencode", "deepseek-v4-pro@medium")
SYNTHESIZER = {"provider": "claude_sub", "model": "sonnet@high"}
REVIEWER_MODEL = "gpt-6.2-sol"
TARGET_MODEL = "claude-opus-5-5"


def _members(*targets: tuple[str, str]) -> list[PanelMemberConfig]:
    return [
        PanelMemberConfig(f"seat_{i}", f"Perspective {i}", provider, model)
        for i, (provider, model) in enumerate(targets, 1)
    ]


def _fixture(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def _review_inputs(sample: str, reviewer: str) -> tuple[ReviewSources, dict[str, ProposalOwner]]:
    """Use the real first-round numbering and the same target text as the prompt."""
    reports: list[str] = []
    owners: dict[str, ProposalOwner] = {}
    for path in sorted((FIXTURES / sample / "reports").glob("*.md")):
        member_id = path.stem
        report = path.read_text(encoding="utf-8")
        owner_model = REVIEWER_MODEL if member_id == reviewer else TARGET_MODEL
        for proposal in parse_specialist_report(member_id, report)["proposals"]:
            owners[proposal["id"]] = (member_id, owner_model)
        if member_id != reviewer:
            reports.append(format_report_for_synthesizer(member_id, report))
    return {"rfc": _fixture(f"{sample}/rfc.md"), "reports": reports}, owners


class PlanningContractTests(unittest.TestCase):
    def test_pairing_only_reuses_matching_confirmed_seats(self) -> None:
        base = "gemini-4-neon"
        provider, full = B
        entry = next(m for m in BUNDLED_MODELS if m["id"] == base)
        models = [{**entry, "id": full}]
        seat = {"id": "a", "provider": provider, "model": base, "effort": "high"}
        self.assertEqual(reviewer_model_key("a", provider, full, {"seats": [seat]}, models), base)
        for change in ({"id": "b"}, {"provider": "other"}, {"model": "other"}, {"effort": "low"}):
            with self.subTest(change=change):
                snapshot = {"seats": [{**seat, **change}]}
                self.assertEqual(reviewer_model_key("a", provider, full, snapshot, models), full)
        old = {"seats": [{"id": "a", "provider": "claude_sub", "model": "opus", "effort": "high"}]}
        self.assertEqual(reviewer_model_key("a", *A, old, []), TARGET_MODEL)

    def test_retired_claude_target_still_matches_other_channel(self) -> None:
        opus = next(m for m in BUNDLED_MODELS if m["id"] == TARGET_MODEL)
        models = [{**opus, "providers": ["agy_sub"]}]
        members = _members(A, ("agy_sub", TARGET_MODEL + "@high"))
        keys = [(m.id, canonical_model_key(m.provider, m.model, models)) for m in members]
        self.assertEqual(keys, [("seat_1", TARGET_MODEL), ("seat_2", TARGET_MODEL)])
        self.assertEqual(eligibility(members, models), {"eligible": False, "reason": "single_model"})
        self.assertEqual(pair_reviewers(keys).skipped_reason, "insufficient_models")
        self.assertEqual(canonical_model_key("agy_sub", "opus@high", models), "opus")

    def test_catalog_identity_reexports(self) -> None:
        from vibebaton import model_catalog, panel_cross_review

        for name in ("_split_identity", "_model_and_effort", "canonical_model_key"):
            self.assertIs(getattr(panel_cross_review, name), getattr(model_catalog, name))
        self.assertEqual(model_catalog._model_and_effort("agy_sub", "gemini-4-neon-high"), ("gemini-4-neon", "high"))
        self.assertEqual(model_catalog.canonical_model_key("claude_sub", "opus", ()), "claude-opus-5-5")

    def test_canonical_model_identity_and_first_seat_order(self) -> None:
        self.assertEqual(canonical_model_key(*A), "claude-opus-5-5")
        self.assertEqual(canonical_model_key(*A_OTHER_CHANNEL), "claude-opus-5-5")
        self.assertEqual(canonical_model_key(*B), "gemini-4-neon")
        self.assertEqual(canonical_model_key("agy_sub", "agy_sub:gemini-4-neon@xhigh"), "gemini-4-neon")
        self.assertEqual(canonical_model_key("openai_http", "gpt-6.2-sol@high"), canonical_model_key(*C))
        self.assertEqual(canonical_model_key("custom_http", "Unlisted-Max@high"), "Unlisted-Max")
        self.assertEqual(canonical_model_key("custom_http", "unlisted-max@high"), "unlisted-max")
        self.assertEqual(distinct_models(_members(B, A, A_OTHER_CHANNEL)), ["gemini-4-neon", "claude-opus-5-5"])

    def test_eligibility_and_call_counts(self) -> None:
        for targets, reason, enabled_count in (
            ((A, A_OTHER_CHANNEL, A), "single_model", None),
            ((A, ("codex_sub", "")), "single_model", None),
            ((A, A_OTHER_CHANNEL, B), None, 6),
            ((A, B, C), None, 7),
            ((A, B, C, D), "too_many_models", None),
            ((), "single_model", None),
        ):
            with self.subTest(targets=targets):
                members = _members(*targets)
                model_count = len(distinct_models(members))
                self.assertEqual(eligibility(members), {"eligible": reason is None, "reason": reason})
                if enabled_count is not None:
                    self.assertEqual(planned_calls(len(members), model_count, False), 4)
                    self.assertEqual(planned_calls(len(members), model_count, True), enabled_count)

    def test_pairing_uses_one_successful_reviewer_per_model(self) -> None:
        cases = (
            (
                [("a1", "a"), ("b", "b"), ("a2", "a")],
                [("a1", "a", ["b"]), ("b", "b", ["a1", "a2"])],
            ),
            (
                [("a", "a"), ("b", "b"), ("c", "c")],
                [("a", "a", ["b", "c"]), ("b", "b", ["a", "c"]), ("c", "c", ["a", "b"])],
            ),
        )
        for successful, expected in cases:
            with self.subTest(successful=successful):
                assignments = pair_reviewers(successful)
                self.assertEqual(assignments, expected)
                self.assertIsNone(assignments.skipped_reason)
        for successful in ([], [("a", "a")], [("a1", "a"), ("a2", "a")]):
            with self.subTest(successful=successful):
                assignments = pair_reviewers(successful)
                self.assertEqual(assignments, [])
                self.assertEqual(assignments.skipped_reason, "insufficient_models")

    def test_confirmation_has_ordered_seats_and_full_synthesizer_spec(self) -> None:
        settings = PanelSettings(members=_members(A, A_OTHER_CHANNEL, B))
        snapshot = build_confirmation_snapshot(settings, SYNTHESIZER)
        self.assertEqual(snapshot, {
            "seats": [
                {"id": "seat_1", "provider": "claude_sub", "model": "claude-opus-5-5", "effort": "high"},
                {"id": "seat_2", "provider": "agy_sub", "model": "claude-opus-5-5", "effort": "low"},
                {"id": "seat_3", "provider": "gemini_http", "model": "gemini-4-neon", "effort": "high"},
            ],
            "synthesizer": SYNTHESIZER,
            "planned_calls": 6,
        })
        self.assertFalse(settings.cross_review)
        # Equivalent aliases within a channel produce the same specialist seat spec.
        settings.members[0] = replace(settings.members[0], model="claude-opus-5-5@high")
        self.assertEqual(build_confirmation_snapshot(settings, SYNTHESIZER), snapshot)
        self.assertEqual(validate_snapshot(snapshot, snapshot), (True, None, snapshot))

    def test_lineup_changes_require_confirmation_even_at_the_same_count(self) -> None:
        two = build_confirmation_snapshot(PanelSettings(members=_members(A, A_OTHER_CHANNEL, B)), SYNTHESIZER)
        three = build_confirmation_snapshot(PanelSettings(members=_members(A, B, C)), SYNTHESIZER)
        changed = build_confirmation_snapshot(PanelSettings(members=_members(A, B, D)), SYNTHESIZER)
        self.assertEqual([plan["planned_calls"] for plan in (two, three, changed)], [6, 7, 7])
        self.assertEqual(validate_snapshot(two, three), (False, "plan_changed", three))
        self.assertEqual(validate_snapshot(three, changed), (False, "plan_changed", changed))

    def test_snapshot_validation_checks_every_field_and_recomputes_counts(self) -> None:
        resolved = build_confirmation_snapshot(PanelSettings(members=_members(A, B, C)), SYNTHESIZER)
        self.assertEqual(validate_snapshot(None, resolved), (False, "snapshot_missing", resolved))
        for field, value in (
            ("id", "other_seat"), ("provider", "agy_sub"), ("model", "claude-sonnet-5-5"), ("effort", "max"),
        ):
            with self.subTest(seat_field=field):
                submitted = json.loads(json.dumps(resolved))
                submitted["seats"][0][field] = value
                self.assertEqual(validate_snapshot(submitted, resolved), (False, "plan_changed", resolved))
        for field, value in (("provider", "agy_sub"), ("model", "sonnet@medium")):
            with self.subTest(synthesizer_field=field):
                submitted = json.loads(json.dumps(resolved))
                submitted["synthesizer"][field] = value
                self.assertEqual(validate_snapshot(submitted, resolved), (False, "plan_changed", resolved))
        for count in (6, "7", 7.0):
            with self.subTest(count=count):
                submitted = {**resolved, "planned_calls": count}
                self.assertEqual(validate_snapshot(submitted, resolved), (False, "plan_changed", resolved))
        stale_count = resolved.copy()
        stale_count["planned_calls"] = 6
        self.assertEqual(validate_snapshot(stale_count, stale_count), (False, "plan_changed", resolved))
        self.assertEqual(stale_count["planned_calls"], 6)

    def test_ineligible_lineups_have_no_confirmation_offer(self) -> None:
        for targets in ((A, A_OTHER_CHANNEL), (A, B, C, D), (A, B, ("codex_sub", ""))):
            with self.subTest(targets=targets):
                snapshot = build_confirmation_snapshot(PanelSettings(members=_members(*targets)), SYNTHESIZER)
                self.assertEqual(validate_snapshot(snapshot, snapshot), (False, "ineligible", None))

    def test_config_loader_uses_opt_in_defaults(self) -> None:
        for raw in ({}, {"panel": {"enabled": True, "cross_review": True, "cross_review_snapshot": {}}}):
            with self.subTest(raw=raw):
                settings = parse_config_dict(raw).panel
                self.assertIs(settings.cross_review, False)
                self.assertIsNone(settings.cross_review_snapshot)


class EvidenceContractTests(unittest.TestCase):
    def test_prompt_renders_the_rfc_and_numbered_target_reports(self) -> None:
        sources, _ = _review_inputs("sample_1", "ops")
        template = (REPO_ROOT / "prompts" / "panel_cross_reviewer.md").read_text(encoding="utf-8")
        prompt = _render(template, {"rfc": sources["rfc"], "reports": "\n\n".join(sources["reports"])})
        self.assertIn(sources["rfc"], prompt)
        self.assertIn("[scope-R1] Upload the draft", prompt)
        self.assertNotIn("[ops-R1]", prompt)

    def test_cli_mixed_batch_keeps_only_the_evidenced_challenge(self) -> None:
        sources, owners = _review_inputs("sample_3", "store")
        valid = _fixture("sample_3/review.md")
        invalid = [_fixture(f"invalid/{name}.md") for name in ("unknown_id", "self_review", "no_evidence", "malformed")]
        checker = Mock(wraps=repo_path_checker(REPO_ROOT))
        reviews, diagnostics = parse_cross_review("store", REVIEWER_MODEL, "\n".join([valid, *invalid]),
                                                  owners.keys(), owners, checker, sources)
        self.assertEqual(reviews, [{
            "reviewer_member_id": "store", "reviewer_model": REVIEWER_MODEL,
            "proposal_id": "cache-R1", "verdict": "challenge",
            "reason": "The invocation maximum applies only when it is positive.",
            "evidence": [{"source": "repo", "location": "src/vibebaton/config.py", "quote": "self.max_invocations > 0"}],
        }])
        self.assertEqual([(item["proposal_id"], item["code"]) for item in diagnostics], [
            ("missing-R1", "unknown_proposal_id"), ("store-R1", "self_review"),
            ("cache-R1", "missing_evidence"), (None, "malformed"),
        ])
        checker.assert_called_once_with("src/vibebaton/config.py")

    def test_self_review_includes_other_seats_of_the_same_canonical_model(self) -> None:
        sources, owners = _review_inputs("sample_3", "store")
        owners["cache-R1"] = ("cache", REVIEWER_MODEL)
        reviews, diagnostics = parse_cross_review("store", REVIEWER_MODEL, _fixture("sample_3/review.md"),
                                                  owners.keys(), owners, None, sources)
        self.assertEqual(reviews, [])
        self.assertEqual([item["code"] for item in diagnostics], ["self_review"])

    def test_cli_checks_location_and_requires_quoted_content(self) -> None:
        sources, owners = _review_inputs("sample_3", "store")
        text = (
            '- ENDORSE cache-F1: The setting defaults to zero.\n'
            '  REPO `./src/vibebaton/config.py:184-186`: "max_invocations: int = 0"\n'
            '- ENDORSE cache-F1: A path without a quote.\n'
            '  REPO `src/vibebaton/config.py`\n'
            '- ENDORSE cache-F1: A quote at a nonexistent location.\n'
            '  REPO `src/vibebaton/missing.py#L12`: "max_invocations: int = 0"\n'
            '- CHALLENGE cache-R1: A quote from the RFC alone.\n'
            '  RFC: "A zero invocation maximum disables the limit."'
        )
        reviews, diagnostics = parse_cross_review("store", REVIEWER_MODEL, text, owners.keys(), owners,
                                                  repo_path_checker(REPO_ROOT), sources)
        self.assertEqual([(item["proposal_id"], item["verdict"]) for item in reviews], [("cache-F1", "endorse")])
        self.assertEqual([item["code"] for item in diagnostics], ["missing_evidence"] * 3)

    def test_http_quotes_and_path_only_claim_match_criterion_14(self) -> None:
        self.assertTrue(repo_path_checker(REPO_ROOT)("src/vibebaton/config.py"))
        for sample, reviewer, filename, evidence_source in (
            ("sample_1", "ops", "rfc_clause", "rfc"),
            ("sample_2", "worker", "report_conflict", "report"),
            ("sample_3", "store", "code_path_only", None),
        ):
            with self.subTest(sample=sample):
                sources, owners = _review_inputs(sample, reviewer)
                text = _fixture(f"http_evidence/{filename}.md")
                reviews, diagnostics = parse_cross_review(reviewer, REVIEWER_MODEL, text,
                                                          owners.keys(), owners, None, sources)
                answer = json.loads(_fixture(f"{sample}/expected.json"))["contradictions"][0]
                if evidence_source is None:
                    self.assertEqual(reviews, [])
                    self.assertEqual([(item["proposal_id"], item["code"]) for item in diagnostics], [
                        (answer["proposal_id"], "code_content_unverified"),
                    ])
                else:
                    self.assertEqual(diagnostics, [])
                    self.assertEqual([(item["proposal_id"], item["verdict"]) for item in reviews], [
                        (answer["proposal_id"], "challenge"),
                    ])
                    self.assertEqual(reviews[0]["evidence"], [
                        {"source": evidence_source, "quote": quote} for quote in answer["contradicts"]
                    ])

    def test_http_requires_quotes_from_the_claimed_material_and_two_distinct_passages(self) -> None:
        sources, owners = _review_inputs("sample_2", "worker")
        header = "- CHALLENGE queue-R1: The proposed retry breaks the queue invariant.\n"
        passage = '  REPORT: "Each draft ID gets at most one queue entry."\n'
        for evidence, code in (
            (passage, "missing_evidence"),
            (passage * 2, "missing_evidence"),
            (passage + '  REPORT: "The retry deletes the queue."', "evidence_not_in_sources"),
            (passage.replace("REPORT:", "RFC:"), "evidence_not_in_sources"),
            ("  REPORT: a passage without quotes", "malformed"),
        ):
            with self.subTest(evidence=evidence):
                reviews, diagnostics = parse_cross_review("worker", REVIEWER_MODEL, header + evidence,
                                                          owners.keys(), owners, None, sources)
                self.assertEqual(reviews, [])
                self.assertEqual([item["code"] for item in diagnostics], [code])

    def test_http_inline_path_alone_is_unverified(self) -> None:
        sources, owners = _review_inputs("sample_3", "store")
        for location in ("src/vibebaton/config.py:185", "README.md:1"):
            with self.subTest(location=location):
                text = f"- CHALLENGE cache-R1: {location} has an incorrect default."
                reviews, diagnostics = parse_cross_review("store", REVIEWER_MODEL, text,
                                                          owners.keys(), owners, None, sources)
                self.assertEqual(reviews, [])
                self.assertEqual([item["code"] for item in diagnostics], ["code_content_unverified"])


class RecordedFilePathTests(unittest.TestCase):
    def test_is_recorded_file_matches_differing_case_and_extended_prefix(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            report = Path(tmp) / "PanelDir" / "expert.md"
            report.parent.mkdir(parents=True, exist_ok=True)
            report.write_text("# Report\n", encoding="utf-8")

            self.assertTrue(_is_recorded_file(report, str(report)))
            self.assertTrue(_is_recorded_file(report, "\\\\?\\" + str(report)))
            if os.name == "nt":
                self.assertTrue(_is_recorded_file(report, str(report).swapcase()))
                self.assertTrue(_is_recorded_file(report, "\\\\?\\" + str(report).swapcase()))
            with patch("vibebaton.panel.os.path.normcase", side_effect=str.lower):
                self.assertTrue(_is_recorded_file(report, str(report).upper()))
                self.assertTrue(_is_recorded_file(report, str(report).lower()))
                self.assertTrue(_is_recorded_file(report, "\\\\?\\" + str(report).upper()))

            self.assertFalse(_is_recorded_file(report, None))
            self.assertFalse(_is_recorded_file(report, ""))
            self.assertFalse(_is_recorded_file(report, 123))
            self.assertFalse(_is_recorded_file(report, str(report.with_name("other.md"))))


if __name__ == "__main__":
    unittest.main()
