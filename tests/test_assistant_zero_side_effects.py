"""Verify chat reads leave the construction database and workspace untouched."""

from __future__ import annotations

import json
import sqlite3
import subprocess
from contextlib import closing
from pathlib import Path
from typing import Any

from tests.assistant_fixtures import snapshot_side_effects
from tests.http_mock_server import MockChatCompletionsServer
from tests.test_assistant_chat_integration import (
    CHAT, RUN_A, RUN_B, TASK_A, VIEW_A, AssistantChatCase, completion, tool_call, tool_round,
)
from vibebaton.assistant_probe import CLI_PAGE_ONLY, PAGE_ONLY, QUERY_ON_DEMAND_TYPEWRITER


def action_fence(payload: dict[str, object]) -> str:
    return f"```vibebaton-action\n{json.dumps(payload)}\n```\n"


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
        assistant_dir = baton / "assistant"
        files = tuple(sorted(
            path.relative_to(baton).as_posix() for path in baton.rglob("*")
            if assistant_dir not in path.parents and not (path == assistant_dir and path.is_dir())
        ))
        return construction_rows, self.git("status", "--porcelain"), files

    def guarded_question(self, question: str, expected: str, **options: Any) -> dict[str, Any]:
        construction, git_status, files = self.snapshot()
        self.assertTrue(git_status, "the fixture must exercise an already dirty workspace")
        result = self.done(self.ask(question, **options), expected)
        self.assertEqual(self.snapshot(), (construction, git_status, files))
        self.assertNotIn(question.encode("utf-8"), self.ledger.read_bytes())
        return result

    def snapshot_guarded_question(
        self, question: str, expected: str, tier: str, references: list[dict[str, str | None]],
        *, usage_rows: int = 1, **options: Any,
    ) -> dict[str, Any]:
        """Ask one question and require identical construction state on both sides of it."""
        before = snapshot_side_effects(self.repo)
        usage_before = len(self.usage_rows())
        result = self.done(self.ask(question, **options), expected)
        self.assertEqual(result["tier"], tier)
        self.assertEqual(result["references"], references)
        self.assertEqual(len(self.usage_rows()) - usage_before, usage_rows)
        self.assertEqual(snapshot_side_effects(self.repo), before)
        self.assertNotIn(question.encode("utf-8"), self.ledger.read_bytes())
        return result

    def card_request(self, card_id: str, operation: str) -> dict[str, Any]:
        with self.request(f"/api/assistant/cards/{card_id}/{operation}", {}) as response:
            self.assertEqual(response.status, 200)
            return json.load(response)

    def assert_no_transcript_on_disk(self, *texts: str) -> None:
        needles = [text.encode("utf-8") for text in texts]
        assistant_dir = self.repo / ".baton" / "assistant"
        profile_path = self.studio.assistant_profile_path
        for root in (self.local, self.repo):
            for path in root.rglob("*"):
                if path != profile_path and assistant_dir not in path.parents and path.is_file():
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
            current = json.loads(upstream.requests[-1].json_body["messages"][-1]["content"])
            current.pop("studio_directory", None)
            self.assertEqual(current, {"question": questions[2]})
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

    def test_acceptance_item_1_six_questions_are_individually_side_effect_free(self) -> None:
        with MockChatCompletionsServer([
            tool_round(
                tool_call("state-alpha", "get_run_state", run_id=RUN_A),
                tool_call("detail-alpha", "get_task_detail", run_id=RUN_A, task_id=TASK_A),
            ),
            completion("On-demand answer alpha 2c71"),
            tool_round(tool_call("state-beta", "get_run_state", run_id=RUN_B)),
            completion("On-demand answer beta 8e14"),
            completion("Prefetch answer alpha 5b3d"),
            completion("Prefetch answer beta 9f06"),
        ]) as upstream:
            self.api_settings(upstream, tools=True)
            on_demand_alpha = self.snapshot_guarded_question(
                "Private on-demand question alpha 3a96",
                "On-demand answer alpha 2c71",
                QUERY_ON_DEMAND_TYPEWRITER,
                [{"run_id": RUN_A, "task_id": None}, {"run_id": RUN_A, "task_id": TASK_A}],
                usage_rows=2,
                view=VIEW_A,
            )
            on_demand_beta = self.snapshot_guarded_question(
                "Private on-demand question beta 6d20",
                "On-demand answer beta 8e14",
                QUERY_ON_DEMAND_TYPEWRITER,
                [{"run_id": RUN_B, "task_id": None}],
                usage_rows=2,
                view={"run_id": RUN_B},
                session_id=on_demand_alpha["session_id"],
            )
            self.assertEqual(on_demand_beta["session_id"], on_demand_alpha["session_id"])

            self.api_settings(upstream)
            prefetch_alpha = self.snapshot_guarded_question(
                "Private prefetch question alpha 71ac",
                "Prefetch answer alpha 5b3d",
                PAGE_ONLY,
                [{"run_id": RUN_A, "task_id": TASK_A}, {"run_id": RUN_A, "task_id": None}],
                view=VIEW_A,
            )
            prefetch_beta = self.snapshot_guarded_question(
                "Private prefetch question beta 4e82",
                "Prefetch answer beta 9f06",
                PAGE_ONLY,
                [{"run_id": RUN_B, "task_id": None}],
                view={"run_id": RUN_B},
                session_id=prefetch_alpha["session_id"],
            )
            self.assertEqual(prefetch_beta["session_id"], prefetch_alpha["session_id"])

            self.cli_stub()
            cli_alpha = self.snapshot_guarded_question(
                "Private CLI question alpha 0c57",
                "CLI answer",
                CLI_PAGE_ONLY,
                [{"run_id": RUN_A, "task_id": TASK_A}, {"run_id": RUN_A, "task_id": None}],
                view=VIEW_A,
            )
            cli_beta = self.snapshot_guarded_question(
                "Private CLI question beta 7b31",
                "CLI answer",
                CLI_PAGE_ONLY,
                [{"run_id": RUN_B, "task_id": None}],
                view={"run_id": RUN_B},
                session_id=cli_alpha["session_id"],
            )
            self.assertEqual(cli_beta["session_id"], cli_alpha["session_id"])

    def test_fenced_proposal_refresh_and_dismiss_leave_side_effects_unchanged(self) -> None:
        question = "Private budget proposal question b5e2"
        visible = "Budget preview answer 12d7"
        reply = action_fence({"action": "set_budget_profile", "params": {"profile": "eco"}}) + visible
        upstream = self.enterContext(MockChatCompletionsServer([completion(reply)]))
        self.api_settings(upstream)

        before = snapshot_side_effects(self.repo)
        events = self.ask(question, view=VIEW_A)
        done = self.done(events, visible)
        self.assertEqual(done["tier"], PAGE_ONLY)
        self.assertEqual(snapshot_side_effects(self.repo), before)
        self.assertNotIn(question.encode("utf-8"), self.ledger.read_bytes())

        [card] = [body for kind, body in events if kind == "card"]
        self.assertEqual(card["action"], "set_budget_profile")
        self.assertEqual(card["rows"], [{"label": "Budget profile", "before": "balanced", "after": "eco"}])
        self.assertNotIn("vibebaton-action", done["text"])

        before_refresh = snapshot_side_effects(self.repo)
        refreshed = self.card_request(card["card_id"], "refresh")
        self.assertEqual(refreshed["status"], "pending")
        self.assertNotEqual(refreshed["card_id"], card["card_id"])
        self.assertEqual(refreshed["rows"], card["rows"])
        self.assertEqual(snapshot_side_effects(self.repo), before_refresh)

        before_dismiss = snapshot_side_effects(self.repo)
        self.assertEqual(self.card_request(refreshed["card_id"], "dismiss"), {"status": "dismissed"})
        self.assertEqual(snapshot_side_effects(self.repo), before_dismiss)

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
