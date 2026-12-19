"""无人值守发车契约。只有创建事务写入的快照能启用整期规则。"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any

from .approval_policy import ApprovalPolicy, resolve_launch_policy
from .config import BatonConfig, LimitSettings, _parse_limits, find_config_path, load_config

SNAPSHOT_EVENT = "unattended_snapshot"


@dataclass(frozen=True)
class PhaseLimits:
    """沿用 LimitSettings 的单位和校验。停车线为零表示该项只提醒。"""

    max_invocations: int
    max_model_minutes: float
    max_reported_cost_usd: float
    max_reworks: int

    def __post_init__(self) -> None:
        values = asdict(self)
        reworks = values.pop("max_reworks")
        if type(reworks) is not int or reworks < 0:
            raise ValueError("Invalid max_reworks. Expected a whole number >= 0.")
        _parse_limits(values)


NO_LIMITS = PhaseLimits(**asdict(LimitSettings()), max_reworks=0)
REFERENCE: dict[str | None, PhaseLimits] = {
    "small": PhaseLimits(15, 90, 20, 6),
    "medium": PhaseLimits(80, 700, 45, 18),
    "large": PhaseLimits(230, 2300, 250, 80),
}


@dataclass(frozen=True)
class UnattendedSnapshot:
    metering_version: int
    confirm_node_budget: bool
    use_recommended_limits: bool
    pause_after_plan: bool
    auto_apply: bool
    approval_policy: ApprovalPolicy
    warning: PhaseLimits
    limits: PhaseLimits
    first_run: bool = False

    def __post_init__(self) -> None:
        if type(self.metering_version) is not int or self.metering_version != 1:
            raise ValueError("Unsupported unattended metering version.")
        if not isinstance(self.warning, PhaseLimits) or not isinstance(self.limits, PhaseLimits):
            raise ValueError("Expected immutable phase limits.")
        if self.first_run and self.limits != NO_LIMITS:
            raise ValueError("The first launch only has warning thresholds.")
        if not isinstance(self.approval_policy, ApprovalPolicy) or "final_merge" not in self.approval_policy.gates:
            raise ValueError("Expected an approval policy with final_merge.")
        switches = self.confirm_node_budget, self.use_recommended_limits, self.pause_after_plan, self.first_run
        if self.auto_apply is not True or any(type(value) is not bool for value in switches):
            raise ValueError("Invalid unattended switches.")

    def to_dict(self) -> dict[str, Any]:
        return {**asdict(self), "approval_policy": self.approval_policy.to_dict()}

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> UnattendedSnapshot:
        try:
            data = {**payload}
            data["approval_policy"] = ApprovalPolicy.from_dict(data["approval_policy"])
            for key in ("warning", "limits"):
                data[key] = PhaseLimits(**data[key])
            return cls(**data)
        except (KeyError, TypeError) as exc:
            raise ValueError("Invalid unattended_snapshot.") from exc


def launch_snapshot(
    config: BatonConfig, approval_policy: ApprovalPolicy | None = None, *,
    pause_after_plan: bool = False, size: str | None = None, first_run: bool = False,
    warning: PhaseLimits | None = None, limits: PhaseLimits = NO_LIMITS,
) -> UnattendedSnapshot | None:
    """仅用于根运行。发车方传入本期审批和额度，缺省按项目关卡和无样本规则处理。"""
    settings = config.unattended
    if not settings.enabled:
        return None
    if size is not None and (not isinstance(size, str) or size not in REFERENCE):
        raise ValueError("lineup.size must be small, medium or large")
    if approval_policy is None or approval_policy.source == "legacy_interactive":
        approval_policy = resolve_launch_policy("overnight", None, config.policies.require_human_approval_at)
    return UnattendedSnapshot(
        metering_version=1, confirm_node_budget=settings.confirm_node_budget,
        use_recommended_limits=settings.use_recommended_limits, pause_after_plan=pause_after_plan,
        auto_apply=True, approval_policy=approval_policy,
        warning=warning or REFERENCE.get(size, REFERENCE["medium"]), limits=limits, first_run=first_run,
    )


def root_snapshot(
    conn: sqlite3.Connection, repo: Path, run_id: str, cfg: BatonConfig | None,
    policy: ApprovalPolicy | None, selection: dict[str, Any],
) -> UnattendedSnapshot | None:
    """在插入根运行的事务中判定首次资格，失败、归档和旧运行仍占用资格。"""
    cfg = cfg or load_config(find_config_path(repo))
    if not cfg.unattended.enabled:
        return None
    first = conn.execute(
        "SELECT 1 FROM runs WHERE repo_path = ? AND parent_run_id IS NULL AND id != ? LIMIT 1",
        (str(repo.resolve()), run_id),
    ).fetchone() is None
    lineup = selection.get("lineup")
    size = lineup.get("size") if isinstance(lineup, dict) else None
    return launch_snapshot(cfg, policy, pause_after_plan=selection.get("pause_after_plan", False),
                           size=size, first_run=first)


def read_snapshot(conn: sqlite3.Connection, run_id: str) -> UnattendedSnapshot | None:
    """在调用方的事务内读取。重复或损坏的标记不能降级为旧运行。"""
    rows = conn.execute(
        "SELECT payload_json FROM events WHERE run_id = ? AND kind = ? LIMIT 2", (run_id, SNAPSHOT_EVENT)
    ).fetchall()
    if len(rows) > 1:
        raise ValueError("Duplicate unattended_snapshot.")
    return UnattendedSnapshot.from_dict(json.loads(rows[0][0])) if rows else None


def inherit_snapshot(
    parent: UnattendedSnapshot | None, baseline: ApprovalPolicy, *, limits: PhaseLimits | None = None,
) -> UnattendedSnapshot | None:
    """使用库内解析的继承基线和人工调整后的有效上限，项目设置与升档授权不参与继承。"""
    if parent is None:
        return None
    return replace(parent, approval_policy=baseline, limits=limits or parent.limits, first_run=False)
