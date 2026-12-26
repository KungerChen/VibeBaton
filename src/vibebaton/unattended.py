"""无人值守发车契约。只有创建事务写入的快照能启用整期规则。"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any

from .approval_policy import ApprovalPolicy, resolve_launch_policy
from .config import BatonConfig, LimitSettings, UnattendedSettings, _parse_limits, find_config_path, load_config
from .unattended_limits import METRICS, Coverage, Run, is_first_run, recommend

SNAPSHOT_EVENT = "unattended_snapshot"
WIRE = {("rework" if m == "reworks" else m): m for m in METRICS}


class PreviewChanged(ValueError):
    """The confirmed launch no longer matches the project ledger."""

_UNATTENDED_RESUME = {
    "waiting_human": "无人值守不会替你处理这一项。请在 Studio 处理这条决策，处理前不会自动派发。",
    "paused": "暂停后任何自动机制都不会恢复。若整期上限已触顶，请把所有触顶项的上限调到高于实际用量，再在 Studio 续跑。",
    "failed": "无人值守不会自动重试。请在 Studio 查看保留的诊断，再决定人工重试或放弃。",
    "ready_for_final_gate": "合并始终由人确认。请在验收页核对「中途发生了什么」后合并。",
}


def unattended_message(category: str, message: str, action_hint: str) -> tuple[str, str]:
    """带标记运行的停下提醒：保留具体原因，附上可执行的恢复方式。只由调用方对带标记的运行调用。"""
    resume = _UNATTENDED_RESUME.get(category)
    if resume is None:
        return message, action_hint
    reason = message.strip() or "未记录具体原因"
    return f"无人值守运行已停下：{reason}", " ".join(part for part in (resume, action_hint.strip()) if part)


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
    history_coverage: Coverage = Coverage(0, 0)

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
        return {**asdict(self), "approval_policy": self.approval_policy.to_dict(),
                "history_coverage": self.history_coverage._asdict()}

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> UnattendedSnapshot:
        try:
            data = {**payload}
            data["history_coverage"] = Coverage(**data.get("history_coverage", {"reported": 0, "completed": 0}))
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


_HISTORY_EVENT_KINDS_SQL = (
    "('run_created','failure_retried','role_invoked','role_completed','panel_member_completed',"
    "'panel_synthesized','repair_round_voided','repair_heal_voided','milestone_fix_round_voided',"
    "'unattended_abnormal')"
)


def project_history(conn: sqlite3.Connection, repo: Path, exclude: str | None = "") -> dict[str, Run]:
    """按运行读取项目历史，保留已归档和被取代的父运行。"""
    repo_str = str(repo.resolve())
    if exclude:
        run_where, params = "repo_path=? AND id!=?", (repo_str, exclude)
        join_where = "r.repo_path=? AND r.id!=?"
    else:
        run_where, params = "repo_path=?", (repo_str,)
        join_where = "r.repo_path=?"
    run_rows = conn.execute(
        f"SELECT id,parent_run_id,status,finished_at FROM runs WHERE {run_where}",
        params,
    ).fetchall()
    if not run_rows:
        return {}
    events_by_run: dict[str, list[dict[str, Any]]] = {}
    for run_id, event_id, kind, payload_json in conn.execute(
        "SELECT e.run_id,e.id,e.kind,e.payload_json FROM runs r "
        "JOIN events e ON e.run_id=r.id "
        f"WHERE {join_where} AND e.kind IN {_HISTORY_EVENT_KINDS_SQL} "
        "ORDER BY e.run_id, e.id",
        params,
    ):
        events_by_run.setdefault(run_id, []).append(
            {"id": event_id, "kind": kind, "payload_json": payload_json}
        )
    runs: dict[str, Run] = {}
    for rid, parent, status, finished in run_rows:
        events = events_by_run.get(rid, [])
        abnormal = next(
            (json.loads(e["payload_json"])["abnormal"] for e in reversed(events)
             if e["kind"] == "unattended_abnormal"),
            False,
        )
        runs[rid] = Run(events, parent, status, finished, abnormal)
    return runs


def patch_lines(warning: dict, limits: dict, patch: dict) -> tuple[PhaseLimits, PhaseLimits]:
    if not isinstance(patch, dict) or not patch or patch.keys() - WIRE.keys():
        raise ValueError("Expected a non-empty phase metric patch")
    for metric, pair in patch.items():
        if not isinstance(pair, dict) or pair.keys() != {"warn", "stop"}:
            raise ValueError("Each phase metric requires warn and stop")
        warn, stop = pair["warn"], pair["stop"]
        if type(warn) not in (int, float) or warn <= 0 or (
            stop is not None and (type(stop) not in (int, float) or stop <= warn)
        ):
            raise ValueError("Require 0 < warn < stop, or null stop")
        key = "max_" + WIRE[metric]
        warning[key], limits[key] = warn, stop or 0
    return PhaseLimits(**warning), PhaseLimits(**limits)


def root_snapshot(
    conn: sqlite3.Connection, repo: Path, run_id: str, cfg: BatonConfig | None,
    policy: ApprovalPolicy | None, selection: dict[str, Any],
) -> UnattendedSnapshot | None:
    """在插入根运行的事务中判定首次资格，失败、归档和旧运行仍占用资格。"""
    cfg = cfg or load_config(find_config_path(repo))
    if "unattended" in selection:
        marker, settings, token = studio_offer(conn, repo, run_id, cfg, policy, selection)
        check_offer(cfg, selection, token)
        return marker if settings.enabled else None
    if not cfg.unattended.enabled:
        return None
    return recommended_snapshot(conn, repo, run_id, cfg, policy, selection)


def recommended_snapshot(
    conn: sqlite3.Connection, repo: Path, run_id: str, cfg: BatonConfig, policy: ApprovalPolicy | None, selection: dict,
) -> UnattendedSnapshot:
    history = project_history(conn, repo, run_id)
    lineup = selection.get("lineup")
    size = lineup.get("size") if isinstance(lineup, dict) else None
    recommendation = recommend(history, size if isinstance(size, str) else None)
    lines = recommendation.limits.values()
    marker = launch_snapshot(cfg, policy, pause_after_plan=selection.get("pause_after_plan", False),
                             size=size, first_run=is_first_run(history), warning=PhaseLimits(*(v.warn for v in lines)),
                             limits=PhaseLimits(*(v.stop or 0 for v in lines)))
    assert marker is not None
    return replace(marker, history_coverage=recommendation.coverage)


def studio_offer(
    conn: sqlite3.Connection, repo: Path, run_id: str, cfg: BatonConfig, policy: ApprovalPolicy | None, selection: dict,
) -> tuple[UnattendedSnapshot, UnattendedSettings, str]:
    options = selection["unattended"]
    if not isinstance(options, dict):
        raise ValueError("Expected unattended options")
    switches = {k: v for k, v in options.items() if k not in ("confirmation", "limits")}
    if switches.keys() - asdict(cfg.unattended).keys() or any(type(v) is not bool for v in switches.values()):
        raise ValueError("Invalid unattended switches")
    settings = replace(cfg.unattended, **switches)
    effective = replace(cfg, unattended=replace(settings, enabled=True))
    base = recommended_snapshot(conn, repo, run_id, effective, policy, selection)
    marker = base
    if "limits" in options:
        warning, limits = patch_lines(asdict(base.warning), asdict(base.limits), options["limits"])
        marker = replace(base, warning=warning, limits=limits)
    return marker, settings, confirmation(cfg, selection["workspace"], settings, base, marker)


def confirmation(*evidence) -> str:
    return hashlib.sha256(repr(evidence).encode()).hexdigest()


def check_offer(cfg: BatonConfig | None, selection: dict, token: str) -> None:
    if not cfg or token != selection["unattended"].get("confirmation") or (
        cfg.source_path and load_config(cfg.source_path) != cfg
    ):
        raise PreviewChanged("Confirm the current phase limits and settings")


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
