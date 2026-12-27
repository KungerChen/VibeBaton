"""Golden example for gate rejection of resolved parallel task conflicts."""

from __future__ import annotations

import asyncio
import sys

from tests._conflict_resolver_support import ConflictResolverCase
from vibebaton.schemas import RunStatus


class TestConflictResolverGate(ConflictResolverCase):
    def test_gate_rejects_resolved_content_before_commit(self) -> None:
        status = asyncio.run(self.execute_pipeline(reject_merged=True))

        self.assertEqual(status, RunStatus.WAITING_HUMAN)
        self.assertEqual(len(self.resolver_calls), 1)
        self.assert_resolution_rechecked(f'"{sys.executable}" verify.py --single-edit', passed=False)
        self.assertEqual(self.conflict_events()[-1], ("merge_conflict_failed", {
            "conflicted_files": ["features.txt"], "reason": "gate rejected resolution",
        }))
        self.assert_conflict_stopped_before_commit()
