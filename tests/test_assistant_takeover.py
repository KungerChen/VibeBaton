"""Takeover brief content, redaction and read-only behaviour."""

from __future__ import annotations

import json
import os
import unittest
from unittest.mock import patch

from tests.lineage_fixtures import LineageFixture
from vibebaton import assistant_takeover, assistant_tools_run, case_export  # noqa: F401 - registers the tool
from vibebaton.assistant_takeover import build_takeover_brief
from vibebaton.assistant_tools import ToolContext, call_tool
from vibebaton.config import parse_config_dict
from vibebaton.evidence import receipt_payload
from vibebaton.schemas import MilestoneSpec, PlanDAG, RunStatus, TaskSpec, TaskStatus

FIELDS = {"run_id", "status", "branch", "head_sha", "current_milestone", "failed_tasks", "failed_gates",
          "open_decisions", "changed_files", "safe_next_steps", "markdown"}
TOKEN = "ghp_" + "a1B2" * 9


class TakeoverBriefTests(unittest.TestCase):
    def setUp(self) -> None:
        self.fixture = self.enterContext(LineageFixture())
        self.repo, self.store = self.fixture.repo, self.fixture.open_db()
        self.run_id = self.store.create_run(self.repo, self.repo / "README.md")
        task = TaskSpec("T1", "Add the key", verify_cmd="pytest -q", allowed_paths=["src/a.py"])
        self.store.register_plan(self.run_id, PlanDAG("v1", "S", [MilestoneSpec("M1", "API", tasks=[task])]))
        self.store.set_run_lineage(self.run_id, parent_run_id=None, base_ref="main", start_sha=self.fixture.initial_sha)
        self.fixture.git("checkout", "-b", f"baton/runs/{self.run_id}")
        self.fixture.add_commit(".env", "KEY=1\n", "Private file")
        self.head = self.fixture.add_commit("src/a.py", "KEY = 1\n", "Add the key")
        self.fixture.git("checkout", "main")

    def snapshot(self) -> tuple:
        return (len(self.store.get_events_after(0)), self.store.get_run(self.run_id),
                self.fixture.git("status", "--porcelain"), self.fixture.git("for-each-ref"))

    def brief(self, status: RunStatus, locale: str = "en") -> dict:
        """Build a brief and prove that it changed neither the database nor the repository."""
        with self.store._connect() as conn:
            conn.execute("UPDATE runs SET status = ? WHERE id = ?", (status.value, self.run_id))
        before = self.snapshot()
        brief = build_takeover_brief(self.store, self.repo, self.run_id, locale)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual((set(brief), brief["status"]), (FIELDS, status.value))
        return brief

    def log_gate(self, command: str, exit_code: int, output: str = "") -> None:
        self.store.log_event(self.run_id, "gate_receipt", task_id="T1", milestone_id="M1", payload=receipt_payload(
            "task", "T1", {"command": command, "exit_code": exit_code, "stdout": "", "stderr": output, "duration_sec": 1}))

    def test_running_and_paused_runs_list_the_branch_and_allowed_files(self) -> None:
        running, paused = self.brief(RunStatus.RUNNING), self.brief(RunStatus.PAUSED, "zh")
        self.assertEqual((running["branch"], running["head_sha"]), (f"baton/runs/{self.run_id}", self.head))
        self.assertEqual(running["current_milestone"]["milestone_id"], "M1")
        self.assertEqual(running["changed_files"], {"total": 1, "paths": ["src/a.py"], "truncated": False})
        self.assertIn("# Takeover brief", running["markdown"])
        self.assertIn("# 人工接手交接单", paused["markdown"])

    def test_failed_run_redacts_secrets_and_skips_repaired_gates(self) -> None:
        self.store.update_task(self.run_id, "T1", status=TaskStatus.FAILED, last_error=f"push failed: {TOKEN}")
        for command, code, output in (("ruff", 1, ""), ("ruff", 0, ""), (f"deploy {TOKEN}", 2, f"denied {TOKEN} Basic dXNlcjpwYXNz postgres://u:p@h/db")):
            self.log_gate(command, code, output)
        for locale in ("en", "zh"):
            brief = self.brief(RunStatus.FAILED, locale)
            dumped = json.dumps(brief)
            for secret in (TOKEN, "dXNlcjpwYXNz", "u:p@h"):
                self.assertNotIn(secret, dumped)
            self.assertEqual([gate["command"] for gate in brief["failed_gates"]], ["deploy [REDACTED]"])
            self.assertIn("denied [REDACTED]", brief["failed_gates"][0]["output_tail"])
            self.assertIn("push failed: [REDACTED]", brief["markdown"])

    def test_waiting_run_lists_open_decisions(self) -> None:
        self.store.open_decision(self.run_id, "task_scope_amendment", "M1", "T1", None, reason=f"need path {TOKEN}")
        brief = self.brief(RunStatus.WAITING_HUMAN)
        self.assertEqual([item["reason"] for item in brief["open_decisions"]], ["need path [REDACTED]"])
        self.assertIn("T1: need path [REDACTED]", brief["markdown"])

    def test_git_failure_and_file_limit(self) -> None:
        with patch.object(assistant_takeover, "CHANGED_FILE_LIMIT", 0):
            self.assertIn("Showing 0 of 1 files", self.brief(RunStatus.PAUSED)["markdown"])
        with patch.object(assistant_takeover.subprocess, "run", side_effect=FileNotFoundError):
            brief = build_takeover_brief(self.store, self.repo, self.run_id, "en")
        self.assertEqual((brief["head_sha"], brief["changed_files"]["total"], brief["status"]), ("", 0, "PAUSED"))

    def test_tool_uses_the_view_locale_and_rejects_bad_arguments(self) -> None:
        context = ToolContext(self.store, self.repo, parse_config_dict({}), {"locale": "zh"})
        result = call_tool("get_takeover_brief", context, {"run_id": self.run_id})
        self.assertTrue(result.ok, result.data)
        self.assertIn("人工接手交接单", result.data["markdown"])
        for arguments in ({}, {"run_id": "missing"}, {"run_id": self.run_id, "extra": 1}):
            self.assertFalse(call_tool("get_takeover_brief", context, arguments).ok)
        self.assertEqual(set(build_takeover_brief(self.store, self.repo, "missing", "en")), {"error"})

    def test_build_takeover_brief_compiles_literal_secrets_once(self) -> None:
        literal_secret = "custom-literal-secret-value-987654"
        self.store.open_decision(
            self.run_id,
            "task_scope_amendment",
            "M1",
            "T1",
            None,
            reason=f"decision mentions {literal_secret}",
        )
        self.store.update_task(
            self.run_id,
            "T1",
            status=TaskStatus.FAILED,
            last_error=f"failed with {TOKEN} and {literal_secret}",
        )
        self.log_gate(f"deploy {literal_secret}", 2, f"output {TOKEN} {literal_secret}")
        with (
            patch.dict(os.environ, {"OPENAI_API_KEY": literal_secret}),
            patch.object(
                case_export,
                "_literal_secret_patterns",
                wraps=case_export._literal_secret_patterns,
            ) as literal_spy,
        ):
            brief = self.brief(RunStatus.FAILED, "en")

        self.assertEqual(literal_spy.call_count, 1)
        dumped = json.dumps(brief)
        self.assertNotIn(TOKEN, dumped)
        self.assertNotIn(literal_secret, dumped)
        self.assertEqual(brief["failed_gates"][0]["command"], "deploy [REDACTED]")
        self.assertIn("output [REDACTED] [REDACTED]", brief["failed_gates"][0]["output_tail"])
        self.assertEqual(brief["open_decisions"][0]["reason"], "decision mentions [REDACTED]")
        self.assertIn("failed with [REDACTED] and [REDACTED]", brief["markdown"])
