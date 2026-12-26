"""第 5 节的整期计量。按运行 ID 传入单个项目的记录，包含已归档的根运行。"""
from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal
from math import ceil
from statistics import median
from typing import Any, Mapping, NamedTuple, Sequence

from .review_repair import Contract, select_contract

Event = dict[str, Any]
METRICS = ("invocations", "model_minutes", "reported_cost_usd", "reworks")


@dataclass(frozen=True)
class Run:
    """运行字段与该运行的完整事件，对应 StateStore.get_events(run_id, limit=-1)。"""
    events: Sequence[Event]
    parent_run_id: str | None = None
    status: str = "RUNNING"
    finished_at: float | None = None
    abnormal: bool = False


class Coverage(NamedTuple):
    """只统计已结算调用，报告零元仍算已报，在途预占不参与。"""
    reported: int
    completed: int

    @property
    def rate(self) -> float | None:
        return self.reported / self.completed if self.completed else None


class Usage(NamedTuple):
    invocations: int
    model_minutes: Decimal
    reported_cost_usd: Decimal | None
    reworks: int | None
    coverage: Coverage


class Limit(NamedTuple):
    warn: int
    stop: int | None


class Recommendation(NamedTuple):
    limits: dict[str, Limit]
    coverage: Coverage


def is_first_run(runs: Mapping[str, Run], parent_run_id: str | None = None) -> bool:
    """在创建前判定。根运行落库后，失败、归档或请求重放都不返还首次资格。"""
    return parent_run_id is None and not any(r.parent_run_id is None for r in runs.values())


def _reworks(events: list[Event], calls: list[Event], version: int = 2) -> int | None:
    """按退回后的逻辑写入轮次计数，独立于 v1 的节点修复额度。"""
    from .report import _parse_json_payload, _REPAIR_PURPOSES

    counted = {p.get("call_id") for p in calls}
    manual = set()
    void_rounds = set()
    void_calls = set()
    void_writes = set()
    milestone_starts = {}
    heals = {}
    writes = {}
    known = False
    for event in events:
        kind = event["kind"]
        if kind not in ("run_created", "failure_retried", "repair_heal_voided", "repair_round_voided",
                        "milestone_fix_round_voided", "role_invoked"):
            continue
        p = _parse_json_payload(event.get("payload_json"))
        if kind == "run_created":
            known = select_contract(p) == Contract.V1
        elif kind == "failure_retried" and p.get("source", "human") == "human":
            for kind_name in ("task", "milestone"):
                manual.update((kind_name, target, event["id"]) for target in p.get(kind_name + "_ids", ()))
        elif kind == "repair_heal_voided":
            void_calls.update(p.get("call_ids") or [p["call_id"]])
        elif kind == "repair_round_voided":
            void_rounds.add((p["node_kind"], p["target_id"], p["cycle"], p["round"]))
        elif kind == "milestone_fix_round_voided":
            # 写到一半中断时，作废事件引用首派 ID。里程碑的额度序号可能和写入轮次不同。
            if write := milestone_starts.get(p.get("call_id")):
                void_writes.add(write)
        elif kind == "role_invoked" and p.get("purpose") in ("task_execute", *_REPAIR_PURPOSES):
            known = True
            node = (p.get("node_kind", "task"), p["target_id"], p["cycle"])
            cid = p["call_id"]
            if p["purpose"] == "task_execute":
                # 备用、冷却重派和断点续派共用 <task>_exec_N，只额外附加 _call_K。
                logical = re.sub(r"_call_\d+$", "", p["artifact_key"])
                key = (*node, logical)
            else:
                if p["round"] == 0 and not (node[0] == "milestone" and p.get("decision_kind") == "deferral"):
                    continue
                key = (*node, p["round"])
                # 每次机械自愈只有首派带标志。即使首派退回，同轮备用仍沿用这个边界。
                if p.get("self_heal"):
                    heals[key] = cid
            write = (key, heals.get(key))
            if p["purpose"] == "milestone_repair" and (p.get("attempt") == 1 or p.get("self_heal")):
                milestone_starts[cid] = write
            if cid in counted:
                writes[cid] = write
    if not known:
        return None
    rounds = {(key, heal) for cid, (key, heal) in writes.items()
              if cid not in void_calls and key not in void_rounds}
    rounds.difference_update(void_writes)
    # 里程碑没有首次执行，除了第 0 轮挂账，第一次写入就是返修。version 1 是 v1.4.0 发车的运行，照旧不计这一次。
    free = {key[:3] for key, _ in rounds if version == 1 or key[0] == "task" or key[3] == 0} - manual
    return len(rounds) - len(free)


