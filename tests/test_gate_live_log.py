"""Live gate progress: gate_started events, live log files and the Studio read endpoint."""

from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from vibebaton.config import HotReloadConfig
from vibebaton.db import StateStore
from vibebaton.engine import OrchestrationEngine
from vibebaton.gates import GateSuiteResult, read_gate_live_log, run_gate_command, run_gate_suite

from tests.test_guided_api import GuidedApiTestCase


class GateLiveLogTests(unittest.IsolatedAsyncioTestCase):
    async def test_output_reaches_the_live_log_while_the_command_runs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workdir = Path(tmp)
            (workdir / "slow.py").write_text(
                "import sys, time\nfrom pathlib import Path\n"
                "print('first line', flush=True)\nprint('to stderr', file=sys.stderr, flush=True)\n"
                "while not Path('go').exists():\n    time.sleep(0.02)\nprint('last line', flush=True)\n",
                encoding="utf-8",
            )
            log = workdir / "gates" / "live.log"
            gate = asyncio.create_task(run_gate_command(f'"{sys.executable}" slow.py', workdir, live_log=log))
            async with asyncio.timeout(10):
                while "to stderr" not in (log.read_text(encoding="utf-8") if log.exists() else ""):
                    self.assertFalse(gate.done())
                    await asyncio.sleep(0.02)
            running = read_gate_live_log(log)
            self.assertFalse(running["finished"])
            self.assertIn("first line", running["text"])
            (workdir / "go").touch()
            result = await gate
            self.assertTrue(result.passed)
            done = read_gate_live_log(log)
            self.assertTrue(done["finished"])
            self.assertEqual(done["exit_code"], 0)
            self.assertIn("last line", done["text"])
            # The receipt output is unchanged by the live copy.
            self.assertIn("last line", result.stdout)
            self.assertNotIn("[vibebaton]", result.stdout)

    async def test_suite_reports_each_command_before_it_starts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workdir = Path(tmp)
            started: list[tuple[int, int, str]] = []

            def on_start(index: int, total: int, command: str) -> Path:
                started.append((index, total, command))
                return workdir / f"{index}.log"

            cmds = [f'"{sys.executable}" -c "print(1)"', "  ", f'"{sys.executable}" -c "print(2)"']
            suite = await run_gate_suite(cmds, workdir, timeout_sec=30, on_command_start=on_start)
            self.assertTrue(suite.passed)
            self.assertEqual([(i, t) for i, t, _ in started], [(1, 2), (2, 2)])
            self.assertTrue(read_gate_live_log(workdir / "2.log")["finished"])

    def test_tail_is_bounded_and_a_missing_log_reads_as_not_started(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "big.log"
            log.write_text("x" * 100_000 + "\nend", encoding="utf-8")
            tail = read_gate_live_log(log, max_bytes=1000)
            self.assertLessEqual(len(tail["text"]), 1000)
            self.assertTrue(tail["text"].endswith("end"))
            self.assertTrue(tail["truncated"])
            self.assertEqual(read_gate_live_log(Path(tmp) / "none.log")["size"], 0)


class EngineGateStartedTests(unittest.IsolatedAsyncioTestCase):
    async def test_each_gate_command_logs_a_gate_started_event_with_its_live_log(self) -> None:
        repo = Path(self.enterContext(tempfile.TemporaryDirectory()))
        config_path = repo / "baton.json"
        config_path.write_text(json.dumps({
            "daemon": {"prevent_sleep_windows": False},
            "notifications": {"enabled": False}, "pricing": {"auto_sync": False},
        }), encoding="utf-8")
        rfc = repo / "rfc.md"
        rfc.write_text("# rfc", encoding="utf-8")
        store = StateStore(repo / "state.sqlite")
        run_id = store.create_run(repo, rfc)
        engine = OrchestrationEngine(repo, HotReloadConfig(config_path), store)

        async def fake_suite(commands, *, workdir, timeout_sec, on_command_start):
            for i, command in enumerate(commands, 1):
                path = on_command_start(i, len(commands), command)
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("running\n", encoding="utf-8")
            return GateSuiteResult(True, [])

        with patch("vibebaton.engine.run_gate_suite", side_effect=fake_suite):
            await engine._run_gates(run_id, "milestone", "M1", ["a", "b"], repo, milestone_id="M1")
        started = [e for e in store.get_events(run_id, limit=-1) if e["kind"] == "gate_started"]
        self.assertEqual(len(started), 2)
        payload = json.loads(started[1]["payload_json"])
        self.assertEqual(
            {k: payload[k] for k in ("scope", "target_id", "index", "total", "command", "timeout_sec")},
            {"scope": "milestone", "target_id": "M1", "index": 2, "total": 2, "command": "b", "timeout_sec": 1800},
        )
        self.assertEqual(started[1]["milestone_id"], "M1")
        self.assertRegex(payload["log_key"], r"^[A-Za-z0-9._-]+$")
        log = engine._runtime_dir(run_id) / "gates" / f"{payload['log_key']}.log"
        self.assertEqual(log.read_text(encoding="utf-8"), "running\n")


class GateLiveLogApiTests(GuidedApiTestCase):
    """GET /api/runs/<id>/gate-logs/<key> -> 200 {run_id, log_key, text, size, truncated, finished, exit_code};
    404 for an unknown run or a key no ``gate_started`` event of this run recorded."""

    def test_recorded_key_returns_the_live_tail(self) -> None:
        run_id = self.seed_run()
        self.store.log_event(run_id, "gate_started", milestone_id="M1", payload={
            "scope": "milestone", "target_id": "M1", "index": 1, "total": 1, "command": "x",
            "timeout_sec": 1800, "log_key": "milestone-M1-abc-1",
        })
        gates = self.repo / ".baton" / "runs" / run_id / "gates"
        gates.mkdir(parents=True)
        (gates / "milestone-M1-abc-1.log").write_text("....\nRan 3 tests", encoding="utf-8")
        (gates / "unrecorded.log").write_text("secret", encoding="utf-8")

        status, body = self._get(f"/api/runs/{run_id}/gate-logs/milestone-M1-abc-1")
        self.assertEqual(status, 200, body)
        self.assertEqual((body["run_id"], body["log_key"], body["finished"]), (run_id, "milestone-M1-abc-1", False))
        self.assertTrue(body["text"].endswith("Ran 3 tests"))

        # A live run started by an older seed can still print dispatch indices.
        path = gates / "milestone-M1-abc-1.log"
        rows = (
            b"WSL2 [  2/2] ok   test_linux.py       1 tests  0.1s\n"
            b"Windows [  3/3] FAIL test_first.py   1 tests  0.1s\n"
            + b"." * 18000 + b"\n"
            b"Windows [recheck] ok   test_first.py 1 tests  0.2s\n"
            b"WSL2 [  1/2] ok   test_slow.py       1 tests  0.2s\n"
            b"Windows [  1/3] ok   test_next.py    1 tests  0.3s\n"
            b"Windows [  2/3] ok   test_last.py    1 tests  0.4s\n"
            b"Windows [  3/3] unrelated output\n"
        )
        path.write_bytes(rows)
        status, body = self._get(f"/api/runs/{run_id}/gate-logs/milestone-M1-abc-1")
        self.assertEqual(status, 200)
        self.assertTrue(body["truncated"])
        self.assertIn("WSL2 [  2/2] ok   test_slow.py", body["text"])
        self.assertIn("Windows [  2/3] ok   test_next.py", body["text"])
        self.assertIn("Windows [  3/3] ok   test_last.py", body["text"])
        self.assertIn("Windows [recheck]", body["text"])
        self.assertIn("Windows [  3/3] unrelated output", body["text"])
        self.assertIn("Windows [  1/3] ok   test_next.py", read_gate_live_log(path)["text"])
        self.assertEqual(path.read_bytes(), rows)

        self.assert_error(self._get(f"/api/runs/{run_id}/gate-logs/unrecorded"), 404)
        self.assert_error(self._get(f"/api/runs/{run_id}/gate-logs/..%2Fstate"), 404)
        self.assert_error(self._get("/api/runs/run-missing/gate-logs/milestone-M1-abc-1"), 404)

    def test_runs_gate_log_and_live_output_avoid_full_event_scan(self) -> None:
        from vibebaton.report import compute_run_telemetry
        from vibebaton.schemas import RunStatus

        run_id = self.seed_run()
        self.store.update_run_status(run_id, RunStatus.PAUSED)
        self.store.log_event(run_id, "gate_started", milestone_id="M1", payload={
            "scope": "milestone", "target_id": "M1", "index": 1, "total": 1, "command": "x",
            "timeout_sec": 1800, "log_key": "milestone-M1-fast-1",
        })
        self.store.log_event(run_id, "role_invoked", actor="worker:m1", task_id="M1-T1", milestone_id="M1", payload={
            "call_id": "call-1", "artifact_key": "calls/call-1",
        })
        self.store.log_event(run_id, "role_completed", actor="worker:m1", task_id="M1-T1", milestone_id="M1", payload={
            "call_id": "call-1", "status": "ok", "duration_sec": 1.2,
        })
        gates = self.repo / ".baton" / "runs" / run_id / "gates"
        gates.mkdir(parents=True)
        (gates / "milestone-M1-fast-1.log").write_text("gate ok\n", encoding="utf-8")
        expected_elapsed = compute_run_telemetry(self.store, run_id)["elapsed_sec"]

        with patch.object(self.store, "get_events", side_effect=AssertionError("get_events(limit=-1) should not be called")):
            status, runs_body = self._get("/api/runs")
            self.assertEqual(status, 200, runs_body)
            row = next(r for r in runs_body["runs"] if r["id"] == run_id)
            self.assertEqual(row["elapsed_sec"], expected_elapsed)

            status, gate_body = self._get(f"/api/runs/{run_id}/gate-logs/milestone-M1-fast-1")
            self.assertEqual(status, 200, gate_body)
            self.assertIn("gate ok", gate_body["text"])

            status, live_body = self._get(f"/api/runs/{run_id}/live-output?target=M1-T1")
            self.assertEqual(status, 200, live_body)
            self.assertEqual(live_body["call"]["task_id"], "M1-T1")
            self.assertEqual(live_body["call"]["role"], "worker")
            self.assertEqual(live_body["call"]["model"], "m1")
            self.assertFalse(live_body["running"])


if __name__ == "__main__":
    unittest.main()
