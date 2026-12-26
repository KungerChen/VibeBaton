"""Golden example for resolving parallel task conflicts through the real engine."""

from __future__ import annotations

import asyncio
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

from tests import repair_fixtures as fx
from tests.timing_diagnostics import Timeline
from vibebaton.approval_policy import APPROVAL_PRESETS
from vibebaton.cli_runner import CLIResult
from vibebaton.config import HotReloadConfig, ProviderConfig
from vibebaton.db import StateStore
from vibebaton.engine import OrchestrationEngine
from vibebaton.evidence import gate_receipts
from vibebaton.gates import run_gate_suite
from vibebaton.git_ops import list_changed_files
from vibebaton.report import compute_run_telemetry
from vibebaton.schemas import RunStatus, TaskStatus


class TestConflictResolverEngine(unittest.TestCase):
    base = "features = search\n"
    task_edits = {
        "T-EXPORT": "features = search, export\n",
        "T-ALERTS": "features = search, alerts\n",
    }
    merged = "features = search, export, alerts\n"

    def setUp(self) -> None:
        self.timing = Timeline()
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.enterContext(patch.dict(os.environ, {
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_AUTHOR_NAME": "VibeBaton Test",
            "GIT_AUTHOR_EMAIL": "test@vibebaton.local",
            "GIT_COMMITTER_NAME": "VibeBaton Test",
            "GIT_COMMITTER_EMAIL": "test@vibebaton.local",
        }))
        self.git("init", "-b", "main")
        (self.repo / "features.txt").write_text(self.base, encoding="utf-8")
        (self.repo / ".gitignore").write_text("/.baton/\n/web/node_modules\n", encoding="utf-8")
        dependency_dir = self.repo / "web" / "node_modules"
        dependency_dir.mkdir(parents=True)
        (dependency_dir / "test-dependency.txt").write_text("prewarmed\n", encoding="utf-8")
        (dependency_dir.parent / "package.json").write_text("{}\n", encoding="utf-8")
        (self.repo / "verify.py").write_text(
            "from pathlib import Path\n"
            "import sys\n"
            "content = Path('features.txt').read_text(encoding='utf-8')\n"
            "assert 'search' in content and '<<<<<<< ' not in content\n"
            "assert Path('web/node_modules/test-dependency.txt').is_file()\n"
            "if '--single-edit' in sys.argv:\n"
            "    assert ('export' in content) != ('alerts' in content)\n",
            encoding="utf-8",
        )
        self.git("add", ".")
        self.git("commit", "-m", "Seed features and their verification gate")
        self.rfc = self.root / "rfc.md"
        self.rfc.write_text("Add export and alerts in parallel.\n\n## Verification & Acceptance Criteria\n1. Both features are in features.txt.\n", encoding="utf-8")
        self.store = StateStore(self.repo / ".baton" / "state.sqlite")
        self.run_id = self.store.create_run(self.repo, self.rfc)
        self.timing.mark("repository and run created")
        self.milestone_branch = f"milestone/{self.run_id[-6:]}-m1"
        self.worktrees = self.root / "worktrees"
        self.resolver_calls: list[tuple[Path, str]] = []

    def git(self, *args: str) -> str:
        result = subprocess.run(
            ["git", *args], cwd=self.repo, capture_output=True, text=True, encoding="utf-8", check=False,
        )
        self.assertEqual(result.returncode, 0, f"git {' '.join(args)}\n{result.stderr or result.stdout}")
        return result.stdout

    async def execute_pipeline(
        self, *, auto_resolve: bool = True, leave_markers: bool = False, reject_merged: bool = False,
        approval_preset: str = "smart_guard",
    ) -> RunStatus:
        command = f'"{sys.executable}" verify.py'
        task_command = f"{command} --single-edit" if reject_merged else command
        plan = {
            "rfc_version": "v1.0",
            "complexity_tier": "M",
            "milestones": [{
                "id": "M1",
                "title": "Feature coverage",
                "gate_commands": [command],
                "tasks": [
                    {"id": task_id, "title": task_id, "tier": "critical",
                     "allowed_paths": ["features.txt"], "verify_cmd": task_command}
                    for task_id in self.task_edits
                ],
            }],
        }
        cfg_path = self.root / "baton.json"
        cfg_path.write_text(json.dumps({
            "daemon": {"base_branch": "main", "dev_branch": "dev", "prevent_sleep_windows": False,
                       "worktree_root": str(self.worktrees)},
            "policies": {
                "auto_resolve_merge_conflicts": auto_resolve,
                "max_conflict_resolve_attempts": 2,
                "require_human_approval_at": APPROVAL_PRESETS[approval_preset],
            },
            "notifications": {"enabled": False}, "pricing": {"auto_sync": False},
            "providers": {"test": {"max_concurrency": 2, "command": ["test-cli", "--model", "{model}"]}},
            "roles": {
                role: {"provider": "test", "model": role}
                for role in ("tactical_planner", "critical_executor", "conflict_resolver", "milestone_reviewer")
            },
        }), encoding="utf-8")
        engine = OrchestrationEngine(self.repo, HotReloadConfig(cfg_path), self.store)
        workers_ready = asyncio.Barrier(2)

        async def invoke_provider(
            provider: ProviderConfig, *, cwd: Path, prompt: str, extra_env: dict[str, str], **kwargs: Any,
        ) -> CLIResult:
            role = extra_env["VIBEBATON_ROLE"]
            self.timing.mark(f"entered {role} {extra_env.get('VIBEBATON_TASK_ID', '')}")
            output = ""
            if role == "tactical_planner":
                output = json.dumps(plan)
            elif role == "critical_executor":
                features = cwd / "features.txt"
                self.assertEqual(features.read_text(encoding="utf-8"), self.base)
                features.write_text(self.task_edits[extra_env["VIBEBATON_TASK_ID"]], encoding="utf-8")
                await workers_ready.wait()  # Both branches start from the same base.
                self.timing.mark("worker barrier passed")
            elif role == "conflict_resolver":
                self.resolver_calls.append((cwd, prompt))
                if not leave_markers:
                    (cwd / "features.txt").write_text(self.merged, encoding="utf-8")
            elif role == "milestone_reviewer":
                output = fx.pass_review(prompt, "Feature coverage passed")
            else:
                self.fail(f"Unexpected role {role}")
            return CLIResult(status="ok", exit_code=0, stdout=output, stderr="", duration_sec=0, command=[])

        with (
            self.timing.diagnose(self.store, self.run_id), self.timing.engine_steps(),
            patch("vibebaton.engine.invoke_provider", side_effect=invoke_provider),
            patch("vibebaton.engine.run_gate_suite", wraps=run_gate_suite) as gates,
        ):
            status = await engine.execute_run(self.run_id)
        self.gate_calls = [(call.args[0], call.kwargs["workdir"]) for call in gates.await_args_list]
        self.merge_gate_calls = [(cmds, path) for cmds, path in self.gate_calls if path.name.startswith("_merge_")]
        self.assertTrue(all(path.name.startswith("gate-") for _, path in self.gate_calls))
        self.assertEqual(list(self.worktrees.glob("_merge_*")), [])
        registered = self.git("worktree", "list", "--porcelain").splitlines()
        # A V1 conflict keeps exactly the clean candidate awaiting the owner's decision.
        # A successful sibling and every temporary resolver checkout must already be gone.
        expected = {self.repo.resolve()}
        for decision in self.store.list_open_decisions(self.run_id):
            if decision["decision_kind"] != "merge_conflict":
                continue
            task = self.store.get_task(self.run_id, decision["task_id"])
            self.assertEqual(task["status"], TaskStatus.WAITING_HUMAN)
            checkout = Path(task["worktree_path"]).resolve()
            ref = "refs/heads/" + task["branch_name"]
            self.assertEqual(self.git("-C", str(checkout), "symbolic-ref", "HEAD").strip(), ref)
            self.assertEqual(self.git("rev-parse", "--verify", ref).strip(), decision["candidate_sha"])
            # Git treats the POSIX dependency symlink as a file. Verify the ignored mount itself.
            mounted = checkout / "web" / "node_modules"
            if sys.platform == "win32":
                self.assertEqual(mounted.lstat().st_reparse_tag, stat.IO_REPARSE_TAG_MOUNT_POINT)
            else:
                self.assertTrue(mounted.is_symlink())
            self.assertEqual(mounted.resolve(strict=True), (self.repo / "web/node_modules").resolve(strict=True))
            dependency = mounted / "test-dependency.txt"
            self.assertEqual(list(mounted.iterdir()), [dependency])
            self.assertTrue(stat.S_ISREG(dependency.lstat().st_mode))
            self.assertEqual(dependency.read_bytes(), ("prewarmed" + os.linesep).encode("utf-8"))
            self.assertEqual(list_changed_files(checkout), [])
            self.assertEqual(self.git("-C", str(checkout), "status", "--porcelain"), "")
            expected.add(checkout)
        self.assertCountEqual([Path(line[9:]).resolve() for line in registered if line.startswith("worktree ")],
                              expected)
        self.assertEqual(self.git("branch", "--show-current"), "main\n")
        self.assertEqual(self.git("status", "--porcelain"), "")
        return status

    def conflict_events(self) -> list[tuple[str, dict[str, Any]]]:
        return [
            (event["kind"], json.loads(event["payload_json"])) for event in self.store.get_events(self.run_id)
            if event["kind"].startswith("merge_conflict_")
        ]

    def merge_receipts(self) -> list[tuple[str, str, bool]]:
        """(target, command, passed) of each receipt the merge gate left; the target is a task merge."""
        receipts = gate_receipts(self.store.get_events(self.run_id, limit=-1))
        self.assertEqual({r["target_id"] for r in receipts if r["scope"] == "task"}, set(self.task_edits))
        merges = [r for r in receipts if r["scope"] == "merge"]
        self.assertTrue(all(r["target_id"] in {f"task_{task_id}" for task_id in self.task_edits} for r in merges))
        return [(r["target_id"][:5], r["command"], r["passed"]) for r in merges]

    def assert_resolution_rechecked(self, command: str, *, passed: bool) -> None:
        """A resolver edit must be checked again on its own sealed tree before publication."""
        self.assertEqual(self.merge_gate_calls, [])
        self.assertEqual(self.merge_receipts(), [])
        events = self.store.get_events(self.run_id, limit=-1)
        detected, outcome = [e for e in events if e["kind"].startswith("merge_conflict_")]
        self.assertEqual(detected["kind"], "merge_conflict_detected")
        source = json.loads(detected["payload_json"])["source_branch"]
        task, = [t for t in self.store.get_tasks(self.run_id) if t["branch_name"] == source]
        recheck, = [e for e in events if e["kind"] == "gate_receipt" and e["task_id"] == task["id"]
                    and e["id"] > detected["id"]]
        self.assertLess(recheck["id"], outcome["id"])
        payload = json.loads(recheck["payload_json"])
        self.assertEqual((payload["scope"], payload["target_id"], payload["command"], payload["passed"]),
                         ("task", task["id"], command, passed))
        isolated, = [(cmds, path) for cmds, path in self.gate_calls if path.name == "gate-" + payload["gate_suite_id"]]
        self.assertEqual(isolated[0], [command])
        self.assertFalse(isolated[1].exists())
        candidate = payload["candidate"]
        sha = candidate["candidate_sha"]
        self.assertEqual(self.git("show", "-s", "--format=%P", sha).strip(), candidate["base_sha"])
        self.assertEqual(self.git("rev-parse", sha + "^{tree}").strip(), candidate["tree_sha"])
        self.assertEqual(self.git("show", f"{sha}:features.txt"), self.merged)
        if passed:
            for ref in (self.milestone_branch, "dev"):
                self.assertEqual(self.git("rev-parse", ref + "^{tree}").strip(), candidate["tree_sha"])
        else:
            self.assertEqual(self.git("rev-parse", self.milestone_branch).strip(), candidate["base_sha"])
            decision, = self.store.list_open_decisions(self.run_id)
            self.assertEqual((decision["decision_kind"], decision["task_id"]), ("merge_conflict", task["id"]))
            self.assertNotEqual(decision["candidate_sha"], sha)

    def assert_conflict_stopped_before_commit(self) -> None:
        self.assertEqual(self.git("show", "dev:features.txt"), self.base)
        self.assertIn(self.git("show", f"{self.milestone_branch}:features.txt"), self.task_edits.values())
        self.assertEqual(self.git("rev-list", "--count", f"main..{self.milestone_branch}"), "1\n")

    def test_synthesizes_parallel_edits_and_records_telemetry(self) -> None:
        status = asyncio.run(self.execute_pipeline())

        self.assertEqual(status, RunStatus.READY_FOR_FINAL_GATE, self.store.get_run(self.run_id)["summary"])
        self.assertEqual(self.git("show", f"{self.milestone_branch}:features.txt"), self.merged)
        self.assertEqual(self.git("show", "dev:features.txt"), self.merged)
        detected, resolved = self.conflict_events()
        self.assertEqual(detected[0], "merge_conflict_detected")
        self.assertEqual(detected[1]["target_branch"], self.milestone_branch)
        self.assertIn(detected[1]["source_branch"], [
            f"baton/{self.run_id[-6:]}/{task_id.lower()}" for task_id in self.task_edits
        ])
        self.assertEqual(detected[1]["conflicted_files"], ["features.txt"])
        self.assertEqual(resolved, ("merge_conflict_resolved", {"conflicted_files": ["features.txt"], "attempts": 1}))
        self.assertEqual(compute_run_telemetry(self.store, self.run_id)["conflicts"], {
            "conflicts_detected": 1, "conflicts_auto_resolved": 1, "conflicts_failed": 0,
        })
        [(resolver_cwd, prompt)] = self.resolver_calls
        self.assertEqual(resolver_cwd, self.worktrees / f"_merge_{self.milestone_branch.replace('/', '_')}")
        self.assertIn("synthesize both branches' intents", prompt.lower())
        for text in ("File: features.txt", "base (stage 1)", "ours (stage 2)", "theirs (stage 3)", "<<<<<<< "):
            self.assertIn(text, prompt)
        for content in (self.base, *self.task_edits.values()):
            self.assertIn(content.strip(), prompt)
        self.assert_resolution_rechecked(f'"{sys.executable}" verify.py', passed=True)

    def test_remaining_markers_exhaust_attempts_and_wait_for_human(self) -> None:
        status = asyncio.run(self.execute_pipeline(leave_markers=True))

        self.assertEqual(status, RunStatus.WAITING_HUMAN)
        self.assertCountEqual([task["status"] for task in self.store.get_tasks(self.run_id)], [
            TaskStatus.PASSED, TaskStatus.WAITING_HUMAN,
        ])
        self.assertEqual(len(self.resolver_calls), 2)
        self.assertEqual(self.merge_gate_calls, [])
        self.assertEqual(self.merge_receipts(), [])
        detected, failed = self.conflict_events()
        self.assertEqual(detected[0], "merge_conflict_detected")
        self.assertEqual(failed, ("merge_conflict_failed", {
            "conflicted_files": ["features.txt"], "reason": "resolution attempts exhausted",
        }))
        self.assert_conflict_stopped_before_commit()

    def test_gate_rejects_resolved_content_before_commit(self) -> None:
        status = asyncio.run(self.execute_pipeline(reject_merged=True))

        self.assertEqual(status, RunStatus.WAITING_HUMAN)
        self.assertEqual(len(self.resolver_calls), 1)
        self.assert_resolution_rechecked(f'"{sys.executable}" verify.py --single-edit', passed=False)
        self.assertEqual(self.conflict_events()[-1], ("merge_conflict_failed", {
            "conflicted_files": ["features.txt"], "reason": "gate rejected resolution",
        }))
        self.assert_conflict_stopped_before_commit()

    def test_disabled_auto_resolution_opens_typed_conflict_with_final_gate_only(self) -> None:
        status = asyncio.run(self.execute_pipeline(auto_resolve=False, approval_preset="final_gate_only"))

        self.assertEqual(status, RunStatus.WAITING_HUMAN)
        run = self.store.get_run(self.run_id)
        self.assertEqual(run["status"], RunStatus.WAITING_HUMAN)
        self.assertEqual(self.store.effective_approval_policy(self.run_id).gates, ("final_merge",))
        tasks = self.store.get_tasks(self.run_id)
        waiting_task, = [task for task in tasks if task["status"] == TaskStatus.WAITING_HUMAN]
        passed_task, = [task for task in tasks if task["status"] == TaskStatus.PASSED]

        decision, = self.store.list_open_decisions(self.run_id)
        self.assertEqual(decision["decision_kind"], "merge_conflict")
        self.assertEqual(decision["milestone_id"], "M1")
        self.assertEqual(decision["task_id"], waiting_task["id"])
        self.assertEqual(
            self.git("show", f"{decision['candidate_sha']}:features.txt"), self.task_edits[waiting_task["id"]],
        )

        events = self.store.get_events(self.run_id)
        waiting_event, = [event for event in events if event["kind"] == "waiting_human_decision"]
        self.assertTrue(decision["decision_id"])
        self.assertEqual(json.loads(waiting_event["payload_json"]), decision)
        self.assertIn("features.txt", waiting_event["message"])
        self.assertEqual(self.resolver_calls, [])
        self.assertEqual(self.merge_gate_calls, [])
        self.assertEqual(self.merge_receipts(), [])
        self.assertEqual(self.conflict_events(), [])
        self.assertEqual(self.git("show", f"{self.milestone_branch}:features.txt"), self.task_edits[passed_task["id"]])
        self.assert_conflict_stopped_before_commit()

    def _prepare_conflict_branches(self) -> tuple[OrchestrationEngine, str, str, str]:
        source_branch = f"baton/{self.run_id[-6:]}/t-alerts"
        target_branch = self.milestone_branch
        self.git("checkout", "-b", target_branch, "main")
        (self.repo / "features.txt").write_text(self.task_edits["T-EXPORT"], encoding="utf-8")
        self.git("add", "features.txt")
        self.git("commit", "-m", "Add export")
        target_before = self.git("rev-parse", f"refs/heads/{target_branch}").strip()

        self.git("checkout", "-b", source_branch, "main")
        (self.repo / "features.txt").write_text(self.task_edits["T-ALERTS"], encoding="utf-8")
        self.git("add", "features.txt")
        self.git("commit", "-m", "Add alerts")
        self.git("checkout", "main")

        cfg_path = self.root / "baton-cancel.json"
        cfg_path.write_text(json.dumps({
            "daemon": {"base_branch": "main", "dev_branch": "dev", "prevent_sleep_windows": False,
                       "worktree_root": str(self.worktrees)},
            "policies": {
                "auto_resolve_merge_conflicts": True,
                "max_conflict_resolve_attempts": 2,
                "require_human_approval_at": APPROVAL_PRESETS["smart_guard"],
            },
            "notifications": {"enabled": False}, "pricing": {"auto_sync": False},
            "providers": {"test": {"max_concurrency": 2, "command": ["test-cli", "--model", "{model}"]}},
            "roles": {
                role: {"provider": "test", "model": role}
                for role in ("tactical_planner", "critical_executor", "conflict_resolver", "milestone_reviewer")
            },
        }), encoding="utf-8")
        engine = OrchestrationEngine(self.repo, HotReloadConfig(cfg_path), self.store)
        return engine, source_branch, target_branch, target_before

    def test_cancel_during_conflict_resolver_cancels_inner_coro_and_aborts_merge(self) -> None:
        engine, source_branch, target_branch, target_before = self._prepare_conflict_branches()

        async def scenario() -> None:
            entered = asyncio.Event()
            release = asyncio.Event()
            inner_cancelled = asyncio.Event()
            merged_calls = 0

            def on_merged() -> None:
                nonlocal merged_calls
                merged_calls += 1

            async def hanging_invoke_role(*args: Any, **kwargs: Any) -> tuple[CLIResult, str]:
                entered.set()
                try:
                    await release.wait()
                except asyncio.CancelledError:
                    inner_cancelled.set()
                    raise
                return CLIResult(status="ok", exit_code=0, stdout="", stderr="", duration_sec=0, command=[]), "test:conflict_resolver"

            with patch.object(engine, "_invoke_role", side_effect=hanging_invoke_role):
                task = asyncio.create_task(engine._merge_with_conflict_resolution(
                    run_id=self.run_id,
                    source_branch=source_branch,
                    target_branch=target_branch,
                    commit_message="Merge alerts",
                    gate_commands=None,
                    scope_id="task_T-ALERTS",
                    on_merged=on_merged,
                ))
                try:
                    await asyncio.wait_for(entered.wait(), timeout=10.0)
                    task.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await asyncio.wait_for(task, timeout=3.0)
                finally:
                    release.set()
                    if not task.done():
                        await asyncio.gather(task, return_exceptions=True)

            self.assertTrue(inner_cancelled.is_set(), "Inner resolver coroutine did not receive CancelledError")
            self.assertEqual(merged_calls, 0)

        asyncio.run(scenario())
        self.assertEqual(self.git("rev-parse", f"refs/heads/{target_branch}").strip(), target_before)
        self.assertEqual(list(self.worktrees.glob("_merge_*")), [])

    def test_cancel_during_merge_gate_checker_cancels_inner_coro_and_aborts_merge(self) -> None:
        engine, source_branch, target_branch, target_before = self._prepare_conflict_branches()

        async def scenario() -> None:
            gate_entered = asyncio.Event()
            release = asyncio.Event()
            gate_cancelled = asyncio.Event()
            merged_calls = 0

            def on_merged() -> None:
                nonlocal merged_calls
                merged_calls += 1

            async def resolve_ok(*args: Any, workdir: Path, **kwargs: Any) -> tuple[CLIResult, str]:
                (workdir / "features.txt").write_text(self.merged, encoding="utf-8")
                return CLIResult(status="ok", exit_code=0, stdout="", stderr="", duration_sec=0, command=[]), "test:conflict_resolver"

            async def hanging_run_gates(*args: Any, **kwargs: Any) -> Any:
                gate_entered.set()
                try:
                    await release.wait()
                except asyncio.CancelledError:
                    gate_cancelled.set()
                    raise
                raise AssertionError("Gate should have been cancelled")

            with (
                patch.object(engine, "_invoke_role", side_effect=resolve_ok),
                patch.object(engine, "_run_gates", side_effect=hanging_run_gates),
            ):
                task = asyncio.create_task(engine._merge_with_conflict_resolution(
                    run_id=self.run_id,
                    source_branch=source_branch,
                    target_branch=target_branch,
                    commit_message="Merge alerts",
                    gate_commands=[f'"{sys.executable}" verify.py'],
                    scope_id="task_T-ALERTS",
                    on_merged=on_merged,
                ))
                try:
                    await asyncio.wait_for(gate_entered.wait(), timeout=10.0)
                    task.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await asyncio.wait_for(task, timeout=3.0)
                finally:
                    release.set()
                    if not task.done():
                        await asyncio.gather(task, return_exceptions=True)

            self.assertTrue(gate_cancelled.is_set(), "Inner gate coroutine did not receive CancelledError")
            self.assertEqual(merged_calls, 0)

        asyncio.run(scenario())
        self.assertEqual(self.git("rev-parse", f"refs/heads/{target_branch}").strip(), target_before)
        self.assertEqual(list(self.worktrees.glob("_merge_*")), [])

    def test_direct_merge_with_conflict_resolution_succeeds_and_calls_on_merged(self) -> None:
        engine, source_branch, target_branch, target_before = self._prepare_conflict_branches()
        merged_calls = 0

        def on_merged() -> None:
            nonlocal merged_calls
            merged_calls += 1

        async def resolve_ok(*args: Any, workdir: Path, **kwargs: Any) -> tuple[CLIResult, str]:
            (workdir / "features.txt").write_text(self.merged, encoding="utf-8")
            return CLIResult(status="ok", exit_code=0, stdout="", stderr="", duration_sec=0, command=[]), "test:conflict_resolver"

        async def scenario() -> dict[str, Any]:
            with patch.object(engine, "_invoke_role", side_effect=resolve_ok):
                return await engine._merge_with_conflict_resolution(
                    run_id=self.run_id,
                    source_branch=source_branch,
                    target_branch=target_branch,
                    commit_message="Merge alerts",
                    gate_commands=[f'"{sys.executable}" verify.py'],
                    scope_id="task_T-ALERTS",
                    on_merged=on_merged,
                )

        result = asyncio.run(scenario())
        self.assertTrue(result["merged"])
        self.assertTrue(result["resolved_by_ai"])
        self.assertEqual(result["conflicts"], ["features.txt"])
        self.assertEqual(merged_calls, 1)
        self.assertNotEqual(self.git("rev-parse", f"refs/heads/{target_branch}").strip(), target_before)
        self.assertEqual(self.git("show", f"{target_branch}:features.txt"), self.merged)
        self.assertEqual(list(self.worktrees.glob("_merge_*")), [])
