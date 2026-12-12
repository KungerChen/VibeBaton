"""Contract tests and M2 Golden Example for human interventions display.

Covers the three backend consumption sites:
1. ``web_server._run_snapshot``
2. ``report.derive_briefing``
3. ``report.generate_battle_report``
"""

from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from vibebaton.db import StateStore
from vibebaton.interventions import INTERVENTION_CATEGORIES, count_human_interventions
from vibebaton.report import derive_briefing, generate_battle_report
from vibebaton.schemas import MilestoneSpec, PlanDAG, RunStatus, TaskSpec
from vibebaton.web_server import _run_snapshot

_EXPECTED_BRIEFING_COUNT_KEYS = frozenset(
    {
        "run_completed",
        "run_failed",
        "run_paused",
        "run_resumed",
        "milestones_passed",
        "milestones_rejected",
        "tasks_passed",
        "tasks_failed",
        "tasks_escalated",
        "gate_passed",
        "gate_failed",
        "decisions_resolved",
        "diagnoses",
        "failure_actions",
        "failure_actions_auto",
        "diagnosis_activity",
        "plan_lint_warnings",
        "other",
    }
)

_BASELINE_SNAPSHOT_KEYS = frozenset(
    {
        "run",
        "milestones",
        "tasks",
        "events",
        "quotas",
        "telemetry",
        "approval_policy",
        "open_decisions",
    }
)


def _create_store_with_run(
    test_case: unittest.TestCase,
    run_id: str = "run-display-001",
    *,
    summary: str | None = None,
) -> tuple[StateStore, Path, str]:
    tmp = tempfile.TemporaryDirectory()
    test_case.addCleanup(tmp.cleanup)
    repo = Path(tmp.name).resolve()
    rfc_path = repo / ".baton" / "00_RFC.md"
    rfc_path.parent.mkdir(parents=True, exist_ok=True)
    rfc_path.write_text("# Human Interventions Display Test\n", encoding="utf-8")

    store = StateStore(repo / ".baton" / "state.sqlite")
    store.create_run(repo, rfc_path, run_id=run_id)
    store.register_plan(
        run_id,
        PlanDAG(
            rfc_version="v1.0",
            complexity_tier="S",
            milestones=[
                MilestoneSpec(
                    id="M1",
                    title="Milestone 1",
                    tasks=[TaskSpec(id="T1", title="Task 1", description="Do work")],
                )
            ],
        ),
    )
    if summary is not None:
        store.update_run_status(run_id, RunStatus.COMPLETED, summary=summary)
    return store, repo, run_id


class TestRunSnapshotHumanInterventions(unittest.TestCase):
    """Contract tests for ``_run_snapshot``."""

    def test_snapshot_with_human_events_matches_canonical_counter(self) -> None:
        store, _repo, run_id = _create_store_with_run(self, "run-snap-human")
        store.log_event(run_id, "task_scope_extended", actor="human", task_id="T1", payload={"source": "human"})
        store.log_event(
            run_id,
            "human_decision",
            actor="human",
            task_id="T1",
            payload={"decision": "approve", "source": "human"},
        )
        store.log_event(run_id, "failure_retried", actor="human", payload={"source": "human"})
        store.log_event(run_id, "final_gate_approved", actor="human", payload={"source": "human"})
        store.log_event(run_id, "task_passed", actor="engine", task_id="T1")

        snapshot = _run_snapshot(store, run_id)

        self.assertEqual(set(snapshot), _BASELINE_SNAPSHOT_KEYS | {"human_interventions", "decision_blocking"})
        expected = count_human_interventions(snapshot["events"])
        self.assertEqual(snapshot["human_interventions"], expected)
        self.assertEqual(
            snapshot["human_interventions"],
            {
                "total": 2,
                "by_category": {
                    "decision": 1,
                    "failure_action": 1,
                    "run_control": 0,
                    "outcome": 0,
                    "policy": 0,
                    "scope_extension": 0,
                },
                "required_signoffs": 1,
            },
        )

    def test_snapshot_without_human_events_keeps_key_with_zero_totals(self) -> None:
        store, _repo, run_id = _create_store_with_run(self, "run-snap-engine")
        store.log_event(run_id, "task_passed", actor="engine", task_id="T1")

        snapshot = _run_snapshot(store, run_id)

        self.assertIn("human_interventions", snapshot)
        self.assertEqual(
            snapshot["human_interventions"],
            {
                "total": 0,
                "by_category": {category: 0 for category in INTERVENTION_CATEGORIES},
                "required_signoffs": 0,
            },
        )

    def test_snapshot_for_empty_or_missing_run_id_omits_human_interventions(self) -> None:
        store, _repo, _run_id = _create_store_with_run(self, "run-snap-existing")

        for missing_id in (None, "", "run-does-not-exist"):
            with self.subTest(run_id=missing_id):
                snapshot = _run_snapshot(store, missing_id)
                self.assertNotIn("human_interventions", snapshot)
                self.assertEqual(set(snapshot), _BASELINE_SNAPSHOT_KEYS)
                self.assertIsNone(snapshot["run"])


