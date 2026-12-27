"""Tests for extended Studio assistant non-sensitive read-only visibility tools."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from vibebaton import guided_session
from vibebaton.assistant import TurnState
from vibebaton.assistant_boundaries import BOUNDARY_CREDENTIALS
from vibebaton.assistant_tools import REGISTRY, REPO_READ_TOOLS, ToolContext, call_tool
from vibebaton.config import parse_config_dict
from vibebaton.db import StateStore, run_directory
from vibebaton.evidence import receipt_payload
from vibebaton.schemas import MilestoneSpec, PlanDAG, RunStatus, TaskSpec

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
    return proc.stdout.strip()


class ExtendedAssistantViewsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.repo = self.directory / "repo"
        self.repo.mkdir()
        _git(self.repo, "init", "-b", "main")
        _git(self.repo, "config", "user.name", "Tester")
        _git(self.repo, "config", "user.email", "tester@example.invalid")
        (self.repo / ".gitignore").write_text(".baton/\n", encoding="utf-8")
        (self.repo / "00_RFC.md").write_text(
            "# RFC\n\n## Acceptance Criteria\n- [ ] `pytest -q` passes\n",
            encoding="utf-8",
        )
        (self.repo / "src").mkdir()
        (self.repo / "src" / "main.py").write_text("def run():\n    return 1\n", encoding="utf-8")
        (self.repo / "pyproject.toml").write_text("[project]\nname = 'demo'\n", encoding="utf-8")
        (self.repo / "tests").mkdir()
        (self.repo / "tests" / "test_main.py").write_text("def test_ok(): pass\n", encoding="utf-8")
        _git(self.repo, "add", ".gitignore", "00_RFC.md", "src/main.py", "pyproject.toml", "tests/test_main.py")
        _git(self.repo, "commit", "-m", "Initial commit")
        self.start_sha = _git(self.repo, "rev-parse", "HEAD")

        # Create a result branch commit for run_diff tests.
        _git(self.repo, "checkout", "-b", "baton/runs/run-ext-1")
        (self.repo / "src" / "main.py").write_text("def run():\n    return 2\n", encoding="utf-8")
        (self.repo / ".env").write_text("SECRET_TOKEN=leaked-env\n", encoding="utf-8")
        _git(self.repo, "add", "-f", "src/main.py", ".env")
        _git(self.repo, "commit", "-m", "Implement run result")
        self.result_sha = _git(self.repo, "rev-parse", "HEAD")
        _git(self.repo, "checkout", "main")

        self.store = StateStore(self.repo / ".baton" / "state.sqlite", workspace=self.repo)
        self.run_id = "run-ext-1"
        self.store.create_run(
            self.repo,
            self.repo / "00_RFC.md",
            mode="overnight",
            model_overrides={"T1": "codex_sub:gpt-5"},
            run_id=self.run_id,
        )
        with self.store._connect() as conn:
            conn.execute(
                "UPDATE runs SET start_sha = ?, result_sha = ?, status = ? WHERE id = ?",
                (self.start_sha, self.result_sha, RunStatus.READY_FOR_FINAL_GATE.value, self.run_id),
            )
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
                                description="Update run()",
                                allowed_paths=["src/**"],
                                verify_cmd="pytest -q",
                                assigned_model="codex_sub:gpt-5",
                            ),
                        ],
                    ),
                ],
            ),
        )
        self.run_dir = run_directory(self.repo, self.run_id)
        (self.run_dir / "prompts").mkdir(parents=True, exist_ok=True)
        (self.run_dir / "out").mkdir(parents=True, exist_ok=True)
        (self.run_dir / "panel").mkdir(parents=True, exist_ok=True)

        self.secret = "sk-ext-secret-987654321"
        self.cred_path = self.directory / "credentials.yaml"
        self.config = parse_config_dict({
            "providers": {
                "openai_http": {
                    "type": "http",
                    "base_url": "https://api.openai.com/v1",
                    "api_key_env": "OPENAI_API_KEY",
                    "headers": {"Authorization": f"Bearer {self.secret}"},
                    "env": {"MY_SECRET": self.secret},
                },
            },
            "roles": {
                "critical_executor": {"provider": "openai_http", "model": "gpt-5"},
            },
        })
        self.turn = TurnState(workspace_path=self.repo, workspace_generation=1)
        self.context = ToolContext(
            store=self.store,
            repo_root=self.repo,
            config=self.config,
            view={"locale": "zh"},
            turn=self.turn,
            credentials_path=self.cred_path,
        )

    def test_all_new_tools_registered_and_read_guard_configured(self) -> None:
        expected_repo_guarded = {
            "get_run_events",
            "get_run_artifact",
            "get_run_diff",
            "get_run_facts",
            "get_inbox_and_briefing",
            "get_guided_blueprint",
            "get_git_diff",
            "get_takeover_brief",
            "get_project_conventions",
        }
        for name in (*expected_repo_guarded, "get_studio_config"):
            with self.subTest(name=name):
                self.assertIn(name, REGISTRY)
                tool = REGISTRY[name]
                self.assertEqual(tool.parameters["type"], "object")
                self.assertIs(tool.parameters["additionalProperties"], False)
        self.assertTrue(expected_repo_guarded <= REPO_READ_TOOLS)
        self.assertNotIn("get_studio_config", REPO_READ_TOOLS)
        for name, arguments in (("get_takeover_brief", {"run_id": self.run_id}), ("get_project_conventions", {})):
            with self.subTest(called=name):
                self.turn.after_repo_read = False
                self.assertTrue(call_tool(name, self.context, arguments).ok)
                self.assertTrue(self.turn.after_repo_read)

    def test_get_run_events_pages_and_filters_beyond_twenty_events(self) -> None:
        for i in range(25):
            self.store.log_event(
                self.run_id,
                "telemetry",
                message=f"tick {i}",
                task_id="T1" if i % 2 == 0 else None,
                milestone_id="M1",
                payload={"seq": i},
            )
        page1 = call_tool("get_run_events", self.context, {"run_id": self.run_id, "limit": 10})
        self.assertTrue(page1.ok)
        self.assertTrue(page1.data["has_more"])
        self.assertEqual(len(page1.data["events"]), 10)
        self.assertIsNotNone(page1.data["next_after_id"])
        self.assertTrue(self.turn.after_repo_read)

        filtered = call_tool("get_run_events", self.context, {
            "run_id": self.run_id,
            "kind": "telemetry",
            "task_id": "T1",
            "after_id": page1.data["next_after_id"],
            "limit": 20,
        })
        self.assertTrue(filtered.ok)
        self.assertTrue(all(ev["kind"] == "telemetry" and ev["task_id"] == "T1" for ev in filtered.data["events"]))

    def test_get_run_artifact_covers_all_kinds_and_redacts_secrets(self) -> None:
        self.store.log_event(
            self.run_id,
            "role_invoked",
            actor="critical_executor:gpt-5",
            task_id="T1",
            milestone_id="M1",
            payload={"artifact_key": "T1_exec_1"},
        )
        (self.run_dir / "prompts" / "T1_exec_1.md").write_text(
            f"Prompt text {self.secret}\n",
            encoding="utf-8",
        )
        (self.run_dir / "out" / "T1_exec_1.json").write_text(
            json.dumps({"status": "ok", "note": self.secret}),
            encoding="utf-8",
        )
        self.store.log_event(
            self.run_id,
            "gate_receipt",
            task_id="T1",
            milestone_id="M1",
            payload=receipt_payload("task", "T1", {
                "command": "pytest -q",
                "exit_code": 0,
                "stdout": "1 passed",
                "stderr": "",
                "duration_sec": 0.4,
            }),
        )
        self.store.log_event(
            self.run_id,
            "panel_synthesized",
            actor="panel",
            payload={"summary": "panel done"},
        )
        (self.run_dir / "panel" / "trace.json").write_text(
            json.dumps({"members": [], "master_spec": None}),
            encoding="utf-8",
        )

        with mock.patch.dict(os.environ, {"OPENAI_API_KEY": self.secret}):
            art = call_tool("get_run_artifact", self.context, {
                "run_id": self.run_id,
                "kind": "artifact",
                "artifact_key": "T1_exec_1",
            })
        self.assertTrue(art.ok)
        self.assertNotIn(self.secret, art.data["prompt"]["text"])
        self.assertNotIn(self.secret, art.data["output"]["text"])
        self.assertGreater(art.redacted, 0)

        for kind in ("rfc", "panel_trace", "report", "evidence", "handoffs", "relay_timeline", "node_models"):
            with self.subTest(kind=kind):
                res = call_tool("get_run_artifact", self.context, {"run_id": self.run_id, "kind": kind})
                self.assertTrue(res.ok, res.data)
                self.assertEqual(res.data["kind"], kind)
                if kind == "node_models":
                    self.assertEqual(res.data["model_overrides"], {"T1": "codex_sub:gpt-5"})
                    self.assertEqual(res.data["tasks"][0]["assigned_model"], "codex_sub:gpt-5")
                elif kind == "report":
                    self.assertIn("run-ext-1", res.data["battle_report_markdown"])
                elif kind == "rfc":
                    self.assertIn("pytest -q", res.data["rfc"]["text"])

    def test_get_run_diff_excludes_secret_files_and_reports_approval(self) -> None:
        self.store.log_event(
            self.run_id,
            "final_gate_started",
            payload={"approval_id": "app-1", "result_sha": self.result_sha},
        )
        self.store.log_event(
            self.run_id,
            "final_gate_failed",
            payload={"approval_id": "app-1", "code": "GATE_FAILED", "error": "lint failed", "details": {}},
        )

        diff = call_tool("get_run_diff", self.context, {"run_id": self.run_id})
        self.assertTrue(diff.ok)
        self.assertTrue(diff.data["available"])
        paths = [f["path"] for f in diff.data["files"]]
        self.assertIn("src/main.py", paths)
        self.assertNotIn(".env", paths)
        self.assertEqual(diff.data["approval"]["state"], "failed")

        denied = call_tool("get_run_diff", self.context, {"run_id": self.run_id, "file": ".env"})
        self.assertFalse(denied.ok)
        self.assertEqual(denied.code, BOUNDARY_CREDENTIALS)

    def test_get_inbox_and_briefing_returns_attention_and_deferrals(self) -> None:
        self.store.log_event(
            self.run_id,
            "ready_for_final_gate",
            message="Ready for L0 review",
            payload={"result_sha": self.result_sha},
        )
        self.store.log_event(
            self.run_id,
            "scope_deferred",
            task_id="T1",
            milestone_id="M1",
            payload={
                "deferral_id": "def-1",
                "source_task_id": "T1",
                "milestone_id": "M1",
                "items": [{"path": "src/extra.py", "reason": "follow-up"}],
            },
        )
        res = call_tool("get_inbox_and_briefing", self.context, {"run_id": self.run_id})
        self.assertTrue(res.ok)
        self.assertIn("inbox", res.data)
        self.assertIn("briefing", res.data)
        self.assertEqual(len(res.data["scope_deferrals"]), 1)
        self.assertEqual(res.data["scope_deferrals"][0]["deferral_id"], "def-1")

    def test_get_guided_blueprint_reads_saved_session_and_hints(self) -> None:
        session = guided_session.default_session()
        session["rfc_markdown"] = "# My Goal\n"
        guided_session.save_session(self.repo, session)

        res = call_tool("get_guided_blueprint", self.context, {})
        self.assertTrue(res.ok)
        self.assertEqual(res.data["session"]["rfc_markdown"], "# My Goal\n")
        self.assertIsInstance(res.data["check_hints"], list)
        self.assertTrue(self.turn.after_repo_read)

    def test_get_studio_config_exposes_non_secret_settings_without_blocking_proposals(self) -> None:
        with mock.patch.dict(os.environ, {"OPENAI_API_KEY": self.secret}):
            res = call_tool("get_studio_config", self.context, {"section": "all"})
        self.assertTrue(res.ok)
        self.assertFalse(self.turn.after_repo_read)
        serialized = json.dumps(res.data)
        self.assertNotIn(self.secret, serialized)
        self.assertIn("roles", res.data)
        self.assertIn("models", res.data)
        self.assertIn("cli_registry", res.data)
        self.assertIn("pricing", res.data)
        self.assertIn("scene_mode", res.data)
        self.assertIn("settings", res.data)
        provider_info = res.data["roles"]["providers"]["openai_http"]
        self.assertNotIn("headers", provider_info)
        self.assertNotIn("env", provider_info)

    def test_get_git_diff_reads_working_tree_and_commit_with_boundary_filter(self) -> None:
        (self.repo / "src" / "main.py").write_text("def run():\n    return 99\n", encoding="utf-8")
        wt = call_tool("get_git_diff", self.context, {})
        self.assertTrue(wt.ok)
        self.assertTrue(wt.data["available"])
        self.assertIn("src/main.py", wt.data["files"])
        self.assertIn("+    return 99", wt.data["diff"])
        self.assertTrue(self.turn.after_repo_read)

        commit_diff = call_tool("get_git_diff", self.context, {"commit": self.result_sha})
        self.assertTrue(commit_diff.ok)
        self.assertIn("src/main.py", commit_diff.data["files"])
        self.assertNotIn(".env", commit_diff.data["files"])
        self.assertNotIn("SECRET_TOKEN=leaked-env", commit_diff.data["diff"])

        denied = call_tool("get_git_diff", self.context, {"path": ".env"})
        self.assertFalse(denied.ok)
        self.assertEqual(denied.code, BOUNDARY_CREDENTIALS)

    def test_get_git_diff_uses_no_patch_when_commit_only_touches_excluded_files(self) -> None:
        _git(self.repo, "checkout", "-b", "secret-only")
        (self.repo / ".ENV").write_text("SECRET=1\n", encoding="utf-8")
        (self.repo / "keys").mkdir(exist_ok=True)
        (self.repo / "keys" / "id_rsa").write_text("private-key\n", encoding="utf-8")
        (self.repo / "secret.KEY").write_text("key-material\n", encoding="utf-8")
        (self.repo / ".baton").mkdir(exist_ok=True)
        (self.repo / ".baton" / "internal.log").write_text("internal\n", encoding="utf-8")
        _git(self.repo, "add", "-f", ".ENV", "keys/id_rsa", "secret.KEY", ".baton/internal.log")
        _git(self.repo, "commit", "-m", "Excluded files only")
        secret_sha = _git(self.repo, "rev-parse", "HEAD")
        _git(self.repo, "checkout", "main")

        res = call_tool("get_git_diff", self.context, {"commit": secret_sha})
        self.assertTrue(res.ok)
        self.assertEqual(res.data["files"], [])
        self.assertIn("Excluded files only", res.data["diff"])
        for leaked in (".ENV", "id_rsa", "secret.KEY", ".baton", "internal.log"):
            with self.subTest(leaked=leaked):
                self.assertNotIn(leaked, res.data["diff"])


if __name__ == "__main__":
    unittest.main()
