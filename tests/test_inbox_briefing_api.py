"""Tests for GET /api/inbox-briefing read-only snapshot and paused in-flight review (#09)."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from urllib.request import urlopen

from vibebaton.db import StateStore
from vibebaton.report import derive_in_flight_review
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


if __name__ == "__main__":
    unittest.main()
