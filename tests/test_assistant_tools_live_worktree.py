"""Tests for Studio assistant live-output and task-worktree inspection tools."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from vibebaton.assistant import TurnState
from vibebaton.assistant_boundaries import (
    BOUNDARY_CREDENTIALS,
    BOUNDARY_ENGINE_STATE,
    BOUNDARY_OUTSIDE_WORKSPACE,
)
from vibebaton.assistant_tools import REGISTRY, REPO_READ_TOOLS, ToolContext, call_tool
from vibebaton.config import parse_config_dict
from vibebaton.db import StateStore, run_directory
from vibebaton.schemas import MilestoneSpec, PlanDAG, RunStatus, TaskSpec, TaskStatus

_GIT = ("git", "--no-optional-locks")


def _git(cwd: Path, *args: str) -> str:
    proc = subprocess.run(
        [*_GIT, *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    return proc.stdout


class LiveAndWorktreeToolsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.repo = self.directory / "repo"
        self.repo.mkdir()
        _git(self.repo, "init", "-b", "main")
        _git(self.repo, "config", "user.name", "Tester")
        _git(self.repo, "config", "user.email", "tester@example.invalid")
        (self.repo / ".gitignore").write_text(".baton/\n", encoding="utf-8")
        (self.repo / "src").mkdir()
        (self.repo / "src" / "app.py").write_text("def greet():\n    return 'hi'\n", encoding="utf-8")
        (self.repo / "00_RFC.md").write_text("# RFC\n", encoding="utf-8")
        _git(self.repo, "add", ".gitignore", "src/app.py", "00_RFC.md")
        _git(self.repo, "commit", "-m", "Initial commit")

        self.store = StateStore(self.repo / ".baton" / "state.sqlite", workspace=self.repo)
        self.run_id = "run-live-1"
        self.store.create_run(
            self.repo,
            self.repo / "00_RFC.md",
            mode="overnight",
            run_id=self.run_id,
        )
        self.store.update_run_status(self.run_id, RunStatus.RUNNING, "Implement greeting")
        self.ms_branch = f"milestone/{self.run_id[-6:]}-m1"
        _git(self.repo, "branch", self.ms_branch, "HEAD")
        self.store.register_plan(
            self.run_id,
            PlanDAG(
                rfc_version="v1.0",
                complexity_tier="S",
                milestones=[
                    MilestoneSpec(
                        id="M1",
                        title="Milestone 1",
                        tasks=[
                            TaskSpec(
                                id="T1",
                                title="Task 1",
                                description="Update greet",
                                allowed_paths=["src/**"],
                                verify_cmd="pytest",
                            ),
                            TaskSpec(
                                id="T2",
                                title="Task 2",
                                description="Follow-up task",
                                allowed_paths=["src/**"],
                                verify_cmd="pytest",
                            ),
                        ],
                    ),
                ],
            ),
        )

        self.worktree_dir = self.repo / ".baton" / "worktrees" / "task-T1"
        self.task_branch = f"baton/{self.run_id}/task-T1"
        _git(
            self.repo,
            "worktree",
            "add",
            "-b",
            self.task_branch,
            str(self.worktree_dir),
            self.ms_branch,
        )
        self.store.update_task(
            self.run_id,
            "T1",
            status=TaskStatus.RUNNING,
            current_role="executor",
            worktree_path=str(self.worktree_dir),
            branch_name=self.task_branch,
        )
        self.run_dir = run_directory(self.repo, self.run_id)
        self.live_dir = self.run_dir / "live"
        self.live_dir.mkdir(parents=True, exist_ok=True)
        self.secret = "sk-live-supersecret-token-123456"
        self.turn = TurnState(workspace_path=self.repo, workspace_generation=1)
        self.context = ToolContext(
            store=self.store,
            repo_root=self.repo,
            config=parse_config_dict({}),
            view={},
            turn=self.turn,
        )

    def tearDown(self) -> None:
        if self.worktree_dir.exists():
            subprocess.run(
                [*_GIT, "worktree", "remove", "--force", str(self.worktree_dir)],
                cwd=self.repo,
                check=False,
                capture_output=True,
            )

    def test_new_tools_are_registered_and_guarded(self) -> None:
        for name in ("get_live_output", "get_task_diff", "read_task_file"):
            with self.subTest(name=name):
                self.assertIn(name, REGISTRY)
                self.assertIn(name, REPO_READ_TOOLS)
                tool = REGISTRY[name]
                self.assertEqual(tool.parameters["type"], "object")
                self.assertIs(tool.parameters["additionalProperties"], False)

    def test_get_live_output_streams_codex_claude_agy_and_redacts_secrets(self) -> None:
        self.store.log_event(
            self.run_id,
            "role_invoked",
            actor="executor:gpt-5",
            task_id="T1",
            milestone_id="M1",
            payload={"artifact_key": "T1_exec_1"},
        )
        self.store.log_event(
            self.run_id,
            "role_completed",
            actor="executor:gpt-5",
            task_id="T1",
            milestone_id="M1",
            payload={"status": "ok", "duration_sec": 3.0},
        )
        self.store.log_event(
            self.run_id,
            "role_invoked",
            actor="executor:claude-sonnet",
            task_id="T2",
            milestone_id="M1",
            payload={"artifact_key": "T2_exec_1"},
        )
        call1, call2 = [
            e["id"] for e in self.store.get_events(self.run_id, limit=-1)
            if e["kind"] == "role_invoked"
        ]

        (self.live_dir / "T1_exec_1.log").write_text(
            "\n".join([
                json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": "Codex finished edit"}}),
                json.dumps({"type": "item.completed", "item": {"type": "file_change", "changes": [{"path": "src/app.py"}]}}),
            ]) + "\n",
            encoding="utf-8",
        )
        (self.live_dir / "T2_exec_1.log").write_text(
            "\n".join([
                json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": f"Working with {self.secret}"}]}}),
                json.dumps({"event": "step_update", "step_update": {"step_type": "tool", "state": "ACTIVE", "tool_name": "edit_file", "tool_info": {"parameters": {"path": "src/app.py"}}}}),
            ]) + "\n",
            encoding="utf-8",
        )

        with mock.patch.dict(os.environ, {"OPENAI_API_KEY": self.secret}):
            # Default selection picks active call (T2).
            latest = call_tool("get_live_output", self.context, {"run_id": self.run_id})
            self.assertTrue(latest.ok)
            self.assertTrue(latest.data["running"])
            self.assertTrue(latest.data["available"])
            self.assertEqual(latest.data["call"]["id"], call2)
            self.assertNotIn(self.secret, latest.data["text"])
            self.assertIn("edit_file", latest.data["text"])
            self.assertGreater(latest.redacted, 0)
            self.assertTrue(self.turn.after_repo_read)

            # target_id picks the latest call for T1.
            by_target = call_tool("get_live_output", self.context, {"run_id": self.run_id, "target_id": "T1"})
            self.assertTrue(by_target.ok)
            self.assertFalse(by_target.data["running"])
            self.assertEqual(by_target.data["call"]["id"], call1)
            self.assertIn("Codex finished edit", by_target.data["text"])
            self.assertIn("> edit src/app.py", by_target.data["text"])

            # call_id selects explicitly.
            by_call = call_tool("get_live_output", self.context, {"run_id": self.run_id, "call_id": call1})
            self.assertTrue(by_call.ok)
            self.assertEqual(by_call.data["call"]["id"], call1)

            # Passing both target_id and call_id is rejected.
            both = call_tool("get_live_output", self.context, {"run_id": self.run_id, "target_id": "T1", "call_id": call1})
            self.assertFalse(both.ok)

    def test_get_live_output_paginates_across_32kb_pages(self) -> None:
        self.store.log_event(
            self.run_id,
            "role_invoked",
            actor="executor:codex",
            task_id="T1",
            milestone_id="M1",
            payload={"artifact_key": "T1_exec_1"},
        )
        line = json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": "x" * 180}})
        # > 40 KB raw JSONL so pagination triggers across 32 KB window.
        (self.live_dir / "T1_exec_1.log").write_text((line + "\n") * 220, encoding="utf-8")

        first = call_tool("get_live_output", self.context, {"run_id": self.run_id, "target_id": "T1"})
        self.assertTrue(first.ok)
        self.assertTrue(first.data["available"])
        self.assertFalse(first.data["eof"])
        self.assertIsNotNone(first.data["next_offset"])

        second = call_tool("get_live_output", self.context, {
            "run_id": self.run_id,
            "target_id": "T1",
            "offset": first.data["next_offset"],
        })
        self.assertTrue(second.ok)
        self.assertTrue(second.data["eof"])
        self.assertIsNone(second.data["next_offset"])
        self.assertIn("x" * 180, first.data["text"] + second.data["text"])

    def test_get_live_output_rejects_symlink_escape(self) -> None:
        self.store.log_event(
            self.run_id,
            "role_invoked",
            actor="executor:codex",
            task_id="T1",
            milestone_id="M1",
            payload={"artifact_key": "T1_exec_1"},
        )
        link = self.live_dir / "T1_exec_1.log"
        link.write_text("dummy\n", encoding="utf-8")
        with mock.patch(
            "vibebaton.assistant_tools_run._is_link_or_reparse",
            side_effect=lambda p: Path(p) == link,
        ):
            result = call_tool("get_live_output", self.context, {"run_id": self.run_id, "target_id": "T1"})
        self.assertFalse(result.ok)
        self.assertIn("redirected", result.data["reason"])

    def test_get_task_diff_shows_committed_and_uncommitted_changes_and_filters_secrets(self) -> None:
        # Commit one change on the task branch, then leave another uncommitted edit + untracked file.
        (self.worktree_dir / "src" / "app.py").write_text("def greet(name='world'):\n    return f'hi {name}'\n", encoding="utf-8")
        _git(self.worktree_dir, "add", "src/app.py")
        _git(self.worktree_dir, "-c", "user.name=Tester", "-c", "user.email=tester@example.invalid", "commit", "-m", "wip")

        (self.worktree_dir / "src" / "app.py").write_text(
            f"def greet(name='world'):\n    token = '{self.secret}'\n    return f'hello {{name}}'\n",
            encoding="utf-8",
        )
        (self.worktree_dir / "src" / "new_helper.py").write_text("def helper():\n    return 42\n", encoding="utf-8")
        # Excluded files must never appear in status_entries, untracked_files, or diff.
        (self.worktree_dir / ".env").write_text("API_KEY=plain_secret\n", encoding="utf-8")
        (self.worktree_dir / "credentials.json").write_text("{}\n", encoding="utf-8")

        with mock.patch.dict(os.environ, {"OPENAI_API_KEY": self.secret}):
            result = call_tool("get_task_diff", self.context, {"run_id": self.run_id, "task_id": "T1"})

        self.assertTrue(result.ok)
        self.assertTrue(result.data["available"])
        self.assertTrue(result.data["worktree_active"])
        self.assertEqual(result.data["source"], "worktree")
        self.assertIn("src/new_helper.py", result.data["untracked_files"])
        self.assertNotIn(".env", result.data["untracked_files"])
        self.assertNotIn("credentials.json", result.data["untracked_files"])
        paths_in_status = [entry["path"] for entry in result.data["status_entries"]]
        self.assertNotIn(".env", paths_in_status)
        self.assertNotIn("credentials.json", paths_in_status)
        self.assertIn("+    return f'hello {name}'", result.data["diff"])
        self.assertNotIn(self.secret, result.data["diff"])
        self.assertNotIn("API_KEY=plain_secret", result.data["diff"])
        self.assertTrue(self.turn.after_repo_read)

        # Filtering by excluded path is rejected with boundary code.
        denied = call_tool("get_task_diff", self.context, {"run_id": self.run_id, "task_id": "T1", "path": ".env"})
        self.assertFalse(denied.ok)
        self.assertEqual(denied.code, BOUNDARY_CREDENTIALS)

    def test_get_task_diff_paginates_and_falls_back_to_branch_after_cleanup(self) -> None:
        many_lines = "".join(f"line_{i} = {i}\n" for i in range(1, 300))
        (self.worktree_dir / "src" / "app.py").write_text(many_lines, encoding="utf-8")
        _git(self.worktree_dir, "add", "src/app.py")
        _git(self.worktree_dir, "-c", "user.name=Tester", "-c", "user.email=tester@example.invalid", "commit", "-m", "large change")

        page1 = call_tool("get_task_diff", self.context, {"run_id": self.run_id, "task_id": "T1"})
        self.assertTrue(page1.ok)
        self.assertEqual(page1.data["next_page"], 2)
        page2 = call_tool("get_task_diff", self.context, {"run_id": self.run_id, "task_id": "T1", "page": 2})
        self.assertTrue(page2.ok)
        self.assertIn("+line_290 = 290", page1.data["diff"] + "\n" + page2.data["diff"])

        # Remove worktree directory, keeping the task branch.
        _git(self.repo, "worktree", "remove", "--force", str(self.worktree_dir))
        branch_diff = call_tool("get_task_diff", self.context, {"run_id": self.run_id, "task_id": "T1"})
        self.assertTrue(branch_diff.ok)
        self.assertTrue(branch_diff.data["available"])
        self.assertFalse(branch_diff.data["worktree_active"])
        self.assertEqual(branch_diff.data["source"], "branch")
        self.assertIn("+line_1 = 1", branch_diff.data["diff"])

        # Delete the branch too -> clean unavailable response.
        _git(self.repo, "branch", "-D", self.task_branch)
        gone = call_tool("get_task_diff", self.context, {"run_id": self.run_id, "task_id": "T1"})
        self.assertTrue(gone.ok)
        self.assertFalse(gone.data["available"])
        self.assertIsNone(gone.data["source"])

    def test_get_task_diff_rejects_escaped_worktree_path(self) -> None:
        outside = self.directory / "outside-wt"
        outside.mkdir()
        self.store.update_task(self.run_id, "T1", worktree_path=str(outside))

        result = call_tool("get_task_diff", self.context, {"run_id": self.run_id, "task_id": "T1"})
        self.assertFalse(result.ok)
        self.assertIn("redirected", result.data["reason"])

    def test_validated_task_worktree_rejects_redirected_baton_dir(self) -> None:
        baton_dir = (self.repo / ".baton").resolve()
        with mock.patch(
            "vibebaton.assistant_tools_run._is_link_or_reparse",
            side_effect=lambda p: Path(p) == baton_dir,
        ):
            result = call_tool("get_task_diff", self.context, {"run_id": self.run_id, "task_id": "T1"})
        self.assertFalse(result.ok)
        self.assertIn("redirected", result.data["reason"])

        outside = self.directory / "escaped-worktrees"
        outside.mkdir()
        real_resolve = Path.resolve

        def redirected_resolve(path_self: Path, *args: object, **kwargs: object) -> Path:
            if path_self == baton_dir / "worktrees":
                return outside
            return real_resolve(path_self, *args, **kwargs)

        with mock.patch.object(Path, "resolve", autospec=True, side_effect=redirected_resolve):
            result = call_tool("get_task_diff", self.context, {"run_id": self.run_id, "task_id": "T1"})
        self.assertFalse(result.ok)
        self.assertIn("redirected", result.data["reason"])

    def test_read_task_file_reads_lines_and_enforces_boundaries(self) -> None:
        (self.worktree_dir / "src" / "new_file.py").write_text(
            "".join(f"row {n}\n" for n in range(1, 25)) + f"secret = '{self.secret}'\n",
            encoding="utf-8",
        )
        (self.worktree_dir / ".env").write_text("SECRET=1\n", encoding="utf-8")
        (self.worktree_dir / "bin.dat").write_bytes(b"\x00\x01\x02")

        with mock.patch.dict(os.environ, {"OPENAI_API_KEY": self.secret}):
            page = call_tool("read_task_file", self.context, {
                "run_id": self.run_id,
                "task_id": "T1",
                "path": "src/new_file.py",
                "start_line": 10,
                "line_count": 20,
            })
        self.assertTrue(page.ok)
        self.assertEqual(page.data["run_id"], self.run_id)
        self.assertEqual(page.data["task_id"], "T1")
        self.assertEqual(page.data["start_line"], 10)
        self.assertIn("row 10", page.data["content"])
        self.assertNotIn(self.secret, page.data["content"])
        self.assertTrue(self.turn.after_repo_read)

        for bad_path, expected_code in (
            (".env", BOUNDARY_CREDENTIALS),
            (".baton/state.sqlite", BOUNDARY_ENGINE_STATE),
            ("../outside.txt", BOUNDARY_OUTSIDE_WORKSPACE),
            (".git/HEAD", None),
            ("bin.dat", None),
        ):
            with self.subTest(bad_path=bad_path):
                res = call_tool("read_task_file", self.context, {
                    "run_id": self.run_id,
                    "task_id": "T1",
                    "path": bad_path,
                })
                self.assertFalse(res.ok)
                self.assertEqual(res.code, expected_code)

        # Inactive worktree rejects cleanly.
        shutil.rmtree(self.worktree_dir)
        inactive = call_tool("read_task_file", self.context, {
            "run_id": self.run_id,
            "task_id": "T1",
            "path": "src/new_file.py",
        })
        self.assertFalse(inactive.ok)
        self.assertIn("not currently active", inactive.data["reason"])


if __name__ == "__main__":
    unittest.main()
