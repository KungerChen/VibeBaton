"""Tests for GET /api/inbox-briefing read-only snapshot and paused in-flight review (#09)."""

from __future__ import annotations

import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.request import urlopen

from vibebaton import report as report_mod
from vibebaton.db import StateStore
from vibebaton.report import compute_run_telemetry, derive_briefing, derive_in_flight_review, derive_inbox
from vibebaton.schemas import MilestoneSpec, PlanDAG, RunStatus, TaskSpec, TaskStatus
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

            t = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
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

    def test_derive_in_flight_review_pairs_legacy_events_without_call_id(self) -> None:
        ev = [
            {
                "kind": "role_invoked",
                "actor": "milestone_reviewer:opus",
                "milestone_id": "M1",
                "created_at": 10.0,
                "payload_json": json.dumps({"role": "milestone_reviewer"}),
            },
            {
                "kind": "role_invoked",
                "actor": "milestone_reviewer:opus",
                "milestone_id": "M1",
                "created_at": 15.0,
                "payload_json": json.dumps({"role": "milestone_reviewer", "call_id": ""}),
            },
        ]
        # FIFO: first completion pairs with the first invocation, leaving the second active.
        ev.append({
            "kind": "role_completed",
            "actor": "milestone_reviewer:opus",
            "milestone_id": "M1",
            "created_at": 20.0,
            "payload_json": json.dumps({"role": "milestone_reviewer"}),
        })
        active = derive_in_flight_review(ev)
        self.assertIsNotNone(active)
        assert active is not None
        self.assertEqual(active["started_at"], 15.0)
        self.assertEqual(active["target_id"], "M1")

        # Second completion clears the remaining legacy invocation.
        ev.append({
            "kind": "role_completed",
            "actor": "milestone_reviewer:opus",
            "milestone_id": "M1",
            "created_at": 25.0,
            "payload_json": json.dumps({"role": "milestone_reviewer", "call_id": ""}),
        })
        self.assertIsNone(derive_in_flight_review(ev))

    def test_derive_in_flight_review_recognizes_engine_review_purposes_for_custom_roles(self) -> None:
        for purpose in ("task_review", "task_scope_review", "milestone_review"):
            with self.subTest(purpose=purpose):
                ev = [{
                    "kind": "role_invoked",
                    "actor": "security_auditor:opus",
                    "task_id": "M1-T1" if purpose != "milestone_review" else "",
                    "milestone_id": "M1",
                    "created_at": 30.0,
                    "payload_json": json.dumps({
                        "role": "security_auditor",
                        "call_id": f"cid-{purpose}",
                        "purpose": purpose,
                    }),
                }]
                active = derive_in_flight_review(ev)
                self.assertIsNotNone(active)
                assert active is not None
                self.assertEqual(active["status"], "running")
                self.assertEqual(active["role"], "security_auditor")
                self.assertEqual(active["target_id"], "M1-T1" if purpose != "milestone_review" else "M1")

                ev.append({
                    "kind": "role_completed",
                    "actor": "security_auditor:opus",
                    "task_id": "M1-T1" if purpose != "milestone_review" else "",
                    "milestone_id": "M1",
                    "created_at": 40.0,
                    "payload_json": json.dumps({
                        "role": "security_auditor",
                        "call_id": f"cid-{purpose}",
                        "purpose": purpose,
                    }),
                })
                self.assertIsNone(derive_in_flight_review(ev))

        # Non-review custom role invocation is ignored.
        non_review = [{
            "kind": "role_invoked",
            "actor": "bulk_worker:flash",
            "task_id": "M1-T2",
            "milestone_id": "M1",
            "created_at": 50.0,
            "payload_json": json.dumps({"role": "bulk_worker", "call_id": "cid-exec", "purpose": "task_execute"}),
        }]
        self.assertIsNone(derive_in_flight_review(non_review))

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
            t = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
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
            t = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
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
            t = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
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
                self.assertEqual(len(paused_event_calls), 0)
            finally:
                server.shutdown()
                server.server_close()

            expected_briefing = derive_briefing(store, cursor)
            self.assertEqual(merged["briefing"], expected_briefing)

    def test_derive_inbox_skips_compute_run_telemetry_and_matches_attention_payloads(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            (repo / ".baton").mkdir(parents=True)
            rfc = repo / ".baton" / "00_RFC.md"
            rfc.write_text("# RFC\n", encoding="utf-8")
            store = StateStore(repo / ".baton" / "state.sqlite")
            fixed_now = 5000.0

            # 1) PAUSED via limit_reached
            r_limit = store.create_run(repo, rfc, run_id="run-limit-pause")
            store.update_run_status(r_limit, RunStatus.PAUSED, summary="Limit reached")
            store.log_event(
                r_limit,
                "limit_reached",
                message="Cost limit reached",
                payload={
                    "limit": "max_cost_usd",
                    "limit_value": 5.0,
                    "measured_value": 5.2,
                    "unit": "usd",
                    "usage": {"cost_usd": 5.2},
                },
            )

            # 2) PAUSED via manual pause (no limit)
            r_pause = store.create_run(repo, rfc, run_id="run-manual-pause")
            store.update_run_status(r_pause, RunStatus.PAUSED, summary="Manual pause")
            store.log_event(r_pause, "run_paused", message="Paused by operator")

            # 3) WAITING_HUMAN
            r_wait = store.create_run(repo, rfc, run_id="run-wait")
            store.register_plan(
                r_wait,
                PlanDAG(rfc_version="v1", complexity_tier="S", milestones=[
                    MilestoneSpec(id="M1", title="M1", tasks=[TaskSpec(id="M1-T1", title="T1")]),
                ]),
            )
            store.update_task(r_wait, "M1-T1", status=TaskStatus.WAITING_HUMAN, last_error="Need approval")
            store.update_run_status(r_wait, RunStatus.WAITING_HUMAN, human_prompt="Approve step")

            # 4) FAILED
            r_fail = store.create_run(repo, rfc, run_id="run-fail")
            store.update_run_status(r_fail, RunStatus.FAILED, summary="Boom")
            store.log_event(r_fail, "run_exception", message="Unhandled crash")

            # 5) RUNNING with COOLDOWN task
            r_cool = store.create_run(repo, rfc, run_id="run-cool")
            store.register_plan(
                r_cool,
                PlanDAG(rfc_version="v1", complexity_tier="S", milestones=[
                    MilestoneSpec(id="M1", title="M1", tasks=[TaskSpec(id="M1-T1", title="T1")]),
                ]),
            )
            store.update_task(r_cool, "M1-T1", status=TaskStatus.COOLDOWN)
            store.update_run_status(r_cool, RunStatus.RUNNING)
            with patch("vibebaton.db.time.time", return_value=fixed_now - 10.0):
                store.log_event(
                    r_cool,
                    "quota_rate_limited",
                    task_id="M1-T1",
                    milestone_id="M1",
                    message="Rate limited",
                    payload={"wait_sec": 120},
                )

            with patch.object(report_mod, "compute_run_telemetry", side_effect=AssertionError("must not be called")):
                inbox = derive_inbox(store, limit=20, now=fixed_now)

            by_run = {item["run_id"]: item for item in inbox["items"]}
            self.assertEqual(set(by_run), {r_limit, r_pause, r_wait, r_fail, r_cool})
            for rid in (r_limit, r_pause, r_wait, r_fail, r_cool):
                expected_att = compute_run_telemetry(store, rid, now_ts=fixed_now)["attention"]
                self.assertIsNotNone(expected_att)
                item = by_run[rid]
                self.assertEqual(item["kind"], expected_att["category"])
                self.assertEqual(item["severity"], expected_att["severity"])
                self.assertEqual(item["title"], expected_att["title"])
                self.assertEqual(item["message"], expected_att["message"])
                self.assertEqual(item["target"]["milestone_id"], expected_att["milestone_id"])
                self.assertEqual(item["target"]["task_id"], expected_att["task_id"])
                if "limit" in expected_att:
                    self.assertEqual(item["limit"], expected_att["limit"])

            # compute_run_telemetry on a PAUSED run computes limit_state only once.
            with patch.object(
                report_mod, "compute_run_limit_state", wraps=report_mod.compute_run_limit_state,
            ) as mock_limit:
                telemetry = compute_run_telemetry(store, r_limit, now_ts=fixed_now)
            self.assertEqual(mock_limit.call_count, 1)
            self.assertIsNotNone(telemetry["attention"])
            self.assertIsNotNone(telemetry["limit_state"]["limit_pause"])

    def test_inbox_briefing_nonzero_cursor_reuses_inbox_events(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            (repo / ".baton").mkdir(parents=True)
            rfc = repo / ".baton" / "00_RFC.md"
            rfc.write_text("# RFC\n", encoding="utf-8")
            store = StateStore(repo / ".baton" / "state.sqlite")
            run_id = store.create_run(repo, rfc, run_id="run-paused-cursor")
            first_events = store.get_events(run_id, limit=-1)
            cursor_event_id = int(first_events[-1]["id"])
            self.assertGreater(cursor_event_id, 0)

            store.update_run_status(run_id, RunStatus.PAUSED, summary="Paused after cursor")
            store.log_event(run_id, "run_paused", message="Paused")

            creds = Path(tmp) / "credentials.json"
            cursor = {"event_id": cursor_event_id, "at": 100.0}
            cursor_file = Path(tmp) / "briefing_cursors.json"
            cursor_file.write_text(json.dumps({str(repo.resolve()): cursor}), encoding="utf-8")

            server = create_server(repo, port=0, credentials_path=creds)
            port = server.server_address[1]
            t = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
            t.start()
            try:
                with patch.object(StateStore, "get_events", wraps=StateStore.get_events, autospec=True) as mock_get_events:
                    with urlopen(f"http://127.0.0.1:{port}/api/inbox-briefing", timeout=5) as resp:
                        merged = json.loads(resp.read().decode("utf-8"))

                run_event_calls = [c for c in mock_get_events.call_args_list if c.args[1] == run_id]
                self.assertEqual(len(run_event_calls), 0)
            finally:
                server.shutdown()
                server.server_close()

            self.assertEqual(merged["briefing"], derive_briefing(store, cursor))

    def test_get_runs_uses_batch_progress_counts_without_per_run_milestone_or_task_queries(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            (repo / ".baton").mkdir(parents=True)
            rfc = repo / ".baton" / "00_RFC.md"
            rfc.write_text("# RFC\n", encoding="utf-8")
            store = StateStore(repo / ".baton" / "state.sqlite")

            r1 = store.create_run(repo, rfc, run_id="run-1")
            store.register_plan(
                r1,
                PlanDAG(rfc_version="v1", complexity_tier="S", milestones=[
                    MilestoneSpec(id="M1", title="M1", tasks=[
                        TaskSpec(id="M1-T1", title="T1"),
                        TaskSpec(id="M1-T2", title="T2"),
                    ]),
                    MilestoneSpec(id="M2", title="M2", tasks=[
                        TaskSpec(id="M2-T1", title="T3"),
                    ]),
                ]),
            )
            store.update_task(r1, "M1-T1", status=TaskStatus.PASSED)
            store.update_task(r1, "M1-T2", status=TaskStatus.FAILED)
            with store._connect() as conn, conn:
                conn.execute("UPDATE milestones SET status = 'PASSED' WHERE run_id = ? AND id = 'M1'", (r1,))

            r2 = store.create_run(repo, rfc, run_id="run-2")

            creds = Path(tmp) / "credentials.json"
            server = create_server(repo, port=0, credentials_path=creds)
            port = server.server_address[1]
            t = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
            t.start()
            try:
                with (
                    patch.object(StateStore, "get_milestones", wraps=StateStore.get_milestones, autospec=True) as mock_ms,
                    patch.object(StateStore, "get_tasks", wraps=StateStore.get_tasks, autospec=True) as mock_tasks,
                ):
                    with urlopen(f"http://127.0.0.1:{port}/api/runs", timeout=5) as resp:
                        payload = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(mock_ms.call_count, 0)
                self.assertEqual(mock_tasks.call_count, 0)
            finally:
                server.shutdown()
                server.server_close()

            by_id = {row["id"]: row for row in payload["runs"]}
            self.assertEqual(
                (by_id[r1]["passed_tasks"], by_id[r1]["total_tasks"],
                 by_id[r1]["passed_milestones"], by_id[r1]["total_milestones"]),
                (1, 3, 1, 2),
            )
            self.assertEqual(
                (by_id[r2]["passed_tasks"], by_id[r2]["total_tasks"],
                 by_id[r2]["passed_milestones"], by_id[r2]["total_milestones"]),
                (0, 0, 0, 0),
            )

    def test_single_connection_for_inbox_briefing_runs_and_battle_report(self) -> None:
        from vibebaton.report import generate_battle_report

        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            (repo / ".baton").mkdir(parents=True)
            rfc = repo / ".baton" / "00_RFC.md"
            rfc.write_text("# RFC\n", encoding="utf-8")
            store = StateStore(repo / ".baton" / "state.sqlite")

            r1 = store.create_run(repo, rfc, run_id="run-conn-1")
            store.register_plan(
                r1,
                PlanDAG(rfc_version="v1", complexity_tier="S", milestones=[
                    MilestoneSpec(id="M1", title="M1", tasks=[TaskSpec(id="M1-T1", title="T1")]),
                ]),
            )
            store.update_run_status(r1, RunStatus.PAUSED, summary="Paused")
            store.log_event(r1, "run_paused", actor="human", message="Paused")

            r2 = store.create_run(repo, rfc, run_id="run-conn-2")
            store.update_run_status(r2, RunStatus.COMPLETED, summary="Done")

            with patch.object(StateStore, "_connect", wraps=StateStore._connect, autospec=True) as mock_conn:
                inbox = derive_inbox(store)
                self.assertEqual(mock_conn.call_count, 1)
            self.assertEqual(len(inbox["items"]), 1)

            cursor = {"event_id": 0, "at": 0.0}
            with patch.object(StateStore, "_connect", wraps=StateStore._connect, autospec=True) as mock_conn:
                briefing = derive_briefing(store, cursor)
                self.assertEqual(mock_conn.call_count, 1)
            self.assertEqual(len(briefing["runs"]), 2)

            with patch.object(StateStore, "_connect", wraps=StateStore._connect, autospec=True) as mock_conn:
                report = generate_battle_report(store, r1, lang="en")
                self.assertEqual(mock_conn.call_count, 1)
            self.assertIn(r1, report)

            creds = Path(tmp) / "credentials.json"
            server = create_server(repo, port=0, credentials_path=creds)
            port = server.server_address[1]
            t = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
            t.start()
            try:
                with patch.object(StateStore, "_connect", wraps=StateStore._connect, autospec=True) as mock_conn:
                    with urlopen(f"http://127.0.0.1:{port}/api/runs", timeout=5) as resp:
                        runs_payload = json.loads(resp.read().decode("utf-8"))
                    self.assertEqual(mock_conn.call_count, 1)
                self.assertEqual(len(runs_payload["runs"]), 2)

                with patch.object(StateStore, "_connect", wraps=StateStore._connect, autospec=True) as mock_conn:
                    with urlopen(f"http://127.0.0.1:{port}/api/runs/{r1}/report", timeout=5) as resp:
                        report_payload = json.loads(resp.read().decode("utf-8"))
                    self.assertEqual(mock_conn.call_count, 1)
                self.assertEqual(report_payload["battle_report_markdown"], report)
            finally:
                server.shutdown()
                server.server_close()


if __name__ == "__main__":
    unittest.main()
