"""Verify chat reads leave the construction database and workspace untouched."""

from __future__ import annotations

import json
import sqlite3
import subprocess
from contextlib import closing
from pathlib import Path
from typing import Any

from tests.http_mock_server import MockChatCompletionsServer
from tests.test_assistant_chat_integration import (
    CHAT, RUN_A, RUN_B, TASK_A, VIEW_A, AssistantChatCase, completion, tool_call, tool_round,
)


class AssistantZeroSideEffectsTests(AssistantChatCase):
    def setUp(self) -> None:
        super().setUp()
        self.seed_runs()
        self.git("init", "-b", "main")
        (self.repo / ".gitignore").write_text(".baton/\n", encoding="utf-8")
        self.git("add", ".gitignore", "README.md", "baton.toml")
        self.git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-m", "Initial")
        (self.repo / "README.md").write_text("# existing user edit\n", encoding="utf-8")
        (self.repo / "local-notes.txt").write_text("existing untracked file\n", encoding="utf-8")

        # Normal StateStore.get_run reaps this lock and pauses the running run.
        # Use SQL snapshots from the test so the check itself cannot change it.
        with closing(sqlite3.connect(self.studio.store.db_path)) as connection, connection:
            connection.execute("INSERT INTO run_execution_locks (run_id, token) VALUES (?, ?)", (RUN_B, "pid:-1:fixture"))

    def git(self, *args: str) -> bytes:
        return subprocess.run(
            ["git", "--no-optional-locks", *args], cwd=self.repo, check=True, capture_output=True,
        ).stdout

    def snapshot(self) -> tuple[bytes, bytes, tuple[str, ...]]:
        with closing(sqlite3.connect(self.studio.store.db_path)) as connection:
            queries = (
                "SELECT COUNT(*) FROM events WHERE kind = 'role_invoked'",
                "SELECT COUNT(*) FROM events",
                "SELECT id, status FROM runs ORDER BY id",
                "SELECT run_id, token FROM run_execution_locks ORDER BY run_id",
            )
            construction_rows = json.dumps([connection.execute(sql).fetchall() for sql in queries]).encode("utf-8")
        baton = self.repo / ".baton"
        files = tuple(sorted(p.relative_to(baton).as_posix() for p in baton.rglob("*")))
        return construction_rows, self.git("status", "--porcelain"), files

    def guarded_question(self, question: str, expected: str, **options: Any) -> dict[str, Any]:
        construction, git_status, files = self.snapshot()
        self.assertTrue(git_status, "the fixture must exercise an already dirty workspace")
        result = self.done(self.ask(question, **options), expected)
        self.assertEqual(self.snapshot(), (construction, git_status, files))
        self.assertNotIn(question.encode("utf-8"), self.ledger.read_bytes())
        return result

    def assert_no_transcript_on_disk(self, *texts: str) -> None:
        needles = [text.encode("utf-8") for text in texts]
        for root in (self.local, self.repo):
            for path in root.rglob("*"):
                if path.is_file():
                    content = path.read_bytes()
                    for needle in needles:
                        self.assertNotIn(needle, content, path)

    def test_tool_and_prefetch_questions_only_append_private_usage_metadata(self) -> None:
        questions = ("Private inspection question 913f", "Private prefetch question 01b6", "New chat question 25ab")
        answers = ("Assistant inspection answer 70a9", "Assistant prefetch answer cfe8", "New chat answer f3c9")
        with MockChatCompletionsServer([
            tool_round(tool_call("git-1", "get_git_summary"), tool_call("run-1", "get_run_state", run_id=RUN_B)),
            completion(answers[0]), completion(answers[1]), completion(answers[2]),
        ]) as upstream:
            self.api_settings(upstream, tools=True)
            first = self.guarded_question(questions[0], answers[0], view=VIEW_A)
            self.assertEqual(len(self.usage_rows()), len(upstream.requests))
            _, git_result, run_result = upstream.requests[1].json_body["messages"][-3:]
            self.assertTrue(json.loads(git_result["content"])["ok"])
            self.assertEqual(json.loads(run_result["content"])["data"]["run"]["status"], "RUNNING")

            self.api_settings(upstream)
            later = self.guarded_question(questions[1], answers[1], session_id=first["session_id"], view={"run_id": RUN_B})
            self.assertEqual(later["references"], [{"run_id": RUN_B, "task_id": None}])
            self.assertEqual(len(self.usage_rows()), len(upstream.requests))

            fresh = self.guarded_question(questions[2], answers[2])
            self.assertNotEqual(later["session_id"], fresh["session_id"])
            self.assertEqual(upstream.requests[-1].json_body["messages"][-1]["content"], questions[2])
            self.assertEqual(len(upstream.requests[-1].json_body["messages"]), 2)
            self.assertEqual(len(self.usage_rows()), len(upstream.requests))

        self.assert_no_transcript_on_disk(*questions, *answers)
        for row in self.usage_rows():
            self.assertEqual(set(row), {
                "time", "channel", "provider", "model", "tokens", "reported_cost_usd", "stopped", "workspace_hash",
            })
            self.assertEqual(len(row["workspace_hash"]), 64)
            self.assertNotIn(str(self.repo), json.dumps(row))

    def test_cli_question_also_leaves_the_workspace_and_construction_state_intact(self) -> None:
        record: Path = self.cli_stub()
        question = "Private CLI question 810c"
        done = self.guarded_question(question, "CLI answer", view=VIEW_A)
        self.assertEqual(done["references"], [{"run_id": RUN_A, "task_id": TASK_A}, {"run_id": RUN_A, "task_id": None}])
        self.assertTrue(record.exists())
        self.assertEqual(len(self.usage_rows()), 1)
        self.assert_no_transcript_on_disk(question, "CLI answer")

    def test_new_server_rejects_previous_chat_id_on_chat_and_stop(self) -> None:
        upstream = self.enterContext(MockChatCompletionsServer([completion("Local answer 1a2c")]))
        self.api_settings(upstream)
        question = "Private restart question 221a"
        done = self.guarded_question(question, "Local answer 1a2c")
        self.studio.shutdown()
        self.studio.server_close()
        self.start_studio()

        before = self.snapshot()
        session_id = done["session_id"]
        for path, payload in ((CHAT, {"session_id": session_id, "message": "Use the old session"}),
                              (f"{CHAT}/{session_id}/stop", {})):
            with self.request(path, payload) as response:
                self.assertEqual(response.status, 404)
                self.assertEqual(json.load(response), {"error": "Assistant session not found"})
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(len(upstream.requests), 1)
        self.assertEqual(len(self.usage_rows()), 1)
        self.assert_no_transcript_on_disk(question, "Local answer 1a2c")
