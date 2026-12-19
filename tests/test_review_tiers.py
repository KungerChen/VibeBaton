"""Review findings are tiered: only blocking issues cause rework; known limitations are reported."""
from __future__ import annotations

import copy
import json
import unittest
from pathlib import Path

from tests import repair_fixtures as fx
from tests.test_engine_poll_and_cleanup import EngineHarness
from vibebaton.cli_runner import CLIResult
from vibebaton.engine import OrchestrationEngine, _ZH_OUTPUT_LANGUAGE_NOTE, _scope_deferral_items
from vibebaton.report import _known_limitations_section
from vibebaton.rfc_checker import MISSING_BOUNDARIES_WARNING, check_rfc_readiness, extract_boundary_sections
from vibebaton.schemas import ReviewVerdict, VerdictKind

P21_REVIEW = Path(__file__).parent / "fixtures" / "review_tiers" / "p21_milestone_M1_review_r2.json"


def _issue(message: str, tier: str | None = None) -> dict[str, object]:
    issue: dict[str, object] = {"file": "a.py", "line": 3, "category": "concurrency", "message": message,
                                "suggested_fix": "fix"}
    if tier is not None:
        issue["tier"] = tier
    return issue


def _review(verdict: str, issues: list[dict[str, object]], **extra: object) -> dict[str, object]:
    return {"target_id": "M1", "reviewer": "r", "verdict": verdict, "summary": "s", "confidence": 0.9,
            "blocking_issues": issues, "nitpicks": [], "escalate_reason": None, **extra}


class ReviewTierParsingTests(unittest.TestCase):
    def test_an_old_review_without_tiers_reads_as_before(self) -> None:
        verdict = ReviewVerdict.from_dict(_review("MAJOR_REWORK", [_issue("x"), _issue("y")]))
        self.assertEqual(verdict.verdict, VerdictKind.MAJOR_REWORK)
        self.assertEqual([i.message for i in verdict.blocking_issues], ["x", "y"])
        self.assertEqual((verdict.known_limitations, verdict.nitpicks, verdict.downgraded_from), ([], [], None))

    def test_tiers_route_issues_and_keep_the_rejection_when_one_blocks(self) -> None:
        verdict = ReviewVerdict.from_dict(_review("MINOR_FIX", [
            _issue("real", "blocking"), _issue("hook race", "known_limitation"), _issue("rename", "suggestion"),
        ]))
        self.assertEqual(verdict.verdict, VerdictKind.MINOR_FIX)
        self.assertEqual([i.message for i in verdict.blocking_issues], ["real"])
        self.assertEqual([i.message for i in verdict.known_limitations], ["hook race"])
        self.assertEqual(verdict.nitpicks, ["rename"])
        self.assertIsNone(verdict.downgraded_from)

    def test_a_rejection_listing_only_non_blocking_issues_passes(self) -> None:
        for kind in ("MINOR_FIX", "MAJOR_REWORK"):
            with self.subTest(kind=kind):
                verdict = ReviewVerdict.from_dict(_review(kind, [
                    _issue("hook race", "Known_Limitation"), _issue("rename", "suggestion"),
                ]))
                self.assertEqual(verdict.verdict, VerdictKind.PASS)
                self.assertEqual(verdict.downgraded_from, kind)
                self.assertEqual(verdict.blocking_issues, [])

    def test_a_rejection_without_listed_issues_and_an_amendment_are_kept(self) -> None:
        self.assertEqual(ReviewVerdict.from_dict(_review("MINOR_FIX", [])).verdict, VerdictKind.MINOR_FIX)
        amendment = ReviewVerdict.from_dict(_review("PLAN_AMENDMENT", [_issue("x", "known_limitation")]))
        self.assertEqual((amendment.verdict, amendment.downgraded_from), (VerdictKind.PLAN_AMENDMENT, None))

    def test_a_rejection_that_asks_for_escalation_is_kept(self) -> None:
        verdict = ReviewVerdict.from_dict(_review(
            "MINOR_FIX", [_issue("hook race", "known_limitation")], escalate_reason="needs a senior model",
        ))
        self.assertEqual((verdict.verdict, verdict.downgraded_from), (VerdictKind.MINOR_FIX, None))
        self.assertEqual([i.message for i in verdict.known_limitations], ["hook race"])

    def test_an_unknown_tier_blocks(self) -> None:
        verdict = ReviewVerdict.from_dict(_review("MINOR_FIX", [_issue("x", "minor"), _issue("y", "")]))
        self.assertEqual((verdict.verdict, len(verdict.blocking_issues)), (VerdictKind.MINOR_FIX, 2))

    def test_top_level_known_limitations_accept_strings_and_objects(self) -> None:
        verdict = ReviewVerdict.from_dict(_review("PASS", [], known_limitations=[
            "stash race", {"file": "b.py", "line": None, "message": "hook"}, 7, {"line": "bad"}, "  ",
        ]))
        self.assertEqual([i.message for i in verdict.known_limitations], ["stash race", "hook"])

    def test_round_trip_and_rework_feedback(self) -> None:
        verdict = ReviewVerdict.from_dict(_review("MAJOR_REWORK", [_issue("hook race", "known_limitation")]))
        self.assertEqual(ReviewVerdict.from_dict(verdict.to_dict()), verdict)
        rework = verdict.rework_dict()
        self.assertNotIn("known_limitations", rework)
        self.assertNotIn("downgraded_from", rework)
        feedback = OrchestrationEngine._milestone_review_feedback({**verdict.to_dict(), "fix_round": 1}, "rfc")
        self.assertNotIn("hook race", feedback)
        self.assertIn('"fix_round": 1', feedback)
        self.assertTrue(feedback.startswith("```json\n"))
        self.assertTrue(feedback.endswith("\n```"))

    def test_milestone_review_feedback_extends_fence_past_backticks(self) -> None:
        verdict = ReviewVerdict.from_dict(_review("MAJOR_REWORK", [_issue("bad ```code```", "blocking")]))
        feedback = OrchestrationEngine._milestone_review_feedback(verdict.to_dict(), "rfc")
        self.assertTrue(feedback.startswith("````json\n"))
        self.assertTrue(feedback.endswith("\n````"))


