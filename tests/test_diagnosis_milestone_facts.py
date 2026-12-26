"""Phase 20 Golden Example: diagnose milestone failures from the StateStore record."""

from __future__ import annotations

import json
import sqlite3
import unittest
from collections.abc import Sequence
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from tests import repair_fixtures as fx
from vibebaton import diagnosis
from vibebaton.db import StateStore, run_directory
from vibebaton.schemas import MilestoneSpec, PlanDAG, RunStatus, TaskSpec, TaskStatus

REVIEWER = "milestone_reviewer:review-model"
EXECUTOR = "critical_executor:repair-model"
STALLED = "Milestone remediation CLI failed (stalled): root agent idle; waiting for 1 background task(s) to finish"
BLOCKING_ISSUES = [
    {
        "criterion_ref": "Recovery after restart",
        "missing_behavior": "Restore the pending handoff after a worker restart.",
        "suggested_paths": ["src/handoff.py"],
        "verification_hint": "Reopen the store while the handoff is pending.",
    },
    {
        "criterion_ref": "Idempotent completion",
        "missing_behavior": "Ignore a second completion receipt for the same handoff.",
        "suggested_paths": ["src/handoff.py"],
        "verification_hint": "Record the same receipt twice and count the completed handoffs.",
    },
]


@dataclass(frozen=True)
class MilestoneEvent:
    kind: str
    message: str = ""
    actor: str = "engine"
    payload: dict[str, Any] | None = None
    task_id: str | None = None
    milestone_id: str | None = None


@dataclass(frozen=True)
class MilestoneFailureFixture:
    repo: Path
    store: StateStore
    run_id: str
    milestone_id: str

    @property
    def run_dir(self) -> Path:
        return run_directory(self.repo, self.run_id)


def build_milestone_failure(
    repo: Path,
    *,
    milestone_id: str,
    current_events: Sequence[MilestoneEvent] = (),
    previous_events: Sequence[MilestoneEvent] = (),
    review: dict[str, Any] | None = None,
    passed_milestone_ids: Sequence[str] = (),
) -> MilestoneFailureFixture:
    """Make an all-tasks-passed failure and write events in epoch order."""
    rfc = repo / "RFC.md"
    rfc.write_text("# Reliable handoffs\n", encoding="utf-8")
    store = StateStore(repo / ".baton" / "state.sqlite")
    # Pre-Phase 32 failures (e4dcb6, P19) with hand-written states and review_json: a legacy run.
    run_id = fx.legacy_sample(store, store.create_run(repo, rfc))
    specs = [
        MilestoneSpec(mid, mid, tasks=[TaskSpec(f"{mid}-T1", "Implement handoff")])
        for mid in (*passed_milestone_ids, milestone_id)
    ]
    store.register_plan(run_id, PlanDAG("v1", "Reliable handoffs", specs))
    for spec in specs:
        store.update_task(run_id, spec.tasks[0].id, status=TaskStatus.PASSED)
    for mid in passed_milestone_ids:
        store.update_milestone(run_id, mid, TaskStatus.PASSED)

    def log(events: Sequence[MilestoneEvent]) -> None:
        for event in events:
            store.log_event(
                run_id, event.kind, message=event.message, actor=event.actor,
                milestone_id=event.milestone_id or milestone_id, task_id=event.task_id, payload=event.payload,
            )

    if previous_events:
        log(previous_events)
        store.log_event(run_id, "failure_retried", actor="human")
    log(current_events)
    store.update_milestone(run_id, milestone_id, TaskStatus.FAILED, review_json=review)
    store.update_run_status(run_id, RunStatus.FAILED, summary=f"Milestone {milestone_id} failed.")
    return MilestoneFailureFixture(repo, store, run_id, milestone_id)


