"""整期用量与停车状态。派发前核对预占，完成后才触发提醒和停车。"""
from __future__ import annotations

import asyncio
import json
from dataclasses import asdict
from decimal import Decimal
from traceback import walk_tb
from typing import Any

from .cli_runner import CLIResult, _start_cli_process, run_provider_cli
from .config import ProviderConfig
from .unattended import PhaseLimits, SNAPSHOT_EVENT, UnattendedSnapshot
from .unattended_limits import METRICS, Coverage, Event, Run, _reworks, lineage_usage


async def wait_for_settlement(store, run_id: str, calls: dict[asyncio.Future, str]) -> None:
    """A pending local startup might refund the last slot. The transaction still arbitrates across processes."""
    while pending := [future for future, owner in calls.items() if owner == run_id]:
        state = phase_state(store.get_events(run_id, limit=-1))
        if not state["hits"] or state["limit_pause"]:
            return
        await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)


def interruption_kind(exc: BaseException) -> str:
    """Only refund OS errors in the actual CLI adapter before either launch frame acquired a process."""
    if not isinstance(exc, OSError):
        return "interrupted"
    adapter = run_provider_cli.__code__
    preparing = False
    for frame, _ in walk_tb(exc.__traceback__):
        code = frame.f_code
        if code is not adapter and code is not _start_cli_process.__code__:
            continue
        # Fail closed if a future adapter no longer exposes the process binding.
        if "proc" not in code.co_varnames + code.co_cellvars or "proc" in frame.f_locals:
            return "interrupted"
        if code is adapter:
            preparing = True
    return "startup_error" if preparing else "interrupted"


def is_launch_rejection(provider: ProviderConfig, res: CLIResult) -> bool:
    """Require positive evidence of a local rejection before releasing a reservation."""
    if provider.type == "http":
        from .http_provider import HTTPNotSent

        return isinstance(res, HTTPNotSent)
    return (res.status == "error" and not res.command and res.exit_code in (-1, 2)
            and not res.failure_kind and not res.duration_sec)


async def invoke_with_receipt(invoke, provider, marked, **options) -> CLIResult:
    """Preserve usage on HTTP failures and CLI cancellation for metered dispatches only."""
    if marked:
        options["meter_http" if provider.type == "http" else "meter_cli"] = True
    return await invoke(provider, **options)


def completion_payload(res: CLIResult, provider: ProviderConfig, model: str, role: str) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "role": role, "provider": provider.name, "model": model,
        "duration_sec": round(float(res.duration_sec), 3), "status": res.status, "exit_code": res.exit_code,
    }
    has_cli_usage = provider.type != "http" and any((res.prompt_tokens, res.completion_tokens, res.cached_tokens))
    for key in ("prompt_tokens", "completion_tokens", "cached_tokens"):
        if has_cli_usage or getattr(res, key) > 0:
            payload[key] = getattr(res, key)
    if res.cost_usd is not None:
        payload["cost_usd"] = res.cost_usd
    return payload


def unchanged_attempts(events, history, state, item, not_started) -> list[dict[str, Any]]:
    """Only expose the preceding gate after a settled, unchanged run of writer attempts."""
    from .report import unstarted_call

    receipts, completed = {}, {}
    for event in events:
        kind = event["kind"]
        if kind not in ("role_completed", "repair_routing", "phase_repair_unchanged"):
            continue
        data = json.loads(event["payload_json"])
        if kind == "repair_routing":
            if data.get("phase") != "result" or not data.get("unchanged") and data.get("reason") != "verified_unchanged":
                continue
        if key := data.get("call_id"):
            index = completed if kind == "role_completed" else receipts
            index[key] = None if key in index else data
    calls = []
    executed = False
    node = state.node
    for event in reversed(history):
        if event["kind"] != "role_invoked":
            break
        call = json.loads(event["payload_json"])
        if (call.get("purpose") != node.node_kind + "_repair" or call.get("target_id") != node.target_id
                or call.get("cycle") != state.cycle or call.get("candidate_id") != item.input_candidate.candidate_id
                or call.get("round") != item.round or call.get("review_id") != item.trigger_review_id):
            break
        proof, result = receipts.get(call["call_id"]), completed.get(call["call_id"])
        if not result or not call.items() <= result.items():
            return []
        if state.node.node_kind == "task" and result.get("failure_kind") == "interrupted":
            # Cancelled by a pause. The next attempt gets the sealed input in a checkout of its own.
            executed = True
            calls.append(call)
            continue
        if not proof and not item.issue_ids:
            proof = result  # restoring the checkout proves that an ordinary fix left nothing behind
        if not proof:
            return []
        status = proof["status"]
        failure = result.get("failure_kind")
        if (status != (failure if item.issue_ids and failure in not_started else result["status"])
                or status not in (*not_started, "auth_failed", "rate_limited", "error", "timeout", "stalled")
                or not item.issue_ids and status not in ("auth_failed", "rate_limited")):
            return []
        executed |= not unstarted_call(call, result, allow_auth=True)
        calls.append(call)
    if not executed:
        return []
    del history[-len(calls):]
    return calls[::-1]