class TestBriefingHumanInterventions(unittest.TestCase):
    """Contract tests for ``derive_briefing``."""

    def test_briefing_exposes_human_interventions_outside_counts_for_both_cases(self) -> None:
        store, repo, run_human = _create_store_with_run(self, "run-brief-human")
        store.log_event(
            run_human,
            "human_decision",
            actor="human",
            task_id="T1",
            payload={"decision": "approve", "source": "human"},
        )
        store.log_event(run_human, "failure_retried", actor="human", payload={"source": "human"})
        store.log_event(run_human, "final_gate_approved", actor="human", payload={"source": "human"})

        run_engine = "run-brief-engine"
        store.create_run(repo, repo / ".baton" / "00_RFC.md", run_id=run_engine)
        store.log_event(run_engine, "task_passed", actor="engine", task_id="T1")

        briefing = derive_briefing(store, {"event_id": 0, "at": 0.0})
        by_run = {entry["run_id"]: entry for entry in briefing["runs"]}

        human_entry = by_run[run_human]
        self.assertIn("human_approvals", human_entry)
        self.assertIn("human_interventions", human_entry)
        self.assertNotIn("human_interventions", human_entry["counts"])
        self.assertEqual(frozenset(human_entry["counts"].keys()), _EXPECTED_BRIEFING_COUNT_KEYS)
        self.assertEqual(sum(human_entry["counts"].values()), human_entry["event_count"])
        self.assertEqual(
            human_entry["human_interventions"],
            {
                "total": 2,
                "by_category": {
                    "decision": 1,
                    "failure_action": 1,
                    "run_control": 0,
                    "outcome": 0,
                    "policy": 0,
                    "scope_extension": 0,
                },
                "required_signoffs": 1,
            },
        )

        engine_entry = by_run[run_engine]
        self.assertIn("human_interventions", engine_entry)
        self.assertNotIn("human_interventions", engine_entry["counts"])
        self.assertEqual(frozenset(engine_entry["counts"].keys()), _EXPECTED_BRIEFING_COUNT_KEYS)
        self.assertEqual(sum(engine_entry["counts"].values()), engine_entry["event_count"])
        self.assertEqual(
            engine_entry["human_interventions"],
            {
                "total": 0,
                "by_category": {category: 0 for category in INTERVENTION_CATEGORIES},
                "required_signoffs": 0,
            },
        )

    def test_briefing_window_keeps_pre_cursor_retry_paired_with_post_cursor_resume(self) -> None:
        store, _repo, run_id = _create_store_with_run(self, "run-brief-window")
        store.log_event(run_id, "failure_retried", actor="human", payload={"source": "human"})
        cursor_id = int(store.get_events(run_id, limit=-1)[-1]["id"])
        store.log_event(run_id, "run_resumed", actor="human", payload={"source": "human"})
        store.log_event(run_id, "task_passed", actor="engine", task_id="T1")

        cursors = [
            ("workspace_cursor", {"event_id": cursor_id, "at": 0.0}),
            (
                "per_run_cursor_with_zero_workspace",
                {"event_id": 0, "at": 0.0, "runs": {run_id: {"event_id": cursor_id, "at": 0.0}}},
            ),
        ]
        for label, cursor in cursors:
            with self.subTest(cursor=label):
                [entry] = derive_briefing(store, cursor)["runs"]
                self.assertEqual(entry["event_count"], 2)
                self.assertEqual(sum(entry["counts"].values()), entry["event_count"])
                self.assertEqual(
                    entry["human_interventions"],
                    {
                        "total": 0,
                        "by_category": {category: 0 for category in INTERVENTION_CATEGORIES},
                        "required_signoffs": 0,
                    },
                )


