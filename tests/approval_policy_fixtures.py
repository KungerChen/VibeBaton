"""Offline repository, model, and event fixtures for approval policy tests."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any
from unittest import TestCase
from unittest.mock import AsyncMock

# An editable install may point at the main checkout.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from vibebaton.cli_runner import CLIResult
from vibebaton.db import StateStore
from vibebaton.schemas import MilestoneSpec, PlanDAG, TaskSpec

_ROLES = (
    "tactical_planner",
    "critical_executor",
    "bulk_worker",
    "micro_orchestrator",
    "milestone_reviewer",
    "brainstorm_and_final_gate",
)

DESKPILOT_CASE = "tests/cases/ooxml_workbook.json"
DESKPILOT_ADAPTER = "deskpilot/ooxml_adapter.py"
DESKPILOT_WORKBOOK = "tests/workbook/xl/workbook.xml"


def fixture_git(repo: Path, *args: str) -> str:
    """Run Git using the isolated fixture's configuration."""
    git_env = {key: value for key, value in os.environ.items() if not key.upper().startswith("GIT_")}
    git_env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
    result = subprocess.run(["git", *args], cwd=repo, env=git_env, check=True, capture_output=True, text=True)
    return result.stdout.strip()


def make_repo_with_policy(
    tmp: Path, gates: Sequence[str] | None, *, auto_resolve_merge_conflicts: bool = True,
) -> Path:
    """Create a Git repo at tmp/repo with a local Baton config and RFC.

    Pass None to omit require_human_approval_at. Arrays are written verbatim
    so callers can exercise migration through the real config loader.
    """
    repo = tmp / "repo"
    baton = repo / ".baton"
    baton.mkdir(parents=True)
    (repo / ".gitignore").write_text(".baton/\n", encoding="utf-8")
    (baton / "00_RFC.md").write_text(
        "# Approval policy fixture\n\n"
        "## Goals\n\nBuild the work specified in the test plan.\n\n"
        "## Constraints\n\nFollow the paths and verification commands in the test plan.\n\n"
        "## Verification & Acceptance Criteria\n\n1. The candidate passes its mechanical gates.\n\n"
        "```bash\ngit diff --check\n```\n",
        encoding="utf-8",
    )
    policies = "[policies]\n"
    if gates is not None:
        policies += f"require_human_approval_at = {json.dumps(list(gates), ensure_ascii=False)}\n"
    if not auto_resolve_merge_conflicts:
        policies += "auto_resolve_merge_conflicts = false\n"
    command = [sys.executable, "-c", "raise SystemExit('Expected a test stub for _invoke_role')"]
    config = [
        "[daemon]\nprevent_sleep_windows = false",
        "[notifications]\nenabled = false",
        "[pricing]\nauto_sync = false",
        policies.rstrip(),
        f"[providers.stub]\ncommand = {json.dumps(command, ensure_ascii=False)}",
        *(f'[roles.{role}]\nprovider = "stub"\nmodel = "fixture"' for role in _ROLES),
    ]
    (baton / "baton.toml").write_text("\n\n".join(config) + "\n", encoding="utf-8")

    fixture_git(repo, "init", "-b", "main")
    fixture_git(repo, "config", "--local", "user.name", "VibeBaton Policy Test")
    fixture_git(repo, "config", "--local", "user.email", "approval-policy-test@vibebaton.local")
    fixture_git(repo, "config", "--local", "commit.gpgsign", "false")
    fixture_git(repo, "add", "--", ".gitignore")
    fixture_git(repo, "commit", "-m", "Initialize approval policy fixture")
    return repo


def make_deskpilot_repo(
    tmp: Path, gates: Sequence[str] | None = None, *, auto_resolve_merge_conflicts: bool = True,
) -> Path:
    """Seed a Git repo with the adapter, workbook, RFC, and executable JSON gate."""
    fixture = Path(__file__).parent / "fixtures" / "approval_policy" / "deskpilot"
    repo = make_repo_with_policy(tmp, gates, auto_resolve_merge_conflicts=auto_resolve_merge_conflicts)
    shutil.copytree(fixture / "repo", repo, dirs_exist_ok=True)
    shutil.copyfile(fixture / "RFC.md", repo / ".baton" / "00_RFC.md")
    fixture_git(repo, "add", ".")
    fixture_git(repo, "update-index", "--chmod=+x", "scripts/verify_json.py")
    fixture_git(repo, "commit", "-m", "Add DeskPilot workbook fixture")
    return repo


def deskpilot_plan() -> PlanDAG:
    """M1-T05 owns the case JSON; workbook integration requires the shared adapter."""
    json_gate = f'"{sys.executable}" scripts/verify_json.py {DESKPILOT_CASE}'
    task = TaskSpec(
        "M1-T05", "Add the OOXML workbook case",
        allowed_paths=[DESKPILOT_CASE],
        acceptance_criteria=[
            "1. The case JSON parses and declares the expected calculation mode.",
            "2. The adapter rejects a workbook whose calculation mode differs from the case expectation.",
        ],
        verify_cmd=json_gate,
    )
    return PlanDAG("v1", "M", [MilestoneSpec("M1", "Workbook assertions", gate_commands=[json_gate], tasks=[task])])


def _stub_result(text: str) -> tuple[CLIResult, str]:
    result = CLIResult(status="ok", exit_code=0, stdout=text, stderr="", duration_sec=0, command=["stub"])
    return result, "stub:fixture"


def stub_executor(files: Mapping[str, str], *retry_files: Mapping[str, str]) -> AsyncMock:
    """Write worktree-relative files, optionally scripting a different output per attempt."""
    attempts = iter((files, *retry_files))

    async def invoke(*, workdir: Path, **_: object) -> tuple[CLIResult, str]:
        current = next(attempts) if retry_files else files
        for relative_path, content in current.items():
            path = workdir / relative_path
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
        return _stub_result("Work complete")

    return AsyncMock(side_effect=invoke)


def stub_reviewer(*verdicts: Mapping[str, object]) -> AsyncMock:
    """Return each scripted review in order and record the prompts in await_args_list."""
    return AsyncMock(side_effect=[_stub_result(json.dumps(dict(verdict))) for verdict in verdicts])


def events_of_kind(store: StateStore, run_id: str, kind: str) -> list[dict[str, Any]]:
    """Return the full stream for one event kind in insertion order, with decoded payloads."""
    return [
        {**event, "payload": json.loads(event["payload_json"])}
        for event in store.get_events(run_id, limit=-1)
        if event["kind"] == kind
    ]


def assert_event_payloads(
    case: TestCase,
    store: StateStore,
    run_id: str,
    kind: str,
    expected: Sequence[Mapping[str, object]],
) -> None:
    """Assert the complete ordered payload sequence for one event kind."""
    case.assertEqual([event["payload"] for event in events_of_kind(store, run_id, kind)], list(expected))
