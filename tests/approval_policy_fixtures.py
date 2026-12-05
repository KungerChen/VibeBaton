"""Offline repository, model, and event fixtures for approval policy tests."""

from __future__ import annotations

import json
import os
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

_ROLES = (
    "tactical_planner",
    "critical_executor",
    "bulk_worker",
    "micro_orchestrator",
    "milestone_reviewer",
    "brainstorm_and_final_gate",
)


def make_repo_with_policy(tmp: Path, gates: Sequence[str] | None) -> Path:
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

    git_env = {key: value for key, value in os.environ.items() if not key.upper().startswith("GIT_")}
    git_env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")

    def git(*args: str) -> None:
        subprocess.run(["git", *args], cwd=repo, env=git_env, check=True, capture_output=True)

    git("init", "-b", "main")
    git("config", "--local", "user.name", "VibeBaton Policy Test")
    git("config", "--local", "user.email", "approval-policy-test@vibebaton.local")
    git("config", "--local", "commit.gpgsign", "false")
    git("add", "--", ".gitignore")
    git("commit", "-m", "Initialize approval policy fixture")
    return repo


def _stub_result(text: str) -> tuple[CLIResult, str]:
    result = CLIResult(status="ok", exit_code=0, stdout=text, stderr="", duration_sec=0, command=["stub"])
    return result, "stub:fixture"


def stub_executor(files: Mapping[str, str]) -> AsyncMock:
    """Return an _invoke_role mock that writes the supplied worktree-relative files."""
    async def invoke(*, workdir: Path, **_: object) -> tuple[CLIResult, str]:
        for relative_path, content in files.items():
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
