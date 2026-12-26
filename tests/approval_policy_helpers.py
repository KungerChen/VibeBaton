"""审批决策和清理后重跑共用的 DeskPilot 测试环境。"""

from __future__ import annotations

import json
import tempfile
import unittest
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

from tests import repair_fixtures as fx
from tests.approval_policy_fixtures import (
    DESKPILOT_CASE,
    events_of_kind,
    make_deskpilot_repo,
    stub_executor,
    stub_reviewer,
)
from vibebaton.approval_policy import resolve_launch_policy
from vibebaton.cli_runner import CLIResult
from vibebaton.config import HotReloadConfig
from vibebaton.db import StateStore
from vibebaton.engine import OrchestrationEngine
from vibebaton.schemas import PlanDAG

_PASS = {"verdict": "PASS", "summary": "The workbook case meets its contract."}
_AMENDMENT = {"verdict": "PLAN_AMENDMENT", "summary": "Changing the adapter requires separate approval."}
_FIRST_CASE = '{"worksheet_names": ["Summary"], "calculation_mode": "auto"}'
_NEW_CASE = '{"worksheet_names": ["Summary", "Data"], "calculation_mode": "auto"}'


def rerun_roles() -> tuple[AsyncMock, AsyncMock, Callable[..., Awaitable[tuple[CLIResult, str]]]]:
    """为单任务审批前后两次执行创建独立的角色替身。"""
    worker = stub_executor({DESKPILOT_CASE: _FIRST_CASE}, {DESKPILOT_CASE: _NEW_CASE})
    reviewer = stub_reviewer(_AMENDMENT, _PASS)
    milestone_review = stub_reviewer(_PASS)

    async def invoke(*, role_name: str, **kwargs: object) -> tuple[CLIResult, str]:
        return await {
            "bulk_worker": worker, "micro_orchestrator": reviewer, "milestone_reviewer": milestone_review,
        }[role_name](**kwargs)

    return worker, reviewer, invoke


class ApprovalEngineCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.repo = make_deskpilot_repo(self.root)
        self.config = self.repo / ".baton" / "baton.toml"
        self.reopen_engine()

    def reopen_engine(self) -> None:
        self.store = StateStore(self.repo / ".baton" / "state.sqlite")
        self.engine = OrchestrationEngine(self.repo, HotReloadConfig(self.config), self.store)

    def start(self, plan: PlanDAG) -> str:
        plan_path = self.repo / ".baton" / "plan.json"
        plan_path.write_text(json.dumps(plan.to_dict()), encoding="utf-8")
        policy = resolve_launch_policy("overnight", "step_by_step", ())
        run_id = self.engine.create_run(self.repo / ".baton" / "00_RFC.md", plan_path=plan_path, approval_policy=policy)
        # 这两组审批场景都要按旧契约重建候选提交。
        return fx.legacy_sample(self.store, run_id)

    def events(self, run_id: str, kind: str) -> list[dict[str, Any]]:
        return events_of_kind(self.store, run_id, kind)

    def task_receipts(self, run_id: str, task_id: str | None = None) -> list[dict[str, Any]]:
        return [
            event for event in self.events(run_id, "gate_receipt")
            if event["payload"]["scope"] == "task" and (task_id is None or event["task_id"] == task_id)
        ]
