"""战报中的 review_separation_waived 豁免汇总测试。"""

from __future__ import annotations

import re
import tempfile
import unittest
from pathlib import Path

from vibebaton.db import StateStore
from vibebaton.report import generate_battle_report
from vibebaton.review_separation import ActivationSnapshot

_HAN_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]")
_EMOJI_RE = re.compile(r"[\U0001F000-\U0001FAFF\u2600-\u27BF]")


class TestReportReviewSeparation(unittest.TestCase):
    def setUp(self) -> None:
        self.repo = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.store = StateStore(self.repo / "state.sqlite")

    def _create_run(self, run_id: str) -> str:
        return self.store.create_run(self.repo, self.repo / "rfc.md", run_id=run_id)

    def _log_waivers(self, run_id: str) -> None:
        self.store.log_event(
            run_id,
            "review_separation_waived",
            actor="human",
            task_id="M1-T1",
            milestone_id="M1",
            payload={
                "run_id": run_id,
                "node_id": "M1-T1",
                "candidate_sha": "a" * 40,
                "round": 0,
                "purpose": "task_review",
                "decision_id": "decision-1",
                "actor": "human",
                "review_id": "review-1",
                "model_key": "deepseek-v4.1-flash",
            },
        )
        self.store.log_event(
            run_id,
            "review_separation_waived",
            actor="human",
            milestone_id="M2",
            payload={
                "run_id": run_id,
                "node_id": "M2",
                "candidate_sha": "b" * 40,
                "round": 2,
                "purpose": "milestone_review",
                "decision_id": "decision-2",
                "actor": "human",
                "review_id": "review-2",
                "model_key": "gpt-6.2-sol",
            },
        )

    def _section(self, report: str, heading: str) -> str:
        _, marker, rest = report.partition(heading + "\n")
        self.assertTrue(marker)
        return rest.split("\n## ", 1)[0]

    def test_two_waivers_are_listed_with_count_in_both_languages(self) -> None:
        run_id = self._create_run("run-review-waivers")
        self._log_waivers(run_id)

        en_report = generate_battle_report(self.store, run_id, lang="en")
        en_section = self._section(en_report, "## Review Separation Waivers")
        self.assertIn("- One-time review separation waivers: **2**", en_section)
        for expected in (
            "Node `M1-T1`", "Round `0`", "purpose `task_review`",
            "Model `deepseek-v4.1-flash`", "Actor `human`",
            "Node `M2`", "Round `2`", "purpose `milestone_review`",
            "Model `gpt-6.2-sol`",
        ):
            self.assertIn(expected, en_section)
        self.assertEqual(en_section.count("Actor `human`"), 2)
        self.assertTrue(en_section.isascii())
        self.assertNotIn("opencode", en_report.lower())
        self.assertNotRegex(en_section, _HAN_RE)
        self.assertNotRegex(en_section, _EMOJI_RE)

        zh_report = generate_battle_report(self.store, run_id, lang="zh")
        zh_section = self._section(zh_report, "## 评审职责分离豁免")
        self.assertIn("- 单次评审分离豁免：**2** 次", zh_section)
        for expected in (
            "节点 `M1-T1`", "轮次 `0`", "purpose `task_review`",
            "模型 `deepseek-v4.1-flash`", "操作者 `human`",
            "节点 `M2`", "轮次 `2`", "purpose `milestone_review`",
            "模型 `gpt-6.2-sol`",
        ):
            self.assertIn(expected, zh_section)
        self.assertEqual(zh_section.count("操作者 `human`"), 2)
        self.assertRegex(zh_section, _HAN_RE)
        self.assertNotIn("## Review Separation Waivers", zh_report)
        self.assertNotRegex(zh_section, _EMOJI_RE)
        self.assertNotIn("opencode", zh_report.lower())

    def test_report_without_waivers_omits_section(self) -> None:
        run_id = self._create_run("run-no-waivers")

        en_report = generate_battle_report(self.store, run_id, lang="en")
        self.assertNotIn("## Review Separation Waivers", en_report)
        self.assertNotIn("One-time review separation", en_report)
        self.assertNotIn("review_separation_waived", en_report)

        zh_report = generate_battle_report(self.store, run_id, lang="zh")
        self.assertNotIn("## 评审职责分离豁免", zh_report)
        self.assertNotIn("单次评审分离豁免", zh_report)
        self.assertNotIn("review_separation_waived", zh_report)

    def test_policy_without_effect_is_reported_with_the_models_left_out(self) -> None:
        one = frozenset({"gemini-4-neon"})
        excluded = {"claude_sub:claude-opus-99@high": "unverified_identity", "codex_sub:gpt-99@high": "later_reason",
                    "claude_sub:claude-opus-99@medium": "unverified_identity"}
        for name, policy, active, shown in (("inactive", "default", False, True), ("active", "default", True, False),
                                            ("relaxed", "relaxed", False, False)):
            run_id = self._create_run(f"run-{name}")
            self.store.save_review_separation_snapshot(run_id, policy, ActivationSnapshot(active, one, one, excluded))
            for lang, heading, unlisted, other in (
                ("en", "## Review Separation Not Enforced", "- Not counted, not found in the model catalog at launch (open "
                 "Studio to refresh it; some providers are never listed): `claude_sub:claude-opus-99@high`, "
                 "`claude_sub:claude-opus-99@medium`",
                 "- Not counted, later_reason: `codex_sub:gpt-99@high`"),
                ("zh", "## 评审职责分离未执行", "- 未计入（发车时在型号目录里没有查到。打开 Studio 可更新目录，有些渠道不收录）："
                 "`claude_sub:claude-opus-99@high`、`claude_sub:claude-opus-99@medium`",
                 "- 未计入（later_reason）：`codex_sub:gpt-99@high`"),
            ):
                with self.subTest(run=name, lang=lang):
                    report = generate_battle_report(self.store, run_id, lang=lang)
                    self.assertEqual(heading in report, shown)
                    if shown:
                        section = self._section(report, heading)
                        for line in ("`default`", unlisted, other):
                            self.assertIn(line, section)
                        self.assertEqual(section.isascii(), lang == "en")


if __name__ == "__main__":
    unittest.main()