class P21ReplayTests(unittest.TestCase):
    """Replay the last milestone review of the Phase 21 run that was rejected three times."""

    def setUp(self) -> None:
        self.raw = json.loads(P21_REVIEW.read_text(encoding="utf-8"))

    def test_the_original_output_still_rejects_with_three_blockers(self) -> None:
        verdict = ReviewVerdict.from_dict(self.raw)
        self.assertEqual((verdict.verdict, len(verdict.blocking_issues)), (VerdictKind.MAJOR_REWORK, 3))

    def test_under_the_tier_rules_only_the_gate_regression_blocks(self) -> None:
        tiered = copy.deepcopy(self.raw)
        # 0: a post-checkout hook moves main back; 1: another process pushes stash entries mid-operation;
        # 2: the default gate path turns a progress-callback error into a command failure.
        for issue, tier in zip(tiered["blocking_issues"], ("known_limitation", "known_limitation", "blocking")):
            issue["tier"] = tier
        verdict = ReviewVerdict.from_dict(tiered)
        self.assertEqual(verdict.verdict, VerdictKind.MAJOR_REWORK)
        self.assertEqual([i.file for i in verdict.blocking_issues], ["src/vibebaton/gates.py"])
        self.assertEqual([i.file for i in verdict.known_limitations],
                         ["src/vibebaton/web_server.py", "src/vibebaton/web_server.py"])


RFC_WITH_BOUNDARIES = """# Background approval

## Goals

Run the final gate in a background thread and show its progress to the person signing off.

## Constraints

- Keep the sync path.

### Concurrency & Boundaries

- Must guarantee: two approvals of the same run never both succeed.
- Detect and report only: a git hook moves the base ref during checkout.

```text
### not a heading
```

## Non-Goals

- No auto-approval.

## Verification & Acceptance Criteria

1. Tests pass.

```bash
python -m unittest
```
"""