def e4dcb6_failure(repo: Path) -> MilestoneFailureFixture:
    return build_milestone_failure(
        repo, milestone_id="M3", passed_milestone_ids=("M1", "M2"),
        review={
            "verdict": "MAJOR_REWORK", "summary": "Recovery and duplicate receipts still need work.",
            "blocking_issues": BLOCKING_ISSUES, "fix_round": 2, "reviewer": REVIEWER,
        },
        previous_events=(
            MilestoneEvent("milestone_rejected", "Earlier review rejected the old candidate.", REVIEWER),
            MilestoneEvent("milestone_fix_round", payload={"round": 1}),
            MilestoneEvent("milestone_fix_applied", "Applied the pre-retry repair.", EXECUTOR),
            MilestoneEvent("role_invoked", actor=EXECUTOR, payload={"artifact_key": "milestone_M3_fix_r1"}),
        ),
        current_events=(
            MilestoneEvent("milestone_rejected", "The handoff is lost after a restart.", REVIEWER),
            MilestoneEvent("milestone_fix_round", payload={"round": 1}),
            MilestoneEvent("milestone_fix_applied", "Applied remediation round 1.", EXECUTOR),
            MilestoneEvent("milestone_rejected", "Resuming the handoff may record it twice.", REVIEWER),
            MilestoneEvent("milestone_fix_round", payload={"round": 2}),
            MilestoneEvent("milestone_fix_applied", "Applied remediation round 2.", EXECUTOR),
            MilestoneEvent("milestone_rejected", "Recovery and duplicate receipts still need work.", REVIEWER),
        ),
    )


def p19_failure(repo: Path) -> MilestoneFailureFixture:
    return build_milestone_failure(
        repo, milestone_id="m2", passed_milestone_ids=("m1",),
        review={
            "verdict": "MINOR_FIX", "summary": "Restore the pending handoff.",
            "blocking_issues": BLOCKING_ISSUES[:1], "fix_round": 0,
        },
        current_events=(
            MilestoneEvent("milestone_rejected", "Restore the pending handoff.", REVIEWER),
            MilestoneEvent("milestone_fix_round", payload={"round": 1}),
            MilestoneEvent("role_invoked", actor=EXECUTOR, payload={"artifact_key": "milestone_m2_fix_r1"}),
            MilestoneEvent("milestone_fix_error", STALLED, EXECUTOR),
        ),
    )


class MilestoneFailureFactsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.repo = Path(self.enterContext(TemporaryDirectory()))

    def test_e4dcb6_limits_evidence_to_the_current_retry(self) -> None:
        fixture = e4dcb6_failure(self.repo)
        facts = diagnosis.failure_facts(fixture.store, fixture.run_id)
        first, second, failed = facts["milestones"]

        self.assertEqual(facts["failed_tasks"], [])
        self.assertTrue(all(task["status"] == TaskStatus.PASSED.value for task in facts["tasks"]))
        self.assertEqual(facts["failure_epoch"], 1)
        for milestone in (first, second):
            self.assertEqual(set(milestone), {"milestone_id", "status", "branch_name", "gate_receipts"})
        self.assertEqual(failed["milestone_id"], "M3")
        self.assertEqual(failed["latest_review"], {
            "verdict": "MAJOR_REWORK", "summary": "Recovery and duplicate receipts still need work.",
            "blocking_issues": BLOCKING_ISSUES, "fix_round": 2, "current_epoch": True,
        })
        events = fixture.store.get_events(fixture.run_id, limit=-1)
        retry_id = next(event["id"] for event in events if event["kind"] == "failure_retried")
        self.assertEqual(failed["review_rejections"], [
            {"event_id": event["id"], "actor": REVIEWER, "message": event["message"]}
            for event in events if event["kind"] == "milestone_rejected" and event["id"] > retry_id
        ])
        self.assertEqual(len(failed["review_rejections"]), 3)
        self.assertTrue(all(len(item["message"]) <= 2000 for item in failed["review_rejections"]))
        self.assertEqual(failed["fix_rounds"], [
            {"round": rnd, "outcome": "applied", "actor": EXECUTOR, "message": f"Applied remediation round {rnd}."}
            for rnd in (1, 2)
        ])
        self.assertIsNone(failed["last_fix_artifact_key"])
        signals = diagnosis.failure_signals(facts)
        self.assertEqual(signals["milestone_review_rejected"], ["M3"])
        self.assertEqual(signals["remediation_stalled"], [])

    def test_p19_records_the_stalled_repair_without_a_failed_task(self) -> None:
        fixture = p19_failure(self.repo)
        facts = diagnosis.failure_facts(fixture.store, fixture.run_id)
        failed = facts["milestones"][-1]

        self.assertEqual(facts["failed_tasks"], [])
        self.assertTrue(all(task["status"] == TaskStatus.PASSED.value for task in facts["tasks"]))
        self.assertEqual(failed["milestone_id"], "m2")
        self.assertEqual(len(failed["review_rejections"]), 1)
        self.assertEqual(failed["fix_rounds"], [
            {"round": 1, "outcome": "error", "actor": EXECUTOR, "message": STALLED},
        ])
        self.assertEqual(failed["last_fix_artifact_key"], "milestone_m2_fix_r1")
        signals = diagnosis.failure_signals(facts)
        self.assertEqual(signals["milestone_review_rejected"], ["m2"])
        self.assertEqual(signals["remediation_stalled"], ["m2"])

    def test_last_outputs_reads_the_recorded_fix_artifact_and_scrubs_ms_paths(self) -> None:
        fixture = p19_failure(self.repo)
        facts = diagnosis.failure_facts(fixture.store, fixture.run_id)
        worktree_root = self.repo / "worktrees"
        milestone_root = worktree_root / fixture.run_id[-6:] / "_ms_m2"
        out_dir = fixture.run_dir / "out"
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "milestone_m2_fix_r1.json").write_text(
            f"Edited {milestone_root / 'src' / 'x.py'} and inspected {milestone_root}", encoding="utf-8",
        )
        (out_dir / "milestone_m2_fix_r2.json").write_text("Stale repair output.", encoding="utf-8")

        worktree_paths = diagnosis._task_worktree_paths(fixture.store, fixture.run_id)
        worktree_paths.extend(
            diagnosis._milestone_worktree_paths(fixture.store, fixture.run_id, worktree_root),
        )
        outputs = diagnosis._last_outputs(
            fixture.run_dir, facts, worktree_paths=worktree_paths, worktree_root=worktree_root,
        )

        self.assertEqual(worktree_paths, [str(milestone_root)])
        self.assertEqual(set(outputs), {"milestone:m2"})
        self.assertIn("Edited src/x.py and inspected", outputs["milestone:m2"])
        self.assertNotIn("Stale repair output.", outputs["milestone:m2"])
        self.assertNotIn(str(milestone_root), outputs["milestone:m2"])
        self.assertNotIn("_ms_m2", outputs["milestone:m2"])
        self.assertEqual(diagnosis._milestone_worktree_paths(fixture.store, fixture.run_id, None), [])
        self.assertEqual(diagnosis._milestone_worktree_paths(fixture.store, fixture.run_id, ""), [])

    def test_last_outputs_keeps_the_end_of_an_oversized_fix_artifact(self) -> None:
        fixture = p19_failure(self.repo)
        facts = diagnosis.failure_facts(fixture.store, fixture.run_id)
        out_dir = fixture.run_dir / "out"
        out_dir.mkdir(parents=True, exist_ok=True)
        repair_tail = "修" * 3000 + "\nFINAL REPAIR ERROR"
        (out_dir / "milestone_m2_fix_r1.json").write_bytes(("A" * 200_000 + repair_tail).encode("utf-8"))

        outputs = diagnosis._last_outputs(fixture.run_dir, facts)

        self.assertEqual(outputs, {"milestone:m2": repair_tail[-3000:]})

    def test_prompt_includes_the_rfc_rules_and_original_review_issues(self) -> None:
        fixture = e4dcb6_failure(self.repo)
        facts = diagnosis.failure_facts(fixture.store, fixture.run_id)
        prompt = diagnosis.build_diagnosis_prompt(
            facts, diagnosis.failure_signals(facts), locale="en", expression_style=diagnosis.DEFAULT_EXPRESSION_STYLE,
            last_outputs={}, rfc_excerpt="",
        )

        self.assertIn(
            "- A failed milestone whose last repair round stalled or timed out is usually transient: recommend `retry`.\n"
            "- A failed milestone rejected by review whose last repair round did not stall or time out: "
            "use `latest_review.blocking_issues` to decide whether the fixes fit the RFC. If they do, recommend `retry` "
            "and put the issues the next repair round must fix first in `note`, quoting the review, within the note "
            "limit; the category may be deterministic. If the scope or plan must change, recommend `stop_and_replan`.\n"
            "- For a milestone-level failure (no failed tasks), omit `task_id` in `recommended_action`.\n",
            prompt,
        )
        self.assertIn("## Last execution output of each failed task or milestone repair (tail)\n", prompt)
        run_facts = prompt.split("## Run facts (from the run record)\n", 1)[1].split("## Deterministic signals", 1)[0]
        self.assertIn('"blocking_issues": [', run_facts)
        self.assertIn(BLOCKING_ISSUES[0]["missing_behavior"], run_facts)

    def test_missing_review_is_null_even_when_a_rejection_was_logged(self) -> None:
        fixture = build_milestone_failure(
            self.repo, milestone_id="M3", current_events=(MilestoneEvent("milestone_rejected"),),
        )
        facts = diagnosis.failure_facts(fixture.store, fixture.run_id)
        self.assertIsNone(facts["milestones"][0]["latest_review"])

    def test_invalid_review_json_is_null(self) -> None:
        fixture = build_milestone_failure(self.repo, milestone_id="M3")
        with closing(sqlite3.connect(fixture.store.db_path)) as conn, conn:
            conn.execute("UPDATE milestones SET review_json = ? WHERE run_id = ?", ("{invalid", fixture.run_id))

        facts = diagnosis.failure_facts(fixture.store, fixture.run_id)
        self.assertIsNone(facts["milestones"][0]["latest_review"])

    def test_latest_review_truncates_summary_then_keeps_a_prefix_of_whole_issues(self) -> None:
        summary = "评" * 1200
        first = {"missing_behavior": "修"}
        too_large = {"missing_behavior": "复" * 3100}
        fixture = build_milestone_failure(
            self.repo, milestone_id="M3", previous_events=(MilestoneEvent("milestone_rejected"),),
            review={
                "verdict": "MAJOR_REWORK", "summary": summary, "fix_round": 0,
                "blocking_issues": [first, too_large, {"missing_behavior": "Later and short"}],
            },
        )

        failed = diagnosis.failure_facts(fixture.store, fixture.run_id)["milestones"][0]
        review = failed["latest_review"]
        self.assertEqual(review["summary"], summary[:1000])
        self.assertEqual(review["blocking_issues"], [first])
        self.assertLessEqual(len(json.dumps(review, ensure_ascii=False)), 4000)
        self.assertFalse(review["current_epoch"])
        self.assertEqual(failed["review_rejections"], [])

    def test_rejections_keep_last_three_and_event_messages_are_truncated(self) -> None:
        fixture = build_milestone_failure(
            self.repo, milestone_id="M3", current_events=(
                *(MilestoneEvent("milestone_rejected", str(i) * 2100, REVIEWER) for i in range(4)),
                MilestoneEvent("milestone_fix_round", payload={"round": 1}),
                MilestoneEvent("milestone_fix_error", "修" * 550, EXECUTOR),
            ),
        )

        failed = diagnosis.failure_facts(fixture.store, fixture.run_id)["milestones"][0]
        self.assertEqual([item["message"] for item in failed["review_rejections"]], [str(i) * 2000 for i in (1, 2, 3)])
        self.assertEqual(failed["fix_rounds"][0]["message"], "修" * 500)

    def test_round_accepts_first_eligible_result_and_leaves_unfinished_round_unknown(self) -> None:
        fixture = build_milestone_failure(
            self.repo, milestone_id="M3", passed_milestone_ids=("M2",), current_events=(
                MilestoneEvent("scope_deferred_fix_started", payload={"round": 0}),
                MilestoneEvent("milestone_fix_error", STALLED, EXECUTOR),
                MilestoneEvent("milestone_fix_round", payload={"round": 1}),
                MilestoneEvent("milestone_fix_round_voided", payload={"round": 0}),
                MilestoneEvent("milestone_fix_error", STALLED, EXECUTOR, milestone_id="M2"),
                MilestoneEvent("milestone_fix_round_voided", "Gate could not start.", payload={"round": 1}),
                MilestoneEvent("milestone_fix_applied", "Later duplicate result.", EXECUTOR),
                MilestoneEvent("milestone_fix_round", payload={"round": 2}),
                MilestoneEvent("milestone_fix_error", STALLED, EXECUTOR),
                MilestoneEvent("milestone_fix_round", payload={"round": 3}),
            ),
        )

        facts = diagnosis.failure_facts(fixture.store, fixture.run_id)
        self.assertEqual(facts["milestones"][-1]["fix_rounds"], [
            {"round": 1, "outcome": "voided", "actor": "engine", "message": "Gate could not start."},
            {"round": 2, "outcome": "error", "actor": EXECUTOR, "message": STALLED},
            {"round": 3, "outcome": "unknown", "actor": None, "message": None},
        ])
        self.assertEqual(diagnosis.failure_signals(facts)["remediation_stalled"], [])

    def test_artifact_uses_the_last_milestone_invocation_and_preserves_id_case(self) -> None:
        fixture = build_milestone_failure(
            self.repo, milestone_id="M3", passed_milestone_ids=("M2",), current_events=(
                MilestoneEvent("role_invoked", payload={"artifact_key": "milestone_M3_fix_r1"}),
                MilestoneEvent("role_invoked", payload={"artifact_key": "M3-T1_exec_1"}, task_id="M3-T1"),
                MilestoneEvent("role_invoked", payload={"artifact_key": "milestone_M2_fix_r1"}, milestone_id="M2"),
            ),
        )

        facts = diagnosis.failure_facts(fixture.store, fixture.run_id)
        self.assertEqual(facts["milestones"][-1]["last_fix_artifact_key"], "milestone_M3_fix_r1")

        fixture.store.log_event(
            fixture.run_id, "role_invoked", milestone_id="M3", payload={"artifact_key": "milestone_m3_fix_r2"},
        )
        facts = diagnosis.failure_facts(fixture.store, fixture.run_id)
        self.assertEqual(facts["milestones"][-1]["last_fix_artifact_key"], "milestone_M3_fix_r1")

    def test_artifact_survives_the_review_invoked_after_the_repair(self) -> None:
        # e4dcb6 shape: fix r1 -> review r1 -> rejected; the review invocation has no task id either.
        fixture = build_milestone_failure(
            self.repo, milestone_id="M3", passed_milestone_ids=("M2",), current_events=(
                MilestoneEvent("milestone_fix_round", payload={"round": 1}),
                MilestoneEvent("role_invoked", payload={"artifact_key": "milestone_M3_fix_r1"}),
                MilestoneEvent("milestone_fix_applied", "Applied remediation round 1.", EXECUTOR),
                MilestoneEvent("role_invoked", payload={"artifact_key": "milestone_M3_review_r1"}),
                MilestoneEvent("milestone_rejected", "Still broken.", REVIEWER),
            ),
        )

        facts = diagnosis.failure_facts(fixture.store, fixture.run_id)
        self.assertEqual(facts["milestones"][-1]["last_fix_artifact_key"], "milestone_M3_fix_r1")

    def test_prompt_facts_scrub_paths_in_nested_milestone_evidence(self) -> None:
        worktree_root = self.repo / "worktrees"
        path = str(worktree_root / "abcdef" / "_ms_m3" / "src" / "handoff.py")
        fixture = build_milestone_failure(
            self.repo, milestone_id="M3",
            review={"blocking_issues": [{"suggested_paths": [path]}]},
            current_events=(
                MilestoneEvent("milestone_rejected", f"Missing behavior in {path}", REVIEWER),
                MilestoneEvent("milestone_fix_round", payload={"round": 1}),
                MilestoneEvent("milestone_fix_applied", f"Updated {path}", EXECUTOR),
            ),
        )

        facts = diagnosis.failure_facts(fixture.store, fixture.run_id)
        visible = json.loads(diagnosis._prompt_facts(facts, worktree_root=worktree_root))["milestones"][0]
        self.assertEqual(visible["latest_review"]["blocking_issues"], [{"suggested_paths": ["src/handoff.py"]}])
        self.assertEqual(visible["review_rejections"][0]["message"], "Missing behavior in src/handoff.py")
        self.assertEqual(visible["fix_rounds"][0]["message"], "Updated src/handoff.py")
