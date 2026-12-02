"""HTTP and evidence contract for immutable per-run RFC snapshots (M3 / AC 9).

    vibebaton.evidence.read_rfc_snapshot(run, run_dir) -> {text, truncated, bytes} | None
    GET /api/runs/<id>/rfc -> 200 {"run_id": str, "rfc": {text, truncated, bytes} | None}
                              404 {"error": str} when run_id is unknown
"""

from __future__ import annotations

import sys
from pathlib import Path

# The editable install may point to the main checkout, not this worktree.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from tests.test_guided_api import GuidedApiTestCase
from vibebaton.evidence import ARTIFACT_MAX_BYTES, read_rfc_snapshot
from vibebaton.schemas import RunStatus


class LineageRfcSnapshotApiTests(GuidedApiTestCase):
    def _write_live_rfc(self, text: str) -> Path:
        rfc_path = self.repo / ".baton" / "00_RFC.md"
        rfc_path.parent.mkdir(parents=True, exist_ok=True)
        rfc_path.write_text(text, encoding="utf-8", newline="\n")
        return rfc_path

    def _run_dir(self, run_id: str) -> Path:
        return self.repo / ".baton" / "runs" / run_id

    def test_returns_saved_rfc_snapshot_and_ignores_subsequent_live_rfc_edits(self) -> None:
        original_text = "# Blueprint V1\n\nFrozen at launch.\n"
        rfc_path = self._write_live_rfc(original_text)
        run_id = self.store.create_run(self.repo, rfc_path, run_id="run-rfc-v1")

        # Mutate the live .baton/00_RFC.md after the run snapshot was frozen.
        self._write_live_rfc("# Live RFC V2\n\nChanged later on disk.\n")

        run = self.store.get_run(run_id)
        self.assertIsNotNone(run)
        expected = {
            "text": original_text,
            "truncated": False,
            "bytes": len(original_text.encode("utf-8")),
        }
        self.assertEqual(read_rfc_snapshot(run, self._run_dir(run_id)), expected)

        status, body = self._get(f"/api/runs/{run_id}/rfc")
        self.assertEqual(status, 200, body)
        self.assertEqual(body, {"run_id": run_id, "rfc": expected})

    def test_parent_and_child_revisions_return_their_own_distinct_snapshots(self) -> None:
        parent_text = "# Parent RFC\n\nInitial scope.\n"
        child_text = "# Child Revision RFC\n\nUpdated scope after review.\n"

        rfc_path = self._write_live_rfc(parent_text)
        r1 = self.store.create_run(self.repo, rfc_path, run_id="run-parent-rfc")
        self.store.set_run_lineage(r1, parent_run_id=None, base_ref="main", start_sha="a" * 40)
        self.store.set_run_result_sha(r1, "b" * 40)
        self.store.update_run_status(r1, RunStatus.SUPERSEDED)

        self._write_live_rfc(child_text)
        r2 = self.store.create_run(self.repo, rfc_path, run_id="run-child-rfc")
        self.store.set_run_lineage(r2, parent_run_id=r1, base_ref="main", start_sha="b" * 40)

        status1, body1 = self._get(f"/api/runs/{r1}/rfc")
        status2, body2 = self._get(f"/api/runs/{r2}/rfc")
        self.assertEqual(status1, 200, body1)
        self.assertEqual(status2, 200, body2)
        self.assertEqual(body1["rfc"]["text"], parent_text)
        self.assertEqual(body2["rfc"]["text"], child_text)
        self.assertNotEqual(body1["rfc"]["text"], body2["rfc"]["text"])
        self.assertEqual(read_rfc_snapshot(self.store.get_run(r1), self._run_dir(r1)), body1["rfc"])
        self.assertEqual(read_rfc_snapshot(self.store.get_run(r2), self._run_dir(r2)), body2["rfc"])

    def test_returns_none_when_snapshot_is_missing_and_never_falls_back_to_live_rfc(self) -> None:
        missing_rfc_path = self.repo / ".baton" / "00_RFC.md"
        run_id = self.store.create_run(self.repo, missing_rfc_path, run_id="run-no-snapshot")

        # Write a live RFC after creation; snapshot is still absent and must not fall back.
        self._write_live_rfc("# Live RFC created later\n")

        run = self.store.get_run(run_id)
        self.assertIsNone(run["rfc_snapshot_path"])
        self.assertFalse((self._run_dir(run_id) / "00_RFC.md").exists())
        self.assertIsNone(read_rfc_snapshot(run, self._run_dir(run_id)))

        status, body = self._get(f"/api/runs/{run_id}/rfc")
        self.assertEqual(status, 200, body)
        self.assertEqual(body, {"run_id": run_id, "rfc": None})

    def test_unknown_run_id_returns_404(self) -> None:
        response = self._get("/api/runs/no-such-run-id/rfc")
        self.assert_error(response, 404)

    def test_stale_snapshot_pointer_cannot_substitute_another_runs_rfc(self) -> None:
        path = self._write_live_rfc("# first\n")
        first = self.store.create_run(self.repo, path)
        self._write_live_rfc("# second\n")
        second = self.store.create_run(self.repo, path)
        with self.store._connect() as conn:
            conn.execute("UPDATE runs SET rfc_snapshot_path = ? WHERE id = ?",
                         (str(self._run_dir(second) / "00_RFC.md"), first))
        status, body = self._get(f"/api/runs/{first}/rfc")
        self.assertEqual(status, 200)
        self.assertIsNone(body["rfc"])

    def test_oversized_snapshot_is_bounded_and_marked_truncated(self) -> None:
        oversized_text = "# Large RFC\n" + ("x" * (ARTIFACT_MAX_BYTES + 250))
        expected_bytes = len(oversized_text.encode("utf-8"))
        rfc_path = self._write_live_rfc(oversized_text)
        run_id = self.store.create_run(self.repo, rfc_path, run_id="run-oversized-rfc")

        run = self.store.get_run(run_id)
        direct = read_rfc_snapshot(run, self._run_dir(run_id))
        self.assertIsNotNone(direct)
        self.assertIs(direct["truncated"], True)
        self.assertEqual(direct["bytes"], expected_bytes)
        self.assertLessEqual(len(direct["text"].encode("utf-8")), ARTIFACT_MAX_BYTES)

        status, body = self._get(f"/api/runs/{run_id}/rfc")
        self.assertEqual(status, 200, body)
        self.assertEqual(body, {"run_id": run_id, "rfc": direct})

    def test_query_parameters_cannot_redirect_to_arbitrary_files(self) -> None:
        frozen_text = "# Frozen RFC\n\nSafe snapshot.\n"
        rfc_path = self._write_live_rfc(frozen_text)
        run_id = self.store.create_run(self.repo, rfc_path, run_id="run-query-ignored")
        (self.repo / "pyproject.toml").write_text("[project]\nname = 'secret'\n", encoding="utf-8")

        status, body = self._get(f"/api/runs/{run_id}/rfc?path=../../pyproject.toml")
        self.assertEqual(status, 200, body)
        self.assertEqual(body["rfc"]["text"], frozen_text)
        self.assertNotIn("secret", body["rfc"]["text"])