class BoundarySectionTests(unittest.TestCase):
    def test_extracts_the_section_up_to_the_next_heading_of_the_same_level(self) -> None:
        text = extract_boundary_sections(RFC_WITH_BOUNDARIES)
        self.assertTrue(text.startswith("### Concurrency & Boundaries"))
        self.assertIn("Detect and report only", text)
        self.assertIn("### not a heading", text)
        self.assertNotIn("No auto-approval", text)

    def test_chinese_known_limitation_heading_is_extracted(self) -> None:
        text = extract_boundary_sections("# T\n\n## 约束\n\n### 已知限制（本期接受）\n\n- 钩子交错\n\n## 非目标\n\n- 无\n")
        self.assertEqual(text, "### 已知限制（本期接受）\n\n- 钩子交错")

    def test_the_phase_22_headings_are_extracted(self) -> None:
        rfc = ("# T\n\n### 评审口径\n\n- 只看真实场景\n\n### 动机\n\n- x\n\n## Constraints\n\n"
               "### 必须保证与只需接受\n\n- 必须：A\n\n### Studio\n\n- y\n")
        text = extract_boundary_sections(rfc)
        self.assertIn("只看真实场景", text)
        self.assertIn("必须：A", text)
        self.assertNotIn("动机", text)
        self.assertNotIn("Studio", text)

    def test_concurrency_without_the_section_warns_without_changing_the_score(self) -> None:
        without = RFC_WITH_BOUNDARIES.replace("### Concurrency & Boundaries", "### Notes")
        warned, clean = check_rfc_readiness(without), check_rfc_readiness(RFC_WITH_BOUNDARIES)
        self.assertIn(MISSING_BOUNDARIES_WARNING, warned["warnings"])
        self.assertNotIn(MISSING_BOUNDARIES_WARNING, clean["warnings"])
        self.assertEqual(warned["score"], clean["score"])
        self.assertEqual(warned["safe_for_overnight"], clean["safe_for_overnight"])

    def test_an_rfc_without_concurrency_does_not_warn(self) -> None:
        plain = RFC_WITH_BOUNDARIES.replace("### Concurrency & Boundaries", "### Notes").replace(
            "background thread", "page",
        )
        self.assertNotIn(MISSING_BOUNDARIES_WARNING, check_rfc_readiness(plain)["warnings"])


class KnownLimitationReportTests(unittest.TestCase):
    def test_the_latest_review_per_target_is_listed(self) -> None:
        def event(target: str, messages: list[str]) -> dict[str, object]:
            items = [{"file": "w.py", "line": 9, "message": m} for m in messages]
            return {"kind": "review_known_limitations",
                    "payload_json": json.dumps({"target_id": target, "items": items})}
        events = [event("M1", ["old"]), event("M1", ["hook\nrace"]), event("T2", [""]),
                  {"kind": "other", "payload_json": "{}"}]
        self.assertEqual(_known_limitations_section(events, lang="zh"),
                         ["", "## 已知限制（评审未阻断）", "", "- **M1** `w.py:9` hook race"])
        self.assertEqual(_known_limitations_section([], lang="en"), [])


VERDICT = json.dumps(_review("MAJOR_REWORK", [_issue("hook race", "known_limitation")]))


class ReviewEventTests(EngineHarness):
    def write_config(self, *, poll_interval_sec: float) -> None:
        self.config_path.write_text(json.dumps({
            "daemon": {"prevent_sleep_windows": False, "poll_interval_sec": poll_interval_sec},
            "notifications": {"enabled": False}, "pricing": {"auto_sync": False},
            "providers": {"main": {}, "worker": {}},
            "roles": {
                "bulk_worker": {"provider": "worker", "model": "flash@low"},
                "milestone_reviewer": {"provider": "main", "model": "opus@high"},
            },
        }), encoding="utf-8")

    async def test_a_downgraded_review_is_logged_and_the_prompt_asks_for_tiers(self) -> None:
        run_id = self.store.create_run(self.repo, self.rfc_path)
        fx.legacy_sample(self.store, run_id)
        self.cli.side_effect = [CLIResult("ok", 0, VERDICT, "", 1.0, [])]
        verdict = await self.engine._run_review(
            run_id=run_id, reviewer_role="milestone_reviewer", target_id="M1", context_title="M1",
            acceptance_criteria=["works"], diff_text="", workdir=Path(self.repo), artifact_key="M1_review",
            overrides={}, milestone_id="M1",
        )
        self.assertEqual((verdict.verdict, verdict.downgraded_from), (VerdictKind.PASS, "MAJOR_REWORK"))
        self.assertIn("`known_limitation`", str(self.cli.call_args))
        logged = [e for e in self.store.get_events(run_id, limit=-1) if e["kind"] == "review_known_limitations"]
        self.assertEqual(len(logged), 1)
        payload = json.loads(logged[0]["payload_json"])
        self.assertEqual((payload["target_id"], payload["downgraded_from"]), ("M1", "MAJOR_REWORK"))
        self.assertEqual([item["message"] for item in payload["items"]], ["hook race"])

    async def test_a_plain_review_logs_nothing(self) -> None:
        run_id = self.store.create_run(self.repo, self.rfc_path)
        fx.legacy_sample(self.store, run_id)
        self.cli.side_effect = [CLIResult("ok", 0, json.dumps(_review("PASS", [])), "", 1.0, [])]
        await self.engine._run_review(
            run_id=run_id, reviewer_role="milestone_reviewer", target_id="M1", context_title="M1",
            acceptance_criteria=["works"], diff_text="", workdir=Path(self.repo), artifact_key="M1_review",
            overrides={}, milestone_id="M1",
        )
        self.assertFalse([e for e in self.store.get_events(run_id, limit=-1)
                          if e["kind"] == "review_known_limitations"])


