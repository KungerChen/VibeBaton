"""Golden example for resolving parallel task conflicts through the real engine."""

from __future__ import annotations

import asyncio
import sys

from tests._conflict_resolver_support import ConflictResolverCase
from vibebaton.report import compute_run_telemetry
from vibebaton.schemas import RunStatus


class TestConflictResolverEngine(ConflictResolverCase):
    def test_synthesizes_parallel_edits_and_records_telemetry(self) -> None:
        status = asyncio.run(self.execute_pipeline())

        self.assertEqual(status, RunStatus.READY_FOR_FINAL_GATE, self.store.get_run(self.run_id)["summary"])
        self.assertEqual(self.git("show", f"{self.milestone_branch}:features.txt"), self.merged)
        self.assertEqual(self.git("show", "dev:features.txt"), self.merged)
        detected, resolved = self.conflict_events()
        self.assertEqual(detected[0], "merge_conflict_detected")
        self.assertEqual(detected[1]["target_branch"], self.milestone_branch)
        self.assertIn(detected[1]["source_branch"], [
            f"baton/{self.run_id[-6:]}/{task_id.lower()}" for task_id in self.task_edits
        ])
        self.assertEqual(detected[1]["conflicted_files"], ["features.txt"])
        self.assertEqual(resolved, ("merge_conflict_resolved", {"conflicted_files": ["features.txt"], "attempts": 1}))
        self.assertEqual(compute_run_telemetry(self.store, self.run_id)["conflicts"], {
            "conflicts_detected": 1, "conflicts_auto_resolved": 1, "conflicts_failed": 0,
        })
        [(resolver_cwd, prompt)] = self.resolver_calls
        self.assertEqual(resolver_cwd, self.worktrees / f"_merge_{self.milestone_branch.replace('/', '_')}")
        self.assertIn("synthesize both branches' intents", prompt.lower())
        for text in ("File: features.txt", "base (stage 1)", "ours (stage 2)", "theirs (stage 3)", "<<<<<<< "):
            self.assertIn(text, prompt)
        for content in (self.base, *self.task_edits.values()):
            self.assertIn(content.strip(), prompt)
        self.assert_resolution_rechecked(f'"{sys.executable}" verify.py', passed=True)

    def test_gate_rejects_resolved_content_before_commit(self) -> None:
        status = asyncio.run(self.execute_pipeline(reject_merged=True))

        self.assertEqual(status, RunStatus.WAITING_HUMAN)
        self.assertEqual(len(self.resolver_calls), 1)
        self.assert_resolution_rechecked(f'"{sys.executable}" verify.py --single-edit', passed=False)
        self.assertEqual(self.conflict_events()[-1], ("merge_conflict_failed", {
            "conflicted_files": ["features.txt"], "reason": "gate rejected resolution",
        }))
        self.assert_conflict_stopped_before_commit()
