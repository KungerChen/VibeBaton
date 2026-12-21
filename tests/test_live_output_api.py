"""HTTP contract of the live output of a model call (Phase 26 M1).

    GET /api/runs/<id>/live-output?target=<task or milestone id>[&offset=N][&raw=1]
    GET /api/runs/<id>/live-output?call=<role_invoked event id>[&offset=N][&raw=1]
        -> 200 {call, running, available, offset, text, eof, reset, capped}
           404 unknown run or call; 400 bad parameters

The route only reads: the run's events and ``<run_dir>/live/<artifact_key>.log``. Each case uses a
real SQLite run behind a loopback server; the live file is written by the test, the way the
runner appends to it. Rendering and offsets are covered by ``tests/test_live_output.py``.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any
from unittest.mock import patch
from urllib.parse import quote

# The editable install may point to the main checkout, not this worktree.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from tests.test_guided_api import GuidedApiTestCase
from vibebaton import db, live_output
from vibebaton.schemas import MilestoneSpec, PlanDAG, RunStatus, TaskSpec

EXECUTOR = "critical_executor:gpt-6.2-sol@high"
REVIEWER = "milestone_reviewer:gemini-4-carbon@medium"
NO_CALL = {"call": None, "running": False, "available": False, "offset": 0, "text": "", "eof": True,
           "reset": False, "capped": False}
RESPONSE_KEYS = set(NO_CALL)
CALL_KEYS = {"id", "artifact_key", "role", "model", "task_id", "milestone_id", "started_at"}


def message(text: str) -> bytes:
    """One Codex event line that renders as ``text``."""
    return json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": text}}).encode() + b"\n"


class LiveOutputApiTests(GuidedApiTestCase):
    def setUp(self) -> None:
        super().setUp()
        rfc = self.repo / ".baton" / "00_RFC.md"
        rfc.write_text("# Live output RFC\n", encoding="utf-8")
        self.run_id = self.store.create_run(self.repo, rfc)
        self.store.register_plan(self.run_id, PlanDAG(rfc_version="v1.0", complexity_tier="M", milestones=[
            MilestoneSpec(id="M1", title="First", tasks=[
                TaskSpec(id="M1-T1", title="Build", description="b"),
                TaskSpec(id="M1-T2", title="Test", description="t"),
            ]),
            MilestoneSpec(id="M2", title="Second", tasks=[TaskSpec(id="M2-T1", title="Ship", description="s")]),
        ]))
        self.store.update_run_status(self.run_id, RunStatus.RUNNING)
        self.live_dir = db.run_directory(self.repo, self.run_id) / "live"

    # -- fixture helpers ---------------------------------------------------------------------

    def invoked(self, key: str | None, *, actor: str = EXECUTOR, task_id: str | None = "M1-T1",
                milestone_id: str | None = "M1", run_id: str | None = None) -> int:
        """Record a ``role_invoked`` event the way the engine does and return its id."""
        run_id = run_id or self.run_id
        self.store.log_event(run_id, "role_invoked", actor=actor, task_id=task_id, milestone_id=milestone_id,
                             message="Invoking", payload={} if key is None else {"artifact_key": key})
        return self.store.get_events(run_id, limit=1)[-1]["id"]

    def completed(self, *, actor: str = EXECUTOR, task_id: str | None = "M1-T1", milestone_id: str | None = "M1",
                  status: str = "ok") -> None:
        self.store.log_event(self.run_id, "role_completed", actor=actor, task_id=task_id, milestone_id=milestone_id,
                             message="Completed", payload={"status": status, "duration_sec": 1.5, "exit_code": 0})

    def write_live(self, key: str, data: bytes, *, append: bool = False) -> Path:
        path = self.live_dir / f"{key}.log"
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("ab" if append else "wb") as stream:
            stream.write(data)
        return path

    def set_status(self, status: RunStatus) -> None:
        with self.store._connect() as conn:
            conn.execute("UPDATE runs SET status = ? WHERE id = ?", (status.value, self.run_id))

    def live(self, run_id: str | None = None, **query: Any) -> tuple[int, Any]:
        pairs = "&".join(f"{name}={quote(str(value), safe='')}" for name, value in query.items())
        return self._get(f"/api/runs/{run_id or self.run_id}/live-output?{pairs}")

    def ok(self, **query: Any) -> dict[str, Any]:
        status, body = self.live(**query)
        self.assertEqual(status, 200, body)
        self.assertEqual(set(body), RESPONSE_KEYS)
        if body["call"] is not None:
            self.assertEqual(set(body["call"]), CALL_KEYS)
        return body

    # -- a running call ----------------------------------------------------------------------

    def test_target_and_call_read_the_same_running_call(self) -> None:
        call_id = self.invoked("M1-T1_exec_1")
        data = message("Reading the code") + message("Writing the fix")
        self.write_live("M1-T1_exec_1", data)

        by_target = self.ok(target="M1-T1")
        by_call = self.ok(call=call_id)
        self.assertEqual(by_target, by_call)
        started_at = next(event["created_at"] for event in self.store.get_events(self.run_id, limit=-1)
                          if event["id"] == call_id)
        self.assertEqual(by_target, {
            "call": {"id": call_id, "artifact_key": "M1-T1_exec_1", "role": "critical_executor",
                     "model": "gpt-6.2-sol@high", "task_id": "M1-T1", "milestone_id": "M1", "started_at": started_at},
            "running": True, "available": True, "offset": len(data),
            "text": "Reading the code\nWriting the fix\n", "eof": True, "reset": False, "capped": False,
        })

    def test_second_request_gets_only_what_was_added(self) -> None:
        self.invoked("M1-T1_exec_1")
        first_data = message("first") + b'{"type":"item.completed","item":{"type":"agent_mess'
        self.write_live("M1-T1_exec_1", first_data)
        first = self.ok(target="M1-T1")
        # The partial last line is held back while the call runs.
        self.assertEqual((first["text"], first["offset"], first["eof"]), ("first\n", len(message("first")), False))

        self.write_live("M1-T1_exec_1", b'age","text":"second"}}\n' + message("third"), append=True)
        second = self.ok(target="M1-T1", offset=first["offset"])
        self.assertEqual(second["text"], "second\nthird\n")
        self.assertTrue(second["eof"])
        self.assertEqual(second["offset"], (self.live_dir / "M1-T1_exec_1.log").stat().st_size)
        third = self.ok(target="M1-T1", offset=second["offset"])
        self.assertEqual((third["text"], third["offset"], third["eof"]), ("", second["offset"], True))

    def test_opencode_progress_across_reads_before_the_final_answer(self) -> None:
        key = "M1-T1_exec_1"
        actor = "critical_executor:opencode_cli/deepseek-v4.1-flash@max"
        call = self.invoked(key, actor=actor)
        data = (b'{"type":"step_start","part":{"type":"step-start"}}\n'
                b'{"type":"tool_use","part":{"type":"tool","tool":"shell","state":{"status":"running"}}}\n'
                b'{"type":"background_wait","jobs":[{"kind":"shell","title":"private"}]}\n')
        answer = json.dumps({"type": "text", "part": {"text": "验证完成"}}, ensure_ascii=False).encode()
        self.write_live(key, data + answer[:-3])
        first = self.ok(call=call)
        self.assertTrue(first["running"])
        self.assertEqual(first["text"], "> shell [running]\n[waiting] background jobs (1): private\n")
        self.assertEqual(first["offset"], len(data))
        self.assertEqual(self.ok(call=call, raw=1)["text"].encode(), data)
        self.write_live(key, answer[-3:] + b"\n", append=True)
        final = self.ok(target="M1-T1", offset=first["offset"])
        self.assertEqual(final["text"], "验证完成\n")
        self.assertEqual(self.ok(call=call, offset=final["offset"])["text"], "")

    def test_raw_returns_the_lines_as_written(self) -> None:
        call_id = self.invoked("M1-T1_exec_1")
        data = message("Hello").rstrip(b"\n") + b"\r\nplain\n"
        self.write_live("M1-T1_exec_1", data)
        raw = self.ok(call=call_id, raw=1)
        self.assertEqual(raw["text"], message("Hello").decode() + "plain\n")
        self.assertEqual(self.ok(call=call_id)["text"], "Hello\nplain\n")
        # Only the value 1 asks for raw lines.
        self.assertEqual(self.ok(call=call_id, raw="true")["text"], "Hello\nplain\n")
        self.assertEqual(self.ok(call=call_id, raw=0)["text"], "Hello\nplain\n")

    def test_offset_past_the_file_restarts_and_capped_is_reported(self) -> None:
        self.invoked("M1-T1_exec_1")
        self.write_live("M1-T1_exec_1", message("new call"))
        body = self.ok(target="M1-T1", offset=10_000)
        self.assertEqual((body["text"], body["reset"], body["capped"]), ("new call\n", True, False))
        with patch.object(live_output, "MAX_LIVE_OUTPUT_BYTES", 8):
            self.assertTrue(self.ok(target="M1-T1")["capped"])

    def test_finished_call_shows_its_last_partial_line(self) -> None:
        call_id = self.invoked("M1-T1_exec_1")
        self.write_live("M1-T1_exec_1", message("kept") + b"cut off mid-line")
        self.assertEqual(self.ok(call=call_id)["text"], "kept\n")
        self.completed(status="error")
        body = self.ok(call=call_id)
        self.assertEqual((body["running"], body["available"], body["eof"]), (False, True, True))
        self.assertEqual(body["text"], "kept\ncut off mid-line\n")

    # -- running -----------------------------------------------------------------------------

    def test_running_ends_with_the_paired_completion(self) -> None:
        call_id = self.invoked("M1-T1_exec_1")
        self.assertTrue(self.ok(call=call_id)["running"])
        # Another actor's completion does not pair with this call.
        self.completed(actor=REVIEWER)
        self.completed(task_id="M1-T2")
        self.assertTrue(self.ok(call=call_id)["running"])
        self.completed()
        self.assertFalse(self.ok(call=call_id)["running"])
        self.assertFalse(self.ok(target="M1-T1")["running"])

    def test_newer_call_of_the_same_actor_and_target_ends_the_older_one(self) -> None:
        # The first call was cancelled: it never gets a role_completed.
        first = self.invoked("M1-T1_exec_1")
        other_task = self.invoked("M1-T2_exec_1", task_id="M1-T2")
        other_actor = self.invoked("M1-T1_review_1", actor=REVIEWER)
        self.assertTrue(self.ok(call=first)["running"])
        second = self.invoked("M1-T1_exec_2")
        self.assertFalse(self.ok(call=first)["running"])
        for call_id in (other_task, other_actor, second):
            with self.subTest(call=call_id):
                self.assertTrue(self.ok(call=call_id)["running"])
        self.assertEqual(self.ok(target="M1-T1")["call"]["id"], second)

    def test_running_follows_the_run_status(self) -> None:
        call_id = self.invoked("M1-T1_exec_1")
        expected = {
            RunStatus.PLANNING: True, RunStatus.RUNNING: True, RunStatus.WAITING_HUMAN: True,
            RunStatus.PAUSED: False, RunStatus.FAILED: False, RunStatus.COMPLETED: False,
            RunStatus.PENDING: False, RunStatus.READY_FOR_FINAL_GATE: False, RunStatus.SUPERSEDED: False,
        }
        self.assertEqual(set(expected), set(RunStatus))
        for status, running in expected.items():
            with self.subTest(status=status.value):
                self.set_status(status)
                self.assertIs(self.ok(call=call_id)["running"], running)

    def test_stopped_run_shows_the_whole_file(self) -> None:
        call_id = self.invoked("M1-T1_exec_1")
        self.write_live("M1-T1_exec_1", message("done so far") + b"half a line")
        self.set_status(RunStatus.PAUSED)
        body = self.ok(call=call_id)
        self.assertEqual((body["running"], body["text"], body["eof"]), (False, "done so far\nhalf a line\n", True))

    # -- finding the call --------------------------------------------------------------------

    def test_target_without_a_call_is_an_empty_answer(self) -> None:
        self.assertEqual(self.ok(target="M1-T1"), NO_CALL)
        self.invoked("M1-T1_exec_1")
        for target in ("M1-T2", "M2", "unknown-target", "M1"):
            with self.subTest(target=target):
                self.assertEqual(self.ok(target=target, offset=77), NO_CALL)

    def test_unknown_call_and_unknown_run_are_not_found(self) -> None:
        call_id = self.invoked("M1-T1_exec_1")
        other_run = self.seed_run()
        foreign = self.invoked("M1-T1_exec_1", run_id=other_run)
        # Events that are not role_invoked are not calls either.
        self.completed()
        completion = self.store.get_events(self.run_id, limit=1)[-1]["id"]
        for missing in (call_id + 1000, 0, -1, foreign, completion):
            with self.subTest(call=missing):
                self.assert_error(self.live(call=missing), 404)
        self.assert_error(self.live(run_id="no-such-run", target="M1-T1"), 404)
        self.assert_error(self.live(run_id="no-such-run", call=call_id), 404)
        self.assertEqual(self.ok(call=call_id)["call"]["id"], call_id)

    def test_bad_parameters_are_rejected(self) -> None:
        call_id = self.invoked("M1-T1_exec_1")
        base = f"/api/runs/{self.run_id}/live-output"
        for query in (
            "", "?offset=0", "?raw=1",
            f"?target=M1-T1&call={call_id}", "?target=M1-T1&target=M1-T2", f"?call={call_id}&call={call_id}",
            "?target=",
            "?call=abc", "?call=1.5", "?call=", "?call=1e3", "?call=+7", "?call=%201", "?call=0x10",
            "?call=" + "9" * 40,
            "?target=M1-T1&offset=-1", "?target=M1-T1&offset=abc", "?target=M1-T1&offset=1.0",
            "?target=M1-T1&offset=", "?target=M1-T1&offset=+5", "?target=M1-T1&offset=0&offset=0",
            "?target=M1-T1&offset=" + "9" * 40,
            f"?call={call_id}&offset=-5",
        ):
            with self.subTest(query=query[:60]):
                self.assert_error(self._get(base + query), 400)
        # The same requests succeed once the parameters are valid.
        self.assertEqual(self.ok(target="M1-T1", offset=0)["call"]["id"], call_id)

    def test_milestone_target_reads_milestone_level_calls_only(self) -> None:
        task_call = self.invoked("M1-T1_exec_1")
        self.write_live("M1-T1_exec_1", message("task output"))
        self.assertEqual(self.ok(target="M1"), NO_CALL)

        review = self.invoked("milestone_M1_review_r0", actor=REVIEWER, task_id=None)
        self.write_live("milestone_M1_review_r0", message("review output"))
        # A later task call does not take the milestone's place.
        later_task_call = self.invoked("M1-T2_exec_1", task_id="M1-T2")
        body = self.ok(target="M1")
        self.assertEqual((body["call"]["id"], body["call"]["task_id"], body["call"]["milestone_id"]), (review, None, "M1"))
        self.assertEqual(body["text"], "review output\n")
        self.assertEqual(self.ok(target="M1-T1")["call"]["id"], task_call)
        self.assertEqual(self.ok(target="M1-T2")["call"]["id"], later_task_call)

        fix = self.invoked("milestone_M1_fix_r1", task_id=None)
        self.write_live("milestone_M1_fix_r1", message("fix output"))
        body = self.ok(target="M1")
        self.assertEqual((body["call"]["id"], body["text"]), (fix, "fix output\n"))
        self.assertEqual(self.ok(target="M2"), NO_CALL)

    def test_role_and_model_come_from_the_actor(self) -> None:
        cases = {
            "critical_executor:gpt-6.2-sol@high": ("critical_executor", "gpt-6.2-sol@high"),
            "bulk_worker:provider:model@low+fast": ("bulk_worker", "provider:model@low+fast"),
            "tactical_planner": ("tactical_planner", ""),
        }
        for index, (actor, (role, model)) in enumerate(cases.items()):
            with self.subTest(actor=actor):
                call_id = self.invoked(f"call_{index}", actor=actor)
                call = self.ok(call=call_id)["call"]
                self.assertEqual((call["role"], call["model"]), (role, model))
                event = next(e for e in self.store.get_events(self.run_id, limit=-1) if e["id"] == call_id)
                self.assertEqual(event["actor"], actor)
                self.assertEqual(call["started_at"], event["created_at"])

    def test_run_level_call_is_reachable_by_call_id(self) -> None:
        """Planner and conflict-resolver calls carry no task or milestone."""
        self.set_status(RunStatus.PLANNING)
        call_id = self.invoked("plan_attempt_1", actor="tactical_planner:gpt-6.2-sol@high", task_id=None,
                               milestone_id=None)
        self.write_live("plan_attempt_1", message("planning"))
        body = self.ok(call=call_id)
        self.assertEqual((body["call"]["task_id"], body["call"]["milestone_id"]), (None, None))
        self.assertEqual((body["running"], body["text"]), (True, "planning\n"))

    # -- finding the file --------------------------------------------------------------------

    def unavailable(self, body: dict[str, Any], *, offset: int = 0) -> None:
        self.assertIsNotNone(body["call"])
        self.assertEqual({key: body[key] for key in ("available", "offset", "text", "eof", "reset", "capped")},
                         {"available": False, "offset": offset, "text": "", "eof": True, "reset": False,
                          "capped": False})

    def test_call_without_a_file_is_unavailable(self) -> None:
        call_id = self.invoked("M1-T1_exec_1")
        body = self.ok(call=call_id, offset=321)
        self.unavailable(body, offset=321)
        # ``running`` is still reported as it is.
        self.assertTrue(body["running"])
        self.completed()
        body = self.ok(target="M1-T1", offset=321)
        self.unavailable(body, offset=321)
        self.assertFalse(body["running"])

    def test_older_call_of_a_reused_key_is_unavailable(self) -> None:
        first = self.invoked("M1-T1_exec_1")
        self.completed(status="rate_limited")
        # The key is dispatched again (a rate-limit retry); the file now belongs to the new call.
        second = self.invoked("M1-T1_exec_1", actor="critical_executor:backup-model")
        self.write_live("M1-T1_exec_1", message("second attempt"))
        self.unavailable(self.ok(call=first))
        self.assertEqual(self.ok(call=second)["text"], "second attempt\n")
        self.assertEqual(self.ok(target="M1-T1")["call"]["id"], second)

    def test_call_without_a_usable_key_is_unavailable(self) -> None:
        outside = self.repo / "outside.log"
        outside.write_bytes(message("not a live file"))
        (self.live_dir.parent / "out").mkdir(parents=True, exist_ok=True)
        (self.live_dir.parent / "out" / "x.log").write_bytes(message("an artifact"))
        self.write_live("ok", message("fine"))
        for index, key in enumerate((None, "../../../outside", "../out/x", "..", "a/b", "CON", ".hidden", "")):
            with self.subTest(key=key):
                call_id = self.invoked(key, task_id=f"T{index}")
                body = self.ok(call=call_id)
                self.unavailable(body)
                self.assertEqual(body["call"]["artifact_key"], key or None)

    def test_file_with_a_second_name_is_unavailable(self) -> None:
        call_id = self.invoked("M1-T1_exec_1")
        path = self.write_live("M1-T1_exec_1", message("linked"))
        self.assertTrue(self.ok(call=call_id)["available"])
        try:
            os.link(path, self.repo / "second-name.log")
        except OSError as exc:
            self.skipTest(f"this file system cannot create a hard link: {exc}")
        self.unavailable(self.ok(call=call_id))
        self.unavailable(self.ok(target="M1-T1"))

    def test_symbolic_links_are_not_followed(self) -> None:
        call_id = self.invoked("M1-T1_exec_1")
        secret = self.repo / "secret.txt"
        secret.write_bytes(b"do not serve this\n")
        self.live_dir.mkdir(parents=True)
        try:
            (self.live_dir / "M1-T1_exec_1.log").symlink_to(secret)
        except (OSError, NotImplementedError) as exc:
            self.skipTest(f"this system cannot create a symbolic link: {exc}")
        self.unavailable(self.ok(call=call_id))

        # A linked live directory is refused as well.
        (self.live_dir / "M1-T1_exec_1.log").unlink()
        self.live_dir.rmdir()
        elsewhere = self.repo / "elsewhere"
        elsewhere.mkdir()
        (elsewhere / "M1-T1_exec_1.log").write_bytes(message("redirected"))
        self.live_dir.symlink_to(elsewhere, target_is_directory=True)
        self.unavailable(self.ok(call=call_id))

    # -- read only ---------------------------------------------------------------------------

    def test_requests_change_nothing_even_with_a_dead_executor_lock(self) -> None:
        call_id = self.invoked("M1-T1_exec_1")
        path = self.write_live("M1-T1_exec_1", message("output") + b"partial")
        process = subprocess.Popen([sys.executable, "-c", "pass"])
        self.assertEqual(process.wait(timeout=30), 0)
        token = f"pid:{process.pid}:0:x"
        self.assertFalse(db._is_lock_token_alive(token))
        # Reaping this lock would pause the run, reset the task and write an executor_recovered event.
        with self.store._connect() as conn:
            conn.execute("UPDATE tasks SET status = 'RUNNING' WHERE run_id = ?", (self.run_id,))
            conn.execute("INSERT INTO run_execution_locks (run_id, token) VALUES (?, ?)", (self.run_id, token))

        def state() -> tuple[Any, ...]:
            with self.store._connect() as conn:
                tables = tuple([tuple(row) for row in conn.execute(f"SELECT * FROM {table} ORDER BY rowid")]
                               for table in ("runs", "tasks", "milestones", "events", "run_execution_locks"))
            files = sorted((str(item.relative_to(self.live_dir.parent)), item.read_bytes() if item.is_file() else None)
                           for item in self.live_dir.parent.rglob("*"))
            return tables, files

        before = state()
        for query in ({"target": "M1-T1"}, {"call": call_id}, {"call": call_id, "raw": 1},
                      {"target": "M1-T1", "offset": 3}, {"target": "M1-T1", "offset": 10_000},
                      {"target": "M2"}, {"target": "M1"}):
            with self.subTest(query=query):
                self.ok(**query)
        self.assert_error(self.live(call=call_id + 500), 404)
        self.assert_error(self.live(target="M1-T1", offset=-1), 400)
        self.assertEqual(state(), before)
        self.assertEqual(path.read_bytes(), message("output") + b"partial")
        self.assertTrue(self.ok(call=call_id)["running"])

    def test_other_methods_are_not_routed(self) -> None:
        self.invoked("M1-T1_exec_1")
        status, body = self._post(f"/api/runs/{self.run_id}/live-output?target=M1-T1")
        self.assertEqual(status, 404, body)