class ScopeDeferralTierTests(unittest.TestCase):
    """A policy review defers scope only when nothing blocks; non-blocking tiers do not stand in the way."""

    SUMMARY = "Scope deferred: AC-2 | export button | run the export test"

    def deferred(self, issues: list[dict[str, object]]) -> list[str]:
        verdict = ReviewVerdict.from_dict({**_review("PASS", issues), "summary": self.SUMMARY})
        return [item.criterion_ref for item in _scope_deferral_items(verdict, Path("."), [])]

    def test_known_limitations_and_suggestions_do_not_block_a_deferral(self) -> None:
        self.assertEqual(self.deferred([_issue("hook race", "known_limitation"), _issue("rename", "suggestion")]),
                         ["AC-2"])

    def test_a_blocking_issue_still_rejects_the_deferral(self) -> None:
        self.assertEqual(self.deferred([_issue("real"), _issue("hook race", "known_limitation")]), [])


class OutputLanguagePromptTests(EngineHarness):
    def _set_rfc_snapshot(self, run_id: str, text: str) -> None:
        snap = self.engine._runtime_dir(run_id) / "00_RFC.md"
        snap.parent.mkdir(parents=True, exist_ok=True)
        snap.write_text(text, encoding="utf-8")
        with self.store._connect() as conn:
            conn.execute("UPDATE runs SET rfc_snapshot_path = ? WHERE id = ?", (str(snap.resolve()), run_id))

    async def test_launch_locale_zh_appends_note_once_even_for_english_rfc(self) -> None:
        run_id = self.store.create_run(
            self.repo, self.rfc_path, guided_launch_selection={"locale": "zh"},
        )
        self._set_rfc_snapshot(run_id, "# English RFC\nImplement feature X.")
        once = self.engine._with_output_language(run_id, "# Task\nDo work.")
        self.assertIn(_ZH_OUTPUT_LANGUAGE_NOTE, once)
        self.assertEqual(once.count(_ZH_OUTPUT_LANGUAGE_NOTE), 1)
        twice = self.engine._with_output_language(run_id, once)
        self.assertEqual(twice, once)

        self.cli.side_effect = [CLIResult("ok", 0, "done", "", 1.0, [])]
        await self.engine._invoke_role(
            run_id=run_id, role_name="bulk_worker", prompt="# Task\nDo work.",
            workdir=Path(self.repo), artifact_key="T1_exec", model_overrides={},
        )
        self.assertIn(_ZH_OUTPUT_LANGUAGE_NOTE, self.cli.call_args.kwargs["prompt"])

    def test_launch_locale_en_overrides_chinese_rfc(self) -> None:
        run_id = self.store.create_run(
            self.repo, self.rfc_path, guided_launch_selection={"locale": "en"},
        )
        self._set_rfc_snapshot(run_id, "# 中文规范\n实现功能 X。")
        prompt = "# Task\nDo work."
        self.assertEqual(self.engine._with_output_language(run_id, prompt), prompt)

    def test_missing_launch_locale_falls_back_to_rfc_locale(self) -> None:
        zh_run = self.store.create_run(self.repo, self.rfc_path)
        self._set_rfc_snapshot(zh_run, "# 中文规范\n实现功能 X。")
        self.assertIn(_ZH_OUTPUT_LANGUAGE_NOTE, self.engine._with_output_language(zh_run, "# Task"))

        en_run = self.store.create_run(self.repo, self.rfc_path)
        self._set_rfc_snapshot(en_run, "# English RFC\nImplement feature X.")
        self.assertEqual(self.engine._with_output_language(en_run, "# Task"), "# Task")


if __name__ == "__main__":
    unittest.main()
