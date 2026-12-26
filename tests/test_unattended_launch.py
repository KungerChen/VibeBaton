"""Phase 33 AC13、AC20。真实发车和修订，仅隔离宿主探测与后台进程。"""

import asyncio
import io
import json
import os
import shutil
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import asdict
from pathlib import Path
from unittest.mock import patch

from tests.approval_policy_fixtures import make_repo_with_policy
from tests.readiness_fixtures import all_ready_host
from vibebaton import cli, mcp_server
from vibebaton.config import HotReloadConfig
from vibebaton.db import ActiveRunError, StateStore
from vibebaton.engine import OrchestrationEngine
from vibebaton.unattended import NO_LIMITS, PhaseLimits

RFC = ".baton/00_RFC.md"


class UnattendedLaunchTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1",
                                     VIBEBATON_DISABLE_MODEL_SYNC="1", HOME=str(self.tmp), USERPROFILE=str(self.tmp)))
        self.enterContext(all_ready_host())

    def check_launch(self, repo: Path, entry: str, enabled: bool) -> None:
        config = repo / ".baton/baton.toml"
        settings = config.read_text(encoding="utf-8") + "\n[limits]\nmax_invocations = 1\n[unattended]\nenabled = "
        git = (repo / ".git").exists()
        if not git:
            config.write_text(settings + json.dumps(not enabled), encoding="utf-8")
            config = repo / "explicit.toml"
        config.write_text(settings + json.dumps(enabled), encoding="utf-8")
        store = StateStore(repo / ".baton/state.sqlite", workspace=repo)
        if entry == "cli":
            args = ["run", "--repo", str(repo), "--rfc", RFC, "--detach"]
            if not git:
                args.extend(["--config", str(config)])
            with patch.object(cli, "_spawn_detached_daemon", return_value=42), redirect_stdout(io.StringIO()) as out:
                self.assertEqual(cli.main(args), 0)
            rid = store.get_latest_run()["id"]
            lines = out.getvalue().splitlines()
            self.assertEqual(lines.pop(), f"[ok] Detached background run started: run_id={rid} pid=42")
            budget = None
            if enabled:
                self.assertEqual(len(lines), 1)
                self.assertTrue(lines[0].startswith("[phase_budget] "))
                budget = json.loads(lines.pop(0).removeprefix("[phase_budget] "))
            self.assertEqual(lines, [])
        else:
            server = mcp_server.VibeBatonMCPServer(repo, explicit_config=None if git else config)
            with patch.object(mcp_server, "_spawn_detached_daemon", return_value=42):
                reply = server.handle_request({
                    "jsonrpc": "2.0", "id": 1, "method": "tools/call",
                    "params": {"name": "baton_start", "arguments": {"rfc_path": RFC}},
                })
            self.assertFalse(reply["result"]["isError"], reply)
            response = json.loads(reply["result"]["content"][0]["text"])
            rid = response["run_id"]
            budget = response.pop("phase_budget", None) if enabled else None
            self.assertEqual(response, {
                "run_id": rid, "daemon_pid": 42, "status": "STARTED",
                "message": f"Pipeline '{rid}' dispatched to detached background daemon (pid=42).",
            })

        root = store.unattended_snapshot(rid)
        if git:
            config.write_text(settings + json.dumps(not enabled), encoding="utf-8")
            engine = OrchestrationEngine(repo, HotReloadConfig(config), store)
            asyncio.run(engine.stop_run_for_replan(rid))
            child = engine.create_run(repo / RFC, parent_run_id=rid)
            revision = store.unattended_snapshot(child)
            if root is None:
                self.assertIsNone(revision)
            else:
                self.assertIsNotNone(revision)
                self.assertEqual(revision.limits, root.limits)
                self.assertEqual(revision.warning, root.warning)
        if enabled:
            self.assertIsNotNone(root)
            self.assertEqual(root.warning, PhaseLimits(80, 700, 45, 18))
            self.assertEqual(root.limits, NO_LIMITS)
            self.assertEqual(budget, {"warning": asdict(root.warning), "limits": asdict(root.limits)})
        else:
            self.assertIsNone(root)

    def check_entries(self, enabled: bool) -> None:
        for entry in ("cli", "mcp"):
            repo = make_repo_with_policy(self.tmp / entry, None)
            plain = self.tmp / entry / "plain"
            shutil.copytree(repo / ".baton", plain / ".baton")
            for path in (repo, plain):
                with self.subTest(entry=entry, repo=path.name):
                    self.check_launch(path, entry, enabled)

    def test_launch_and_revision(self) -> None:
        self.check_entries(True)

    def test_unmarked_output_and_revision(self) -> None:
        self.check_entries(False)

    def marked_repo(self) -> Path:
        repo = make_repo_with_policy(self.tmp, None)
        with (repo / ".baton/baton.toml").open("a", encoding="utf-8") as config:
            config.write("\n[unattended]\nenabled = true\n")
        return repo

    def test_snapshot_read_failure_aborts_before_dispatch(self) -> None:
        repo = self.marked_repo()
        with (
            patch.object(StateStore, "unattended_snapshot", side_effect=ValueError("bad snapshot")),
            patch.object(cli, "_spawn_detached_daemon") as spawn,
            redirect_stderr(io.StringIO()) as error,
        ):
            self.assertEqual(cli.main(["run", "--repo", str(repo), "--rfc", RFC, "--detach"]), 1)
        spawn.assert_not_called()
        self.assertIn("bad snapshot", error.getvalue())
        self.assertEqual(StateStore(repo / ".baton/state.sqlite").get_latest_run()["status"], "FAILED")

    def test_resume_waits_for_executor_handoff(self) -> None:
        repo = self.marked_repo()
        store = StateStore(repo / ".baton/state.sqlite")
        server = mcp_server.VibeBatonMCPServer(repo)
        with patch.object(mcp_server, "_spawn_detached_daemon", return_value=42) as spawn:
            rid = server.dispatch_tool("baton_start", {"rfc_path": RFC})["run_id"]
            owner = store.claim_run_execution(rid)
            store.pause_run(rid)
            resume = {"run_id": rid, "action": "resume"}
            with patch.object(mcp_server, "_EXECUTOR_EXIT_WAIT_SEC", 0), self.assertRaises(ActiveRunError):
                server.dispatch_tool("baton_control", resume)
            spawn.assert_called_once()
            self.assertTrue(store.has_run_executor(rid))
            self.assertEqual(store.get_run(rid)["status"], "PAUSED")

            worker = self.enterContext(ThreadPoolExecutor(max_workers=1))
            claims = []

            def takeover(path: Path, config: Path, run_id: str) -> int:
                self.assertEqual(run_id, rid)
                self.assertFalse(store.has_run_executor(rid))
                # Popen returns the PID without waiting for the child's write transaction.
                claims.append(worker.submit(store.claim_run_execution, rid))
                return 43

            spawn.side_effect = takeover
            with patch.object(mcp_server, "time", wraps=time) as clock:
                clock.sleep.side_effect = lambda _: store.release_run_execution(rid, owner)
                result = server.dispatch_tool("baton_control", resume)
            self.assertEqual(result, {"run_id": rid, "status": "RESUMED", "daemon_pid": 43})
            claim, = claims
            next_owner = claim.result(timeout=10)
            try:
                self.assertNotEqual(next_owner, owner)
                self.assertTrue(store.has_run_executor(rid))
            finally:
                store.release_run_execution(rid, next_owner)
            self.assertFalse(store.has_run_executor(rid))