def phase_state(events: list[Event], snapshot: UnattendedSnapshot | None = None) -> dict[str, Any]:
    """修订只累计父运行结转值和本次事件。hits 含预占，reached 仅反映结算。"""
    events = sorted({e["id"]: e for e in events}.values(), key=lambda e: e["id"])
    marker, = [e for e in events if e["kind"] == SNAPSHOT_EVENT]
    snapshot = snapshot or UnattendedSnapshot.from_dict(json.loads(marker["payload_json"]))
    warning, limits = asdict(snapshot.warning), asdict(snapshot.limits)
    settled: list[Event] = []
    # A run launched by v1.4.0 keeps the count its stop line was set for.
    version = next((json.loads(e["payload_json"]).get("rework_metering", 1) for e in events if e["kind"] == "run_created"), 1)
    current = lineage_usage([Run(events)], settled=settled, version=version)
    inherited = {}
    warned = set()
    required = set()
    pause = None
    limit_id = marker["id"]
    for event in events:
        kind = event["kind"]
        if kind == "phase_usage_inherited":
            inherited = json.loads(event["payload_json"])
            warned.update(inherited["warned"])
        elif kind == "limit_warning":
            warned.add(json.loads(event["payload_json"])["limit"])
        elif kind == "phase_limits_updated":
            patch = json.loads(event["payload_json"])
            limits = asdict(PhaseLimits(**patch["limits"]))
            warning = asdict(PhaseLimits(**patch.get("warning", warning)))
            limit_id, pause = event["id"], None
        elif kind == "limit_reached":
            pause = dict(json.loads(event["payload_json"]), event_id=event["id"],
                         created_at=event["created_at"], message=event.get("message", ""))
            required.update(pause["hits"])
        elif kind in ("run_resumed", "role_invoked") and not pause:
            required.clear()

    prior = inherited.get("usage", {})
    previous = prior.get("coverage", {})
    coverage = Coverage(current.coverage.reported + previous.get("reported", 0),
                        current.coverage.completed + previous.get("completed", 0))
    cost = (current.reported_cost_usd or Decimal(0)) + Decimal(str(prior.get("reported_cost_usd") or 0))
    seconds = current.model_minutes * 60 + Decimal(str(prior.get("model_duration_sec", 0)))
    usage = dict(invocations=current.invocations + prior.get("invocations", 0),
                 model_duration_sec=float(seconds), model_minutes=float(seconds / 60),
                 reported_cost_usd=float(cost) if coverage.reported else None,
                 reworks=(current.reworks or 0) + prior.get("reworks", 0),
                 unreported_cost_invocations=coverage.completed - coverage.reported,
                 coverage=dict(coverage._asdict(), rate=coverage.rate))
    pending = current.invocations - len(settled)
    paid = {"invocations": usage["invocations"] - pending,
            "model_minutes": seconds / 60, "reported_cost_usd": cost,
            "reworks": (prior.get("reworks", 0) + (_reworks(events, settled, version) or 0)
                        if pending else usage["reworks"])}
    hits, warnings, reached = [], {}, {}
    for metric, unit in zip(METRICS, ("invocations", "minutes", "usd", "reworks")):
        key = "max_" + metric
        actual = usage[metric]
        if actual is None:
            continue
        value = paid[metric]
        measured = float(value) if isinstance(value, Decimal) else value
        if warning[key] and value >= Decimal(str(warning[key])) and key not in warned:
            warnings[key] = measured
        stop = Decimal(str(limits[key]))
        if stop and (actual if metric in ("invocations", "reworks") else value) >= stop:
            hits.append(key)
            if value >= stop:
                reached[key] = dict(limit=key, limit_value=limits[key], measured_value=measured, unit=unit)
    return dict(had_limits_event=False, limits=limits, limits_event_id=limit_id, baseline_event_id=0,
                usage=usage, reached=next(iter(reached.values()), None), limit_pause=pause,
                hits=hits, settled_hits=list(reached), pending=pending, required=sorted(required.union(hits)),
                warning=warning, warnings=warnings, warned=sorted(warned),
                history_coverage=dict(snapshot.history_coverage._asdict(), rate=snapshot.history_coverage.rate))