class TestBattleReportHumanInterventions(unittest.TestCase):
    """Contract tests and Golden Example for ``generate_battle_report``."""

    def test_golden_example_zh_and_en_section_placement_and_exact_copy(self) -> None:
        store, _repo, run_id = _create_store_with_run(
            self,
            "run-report-golden",
            summary="All milestones finished cleanly.",
        )
        store.log_event(
            run_id,
            "task_allocated",
            actor="engine",
            task_id="T1",
            payload={
                "task_id": "T1",
                "budget_profile": "standard",
                "provider": "codex_sub",
                "model": "gpt-6.2-sol",
                "reason": "critical task",
                "pinned": False,
            },
        )
        # All six categories: decision=1, failure_action=2, run_control=1, outcome=1, policy=1, scope_extension=1
        store.log_event(
            run_id,
            "human_decision",
            actor="human",
            task_id="T1",
            payload={"decision": "approve", "source": "human"},
        )
        store.log_event(run_id, "failure_retried", actor="human", payload={"source": "human"})
        store.log_event(run_id, "failure_retried", actor="human", payload={"source": "human"})
        store.log_event(run_id, "run_paused", actor="human", payload={"source": "human"})
        store.log_event(run_id, "revision_requested", actor="human", payload={"source": "human"})
        store.log_event(
            run_id,
            "approval_policy_updated",
            actor="human",
            payload={"scope": "run_baseline", "version": 2, "source": "human"},
        )
        store.log_event(run_id, "task_scope_extended", actor="human", task_id="T1", payload={"source": "human"})
        store.log_event(run_id, "final_gate_approved", actor="human", payload={"source": "human"})
        store.log_event(run_id, "final_gate_approved", actor="human", payload={"source": "human"})

        en_report = generate_battle_report(store, run_id, lang="en")
        expected_en_line = (
            "- 7 human interventions "
            "(decisions 1 \u00b7 failure actions 2 \u00b7 run control 1 \u00b7 "
            "rework or rollbacks 1 \u00b7 policy changes 1 \u00b7 scope extensions 1); "
            "plus 2 required sign-offs. Excludes files edited or Git commands run outside Studio."
        )
        expected_en_block = f"\n## Human interventions\n\n{expected_en_line}\n"
        self.assertIn(expected_en_block, en_report)
        self.assertTrue(expected_en_line.replace(" \u00b7 ", " ").isascii())
        self.assertLess(en_report.index("## Summary"), en_report.index("## Human interventions"))
        self.assertLess(en_report.index("## Human interventions"), en_report.index("## Smart Allocation Summary"))

        zh_report = generate_battle_report(store, run_id, lang="zh")
        expected_zh_line = (
            "- 人工介入 7 次（决策 1 \u00b7 失败处置 2 \u00b7 运行控制 1 \u00b7 "
            "返工/回滚 1 \u00b7 策略修改 1 \u00b7 放宽文件范围 1）；"
            "另有终审签收 2 次。不含在 Studio 外手动改文件或操作 Git。"
        )
        expected_zh_block = f"\n## 人工介入\n\n{expected_zh_line}\n"
        self.assertIn(expected_zh_block, zh_report)
        self.assertLess(zh_report.index("## 运行总结"), zh_report.index("## 人工介入"))
        self.assertLess(zh_report.index("## 人工介入"), zh_report.index("## 智能配给摘要"))

    def test_battle_report_omits_section_when_total_is_zero(self) -> None:
        for with_signoff in (False, True):
            with self.subTest(with_signoff=with_signoff):
                store, _repo, run_id = _create_store_with_run(self, f"run-report-zero-{with_signoff}")
                store.log_event(run_id, "task_passed", actor="engine", task_id="T1")
                if with_signoff:
                    store.log_event(run_id, "final_gate_approved", actor="human", payload={"source": "human"})

                self.assertNotIn("## 人工介入", generate_battle_report(store, run_id, lang="zh"))
                self.assertNotIn("## Human interventions", generate_battle_report(store, run_id, lang="en"))

    def test_battle_report_omits_zero_categories_and_zero_signoffs_sentence(self) -> None:
        store, _repo, run_id = _create_store_with_run(self, "run-report-no-signoff")
        store.log_event(
            run_id,
            "human_decision",
            actor="human",
            task_id="T1",
            payload={"decision": "revise", "source": "human"},
        )
        store.log_event(run_id, "run_paused", actor="human", payload={"source": "human"})

        en_report = generate_battle_report(store, run_id, lang="en")
        self.assertIn(
            "\n## Human interventions\n\n"
            "- 2 human interventions (decisions 1 \u00b7 run control 1). "
            "Excludes files edited or Git commands run outside Studio.\n",
            en_report,
        )

        zh_report = generate_battle_report(store, run_id, lang="zh")
        self.assertIn(
            "\n## 人工介入\n\n"
            "- 人工介入 2 次（决策 1 \u00b7 运行控制 1）。不含在 Studio 外手动改文件或操作 Git。\n",
            zh_report,
        )

    def test_battle_report_en_uses_singular_for_one_intervention_and_one_signoff(self) -> None:
        store, _repo, run_id = _create_store_with_run(self, "run-report-singular")
        store.log_event(
            run_id,
            "human_decision",
            actor="human",
            task_id="T1",
            payload={"decision": "approve", "source": "human"},
        )
        store.log_event(run_id, "final_gate_approved", actor="human", payload={"source": "human"})

        en_report = generate_battle_report(store, run_id, lang="en")
        self.assertIn(
            "\n## Human interventions\n\n"
            "- 1 human intervention (decisions 1); plus 1 required sign-off. "
            "Excludes files edited or Git commands run outside Studio.\n",
            en_report,
        )

        zh_report = generate_battle_report(store, run_id, lang="zh")
        self.assertIn(
            "\n## 人工介入\n\n"
            "- 人工介入 1 次（决策 1）；另有终审签收 1 次。不含在 Studio 外手动改文件或操作 Git。\n",
            zh_report,
        )

    def test_battle_report_uses_full_events_past_2000_recent_window(self) -> None:
        store, _repo, run_id = _create_store_with_run(self, "run-report-full-history")
        store.log_event(
            run_id,
            "human_decision",
            actor="human",
            task_id="T1",
            payload={"decision": "approve", "source": "human"},
        )
        with closing(sqlite3.connect(str(store.db_path))) as conn:
            with conn:
                conn.executemany(
                    "INSERT INTO events (run_id, kind, actor, message, payload_json, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    [
                        (run_id, "prior_event", "engine", "", json.dumps({}), float(idx))
                        for idx in range(2005)
                    ],
                )

        en_report = generate_battle_report(store, run_id, lang="en")
        self.assertIn(
            "\n## Human interventions\n\n"
            "- 1 human intervention (decisions 1). Excludes files edited or Git commands run outside Studio.\n",
            en_report,
        )


if __name__ == "__main__":
    unittest.main()