def _chain(runs: Mapping[str, Run], run_id: str) -> list[Run]:
    chain = []
    seen = set()
    while True:
        if run_id in seen:
            raise ValueError("修订链存在循环")
        seen.add(run_id)
        if run_id not in runs:
            raise ValueError(f"修订链缺少运行 {run_id}")
        run = runs[run_id]
        chain.append(run)
        if run.parent_run_id is None:
            return chain[::-1]
        run_id = run.parent_run_id


def lineage_usage(chain: Sequence[Run], *, settled: list[Event] | None = None, version: int = 2) -> Usage:
    """已由 get_run_lineage_chain 取齐祖先时，直接累计各运行的事件。"""
    # report 依赖 db，事务内计量时延迟导入以避免循环依赖。
    from .report import _meter_usage

    invocations = reported = completed = 0
    seconds = cost = Decimal(0)
    reworks = []
    for run in chain:
        by_id = {e["id"]: e for e in run.events}
        events = [by_id[i] for i in sorted(by_id)]
        meter, _, amount, calls = _meter_usage(events, 0, settled=settled if settled is not None else [])
        invocations += meter["invocations"]
        # 回执精度为毫秒。保留秒数，避免浮点累加误差在整分钟处被向上取整。
        seconds += Decimal(str(meter["model_duration_sec"]))
        cost += amount
        receipts = meter["completed"]
        completed += receipts
        reported += receipts - meter["unreported_cost_invocations"]
        count = _reworks(events, calls, version)
        if count is not None:
            reworks.append(count)
    return Usage(invocations, seconds / 60, cost if reported else None,
                 sum(reworks) if reworks else None, Coverage(reported, completed))


def chain_usage(runs: Mapping[str, Run], run_id: str) -> Usage:
    """按父运行关系累计到当前运行，忽略 limits_in_force 和提交 SHA。"""
    return lineage_usage(_chain(runs, run_id))


class Sample(NamedTuple):
    finished_at: float
    run_id: str
    value: Decimal | int


def recommend_limit(samples: Sequence[Sample], reference: int, floor: int = 1) -> Limit:
    """单项推荐，每条有效链取一个样本。完工时间相同时按末端运行 ID 升序。"""
    if not samples:
        return Limit(reference, None)
    recent = sorted(samples, key=lambda s: (-s.finished_at, s.run_id))[:12]
    if len(recent) == 12:
        for extreme in (max, min):
            value = extreme(s.value for s in recent)
            recent.remove(min(s for s in recent if s.value == value))
    weighted = [(s.value, 2 ** (-i / 3)) for i, s in enumerate(recent[:10])]
    threshold = 0.9 * sum(w for _, w in weighted)
    cumulative = 0.0
    for value, weight in sorted(weighted):
        cumulative += weight
        if cumulative >= threshold:
            break
    base = Decimal(value)
    if len(weighted) >= 5:
        base = min(base, 2 * median(Decimal(v) for v, _ in weighted))
    base = max(Decimal(floor), base)
    stop = ceil(2 * base)
    return Limit(min(stop - 1, ceil(6 * base / 5)), stop)


def recommend(runs: Mapping[str, Run], size: str | None = None) -> Recommendation:
    """只选末端已完工的链，为新根运行推荐上限。历史无标记链同样参与。"""
    from .unattended import REFERENCE

    parents = {r.parent_run_id for r in runs.values()}
    samples: dict[str, list[Sample]] = {metric: [] for metric in METRICS}
    reported = completed = 0
    for rid, run in runs.items():
        if rid in parents or run.status != "COMPLETED" or run.finished_at is None:
            continue
        chain = _chain(runs, rid)
        if any(r.abnormal for r in chain):
            continue
        usage = lineage_usage(chain)
        reported += usage.coverage.reported
        completed += usage.coverage.completed
        for metric in METRICS:
            value = getattr(usage, metric)
            if value is not None:
                samples[metric].append(Sample(run.finished_at, rid, value))
    refs = REFERENCE.get(size, REFERENCE["medium"])
    limits = {m: recommend_limit(samples[m], getattr(refs, f"max_{m}"), 3 if m == "reworks" else 1)
              for m in METRICS}
    return Recommendation(limits, Coverage(reported, completed))
