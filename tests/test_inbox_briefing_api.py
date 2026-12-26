"""Tests for GET /api/inbox-briefing read-only snapshot and paused in-flight review (#09)."""

from __future__ import annotations

import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.request import urlopen

from vibebaton.db import StateStore
from vibebaton.report import compute_run_telemetry, derive_briefing, derive_in_flight_review, derive_inbox
from vibebaton.schemas import RunStatus
from vibebaton.web_server import create_server


class TestInboxBriefingApi(unittest.TestCase):
    def test_merged_snapshot_routes_and_read_only(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            (repo / ".baton").mkdir(parents=True)
            rfc = repo / ".baton" / "00_RFC.md"
            rfc.write_text("# RFC\n", encoding="utf-8")
            store = StateStore(repo / ".baton" / "state.sqlite")
            run_id = store.create_run(repo, rfc)
            store.update_run_status(run_id, RunStatus.PAUSED, summary="Paused during review")
            store.log_event(
                run_id,
                "role_invoked",
                milestone_id="M1",
                payload={"role": "milestone_reviewer", "call_id": "call-rev-1", "purpose": "review"},
            )
            creds = Path(tmp) / "credentials.json"
            cursor_file = Path(tmp) / "briefing_cursors.json"
            cursor_file.write_text(json.dumps({str(repo.resolve()): {"event_id": 0, "at": 100.0}}), encoding="utf-8")
            before = cursor_file.read_bytes()

            server = create_server(repo, port=0, credentials_path=creds)
            port = server.server_address[1]
            import threading

            t = threading.Thread(target=server.serve_forever, daemon=True)
            t.start()
            try:
                def get(path: str) -> dict:
                    with urlopen(f"http://127.0.0.1:{port}{path}", timeout=5) as resp:
                        return json.loads(resp.read().decode("utf-8"))

                merged = get("/api/inbox-briefing")
                inbox = get("/api/inbox")
                briefing = get("/api/briefing")
                self.assertIn("workspace", merged)
                self.assertIn("workspace_key", merged)
                self.assertEqual(merged["inbox"], inbox)
                self.assertEqual(merged["briefing"], briefing)
                self.assertEqual(cursor_file.read_bytes(), before)
                self.assertFalse(store.has_run_executor(run_id))

                paused = [i for i in inbox["items"] if i["run_id"] == run_id]
                self.assertEqual(len(paused), 1)
                self.assertEqual(paused[0]["in_flight_review"]["target_id"], "M1")
                self.assertEqual(paused[0]["in_flight_review"]["status"], "running")
            finally:
                server.shutdown()
                server.server_close()

    def test_derive_in_flight_review_clears_on_completion(self) -> None:
        ev = [{"kind": "role_invoked", "milestone_id": "M1", "created_at": 10.0,
               "payload_json": json.dumps({"role": "milestone_reviewer", "call_id": "c1"})}]
        self.assertIsNotNone(derive_in_flight_review(ev))
        ev.append({"kind": "role_completed", "milestone_id": "M1", "created_at": 20.0,
                   "payload_json": json.dumps({"role": "milestone_reviewer", "call_id": "c1"})})
        self.assertIsNone(derive_in_flight_review(ev))

    def test_get_runs_skips_get_events_for_terminal_and_running_and_matches_telemetry(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            (repo / ".baton").mkdir(parents=True)
            rfc = repo / ".baton" / "00_RFC.md"
            rfc.write_text("# RFC\n", encoding="utf-8")
            store = StateStore(repo / ".baton" / "state.sqlite")

            completed_id = store.create_run(repo, rfc, run_id="run-completed")
            store.update_run_status(completed_id, RunStatus.COMPLETED)

            failed_id = store.create_run(repo, rfc, run_id="run-failed")
            store.update_run_status(failed_id, RunStatus.FAILED)

            running_id = store.create_run(repo, rfc, run_id="run-running")
            store.update_run_status(running_id, RunStatus.RUNNING)

            with store._connect() as conn:
                conn.execute(
                    "UPDATE runs SET created_at = ?, updated_at = ?, finished_at = ? WHERE id = ?",
                    (1000.0, 1042.5, 1042.5, completed_id),
                )
                conn.execute(
                    "UPDATE runs SET created_at = ?, updated_at = ?, finished_at = ? WHERE id = ?",
                    (2000.0, 2019.3, 2019.3, failed_id),
                )
                conn.execute(
                    "UPDATE runs SET created_at = ?, updated_at = ?, finished_at = NULL WHERE id = ?",
                    (3000.0, 3010.0, running_id),
                )

            creds = Path(tmp) / "credentials.json"
            server = create_server(repo, port=0, credentials_path=creds)
            port = server.server_address[1]
            t = threading.Thread(target=server.serve_forever, daemon=True)
            t.start()
            fixed_now = 3123.4
            try:
                with (
                    patch("vibebaton.report.time.time", return_value=fixed_now),
                    patch.object(StateStore, "get_events", wraps=StateStore.get_events, autospec=True) as mock_get_events,
                ):
                    with urlopen(f"http://127.0.0.1:{port}/api/runs", timeout=5) as resp:
                        payload = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(mock_get_events.call_count, 0)
            finally:
                server.shutdown()
                server.server_close()

            by_id = {row["id"]: row for row in payload["runs"]}
            for rid in (completed_id, failed_id, running_id):
                expected = compute_run_telemetry(store, rid, now_ts=fixed_now)["elapsed_sec"]
                self.assertEqual(by_id[rid]["elapsed_sec"], expected)

    def test_get_runs_paused_without_finished_at_matches_telemetry(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            (repo / ".baton").mkdir(parents=True)
            rfc = repo / ".baton" / "00_RFC.md"
            rfc.write_text("# RFC\n", encoding="utf-8")
            store = StateStore(repo / ".baton" / "state.sqlite")

            with patch("vibebaton.db.time.time", return_value=4000.0):
                paused_id = store.create_run(repo, rfc, run_id="run-paused")
            with patch("vibebaton.db.time.time", return_value=4050.0):
                store.update_run_status(paused_id, RunStatus.PAUSED, summary="Paused for review")
            with patch("vibebaton.db.time.time", return_value=4088.6):
                store.log_event(paused_id, "run_paused", message="Paused")

            creds = Path(tmp) / "credentials.json"
            server = create_server(repo, port=0, credentials_path=creds)
            port = server.server_address[1]
            t = threading.Thread(target=server.serve_forever, daemon=True)
            t.start()
            try:
                with urlopen(f"http://127.0.0.1:{port}/api/runs", timeout=5) as resp:
                    payload = json.loads(resp.read().decode("utf-8"))
            finally:
                server.shutdown()
                server.server_close()

            by_id = {row["id"]: row for row in payload["runs"]}
            expected = compute_run_telemetry(store, paused_id)["elapsed_sec"]
            self.assertEqual(by_id[paused_id]["elapsed_sec"], expected)
            self.assertEqual(expected, 88.6)

    def test_inbox_briefing_calls_derive_inbox_once_and_get_events_at_most_once_per_paused_run(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            (repo / ".baton").mkdir(parents=True)
            rfc = repo / ".baton" / "00_RFC.md"
            rfc.write_text("# RFC\n", encoding="utf-8")
            store = StateStore(repo / ".baton" / "state.sqlite")
            run_id = store.create_run(repo, rfc, run_id="run-paused-1")
            store.update_run_status(run_id, RunStatus.PAUSED, summary="Paused during review")
            store.log_event(
                run_id,
                "role_invoked",
                milestone_id="M1",
                payload={"role": "milestone_reviewer", "call_id": "call-rev-1", "purpose": "review"},
            )
            creds = Path(tmp) / "credentials.json"
            cursor = {"event_id": 0, "at": 100.0}
            cursor_file = Path(tmp) / "briefing_cursors.json"
            cursor_file.write_text(json.dumps({str(repo.resolve()): cursor}), encoding="utf-8")

            server = create_server(repo, port=0, credentials_path=creds)
            port = server.server_address[1]
            t = threading.Thread(target=server.serve_forever, daemon=True)
            t.start()
            try:
                inbox_calls = 0
                orig_derive_inbox = derive_inbox

                def counting_derive_inbox(*args, **kwargs):
                    nonlocal inbox_calls
                    inbox_calls += 1
                    return orig_derive_inbox(*args, **kwargs)

                with (
                    patch("vibebaton.web_server.derive_inbox", side_effect=counting_derive_inbox),
                    patch("vibebaton.report.derive_inbox", side_effect=counting_derive_inbox),
                    patch.object(StateStore, "get_events", wraps=StateStore.get_events, autospec=True) as mock_get_events,
                ):
                    with urlopen(f"http://127.0.0.1:{port}/api/inbox-briefing", timeout=5) as resp:
                        merged = json.loads(resp.read().decode("utf-8"))

                self.assertEqual(inbox_calls, 1)
                paused_event_calls = [c for c in mock_get_events.call_args_list if c.args[1] == run_id]
                self.assertEqual(len(paused_event_calls), 1)
            finally:
                server.shutdown()
                server.server_close()

            expected_briefing = derive_briefing(store, cursor)
            self.assertEqual(merged["briefing"], expected_briefing)


if __name__ == "__main__":
    unittest.main()
