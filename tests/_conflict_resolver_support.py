"""Shared fixture base for real-engine conflict resolver tests."""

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
from vibebaton.schemas import RunStatus, TaskStatus


class ConflictResolverCase(unittest.TestCase):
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
