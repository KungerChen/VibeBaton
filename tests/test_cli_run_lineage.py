"""The CLI and MCP launch contract against real repositories and SQLite."""

from __future__ import annotations

import asyncio
import io
import json
import os
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from tests import repair_fixtures as fx
from vibebaton import cli, git_ops, mcp_server, web_server, workflow_recommend
from vibebaton.cli_runner import CLIResult
from vibebaton.config import HotReloadConfig
from vibebaton.db import StateStore
from vibebaton.engine import OrchestrationEngine
from vibebaton.schemas import RunStatus


class LaunchLineageTests(unittest.TestCase):
    def setUp(self) -> None:
        isolated_env = {key: value for key, value in os.environ.items() if not key.upper().startswith("GIT_")}
        self.enterContext(patch.dict(os.environ, {
            **isolated_env,
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
            "VIBEBATON_DISABLE_PRICING_SYNC": "1",
        }, clear=True))
        self.repo = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.rfc = self.repo / "00_RFC.md"
        self.rfc.write_text("# RFC\n\nWrite work.txt.\n", encoding="utf-8")
        self.config = self.repo / "baton.toml"
        self.write_config()
        self.db_path = self.repo / ".baton" / "state.sqlite"
        self.cli_spawn = self.enterContext(patch.object(cli, "_spawn_detached_daemon", return_value=4242))
        self.mcp_spawn = self.enterContext(patch.object(mcp_server, "_spawn_detached_daemon", return_value=4243))
        self.mcp = mcp_server.VibeBatonMCPServer(default_repo=self.repo)

    def write_config(self, base_branch: str = "main") -> None:
        self.config.write_text(
            f'[daemon]\nbase_branch = "{base_branch}"\ndev_branch = "dev"\nprevent_sleep_windows = false\n'
            '[notifications]\nenabled = false\n[pricing]\nauto_sync = false\n'
            '[policies]\nrequire_human_approval_at = ["final_merge"]\nauto_resolve_merge_conflicts = false\n'
            '[providers.fake]\ncommand = ["python", "-c", "pass"]\n'
            '[roles.critical_executor]\nprovider = "fake"\nmodel = "fake-model"\n'
            '[roles.milestone_reviewer]\nprovider = "fake"\nmodel = "fake-model"\n',
            encoding="utf-8",
        )

    def git(self, *args: str) -> str:
        result = subprocess.run(
            ["git", *args], cwd=self.repo, check=False, capture_output=True, text=True, encoding="utf-8",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.strip()

    def init_git(self) -> None:
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.name", "Lineage Test")
        self.git("config", "user.email", "lineage-test@example.invalid")

    def advance_main_after_dev_diverges(self) -> tuple[str, str]:
        self.init_git()
        self.git("commit", "-qm", "Common ancestor", "--allow-empty")
        self.git("switch", "-qc", "dev")
        self.git("commit", "-qm", "Dev-only commit", "--allow-empty")
        dev_sha = self.git("rev-parse", "dev")
        self.git("switch", "-q", "main")
        self.git("commit", "-qm", "Advance main", "--allow-empty")
        return self.git("rev-parse", "main"), dev_sha

    def write_plan(self) -> Path:
        plan = self.repo / "01_PLAN.dag.json"
        plan.write_text(json.dumps({
            "rfc_version": "v1", "complexity_tier": "S", "summary": "Write work.txt",
            "milestones": [{
                "id": "M1", "title": "Work", "reviewer_role": "milestone_reviewer",
                "gate_commands": ["git ls-files --error-unmatch work.txt"],
                "tasks": [{
                    "id": "T1", "title": "Write work.txt", "tier": "critical",
                    "assignee_role": "critical_executor", "reviewer_role": None, "allowed_paths": ["work.txt"],
                }],
            }],
        }), encoding="utf-8")
        return plan

    def cli_run(self, *options: str, rfc: str = "00_RFC.md") -> tuple[int, str]:
        args = cli.build_parser().parse_args([
            "run", "--repo", str(self.repo), "--rfc", rfc, "--detach", *options,
        ])
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as stderr:
            code = cli.cmd_run(args)
        return code, stderr.getvalue()

    def mcp_start(self, **options: object) -> tuple[bool, str]:
        response = self.mcp.handle_request({
            "jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {"name": "baton_start", "arguments": {"rfc_path": self.rfc.name, **options}},
        })
        self.assertIsNotNone(response)
        result = response["result"]
        return result["isError"], result["content"][0]["text"]

    def assert_lineage_run(self, run_id: str, main_sha: str, dev_sha: str, plan: Path) -> None:
        store = StateStore(self.db_path)
        run = store.get_run(run_id)
        self.assertEqual(run["start_sha"], main_sha)
        self.assertEqual(run["base_ref"], "main")
        self.assertEqual(self.git("rev-parse", f"refs/heads/baton/runs/{run_id}"), main_sha)
        self.assertEqual(self.git("rev-parse", "refs/heads/dev"), dev_sha)
        self.assertEqual(self.git("rev-parse", "refs/heads/main"), main_sha)
        self.assertEqual(self.git("branch", "--show-current"), "dev")
        self.assertEqual(Path(run["rfc_snapshot_path"]).read_bytes(), self.rfc.read_bytes())
        self.assertEqual(run["plan_path"], str(plan))
        self.assertEqual(run["mode"], "interactive")
        self.assertEqual(json.loads(run["model_overrides_json"]), {"critical_executor": "fake:other-model"})
        policy = store.effective_approval_policy(run_id)
        self.assertEqual((policy.preset, policy.source), ("final_gate_only", "explicit"))

    def assert_launch_rejected(self, *hints: str) -> None:
        code, stderr = self.cli_run()
        is_error, message = self.mcp_start()
        self.assertEqual(code, 1, stderr)
        self.assertTrue(is_error, message)
        for hint in hints:
            self.assertIn(hint, stderr)
            self.assertIn(hint, message)
        self.cli_spawn.assert_not_called()
        self.mcp_spawn.assert_not_called()
        self.assertEqual(self.git("branch", "--list", "baton/runs/*"), "")

    def test_cli_launch_uses_advanced_main_from_dev_checkout(self) -> None:
        main_sha, dev_sha = self.advance_main_after_dev_diverges()
        self.git("switch", "-q", "dev")
        plan = self.write_plan()
        code, stderr = self.cli_run(
            "--plan", plan.name, "--mode", "interactive", "--override", "critical_executor=fake:other-model",
            "--approval-preset", "final_gate_only",
        )
        self.assertEqual(code, 0, stderr)
        (run,) = StateStore(self.db_path).list_runs()
        self.cli_spawn.assert_called_once_with(self.repo, self.config, run["id"])
        self.assert_lineage_run(run["id"], main_sha, dev_sha, plan)

    def test_mcp_launch_uses_advanced_main_and_keeps_response_shape(self) -> None:
        main_sha, dev_sha = self.advance_main_after_dev_diverges()
        self.git("switch", "-q", "dev")
        plan = self.write_plan()
        is_error, message = self.mcp_start(
            plan_path=plan.name, mode="interactive", model_overrides={"critical_executor": "fake:other-model"},
            approval_preset="final_gate_only",
        )
        self.assertFalse(is_error, message)
        payload = json.loads(message)
        self.assertEqual(set(payload), {"run_id", "daemon_pid", "status", "message"})
        self.assertEqual((payload["daemon_pid"], payload["status"]), (4243, "STARTED"))
        self.mcp_spawn.assert_called_once_with(self.repo, self.config, payload["run_id"])
        self.assert_lineage_run(payload["run_id"], main_sha, dev_sha, plan)

    def test_missing_base_branch_gives_config_hint(self) -> None:
        main_sha, dev_sha = self.advance_main_after_dev_diverges()
        self.write_config("missing-main")
        self.git("tag", "missing-main")
        self.assert_launch_rejected("missing-main", "baton.toml [daemon] base_branch")
        self.assertEqual(self.git("rev-parse", "main"), main_sha)
        self.assertEqual(self.git("rev-parse", "dev"), dev_sha)

    def test_unborn_repo_requests_first_commit(self) -> None:
        self.init_git()
        self.assert_launch_rejected("no commits", "first commit")
        self.assertEqual(self.git("rev-list", "--all"), "")

    def test_active_legacy_run_is_named_by_both_entrypoints(self) -> None:
        self.advance_main_after_dev_diverges()
        store = StateStore(self.db_path)
        run_id = store.create_run(self.repo, self.rfc)
        self.assert_launch_rejected(f"active run {run_id}")
        self.assertEqual([run["id"] for run in store.list_runs()], [run_id])

    def test_mcp_rejects_active_cli_run_until_it_completes(self) -> None:
        main_sha, _ = self.advance_main_after_dev_diverges()
        code, stderr = self.cli_run()
        self.assertEqual(code, 0, stderr)
        store = StateStore(self.db_path)
        first, = store.list_runs()

        is_error, message = self.mcp_start()
        self.assertTrue(is_error, message)
        self.assertIn(f"active run {first['id']}", message)
        self.assertEqual([run["id"] for run in store.list_runs()], [first["id"]])
        self.mcp_spawn.assert_not_called()

        store.update_run_status(first["id"], RunStatus.COMPLETED)
        is_error, message = self.mcp_start()
        self.assertFalse(is_error, message)
        second_id = json.loads(message)["run_id"]
        self.assertNotEqual(second_id, first["id"])
        self.assertEqual(store.get_run(second_id)["start_sha"], main_sha)
        self.mcp_spawn.assert_called_once_with(self.repo, self.config, second_id)

    def test_git_launch_uses_requested_workspace_with_inherited_git_dir(self) -> None:
        main_sha, _ = self.advance_main_after_dev_diverges()
        caller = Path(self.enterContext(tempfile.TemporaryDirectory())) / "caller.git"
        self.git("init", "-q", "--bare", str(caller))

        with patch.dict(os.environ, {"GIT_DIR": str(caller)}):
            code, stderr = self.cli_run()

        self.assertEqual(code, 0, stderr)
        run, = StateStore(self.db_path).list_runs()
        self.assertEqual(run["start_sha"], main_sha)
        self.assertEqual(self.git("rev-parse", f"refs/heads/baton/runs/{run['id']}"), main_sha)

    def test_missing_rfc_precedes_host_scan_and_state_creation(self) -> None:
        self.init_git()
        with patch.object(workflow_recommend, "build_readiness_snapshot") as scan:
            code, stderr = self.cli_run("--mode", "panel", rfc="missing.md")
            self.assertEqual(code, 2, stderr)
            self.assertIn("missing.md", stderr)
            self.assertFalse(self.db_path.exists())
            is_error, message = self.mcp_start(rfc_path="missing.md", mode="panel")
            self.assertTrue(is_error, message)
            self.assertIn("missing.md", message)
            scan.assert_not_called()
        self.assertFalse(self.db_path.exists())
        self.cli_spawn.assert_not_called()
        self.mcp_spawn.assert_not_called()

    def test_invalid_plan_or_arguments_precede_missing_rfc(self) -> None:
        for options, hint in ((["--plan", "missing.json"], "Plan file missing"),
                              (["--override", "invalid"], "Invalid --override"),
                              (["--approval-preset", "invalid"], "invalid")):
            with self.subTest(cli=options):
                code, stderr = self.cli_run(*options, rfc="missing.md")
                self.assertEqual(code, 1, stderr)
                self.assertIn(hint, stderr)
        for options, hint in (({"plan_path": "missing.json"}, "Plan file missing"),
                              ({"model_overrides": []}, "model_overrides"),
                              ({"approval_preset": "invalid"}, "approval_preset")):
            with self.subTest(mcp=options):
                is_error, message = self.mcp_start(rfc_path="missing.md", **options)
                self.assertTrue(is_error, message)
                self.assertIn(hint, message)
        self.assertFalse(self.db_path.exists())

    def test_non_git_launches_use_legacy_store(self) -> None:
        code, stderr = self.cli_run()
        self.assertEqual(code, 0, stderr)
        is_error, message = self.mcp_start()
        self.assertFalse(is_error, message)
        runs = StateStore(self.db_path).list_runs()
        self.assertEqual(len(runs), 2)
        for run in runs:
            self.assertIsNone(run["start_sha"])
            self.assertIsNone(run["base_ref"])
            self.assertEqual(run["rfc_path"], str(self.rfc))

    def test_workspace_predicate_handles_linked_worktrees_and_bare_repos(self) -> None:
        self.advance_main_after_dev_diverges()
        worktree = self.repo / "linked"
        self.git("worktree", "add", "-q", "--detach", str(worktree), "main")
        bare = self.repo / "bare.git"
        self.git("init", "-q", "--bare", str(bare))
        self.assertTrue((worktree / ".git").is_file())
        for path, expected in ((worktree, True), (bare, False)):
            with self.subTest(path=path):
                self.assertEqual(git_ops.is_git_repository(path), expected)
                self.assertEqual(web_server._workspace_info(path)["is_git_repo"], expected)

    def test_legacy_run_merges_into_dev_and_reaches_final_gate(self) -> None:
        main_sha, dev_sha = self.advance_main_after_dev_diverges()
        store = StateStore(self.db_path)
        # The scenario explicitly resumes an existing pre-lineage run.
        run_id = store.create_run(self.repo, self.rfc, plan_path=self.write_plan())
        fx.legacy_sample(store, run_id)
        engine = OrchestrationEngine(self.repo, HotReloadConfig(self.config), store)

        async def invoke(*, role_name: str, workdir: Path, **_kwargs: object) -> tuple[CLIResult, str]:
            if role_name == "critical_executor":
                (workdir / "work.txt").write_text("Legacy work\n", encoding="utf-8")
                output = "Done"
            else:
                self.assertEqual(role_name, "milestone_reviewer")
                output = json.dumps({"verdict": "PASS", "summary": "Verified"})
            result = CLIResult(status="ok", exit_code=0, stdout=output, stderr="", duration_sec=0, command=["fake"])
            return result, "fake:fake-model"

        with patch.object(engine, "_invoke_role", side_effect=invoke):
            status = asyncio.run(engine.execute_run(run_id))
        run = store.get_run(run_id)
        self.assertEqual(status, RunStatus.READY_FOR_FINAL_GATE, run["summary"])
        self.assertIsNone(run["start_sha"])
        self.assertNotEqual(self.git("rev-parse", "dev"), dev_sha)
        self.git("merge-base", "--is-ancestor", dev_sha, "dev")
        self.assertEqual(self.git("show", "dev:work.txt"), "Legacy work")
        self.assertEqual(self.git("rev-parse", "main"), main_sha)
        self.assertEqual(self.git("branch", "--list", f"baton/runs/{run_id}"), "")
