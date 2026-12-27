"""Build-in-Public telemetry & self-hosting battle report generator (`baton report`)."""

from __future__ import annotations

import json
import math
import re
import time
from collections import defaultdict, deque
from decimal import Decimal
from pathlib import Path
from typing import Any, NotRequired, TypedDict

from . import pricing
from .blocking import blocked_scope
from .cli_runner import EXECUTABLE_ERRNOS, EXECUTABLE_WINERRORS
from .db import DECISION_DETAIL_KEYS, RunDecision, StateStore
from .evidence import ReviewEvidence, gate_receipt_passed
from .interventions import count_human_interventions
from .review_repair import Contract, NodeKey, NodeState
from .review_separation import excluded_specs
from .unattended import SNAPSHOT_EVENT

_INVOKING_RE = re.compile(r"Invoking\s+([^\s(]+)\s*\(([^/]+)/([^)]+)\)")
_COMPLETED_RE = re.compile(r"Completed\s+([^\s(]+)\s*\(([^/]+)/([^)]+)\)")
_DSH_PROVIDER_REFERENCE_RE = re.compile(
    r"(?<![\w./\\-])dsh_(?:opencode|deepseek)(?![\w-]|\.\w)", re.ASCII,
)
_ACTIVE_STAGE_STATUSES = {"PLANNING", "RUNNING", "IN_PROGRESS", "REVIEWING", "GATE_CHECKING"}
_ACTIVE_TASK_STATUSES = {"RUNNING", "REVIEWING", "GATE_CHECKING", "COOLDOWN"}

PROVIDER_DISPLAY_NAMES: dict[str, str] = {
    "opencode_cli": "OpenCode",
    "dsh_opencode": "DSH",
    "dsh_deepseek": "DSH",
    "claude_sub": "Claude CLI",
    "codex_sub": "Codex CLI",
    "host_native": "Local Host",
}

_STATUS_ZH = {
    "PENDING": "等待中",
    "PLANNING": "规划中",
    "RUNNING": "运行中",
    "PAUSED": "已暂停",
    "WAITING_HUMAN": "等待人工审批",
    "READY_FOR_FINAL_GATE": "等待验收",
    "PASSED": "已通过",
    "COMPLETED": "已完成",
    "FAILED": "已失败",
    "SUPERSEDED": "已被接替",
    "COOLDOWN": "配额冷却中",
    "GATE_CHECKING": "机械门禁检查中",
    "REVIEWING": "逐项评审中",
    "SKIPPED": "已跳过",
}

_TIER_ZH = {
    "critical": "关键",
    "routine": "常规",
}

_ROLE_ZH = {
    "brainstorm_and_final_gate": "L0 架构决策与验收",
    "tactical_planner": "L1 战术规划师",
    "milestone_reviewer": "L1 里程碑架构评审",
    "micro_orchestrator": "L2 逐项评审与编排",
    "critical_executor": "L2 专家重难任务执行器",
    "bulk_worker": "L3 高吞吐主力执行器",
}


def normalize_report_lang(lang: str | None) -> str:
    return "zh" if (lang or "").strip().lower().startswith("zh") else "en"


def display_provider_name(provider: str, lang: str = "en") -> str:
    if provider == "host_native" and normalize_report_lang(lang) == "zh":
        return "本地宿主"
    return PROVIDER_DISPLAY_NAMES.get(provider, provider or "unknown")


def _infer_provider_from_model(model: str) -> str:
    lowered = model.lower()
    if "deepseek" in lowered or "flash" in lowered:
        return "dsh_opencode"
    if any(token in lowered for token in ("opus", "fable", "sonnet", "haiku", "claude")):
        return "claude_sub"
    if "gpt" in lowered or "codex" in lowered or "o1" in lowered or "o3" in lowered:
        return "codex_sub"
    return "unknown"


def _parse_json_payload(raw: str | None) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        loaded = json.loads(raw)
        return loaded if isinstance(loaded, dict) else {}
    except (TypeError, ValueError, RecursionError):
        return {}


class _BillingTelemetry(TypedDict):
    total_prompt_tokens: int
    total_completion_tokens: int
    total_cached_tokens: int
    total_tokens: int
    total_cost_usd: float | None
    has_exact_billing: bool
    # Run telemetry only: every model call counted, and how many of them reported usage (tokens or a cost).
    total_calls: NotRequired[int]
    reported_calls: NotRequired[int]


class _ConflictTelemetry(TypedDict):
    conflicts_detected: int
    conflicts_auto_resolved: int
    conflicts_failed: int


class _TaskTiming(TypedDict):
    duration_sec: float
    started_at: float | None
    is_active: bool


class _RunAttention(TypedDict):
    category: str
    severity: str
    title: str
    message: str
    action_hint: str
    milestone_id: str | None
    task_id: str | None
    created_at: float
    limit: NotRequired[dict[str, Any]]


_BLOCKING_RUN_STATUSES = {"WAITING_HUMAN", "READY_FOR_FINAL_GATE", "FAILED", "PAUSED"}
_ATTENTION_DEFAULTS = {
    "waiting_human": (
        "warning", "Human decision required", "The run is waiting for a human decision.",
        "Review and resolve the blocker in Studio.",
    ),
    "ready_for_final_gate": (
        "info", "Ready for final gate", "All milestones passed and the run is ready for final review.",
        "Open the battle report and review the L0 final gate.",
    ),
    "failed": (
        "error", "Run failed", "The run stopped because of an error.", "Inspect the run events in Studio.",
    ),
    "paused": (
        "warning", "Run paused", "The run was paused by the user or host.", "Resume the run in Studio when ready.",
    ),
    "long_cooldown": (
        "warning", "Provider quota cooldown", "A task is waiting for its provider quota to recover.",
        "The run will retry automatically after the cooldown.",
    ),
}


def _attention_from_event(
    category: str, event: dict[str, Any], payload: dict[str, Any] | None = None,
) -> _RunAttention:
    severity, title, message, action_hint = _ATTENTION_DEFAULTS[category]
    payload = payload or {}
    return {
        "category": category,
        "severity": str(payload.get("severity") or severity),
        "title": str(payload.get("title") or title),
        "message": str(payload.get("message") or event.get("message") or message),
        "action_hint": str(payload.get("action_hint") or action_hint),
        "milestone_id": event.get("milestone_id"),
        "task_id": event.get("task_id"),
        "created_at": float(event["created_at"]),
    }


def _compute_run_attention(
    run: dict[str, Any],
    run_status: str,
    milestones: list[dict[str, Any]],
    task_map: dict[str, dict[str, Any]],
    events: list[dict[str, Any]],
    now: float,
    *,
    limit_state: dict[str, Any] | None = None,
) -> _RunAttention | None:
    if run.get("archived_at") is not None:
        return None
    if run_status in _BLOCKING_RUN_STATUSES:
        category = run_status.lower()
        if run_status == "PAUSED":
            if limit_state is None:
                limit_state = compute_run_limit_state(events)
            limit_pause = limit_state["limit_pause"]
            if limit_pause is not None:
                return {
                    "category": "paused",
                    "severity": "warning",
                    "title": "Run limit reached",
                    "message": limit_pause["message"],
                    "action_hint": (
                        "请将全部已触顶的上限调高到实际累计用量以上，再手动继续。"
                        if "hits" in limit_state else
                        "Resume the run to grant one more allowance, or change the limit in Settings."
                    ),
                    "milestone_id": None,
                    "task_id": None,
                    "created_at": float(limit_pause["created_at"]),
                    "limit": {
                        "limit": limit_pause["limit"],
                        "limit_value": limit_pause["limit_value"],
                        "measured_value": limit_pause["measured_value"],
                        "unit": limit_pause["unit"],
                        "usage": limit_pause["usage"],
                        "event_id": limit_pause["event_id"],
                    },
                }
        for event in reversed(events):
            if event["kind"] == "human_attention_required":
                payload = _parse_json_payload(event.get("payload_json"))
                if payload.get("category") == category:
                    if run_status == "PAUSED" and "limit" in payload:
                        continue
                    return _attention_from_event(category, event, payload)
                # A prior cooldown or blocker can precede the current status transition.
                break

        context: dict[str, Any] = {}
        task_id = milestone_id = None
        message = run.get("summary")
        if run_status in ("WAITING_HUMAN", "FAILED"):
            context = next((event for event in reversed(events) if (
                event["kind"].endswith(("_error", "_failed"))
                or event["kind"] in (
                    "error", "run_exception", "dag_deadlock", "milestone_rejected", "plan_amendment_requested",
                )
            )), {})
            task = next((task for task in task_map.values() if task["status"] == run_status), {})
            task_id = task.get("id") or context.get("task_id")
            milestone_id = (
                (task_map.get(task_id, {}).get("milestone_id") if task_id else None) or context.get("milestone_id")
                or next((m["id"] for m in milestones if m["status"] == run_status), None)
            )
            if run_status == "WAITING_HUMAN":
                message = run.get("human_prompt") or task.get("last_error") or message
        elif run_status == "PAUSED":
            context = next((event for event in reversed(events) if event["kind"] == "run_paused"), {})
            message = context.get("message") or message

        return _attention_from_event(category, {
            "message": message or context.get("message"),
            "milestone_id": milestone_id,
            "task_id": task_id,
            "created_at": run.get("updated_at") or run["created_at"],
        })

    if run_status not in ("RUNNING", "PLANNING"):
        return None

    cooling_tasks = {task_id for task_id, task in task_map.items() if task["status"] == "COOLDOWN"}
    cooldown_attentions: dict[str, _RunAttention] = {}
    for event in reversed(events):
        if not cooling_tasks:
            break
        task_id = event.get("task_id")
        if task_id not in cooling_tasks:
            continue
        kind = event["kind"]
        if kind in ("role_invoked", "role_fallback"):
            cooling_tasks.remove(task_id)
        elif kind == "human_attention_required":
            payload = _parse_json_payload(event.get("payload_json"))
            if payload.get("category") == "long_cooldown" and task_id not in cooldown_attentions:
                cooldown_attentions[task_id] = _attention_from_event("long_cooldown", event, payload)
        elif kind in ("quota_rate_limited", "quota_cooldown_wait"):
            cooling_tasks.remove(task_id)
            wait_sec = _parse_json_payload(event.get("payload_json")).get("wait_sec")
            if isinstance(wait_sec, (int, float)) and float(event["created_at"]) + wait_sec <= now:
                cooldown_attentions.pop(task_id, None)
            elif task_id not in cooldown_attentions:
                cooldown_attentions[task_id] = _attention_from_event("long_cooldown", event)
    return max(cooldown_attentions.values(), key=lambda attention: attention["created_at"], default=None)


def _parse_token_count(value: object) -> int:
    return value if type(value) is int and value > 0 else 0


def panel_billing_usage(payload: dict[str, Any]) -> dict[str, Any] | None:
    """Translate consultation billing when the provider attempt has no separate role receipt."""
    if payload.get("metered_dispatch") is True:
        return None
    return {"prompt_tokens": payload.get("tokens_in"), "completion_tokens": payload.get("tokens_out"),
            "cost_usd": payload.get("cost_usd"), "model": payload.get("model")}


def _parse_cost_usd(value: object) -> float | None:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return None
    try:
        cost = float(value)
    except OverflowError:
        return None
    return cost if cost >= 0.0 and math.isfinite(cost) else None


def _parse_duration_sec(value: Any) -> float:
    try:
        duration = float(value or 0.0)
    except (TypeError, ValueError, OverflowError):
        return 0.0
    return duration if duration >= 0.0 and math.isfinite(duration) else 0.0


_REVIEW_PURPOSES = ("task_review", "task_scope_review", "milestone_review")
_REPAIR_PURPOSES = ("task_repair", "milestone_repair")


def unstarted_call(
    start: dict[str, Any], result: dict[str, Any], *, allow_auth: bool = False, phase: bool = False,
) -> bool:
    """Only a fully bound, proven non-start can release a dispatch reservation."""
    identity = ("call_id", "purpose", "role", "provider", "model", "target_id", "artifact_key", "cycle")
    purpose = start.get("purpose")
    if purpose in _REVIEW_PURPOSES:
        identity += ("node_kind", "candidate_id", "review_id", "review_kind", "correction", "attempt",
                     "candidate_sha", "tree_sha", "base_sha", "context_hash", "template_sha256")
    elif purpose in _REPAIR_PURPOSES:
        identity += ("candidate_id", "round", "attempt")
    elif purpose != "task_execute":
        if not phase or not purpose:
            return False
        # 规划、面板、冲突解决和诊断没有节点周期。
        identity = ("call_id", "purpose", "role", "provider", "model", "artifact_key")
        if not all(isinstance(start.get(k), str) and start[k] for k in identity):
            return False
    identity += tuple(k for k in ("node_kind", "review_id", "self_heal") if k in start or k in result)
    return bool(((result.get("status") == "error" and result.get("failure_kind") in ("startup_error", "template_error"))
                 or (allow_auth and result.get("status") == "auth_failed"))
                and not any(result.get(k) for k in ("prompt_tokens", "completion_tokens", "cached_tokens", "cost_usd"))
                and all(k in start and k in result and type(start[k]) is type(result[k])
                        and start[k] == result[k] for k in identity))


# Legacy panels stored only the flattened exception. Match evidence of received bytes,
# never infer a response from a connection failure or a generic socket exception.
_HTTP_RESPONSE_FAILURE = re.compile(
    r"HTTP provider redirected to an unsupported URL\.|HTTP response exceeded \d+ bytes\."
    r"|IncompleteRead\(\d+ bytes read(?:, \d+ more expected)?\)"
    r"|got more than \d+ (?:headers|bytes when reading (?:status line|header line|chunk size|trailer line))"
    r"|HTTP/\d+(?:\.\d+)?(?: .*)?"
)


def _legacy_panel_call(kind: str, payload: dict[str, Any]) -> bool | None:
    """True 表示已派发，False 表示明确未派发；证据不足的旧回执保留原费用口径。"""
    if kind == "panel_synthesized":
        return True if _parse_token_count(payload.get("succeeded_count")) or payload.get("master_spec_path") else None
    if payload.get("ok") is not False:
        return True if payload.get("ok") is True else None
    if (_parse_token_count(payload.get("tokens_in")) or _parse_token_count(payload.get("tokens_out"))
            or _parse_cost_usd(payload.get("cost_usd")) is not None):
        return True
    error = str(payload.get("error"))
    rejected = re.match(r"OSError: \[(Errno|WinError) ([0-9]+)\]", error)
    if rejected:
        codes = EXECUTABLE_ERRNOS if rejected[1] == "Errno" else EXECUTABLE_WINERRORS
        return False if int(rejected[2]) in codes else None
    if error in (
        "missing template", "ValueError: embedded null byte", "ValueError: embedded null character",
        "ValueError: illegal environment variable name",
    ) or error.startswith((
        "error (exit 1): API key not configured (", "error (exit 1): Provider base_url must be an http(s) URL",
        "error (exit 127): CLI executable not found", "error (exit 126): CLI executable could not start:",
        "error (exit 126): CLI command line or filename is too long", "error (exit 2): DSH model '",
        "error (exit 2): Refusing to pass unsafe batch metacharacter",
        "error (exit 2): Refusing to pass unsafe quoted argument to Windows batch script",
        "error (exit 2): Refusing to pass unquoted parenthesis to Windows batch script",
        "FileNotFoundError: Panel prompt template not found:", "ValueError: Invalid panel prompt template path:",
        "ValueError: Unsafe panel prompt template path:", "ValueError: Panel prompt template escapes allowed root",
        "RuntimeError: No configured provider for panel call ",
        "No configured provider for panel call ", "Could not prepare panel worktree:",
        "Invalid panel run ID ", "Invalid panel member ID ", "Invalid panel round name ",
    )) or re.fullmatch(r"error \(exit -1\): Provider '.*' has an empty command template", error):
        return False
    if re.match(r"(?:ValueError|error \(exit 2\)): (?:Invalid (?:model name|speed|effort) '|Model spec ')", error):
        return False
    prefix = "error (exit 1): HTTP request failed: "
    if error.startswith(prefix):
        return True if _HTTP_RESPONSE_FAILURE.fullmatch(error[len(prefix):]) else None
    if error == "read_only_violation" or re.match(r"(?:auth_failed|rate_limited|timeout|stalled) \(exit -?[0-9]+\):", error):
        return True
    if not (result := re.fullmatch(r"error \(exit (-?[0-9]+)\): *(.*)", error)):
        return None
    code, detail = result.groups()
    if (detail.startswith("HTTP ") and not re.match(rf"HTTP {code}(?::|$)", detail)
            or detail.startswith("Could not write output file:") and not re.fullmatch(r"2[0-9]{2}", code)):
        return None
    return True


def _meter_usage(
    events: list[dict[str, Any]], after_event_id: int, *, settled: list[dict[str, Any]] | None = None,
) -> tuple[dict[str, Any], Decimal, Decimal, list[dict[str, Any]]]:
    """Meter calls after ``after_event_id``; also return the counted dispatch payloads."""
    # 传入 settled 时使用整期口径，另收集已结算的派发，预占仍在 calls 中。
    phase = settled is not None
    completed = 0
    anonymous = []
    calls: list[dict[str, Any]] = []
    pending_calls: dict[str, dict[str, Any]] = {}
    raw_duration_sec = raw_cost_usd = Decimal(0)
    unreported_cost_invocations = 0
    for event in events:
        if int(event["id"]) <= after_event_id:
            continue
        kind = str(event.get("kind") or "")
        if kind not in ("role_invoked", "role_completed", "panel_member_completed", "panel_synthesized"):
            continue
        payload = _parse_json_payload(event.get("payload_json"))
        if kind == "role_invoked":
            calls.append(payload)
            if ((phase or payload.get("purpose") in ("task_execute", *_REPAIR_PURPOSES, *_REVIEW_PURPOSES))
                    and isinstance(payload.get("call_id"), str) and payload["call_id"]):
                pending_calls[payload["call_id"]] = payload
            elif phase:
                anonymous.append(payload)
        elif kind == "role_completed":
            # A reservation counts immediately, including while the call is in
            # flight. Release it once only on a matching, proven non-start.
            call_id = payload.get("call_id")
            start = pending_calls.pop(call_id, None) if isinstance(call_id, str) else None
            if start and unstarted_call(start, payload, phase=phase):
                calls.remove(start)
                continue
            if settled is not None:
                if start is not None:
                    settled.append(start)
                elif not call_id and anonymous:
                    settled.append(anonymous.pop(0))
            duration = payload.get("duration_sec")
            if isinstance(duration, (int, float)) and not isinstance(duration, bool):
                raw_duration_sec += Decimal(str(_parse_duration_sec(duration)))

        if kind in ("role_completed", "panel_member_completed", "panel_synthesized"):
            if kind != "role_completed":
                if panel_billing_usage(payload) is None:
                    continue
                if settled is not None:
                    dispatched = _legacy_panel_call(kind, payload)
                    if dispatched is False:
                        continue
                    if dispatched:
                        # 旧面板没有预占，整期回放时直接结算。综合的 elapsed_sec 是全组墙钟时间。
                        calls.append(payload)
                        settled.append(payload)
            completed += 1
            cost_val = _parse_cost_usd(payload.get("cost_usd"))
            if cost_val is not None:
                raw_cost_usd += Decimal(str(cost_val))
            else:
                unreported_cost_invocations += 1

    usage = {
        "invocations": len(calls),
        "model_duration_sec": round(float(raw_duration_sec), 3),
        "model_minutes": round(float(raw_duration_sec / 60), 4),
        "reported_cost_usd": round(float(raw_cost_usd), 6),
        "unreported_cost_invocations": unreported_cost_invocations,
    }
    if phase:
        usage["completed"] = completed
    return usage, raw_duration_sec, raw_cost_usd, calls


def compute_run_limit_state(events: list[dict[str, Any]]) -> dict[str, Any]:
    """Derive active run limits, metered usage, and limit-pause state from events."""
    if any(event.get("kind") == SNAPSHOT_EVENT for event in events):
        from .unattended_meter import phase_state

        return phase_state(events)
    had_limits_event = False
    latest_limits_raw: dict[str, Any] | None = None
    limits_event_id = 0
    baseline_event_id = 0
    pending_limit_pause = False
    last_limit_reached_event: dict[str, Any] | None = None
    pause_superseded_after_limit = False

    for event in events:
        ev_id = int(event["id"])
        kind = str(event.get("kind") or "")
        if kind == "limit_reached":
            pending_limit_pause = True
            last_limit_reached_event = event
            pause_superseded_after_limit = False
        elif kind == "limits_in_force":
            had_limits_event = True
            limits_event_id = ev_id
            payload = _parse_json_payload(event.get("payload_json"))

            max_inv_raw = payload.get("max_invocations")
            max_invocations = (
                max_inv_raw if type(max_inv_raw) is int and max_inv_raw >= 0 else 0
            )
            parsed_float_limits: dict[str, float] = {}
            for key in ("max_model_minutes", "max_reported_cost_usd"):
                value = payload.get(key)
                parsed = _parse_cost_usd(value)
                parsed_float_limits[key] = parsed if parsed is not None else 0.0
            latest_limits_raw = {
                "max_invocations": max_invocations,
                "max_model_minutes": parsed_float_limits["max_model_minutes"],
                "max_reported_cost_usd": parsed_float_limits["max_reported_cost_usd"],
            }
            if pending_limit_pause:
                baseline_event_id = ev_id
                pending_limit_pause = False
                last_limit_reached_event = None
                pause_superseded_after_limit = False
        elif kind in ("run_paused", "run_resumed") and pending_limit_pause:
            pause_superseded_after_limit = True

    limits = (
        latest_limits_raw
        if latest_limits_raw is not None and any(value > 0 for value in latest_limits_raw.values())
        else None
    )

    usage, raw_duration_sec, raw_cost_usd, _ = _meter_usage(events, baseline_event_id)
    invocations = usage["invocations"]

    reached: dict[str, Any] | None = None
    if limits is not None:
        if limits["max_invocations"] > 0 and invocations >= limits["max_invocations"]:
            reached = {
                "limit": "max_invocations",
                "limit_value": limits["max_invocations"],
                "measured_value": invocations,
                "unit": "invocations",
            }
        elif (
            limits["max_model_minutes"] > 0
            and raw_duration_sec >= Decimal(str(limits["max_model_minutes"])) * 60
        ):
            reached = {
                "limit": "max_model_minutes",
                "limit_value": limits["max_model_minutes"],
                "measured_value": usage["model_minutes"],
                "unit": "minutes",
            }
        elif (
            limits["max_reported_cost_usd"] > 0
            and raw_cost_usd >= Decimal(str(limits["max_reported_cost_usd"]))
        ):
            reached = {
                "limit": "max_reported_cost_usd",
                "limit_value": limits["max_reported_cost_usd"],
                "measured_value": usage["reported_cost_usd"],
                "unit": "usd",
            }

    limit_pause: dict[str, Any] | None = None
    if (
        pending_limit_pause
        and not pause_superseded_after_limit
        and last_limit_reached_event is not None
    ):
        payload = _parse_json_payload(last_limit_reached_event.get("payload_json"))
        limit_pause = {
            "event_id": int(last_limit_reached_event["id"]),
            "created_at": float(last_limit_reached_event["created_at"]),
            "message": str(last_limit_reached_event.get("message") or ""),
            "limit": payload.get("limit"),
            "limit_value": payload.get("limit_value"),
            "measured_value": payload.get("measured_value"),
            "unit": payload.get("unit"),
            "limits": payload.get("limits"),
            "usage": payload.get("usage"),
            "baseline_event_id": payload.get("baseline_event_id"),
        }

    return {
        "had_limits_event": had_limits_event,
        "limits": limits,
        "limits_event_id": limits_event_id,
        "baseline_event_id": baseline_event_id,
        "usage": usage,
        "reached": reached,
        "limit_pause": limit_pause,
    }


def compute_repair_usage(
    events: list[dict[str, Any]], *, node: NodeKey | None = None, state: NodeState | None = None,
) -> dict[str, Any]:
    """Three independent readings: run-wide usage, the current metering period and the node budget.

    ``cumulative`` meters every call since the run started with the same rules as
    ``compute_run_limit_state``, so limit pauses, resumes and retries never remove
    history. ``period`` is that function's unchanged ``usage``. ``calls`` splits the
    counted calls by kind, for one node when ``node`` is given. ``node`` holds the
    ledger counters from ``state``; they are never derived from the call counts.
    """
    if state is not None and node is not None and state.node != node:
        raise ValueError("Repair state belongs to another node")
    limit_state = compute_run_limit_state(events)
    cumulative, _, _, calls = _meter_usage(events, 0, settled=[] if "hits" in limit_state else None)
    if "hits" in limit_state:
        cumulative = limit_state["usage"]
    if node is not None:
        calls = [c for c in calls if (c.get("node_kind", "task" if c.get("purpose") == "task_execute" else None),
                                      c.get("target_id")) == (node.node_kind, node.target_id)]
    routed = {c["call_id"]: c for c in calls if c.get("purpose") in _REPAIR_PURPOSES and c.get("call_id")}
    escalated, takeovers = set(), set()
    for event in events:
        if event.get("kind") != "repair_routing":
            continue
        payload = _parse_json_payload(event.get("payload_json"))
        call_id = payload.get("call_id")
        call = routed.get(call_id) if isinstance(call_id, str) else None
        if (not call or payload.get("phase") != "result" or payload.get("routing_id") != call_id
                or not payload.get("actual_target") or payload.get("status") in
                ("auth_failed", "rate_limited", "startup_error", "template_error", "interrupted")
                or any(k not in call or call[k] != payload.get(k) for k in
                       ("node_kind", "target_id", "candidate_id", "cycle", "round", "attempt"))):
            continue
        if payload.get("capability_upgrade") is True:
            escalated.add(call_id)
        if payload.get("role_takeover") is True:
            takeovers.add(call_id)
    call_ids = {c.get("call_id") for c in calls if isinstance(c.get("call_id"), str)}
    unreported = sum(
        1 for event in events if event.get("kind") == "role_completed"
        and (payload := _parse_json_payload(event.get("payload_json"))).get("call_id") in call_ids
        and _parse_cost_usd(payload.get("cost_usd")) is None
    )
    reviews = [c for c in calls if c.get("purpose") in _REVIEW_PURPOSES]
    repairs = [c for c in calls if c.get("purpose") in _REPAIR_PURPOSES]
    return {
        "cumulative": cumulative,
        "period": limit_state["usage"],
        "period_baseline_event_id": limit_state["baseline_event_id"],
        "limits": limit_state["limits"],
        "calls": {
            "invocations": len(calls),
            "reviews": len(reviews),
            "review_fallbacks": sum(1 for c in reviews if type(c.get("attempt")) is int and c["attempt"] > 1),
            "corrections": sum(1 for c in reviews if type(c.get("correction")) is int and c["correction"] > 0),
            "repairs": len(repairs),
            "repair_fallbacks": sum(1 for c in repairs if type(c.get("attempt")) is int and c["attempt"] > 1
                                    and not c.get("self_heal")),
            "escalations": len(escalated), "role_takeovers": len(takeovers),
            "unreported_cost": unreported,
        },
        "node": None if state is None else {
            "cycle": state.cycle,
            "valid_rejects": state.valid_rejects,
            "repairs_used": state.repairs_used,
            "repair_limit": state.repair_limit,
        },
    }


def _record_billing(entry: dict[str, Any], billing: _BillingTelemetry, payload: dict[str, Any]) -> bool:
    """Add one call's usage to the totals; False when the call reported no usage at all."""
    prompt_tokens = _parse_token_count(payload.get("prompt_tokens"))
    completion_tokens = _parse_token_count(payload.get("completion_tokens"))
    cached_tokens = _parse_token_count(payload.get("cached_tokens"))
    cost_usd = _parse_cost_usd(payload.get("cost_usd"))
    if prompt_tokens == 0 and completion_tokens == 0 and cached_tokens == 0 and cost_usd is None:
        return False
    if cost_usd is None and prompt_tokens + completion_tokens > 0:
        model_name = payload.get("model") if isinstance(payload.get("model"), str) else entry.get("model")
        if isinstance(model_name, str) and model_name.strip():
            try:
                cost_usd = _parse_cost_usd(pricing.compute_token_cost_usd(
                    model_name, prompt_tokens, completion_tokens, cached_tokens,
                ))
            except ValueError:
                cost_usd = None

    billing["has_exact_billing"] = True
    billing["total_prompt_tokens"] += prompt_tokens
    billing["total_completion_tokens"] += completion_tokens
    billing["total_cached_tokens"] += cached_tokens
    entry["prompt_tokens"] += prompt_tokens
    entry["completion_tokens"] += completion_tokens
    if cost_usd is not None:
        billing["total_cost_usd"] = (billing["total_cost_usd"] or 0.0) + cost_usd
        entry["cost_usd"] = (entry["cost_usd"] or 0.0) + cost_usd
    return True


def _parse_role_event_meta(event: dict[str, Any]) -> tuple[str, str, str]:
    payload = _parse_json_payload(event.get("payload_json"))
    p_role = payload.get("role")
    p_provider = payload.get("provider")
    p_model = payload.get("model")
    if isinstance(p_role, str) and isinstance(p_provider, str) and isinstance(p_model, str) and p_role:
        return p_role, p_provider, p_model

    message = str(event.get("message") or "")
    for pattern in (_INVOKING_RE, _COMPLETED_RE):
        match = pattern.search(message)
        if match:
            return match.group(1), match.group(2), match.group(3)

    actor = str(event.get("actor") or "")
    if ":" in actor:
        role_name, model_name = actor.split(":", 1)
    else:
        role_name, model_name = (actor or "unknown"), "unknown"
    return role_name, _infer_provider_from_model(model_name), model_name


# Events that end an invocation without a receipt, by kind of work and the field naming its owner.
_INVOCATION_STOPS = {
    ("review", "task_id"): {"task_review_passed", "task_review_rejected", "task_escalated", "task_passed",
                            "review_invalid", "review_unavailable", "review_issues_updated"},
    ("work", "task_id"): {"task_exec_error", "mechanical_gate_caught", "task_escalated", "task_passed",
                          "quota_rate_limited", "role_fallback", "role_invoked"},
    ("review", "milestone_id"): {"milestone_passed", "milestone_rejected"},
    ("work", "milestone_id"): {"milestone_fix_applied", "milestone_passed", "role_invoked"},
}


def _estimate_invocation_timings(
    events: list[dict[str, Any]],
    unpaired: set[int],
    run_is_active: bool,
    task_map: dict[str, dict[str, Any]],
    now: float,
) -> dict[int, tuple[float, float | None]]:
    """Map each unpaired invocation to its estimated duration and, if still in flight, its start time.

    One backward pass keeps the nearest later stop per owner. Log order decides, as the clock may move back.
    """
    timings: dict[int, tuple[float, float | None]] = {}
    plan_stop: float | None = None
    planner_stops: dict[str, float] = {}
    stops: dict[tuple[str, str, Any], float] = {}
    stop_kinds = {"plan_generated", "plan_registered"}.union(*_INVOCATION_STOPS.values())
    for index in range(len(events) - 1, min(unpaired, default=len(events)) - 1, -1):
        event = events[index]
        kind = event.get("kind")
        if index not in unpaired and kind not in stop_kinds:
            continue
        at = float(event["created_at"])
        task_id, milestone_id = event.get("task_id"), event.get("milestone_id")
        actor = str(event.get("actor") or "")

        # Look up the stop first: an invocation must not end itself.
        if index in unpaired:
            role = _parse_role_event_meta(event)[0]
            stop = None
            if role == "tactical_planner":
                stop = planner_stops.get(actor, plan_stop)
            elif task_id:
                purpose = _parse_json_payload(event.get("payload_json")).get("purpose")
                is_review = purpose in _REVIEW_PURPOSES or not purpose and role == "micro_orchestrator"
                stop = stops.get(("review" if is_review else "work", "task_id", task_id))
            elif milestone_id:
                stop = stops.get(("review" if role == "milestone_reviewer" else "work", "milestone_id", milestone_id))
            task = task_map.get(task_id) if task_id else None
            if stop is not None:
                timings[index] = max(0.0, stop - at), None
            elif not run_is_active or task and task.get("status") not in _ACTIVE_TASK_STATUSES:
                timings[index] = 0.0, None
            else:
                timings[index] = max(0.0, now - at), at

        if kind in ("plan_generated", "plan_registered"):
            plan_stop = at
            planner_stops.clear()
        elif kind == "role_invoked":
            planner_stops[actor] = at
        for (work, owner), kinds in _INVOCATION_STOPS.items():
            if kind in kinds:
                stops[work, owner, event.get(owner)] = at
    return timings


def _last_run_activity(run: dict[str, Any], events: list[dict[str, Any]]) -> float:
    created_at = float(run["created_at"])
    updated_at = float(run.get("updated_at") or created_at)
    visibility = ("run_archived", "run_unarchived")
    # Only unwind a trailing visibility change that wrote this exact update time.
    # Older archives lack the prior timestamp, so use the last recorded activity.
    for event in reversed(events):
        if event.get("kind") not in visibility or float(event["created_at"]) != updated_at:
            break
        previous = _parse_json_payload(event.get("payload_json")).get("previous_updated_at")
        updated_at = _parse_duration_sec(previous) or created_at
    latest = max((float(e["created_at"]) for e in events if e.get("kind") not in visibility), default=created_at)
    return max(updated_at, latest)


def _milestone_activity(
    events: list[dict[str, Any]], task_map: dict[str, dict[str, Any]],
) -> dict[str, list[dict[str, Any]]]:
    """Older activity records may name only the task. A model choice never starts a stage."""
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for event in events:
        mid = event.get("milestone_id") or task_map.get(event.get("task_id") or "", {}).get("milestone_id")
        if mid and event.get("kind") != "node_model_updated":
            grouped[str(mid)].append(event)
    return grouped


def run_elapsed_sec(
    store: StateStore,
    run: dict[str, Any],
    *,
    now_ts: float | None = None,
    last_activity_ts: float | None = None,
) -> float:
    """Compute a run's elapsed seconds, skipping event queries for finished or active runs."""
    created_at = float(run["created_at"])
    run_status = str(run.get("status") or "PENDING")
    if run.get("finished_at") is not None:
        end_ts = float(run["finished_at"])
    elif run_status in ("RUNNING", "PLANNING"):
        now = time.time() if now_ts is None else float(now_ts)
        end_ts = max(now, float(run.get("updated_at") or created_at))
    else:
        end_ts = store.get_last_activity_ts(run) if last_activity_ts is None else float(last_activity_ts)
    return round(max(0.0, end_ts - created_at), 1)


def compute_run_telemetry(
    store: StateStore,
    run_id: str,
    *,
    now_ts: float | None = None,
    run: dict[str, Any] | None = None,
    milestones: list[dict[str, Any]] | None = None,
    tasks: list[dict[str, Any]] | None = None,
    events: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Compute timing, billing, merge-conflict, and attention telemetry from recorded events.

    A pending run with no stages or tasks keeps its original top-level keys.
    Preloaded rows skip their query, even when empty; ``events`` must be the run's complete history.
    """
    run = store.get_run(run_id) if run is None else run
    if not run:
        raise ValueError(f"Run '{run_id}' not found")

    milestones = store.get_milestones(run_id) if milestones is None else milestones
    tasks = store.get_tasks(run_id) if tasks is None else tasks
    events = store.get_events(run_id, limit=-1) if events is None else events
    now = time.time() if now_ts is None else float(now_ts)
    run_status = str(run.get("status") or "PENDING")
    run_is_active = run_status in ("RUNNING", "PLANNING")
    created_at = float(run["created_at"])

    if run.get("finished_at") is not None:
        end_ts = float(run["finished_at"])
    elif run_is_active:
        end_ts = max(now, float(run.get("updated_at") or created_at))
    else:
        end_ts = _last_run_activity(run, events)

    elapsed_sec = round(max(0.0, end_ts - created_at), 1)

    plan_ts = next(
        (float(e["created_at"]) for e in events if e.get("kind") in ("plan_generated", "plan_registered")),
        None,
    )
    stages: list[dict[str, Any]] = []
    panel_start_ts = next(
        (float(e["created_at"]) for e in events if e.get("kind") == "panel_started"), None
    )
    panel_synth_ts = next(
        (float(e["created_at"]) for e in events if e.get("kind") == "panel_synthesized"), None
    )
    if panel_start_ts is not None or panel_synth_ts is not None:
        panel_start = panel_start_ts if panel_start_ts is not None else panel_synth_ts
        panel_end = panel_synth_ts if panel_synth_ts is not None else end_ts
        panel_is_active = run_is_active and panel_synth_ts is None
        stages.append(
            {
                "id": "00_PANEL",
                "kind": "panel",
                "title": "Panel & Synthesis",
                "status": "PASSED" if panel_synth_ts is not None else run_status,
                "wall_sec": round(max(0.0, panel_end - panel_start), 1),
                "task_sum_sec": 0.0,
                "passed_tasks": 0,
                "total_tasks": 0,
                "started_at": panel_start if panel_is_active else None,
                "is_active": panel_is_active,
            }
        )

    if plan_ts is not None or milestones or run_status == "PLANNING":
        plan_end = plan_ts if plan_ts is not None else end_ts
        plan_status = "PASSED" if (plan_ts is not None or milestones) else run_status
        is_active = run_is_active and plan_status in _ACTIVE_STAGE_STATUSES
        stages.append(
            {
                "id": "PLANNING",
                "kind": "planning",
                "title": "DAG Planning",
                "status": plan_status,
                "wall_sec": round(max(0.0, plan_end - created_at), 1),
                "task_sum_sec": 0.0,
                "passed_tasks": 0,
                "total_tasks": 0,
                "started_at": created_at if is_active else None,
                "is_active": is_active,
            }
        )

    tasks_by_ms: dict[str, list[dict[str, Any]]] = defaultdict(list)
    task_map: dict[str, dict[str, Any]] = {}
    for task in tasks:
        task_map[str(task["id"])] = task
        tasks_by_ms[str(task["milestone_id"])].append(task)
    events_by_ms = _milestone_activity(events, task_map)

    cursor = plan_ts if plan_ts is not None else created_at
    for milestone in milestones:
        mid = str(milestone["id"])
        m_status = str(milestone["status"])
        m_tasks = tasks_by_ms.get(mid, [])
        m_events = events_by_ms.get(mid, [])
        passed_tasks = sum(1 for t in m_tasks if t["status"] == "PASSED")
        task_sum_sec = round(sum(_parse_duration_sec(t.get("duration_sec")) for t in m_tasks), 1)

        is_active = run_is_active and m_status in _ACTIVE_STAGE_STATUSES
        m_start = min((float(e["created_at"]) for e in m_events), default=cursor)
        if m_status == "PENDING" and not m_events:
            wall_sec = 0.0
        else:
            pass_ts = next(
                (float(e["created_at"]) for e in m_events if e.get("kind") == "milestone_passed"),
                None,
            )
            if pass_ts is not None:
                m_end = pass_ts
            elif m_status == "RUNNING":
                m_end = max(now if is_active else end_ts, m_start)
            else:
                m_end = max(
                    m_start,
                    float(milestone.get("updated_at") or m_start),
                    max((float(e["created_at"]) for e in m_events), default=m_start),
                )
            wall_sec = round(max(0.0, m_end - m_start), 1)
            cursor = max(cursor, m_end)

        stages.append(
            {
                "id": mid,
                "kind": "milestone",
                "title": str(milestone["title"]),
                "status": m_status,
                "wall_sec": wall_sec,
                "task_sum_sec": task_sum_sec,
                "passed_tasks": passed_tasks,
                "total_tasks": len(m_tasks),
                "started_at": m_start if is_active else None,
                "is_active": is_active,
            }
        )

    # Events are in insertion order even when the wall clock adjusts between receipts.
    pending_invocations: dict[tuple[str, ...], deque[int]] = defaultdict(deque)
    matched_completions: dict[int, dict[str, Any]] = {}
    unpaired_completed: set[int] = set()
    for idx, event in enumerate(events):
        kind = event.get("kind")
        if kind not in ("role_invoked", "role_completed"):
            continue
        key = (
            str(event.get("actor") or ""),
            str(event.get("task_id") or ""),
            str(event.get("milestone_id") or ""),
            str(_parse_json_payload(event.get("payload_json")).get("call_id") or ""),
        )
        if kind == "role_invoked":
            pending_invocations[key].append(idx)
        elif queue := pending_invocations.get(key):
            matched_completions[queue.popleft()] = event
        else:
            unpaired_completed.add(idx)

    unpaired_invocations = {idx for queue in pending_invocations.values() for idx in queue}
    estimates = _estimate_invocation_timings(events, unpaired_invocations, run_is_active, task_map, now)

    billing: _BillingTelemetry = {
        "total_prompt_tokens": 0,
        "total_completion_tokens": 0,
        "total_cached_tokens": 0,
        "total_tokens": 0,
        "total_cost_usd": None,
        "has_exact_billing": False,
        "total_calls": 0,
        "reported_calls": 0,
    }
    model_buckets: dict[tuple[str, str, str], dict[str, Any]] = {}
    model_starts: dict[tuple[str, str, str], list[float]] = defaultdict(list)
    task_starts: dict[str, float] = {}
    task_durations: dict[str, float] = defaultdict(float)
    phase = any(event.get("kind") == SNAPSHOT_EVENT for event in events)
    for idx, event in enumerate(events):
        kind = event.get("kind")
        active_start = None
        estimated = False
        if kind == "role_invoked":
            role, provider, model = _parse_role_event_meta(event)
            source = _parse_json_payload(event.get("payload_json"))
            matched = matched_completions.get(idx)
            if matched is None:
                payload = {}
                duration, active_start = estimates[idx]
                estimated = True
            else:
                payload = _parse_json_payload(matched.get("payload_json"))
                # Use the same proof of a failed launch as _meter_usage before excluding a call.
                call_id = source.get("call_id")
                if isinstance(call_id, str) and call_id and unstarted_call(source, payload, phase=phase):
                    continue
                duration = payload.get("duration_sec")
                if duration is None and payload.get("failure_kind") != "executor_exited":
                    # Legacy receipts may only have wall-clock timestamps. After an executor exit the receipt
                    # is only written when the run is next opened, so the time in between is not model time.
                    duration = float(matched["created_at"]) - float(event["created_at"])
        elif idx in unpaired_completed:
            role, provider, model = _parse_role_event_meta(event)
            source = payload = _parse_json_payload(event.get("payload_json"))
            duration = payload.get("duration_sec")
        elif kind in ("panel_member_completed", "panel_synthesized"):
            source = _parse_json_payload(event.get("payload_json"))
            usage = panel_billing_usage(source)
            if usage is None or _legacy_panel_call(kind, source) is False:
                continue
            payload = usage
            role = "panel_synthesizer" if kind == "panel_synthesized" else "panel_member"
            model = str(usage.get("model") or "unknown")
            provider = str(source.get("provider") or _infer_provider_from_model(model))
            duration = source.get("elapsed_sec")
        else:
            continue

        dur = _parse_duration_sec(duration)
        bucket_key = (role, provider, model)
        if active_start is not None:
            model_starts[bucket_key].append(active_start)
        task_id = str(event.get("task_id") or "")
        if task_id in task_map:
            task_durations[task_id] += dur
            if active_start is not None:
                task_starts[task_id] = min(active_start, task_starts.get(task_id, active_start))

        entry = model_buckets.get(bucket_key)
        if entry is None:
            entry = {
                "actor": f"{role}:{model}",
                "role": role,
                "provider": provider,
                "display_provider": display_provider_name(provider, "en"),
                "model": model,
                "calls": 0,
                "duration_sec": 0.0,
                "estimated": False,
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "cost_usd": None,
            }
            model_buckets[bucket_key] = entry
        purpose = source.get("purpose")
        if purpose in ("task_execute", "merge_conflict", *_REPAIR_PURPOSES, *_REVIEW_PURPOSES):
            counts = entry.setdefault("calls_by_purpose", {})
            counts[purpose] = counts.get(purpose, 0) + 1
        entry["calls"] += 1
        entry["duration_sec"] += dur
        entry["estimated"] = bool(entry["estimated"] or estimated)
        billing["total_calls"] += 1
        if payload and _record_billing(entry, billing, payload):
            billing["reported_calls"] += 1

    total_model_sec = sum(item["duration_sec"] for item in model_buckets.values())
    models: list[dict[str, Any]] = []
    for bucket_key, item in model_buckets.items():
        starts = model_starts.get(bucket_key, [])
        dur_rounded = round(float(item["duration_sec"]), 1)
        avg_rounded = round(float(item["duration_sec"]) / max(1, int(item["calls"])), 1)
        share_pct = (
            round(item["duration_sec"] / total_model_sec * 100.0, 1)
            if 0.0 < total_model_sec < math.inf else 0.0
        )
        models.append(
            {
                **item,
                "duration_sec": dur_rounded,
                "avg_sec": avg_rounded,
                "share_pct": share_pct,
                "active_started_at": min(starts, default=None),
                **({"active_calls": len(starts)} if len(starts) > 1 else {}),
            }
        )
    models.sort(key=lambda item: (-item["duration_sec"], -item["calls"], item["role"]))

    task_timings: dict[str, _TaskTiming] = {}
    for task_id, task in task_map.items():
        is_active = run_is_active and task["status"] in _ACTIVE_TASK_STATUSES
        task_timings[task_id] = {
            "duration_sec": max(
                _parse_duration_sec(task.get("duration_sec")), _parse_duration_sec(task_durations.get(task_id)),
            ),
            "started_at": task_starts.get(task_id) if is_active else None,
            "is_active": is_active,
        }

    # Cached tokens are included in the prompt count.
    billing["total_tokens"] = billing["total_prompt_tokens"] + billing["total_completion_tokens"]
    total_cost_usd = billing["total_cost_usd"]
    if total_cost_usd is not None:
        billing["total_cost_usd"] = round(total_cost_usd, 6)

    conflicts: _ConflictTelemetry = {
        "conflicts_detected": 0,
        "conflicts_auto_resolved": 0,
        "conflicts_failed": 0,
    }
    for event in events:
        kind = event.get("kind")
        if kind == "merge_conflict_detected":
            conflicts["conflicts_detected"] += 1
        elif kind == "merge_conflict_resolved":
            conflicts["conflicts_auto_resolved"] += 1
        elif kind == "merge_conflict_failed":
            conflicts["conflicts_failed"] += 1

    telemetry: dict[str, Any] = {
        "elapsed_sec": elapsed_sec,
        "stages": stages,
        "models": models,
        "billing": billing,
    }
    if any(conflicts.values()):
        telemetry["conflicts"] = conflicts
    if run_status != "PENDING" or stages or tasks:
        limit_state = compute_run_limit_state(events)
        telemetry["server_now"] = round(now, 3)
        telemetry["task_timings"] = task_timings
        telemetry["attention"] = _compute_run_attention(
            run, run_status, milestones, task_map, events, now, limit_state=limit_state,
        )
        telemetry["limit_state"] = limit_state
    return telemetry


_IN_FLIGHT_REVIEW_PURPOSES = ("review", *_REVIEW_PURPOSES)


def derive_in_flight_review(events: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Return the latest active review call whose completion has not been logged yet (#09)."""
    pending_by_call_id: dict[str, deque[int]] = defaultdict(deque)
    pending_legacy: dict[tuple[str, str, str, str], deque[int]] = defaultdict(deque)
    matched_invocations: set[int] = set()
    parsed_payloads: dict[int, dict[str, Any]] = {}
    for idx, ev in enumerate(events):
        kind = ev.get("kind")
        if kind not in ("role_invoked", "role_completed"):
            continue
        p = _parse_json_payload(ev.get("payload_json"))
        parsed_payloads[idx] = p
        cid = p.get("call_id")
        if isinstance(cid, str) and cid:
            if kind == "role_invoked":
                pending_by_call_id[cid].append(idx)
            elif queue := pending_by_call_id.get(cid):
                matched_invocations.add(queue.popleft())
        else:
            legacy_key = (
                str(ev.get("actor") or ""),
                str(p.get("role") or ""),
                str(ev.get("task_id") or ""),
                str(ev.get("milestone_id") or ""),
            )
            if kind == "role_invoked":
                pending_legacy[legacy_key].append(idx)
            elif queue := pending_legacy.get(legacy_key):
                matched_invocations.add(queue.popleft())
    for idx in range(len(events) - 1, -1, -1):
        ev = events[idx]
        if ev.get("kind") != "role_invoked" or idx in matched_invocations:
            continue
        p = parsed_payloads.get(idx) or {}
        role, cid = p.get("role"), p.get("call_id")
        if role in ("milestone_reviewer", "micro_orchestrator") or p.get("purpose") in _IN_FLIGHT_REVIEW_PURPOSES:
            return {
                "status": "running",
                "target_id": ev.get("task_id") or ev.get("milestone_id") or p.get("target_id") or "",
                "role": str(role or ""),
                "call_id": str(cid or ""),
                "started_at": float(ev.get("created_at") or 0.0),
            }
    return None


def _decision_inbox_items(
    store: StateStore,
    base: dict[str, Any],
    decisions: list[RunDecision],
    *,
    openings: dict[str, dict[str, Any]] | None = None,
    policy: Any = ...,
) -> list[dict[str, Any]]:
    """One item per open decision, each with its own target and prompt.

    The run has a single attention message, and the latest decision overwrites it.
    """
    if openings is None:
        openings = store.waiting_decision_payloads(base["run_id"])
    if policy is ...:
        policy = store.effective_approval_policy(base["run_id"])
    items = []
    for decision in decisions:
        opening = openings.get(decision["decision_id"], {})
        milestone_id, task_id = decision["milestone_id"], decision["task_id"]
        item = {
            **base,
            "id": f"{base['run_id']}|{base['kind']}|{milestone_id or ''}|{task_id or ''}",
            "message": opening.get("prompt") or base["message"],
            "target": {**base["target"], "milestone_id": milestone_id, "task_id": task_id},
            "created_at": decision["created_at"],
            **{key: opening[key] for key in ("reason", *DECISION_DETAIL_KEYS) if key in opening},
            "decision_id": decision["decision_id"],
        }
        if any(item["id"] == other["id"] for other in items):
            item["id"] += f"|{decision['decision_id']}"
        # The link is made now, so it carries the policy in force now; the decision may predate a policy change.
        if decision.get("policy_version") is not None:
            item["policy_version"] = policy.version if policy else decision["policy_version"]
        items.append(item)
    return items


def derive_inbox(
    store: StateStore,
    *,
    limit: int = 20,
    now: float | None = None,
    events_out: dict[str, list[dict[str, Any]]] | None = None,
    _batch: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """List current attention items from the most recent runs, newest attention first."""
    now_ts = time.time() if now is None else float(now)
    batch = _batch if _batch is not None else store.get_briefing_batch_data(
        limit=limit, after_event_id=None, include_inbox=True,
    )
    milestones_by_run = batch["milestones_by_run"]
    tasks_by_run = batch["tasks_by_run"]
    events_by_run = batch["events_by_run"]
    open_decisions_by_run = batch["open_decisions_by_run"]
    waiting_payloads_by_run = batch["waiting_payloads_by_run"]
    policies_by_run = batch["policies_by_run"]
    items: list[dict[str, Any]] = []
    for run in batch["runs"]:
        run_id = str(run["id"])
        if run_id not in milestones_by_run:
            continue
        run_status = str(run.get("status") or "PENDING")
        milestones = milestones_by_run[run_id]
        tasks = tasks_by_run[run_id]
        events = events_by_run[run_id]
        if events_out is not None:
            events_out[run_id] = events
        task_map = {str(task["id"]): task for task in tasks}
        attention = _compute_run_attention(run, run_status, milestones, task_map, events, now_ts)
        if not attention:
            continue

        kind = attention.get("category") or attention.get("kind")
        stage = "build"
        if kind == "ready_for_final_gate" or (
            kind == "paused" and any(
                event.get("kind") == "ready_for_final_gate" for event in events
            )
        ):
            stage = "signoff"
        milestone_id = attention.get("milestone_id") or None
        task_id = attention.get("task_id") or None
        created_at = float(
            attention.get("created_at") or attention.get("since") or run.get("updated_at") or run.get("created_at") or 0.0
        )
        item = {
            "id": f"{run_id}|{kind}|{milestone_id or ''}|{task_id or ''}",
            "run_id": run_id,
            "kind": kind,
            "severity": attention.get("severity", "warning"),
            "title": attention.get("title", ""),
            "message": attention.get("message", ""),
            "target": {"stage": stage, "milestone_id": milestone_id, "task_id": task_id},
            "created_at": created_at,
        }
        if kind == "waiting_human" and (decisions := open_decisions_by_run.get(run_id)):
            pending = _decision_inbox_items(
                store,
                item,
                decisions,
                openings=waiting_payloads_by_run.get(run_id),
                policy=policies_by_run.get(run_id),
            )
        else:
            pending = [item]
        for entry in pending:
            entry["blocked"] = blocked_scope(
                tasks, milestones, task_id=entry["target"]["task_id"], milestone_id=entry["target"]["milestone_id"],
            )
        if kind == "paused":
            item["in_flight_review"] = derive_in_flight_review(events)
        if isinstance(attention.get("limit"), dict):
            item["limit"] = attention["limit"]
        items.extend(pending)

    items.sort(key=lambda item: item["created_at"], reverse=True)
    return {"window": limit, "items": items}


def _briefing_position(cursor: object) -> dict[str, Any] | None:
    if not isinstance(cursor, dict):
        return None
    event_id = cursor.get("event_id")
    at = cursor.get("at")
    if type(event_id) is not int or not 0 <= event_id <= 2**63 - 1:
        return None
    if type(at) not in (int, float):
        return None
    try:
        at = float(at)
    except OverflowError:
        return None
    return {"event_id": event_id, "at": at} if math.isfinite(at) else None


# The rest of a failure's diagnosis and action trail; the two extensions are also notable.
_DIAGNOSIS_ACTIVITY_KINDS = frozenset((
    "failure_diagnosis_started",
    "failure_diagnosis_failed",
    "failure_diagnosis_skipped",
    "failure_chat_turn",
    "failure_auto_apply_skipped",
    "task_scope_extended",
    "gate_timeout_extended",
))


class ScopeDeferral(TypedDict):
    """A registered deferral and its optional close-out evidence."""

    deferral_id: str
    event_id: int
    milestone_id: str | None
    source_task_id: str | None
    commit_sha: str | None
    policy_event_id: int | None
    items: list[dict[str, Any]]
    criterion_refs: list[str]
    resolved_event_id: int | None
    milestone_commit_sha: str | None
    gate_receipt_event_id: int | None


def _scope_deferral_details(events: list[dict[str, Any]]) -> list[ScopeDeferral]:
    """Replay registration, receipt, and close-out events in ID order."""
    deferrals: dict[str, ScopeDeferral] = {}
    milestone_receipts: dict[str, int] = {}
    for event in events:
        kind = event["kind"]
        if kind in ("milestone_gate_failed", "milestone_rejected"):
            milestone_receipts.pop(event["milestone_id"], None)
        if kind not in ("scope_deferred", "scope_deferred_resolved", "gate_receipt"):
            continue
        payload = _parse_json_payload(event.get("payload_json"))
        event_id = event["id"]
        if kind == "gate_receipt":
            target_id = payload.get("target_id")
            exit_code = payload.get("exit_code")
            if (payload.get("scope") == "milestone" and isinstance(target_id, str)
                    and isinstance(payload.get("command"), str) and type(exit_code) is int):
                if gate_receipt_passed(payload):
                    milestone_receipts[target_id] = event_id
                else:
                    milestone_receipts.pop(target_id, None)
            continue

        milestone_id = payload.get("milestone_id", event["milestone_id"])
        if kind == "scope_deferred":
            deferral_id = payload.get("deferral_id")
            if not isinstance(deferral_id, str) or not deferral_id:
                continue
            raw_items = payload.get("items")
            items = [item for item in raw_items if isinstance(item, dict)] if isinstance(raw_items, list) else []
            commit_sha, policy_event_id = payload.get("commit_sha"), payload.get("policy_event_id")
            source_task_id = payload.get("source_task_id", event["task_id"])
            deferrals[deferral_id] = {
                "deferral_id": deferral_id,
                "event_id": event_id,
                "milestone_id": milestone_id if isinstance(milestone_id, str) else None,
                "source_task_id": source_task_id if isinstance(source_task_id, str) else None,
                "commit_sha": commit_sha if isinstance(commit_sha, str) else None,
                "policy_event_id": policy_event_id if type(policy_event_id) is int else None,
                "items": items,
                "criterion_refs": list(dict.fromkeys(
                    ref for item in items if isinstance(ref := item.get("criterion_ref"), str) and ref
                )),
                "resolved_event_id": None,
                "milestone_commit_sha": None,
                "gate_receipt_event_id": None,
            }
            continue

        resolved_ids = payload.get("deferral_ids")
        if not isinstance(resolved_ids, list):
            continue
        for deferral_id in resolved_ids:
            deferral = deferrals.get(deferral_id) if isinstance(deferral_id, str) else None
            if deferral is None or deferral["resolved_event_id"] is not None:
                continue
            target_id = deferral["milestone_id"]
            if milestone_id is not None and milestone_id != target_id:
                continue
            deferral["resolved_event_id"] = event_id
            milestone_commit_sha = payload.get("milestone_commit_sha")
            if isinstance(milestone_commit_sha, str):
                deferral["milestone_commit_sha"] = milestone_commit_sha
            # Milestone receipts carry a target and event ID. The close-out supplies the commit SHA.
            receipt_id = milestone_receipts.get(target_id) if target_id is not None else None
            if receipt_id is not None and receipt_id > deferral["event_id"]:
                deferral["gate_receipt_event_id"] = receipt_id
    return list(deferrals.values())


def list_scope_deferrals(store: StateStore, run_id: str) -> list[ScopeDeferral]:
    """List a run's deferrals in registration order. Raise KeyError for an unknown run.

    Match each gate_receipt_event_id to a receipt's event_id in the run handoffs API.
    """
    if store.get_run(run_id) is None:
        raise KeyError(run_id)
    return _scope_deferral_details(store.get_events(run_id, limit=-1))


_APPROVAL_EVENT_COUNTS = {
    "scope_deferred": "scope_deferred",
    "scope_deferred_resolved": "scope_deferred_resolved",
    "auto_approved": "auto_approved",
    "approval_policy_updated": "policy_updated",
}


def _plan_lint_warning_count(payload: dict[str, Any]) -> int:
    counts = payload.get("counts")
    if isinstance(counts, dict) and type(counts.get("warning")) is int:
        return counts["warning"]
    findings = payload.get("findings")
    if isinstance(findings, list):
        return sum(
            isinstance(finding, dict) and finding.get("severity") == "warning"
            for finding in findings
        )
    return 0


_BRIEFING_PAYLOAD_KINDS = frozenset((
    "human_attention_required",
    "limit_reached",
    "gate_receipt",
    "human_decision",
    "human_resolved",
    "failure_retried",
))


def derive_briefing(
    store: StateStore,
    cursor: dict[str, Any] | None,
    *,
    limit: int = 20,
    now: float | None = None,
    inbox: dict[str, Any] | None = None,
    events_by_run: dict[str, list[dict[str, Any]]] | None = None,
) -> dict[str, Any]:
    """Summarize events after each run's reading cursor.

    Each event contributes one bucket to counts. The open deferral balance includes
    earlier history through the digest's last event. Policy handling counts deferral
    registrations, automatic approvals, and approvals applied under the run policy.
    Runs with approval-policy events include all four approval-policy count buckets.
    ``plan_lint_warnings`` mirrors the latest plan-lint report through the digest's
    last event instead of counting an event bucket.
    """
    workspace_position = _briefing_position(cursor)
    if cursor is None or workspace_position is None:
        return {"window": limit, "cursor": None, "has_attention": False, "runs": []}

    ws_event_id = workspace_position["event_id"]
    cursor_runs = cursor.get("runs")
    run_positions = {
        rid: pos for rid, raw in (cursor_runs.items() if isinstance(cursor_runs, dict) else ())
        if (pos := _briefing_position(raw)) is not None and pos["event_id"] > ws_event_id
    }

    prefetched_events = dict(events_by_run) if events_by_run is not None else {}
    batch = store.get_briefing_batch_data(
        limit=limit,
        after_event_id=ws_event_id,
        run_event_ids={rid: pos["event_id"] for rid, pos in run_positions.items()},
        include_inbox=inbox is None,
        skip_full_event_run_ids=tuple(prefetched_events.keys()) if inbox is not None else (),
    )
    recent_runs = batch["runs"]
    all_events = batch["events_after"]
    after_events_by_run: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for event in all_events:
        after_events_by_run[str(event["run_id"])].append(event)

    for rid, evs in batch["events_by_run"].items():
        prefetched_events.setdefault(rid, evs)

    if inbox is None:
        resolved_inbox = derive_inbox(
            store, limit=limit, now=now, events_out=prefetched_events, _batch=batch,
        )
    else:
        resolved_inbox = inbox
    inbox_items = resolved_inbox["items"]
    inbox_by_run: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for item in inbox_items:
        inbox_by_run[str(item["run_id"])].append(item)

    runs: list[dict[str, Any]] = []
    for run in recent_runs:
        if run.get("archived_at") is not None:
            continue
        run_id = str(run["id"])
        since = run_positions.get(run_id, workspace_position)
        events = [event for event in after_events_by_run.get(run_id, []) if int(event["id"]) > since["event_id"]]
        if not events:
            continue
        last_event_id = int(events[-1]["id"])
        run_history = after_events_by_run[run_id]
        if ws_event_id != 0:
            full_events = prefetched_events.get(run_id)
            if not full_events or int(full_events[-1]["id"]) < last_event_id:
                full_events = store.get_events(run_id, limit=-1)
            run_history = [event for event in full_events if event["id"] <= last_event_id]
        scope_deferrals = _scope_deferral_details(run_history)
        plan_lint_warnings = 0
        for history_event in run_history:
            if history_event["kind"] == "plan_lint_reported":
                plan_lint_warnings = _plan_lint_warning_count(
                    _parse_json_payload(history_event.get("payload_json")),
                )

        counts = {
            "run_completed": 0,
            "run_failed": 0,
            "run_paused": 0,
            "run_resumed": 0,
            "milestones_passed": 0,
            "milestones_rejected": 0,
            "tasks_passed": 0,
            "tasks_failed": 0,
            "tasks_escalated": 0,
            "gate_passed": 0,
            "gate_failed": 0,
            "decisions_resolved": 0,
            "diagnoses": 0,
            "failure_actions": 0,
            "failure_actions_auto": 0,
            "diagnosis_activity": 0,
            "plan_lint_warnings": plan_lint_warnings,
            "other": 0,
        }
        approval_counts = dict.fromkeys(_APPROVAL_EVENT_COUNTS.values(), 0)
        human_approvals = 0
        policy_applied_approvals = 0
        all_notables: list[dict[str, Any]] = []
        for event in events:
            kind = str(event["kind"])
            payload = _parse_json_payload(event.get("payload_json")) if kind in _BRIEFING_PAYLOAD_KINDS else {}
            notable_type: str | None = None
            notable_exit_code: int | None = None
            notable_environment_error: str | None = None

            if kind in ("run_completed", "final_gate_approved"):
                counts["run_completed"] += 1
                notable_type = "run_completed"
                if kind == "final_gate_approved" and event.get("actor") == "human":
                    human_approvals += 1
            elif kind == "run_failed" or (
                kind == "human_attention_required" and payload.get("category") == "failed"
            ):
                counts["run_failed"] += 1
                notable_type = "run_failed"
            elif kind == "run_paused":
                counts["run_paused"] += 1
                notable_type = "run_paused"
            elif kind == "limit_reached":
                counts["run_paused"] += 1
                notable_type = "limit_reached"
            elif kind == "run_resumed":
                counts["run_resumed"] += 1
            elif kind == "milestone_passed":
                counts["milestones_passed"] += 1
            elif kind == "milestone_rejected":
                counts["milestones_rejected"] += 1
                notable_type = "milestone_rejected"
            elif kind == "task_passed":
                counts["tasks_passed"] += 1
            elif kind == "task_failed":
                counts["tasks_failed"] += 1
                notable_type = "task_failed"
            elif kind in ("task_escalated", "manual_escalation"):
                counts["tasks_escalated"] += 1
                notable_type = "task_escalated"
            elif kind == "gate_receipt" and type(payload.get("exit_code")) is int:
                exit_code = payload["exit_code"]
                if gate_receipt_passed(payload):
                    counts["gate_passed"] += 1
                else:
                    counts["gate_failed"] += 1
                    notable_type = "gate_failed"
                    notable_exit_code = exit_code
                    environment_error = payload.get("environment_error")
                    if isinstance(environment_error, str) and environment_error:
                        notable_environment_error = environment_error
            elif kind in (
                "human_decision",
                "human_resolved",
                "final_gate_rolled_back",
                "revision_requested",
                "criterion_binding_confirmed",
                "lineage_rolled_back",
            ):
                counts["decisions_resolved"] += 1
                if kind in ("human_decision", "human_resolved") and payload.get("decision") == "approve":
                    if payload.get("source") in ("policy", "policy_apply"):
                        policy_applied_approvals += 1
                    elif event.get("actor") == "human":
                        human_approvals += 1
            elif kind in _APPROVAL_EVENT_COUNTS:
                approval_counts[_APPROVAL_EVENT_COUNTS[kind]] += 1
            elif kind in ("plan_lint_reported", "plan_lint_failed"):
                # Plan-lint events feed plan_lint_warnings; they are not `other`.
                pass
            elif kind == "failure_diagnosis_completed":
                counts["diagnoses"] += 1
            elif kind == "failure_retried":
                # The engine's retries under [diagnosis].auto_apply are counted apart from a person's.
                if payload.get("source") == "auto_apply":
                    counts["failure_actions_auto"] += 1
                else:
                    counts["failure_actions"] += 1
            elif kind in _DIAGNOSIS_ACTIVITY_KINDS:
                counts["diagnosis_activity"] += 1
                if kind in ("task_scope_extended", "gate_timeout_extended"):
                    notable_type = kind
            else:
                counts["other"] += 1

            if notable_type is not None:
                actor_str = str(event.get("actor") or "")
                is_model_authored = (
                    notable_type == "milestone_rejected"
                    or actor_str not in ("engine", "human", "")
                )
                notable = {
                    "event_id": int(event["id"]),
                    "type": notable_type,
                    "kind": kind,
                    "created_at": float(event["created_at"]),
                    "milestone_id": event.get("milestone_id"),
                    "task_id": event.get("task_id"),
                    "message": "" if is_model_authored or notable_environment_error else str(event.get("message") or ""),
                    "exit_code": notable_exit_code,
                }
                if notable_environment_error is not None:
                    notable["environment_error"] = notable_environment_error
                if notable_type == "limit_reached":
                    notable["limit"] = {
                        "limit": payload.get("limit"),
                        "limit_value": payload.get("limit_value"),
                        "measured_value": payload.get("measured_value"),
                        "unit": payload.get("unit"),
                    }
                all_notables.append(notable)

        if any(event["kind"] in _APPROVAL_EVENT_COUNTS for event in run_history):
            counts.update(approval_counts)
        waiting = inbox_by_run.get(run_id, [])
        status_str = str(run["status"])
        has_failure = status_str.upper() == "FAILED" or (
            counts["run_failed"]
            + counts["milestones_rejected"]
            + counts["tasks_failed"]
            + counts["gate_failed"]
        ) > 0
        has_waiting = len(waiting) > 0
        if waiting:
            target_stage = waiting[0]["target"]["stage"]
        elif status_str.upper() in ("READY_FOR_FINAL_GATE", "COMPLETED"):
            target_stage = "signoff"
        else:
            target_stage = "build"

        runs.append(
            {
                "run_id": run_id,
                "status": status_str,
                "since": since,
                "event_count": len(events),
                "first_event_id": int(events[0]["id"]),
                "last_event_id": last_event_id,
                "first_event_at": float(events[0]["created_at"]),
                "last_event_at": float(events[-1]["created_at"]),
                "counts": counts,
                "open_scope_deferrals": sum(item["resolved_event_id"] is None for item in scope_deferrals),
                "human_approvals": human_approvals,
                "human_interventions": count_human_interventions(
                    run_history,
                    since_event_id=since["event_id"] if since else None,
                ),
                "policy_auto_handled": (
                    approval_counts["auto_approved"] + approval_counts["scope_deferred"] + policy_applied_approvals
                ),
                "notable_total": len(all_notables),
                "notable": all_notables[:20],
                "waiting": waiting,
                "has_failure": has_failure,
                "has_waiting": has_waiting,
                "target": {"stage": target_stage},
            }
        )

    runs.sort(key=lambda run: (not (run["has_failure"] or run["has_waiting"]), -run["last_event_id"]))
    return {
        "window": limit,
        "cursor": workspace_position,
        "has_attention": any(run["notable_total"] > 0 or run["has_waiting"] for run in runs),
        "runs": runs,
    }


def _escape_cell(value: str) -> str:
    return " ".join(str(value).splitlines()).replace("|", r"\|")


def _inline_code_text(value: object) -> str:
    """Sanitize text for list-item inline code without adding table-only pipe escapes."""
    return " ".join(str(value).replace("`", "").splitlines())


def _escape_bold_text(value: object) -> str:
    return " ".join(str(value).splitlines()).replace("*", r"\*")


def _format_cost_usd(value: float | None) -> str:
    return f"${value:.4f}" if value is not None else "—"


def _token_cost_section(
    billing: _BillingTelemetry, models: list[dict[str, Any]], *, lang: str,
) -> list[str]:
    if not billing["has_exact_billing"]:
        return []

    if lang == "zh":
        heading = "## Token 与美元成本统计"
        header = "| 模型 | 输入 Token | 输出 Token | 美元成本 |"
        total_label = "合计"
    else:
        heading = "## Token Usage & Cost Breakdown"
        header = "| Model | Prompt tokens | Completion tokens | Cost USD |"
        total_label = "Total"

    lines = ["", heading, "", header, "| :--- | ---: | ---: | ---: |"]
    for model in models:
        name = model["model"]
        if lang == "en":
            name = name.encode("ascii", errors="backslashreplace").decode("ascii")
        lines.append(
            f"| `{_escape_cell(name)}` | {model['prompt_tokens']} | {model['completion_tokens']} | "
            f"{_format_cost_usd(model['cost_usd'])} |"
        )
    lines.append(
        f"| **{total_label}** | **{billing['total_prompt_tokens']}** | **{billing['total_completion_tokens']}** | "
        f"**{_format_cost_usd(billing['total_cost_usd'])}** |"
    )
    # The totals cover only the calls that reported usage, so say how many did.
    reported, total = billing["reported_calls"], billing["total_calls"]
    lines.extend(["", f"{total} 次调用中 {reported} 次上报了用量。" if lang == "zh"
                  else f"{reported} of {total} calls reported usage."])
    return lines


def _conflict_section(conflicts: _ConflictTelemetry | None, *, lang: str) -> list[str]:
    if conflicts is None:
        return []

    if lang == "zh":
        heading = "## 合并冲突自动解决"
        labels = ("检测到的冲突", "自动解决", "升级人工处理")
        separator = "："
    else:
        heading = "## Merge Conflict Resolution"
        labels = ("Detected", "Auto-resolved", "Escalated")
        separator = ": "

    return [
        "",
        heading,
        "",
        f"- {labels[0]}{separator}**{conflicts['conflicts_detected']}**",
        f"- {labels[1]}{separator}**{conflicts['conflicts_auto_resolved']}**",
        f"- {labels[2]}{separator}**{conflicts['conflicts_failed']}**",
    ]


def _panel_section(events: list[dict[str, Any]], *, lang: str) -> list[str]:
    panel_events = [
        event for event in events if str(event.get("kind") or "").startswith("panel_")
    ]
    if not panel_events:
        return []

    members = [
        _parse_json_payload(event.get("payload_json"))
        for event in panel_events
        if event.get("kind") == "panel_member_completed"
    ]
    synthesizer = next(
        (
            _parse_json_payload(event.get("payload_json"))
            for event in reversed(panel_events)
            if event.get("kind") == "panel_synthesized"
        ),
        None,
    )

    if lang == "zh":
        heading = "## 专家会诊与综合"
        header = "| 成员 | 视角 | 服务商 / 模型 | 成功 | Token | 美元成本 |"
        yes_label, no_label = "是", "否"
        synthesizer_label, master_spec_label = "综合器", "主规格文档"
        token_suffix = "个 Token"
        cost_separator = "，"
    else:
        heading = "## Panel & Synthesis"
        header = "| Member | Perspective | Provider / Model | OK | Tokens | Cost USD |"
        yes_label, no_label = "Yes", "No"
        synthesizer_label, master_spec_label = "Synthesizer", "Master spec"
        token_suffix = "tokens"
        cost_separator = ", "

    lines = ["", heading, ""]
    if members:
        lines.extend([header, "| :--- | :--- | :--- | :---: | ---: | ---: |"])
        for member in members:
            provider = display_provider_name(str(member.get("provider") or ""), lang)
            model = _escape_cell(str(member.get("model") or ""))
            provider_model = f"{provider} / `{model}`" if model else provider
            tokens = _parse_token_count(member.get("tokens_in")) + _parse_token_count(
                member.get("tokens_out")
            )
            lines.append(
                f"| `{_escape_cell(str(member.get('member_id') or ''))}` | "
                f"{_escape_cell(str(member.get('perspective') or ''))} | {provider_model} | "
                f"{yes_label if member.get('ok') else no_label} | {tokens} | "
                f"{_format_cost_usd(_parse_cost_usd(member.get('cost_usd')))} |"
            )

    if synthesizer is not None:
        provider = display_provider_name(str(synthesizer.get("provider") or ""), lang)
        model = _escape_cell(str(synthesizer.get("model") or ""))
        provider_model = f"{provider} / `{model}`" if model else provider
        tokens = _parse_token_count(synthesizer.get("tokens_in")) + _parse_token_count(
            synthesizer.get("tokens_out")
        )
        cost = _format_cost_usd(_parse_cost_usd(synthesizer.get("cost_usd")))
        separator = "：" if lang == "zh" else ": "
        lines.extend(
            [
                "",
                f"- **{synthesizer_label}**{separator}{provider_model} — "
                f"{tokens} {token_suffix}{cost_separator}{cost}",
            ]
        )
        master_spec_path = _inline_code_text(synthesizer.get("master_spec_path") or "") or "—"
        lines.append(f"- **{master_spec_label}**{separator}`{master_spec_path}`")
    return lines


def _localized_summary(summary: str, lang: str) -> str:
    if lang != "zh":
        return summary
    final_gate = r"Ready for L0 final gate review before merging to '(\S+)'\."
    match = re.fullmatch(
        r"All ([0-9]+) milestone\(s\) passed AI reviews and are merged into '(\S+)'\. "
        r"No mechanical gate ran in this run\. " + final_gate,
        summary,
    )
    if match:
        count, dev, base = match.groups()
        return f"全部 {count} 个里程碑已通过 AI 评审并合并到 '{dev}'。本次运行没有运行任何机械门禁。等待你验收并合并到 '{base}'"
    match = re.fullmatch(
        r"All ([0-9]+) milestone\(s\) passed mechanical gates and AI reviews and are merged into '(\S+)'\. "
        + final_gate,
        summary,
    )
    if match:
        count, dev, base = match.groups()
        return f"全部 {count} 个里程碑已通过机械门禁与 AI 评审并合并到 '{dev}'，等待你验收并合并到 '{base}'"
    return summary


def repair_event_summary(kind: str, data: dict[str, Any]) -> str | None:
    """Portable metadata only. Never copy messages, paths, prompts or reviewer text."""
    if kind in ("role_invoked", "role_completed"):
        if data.get("purpose") not in ("task_execute", "merge_conflict", *_REPAIR_PURPOSES, *_REVIEW_PURPOSES):
            return None
    elif not kind.startswith(("review_", "repair_")):
        return None
    fields = [kind]
    operation = data.get("operation_id")
    if (kind in ("review_invalid", "review_issues_updated") and isinstance(operation, str)
            and operation.startswith("review-result/")):
        data = dict(data, call_id=operation.removeprefix("review-result/"))
    for key in ("purpose", "review_id", "call_id", "role", "provider", "model", "status", "phase",
                "verdict", "action", "reason"):
        value = data.get(key)
        if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_@.+:-]{0,159}", value):
            fields.append(f"{key}={value}")
    for key in ("cycle", "round", "attempt", "correction", "valid_rejects", "repairs_used", "repair_limit"):
        if type(data.get(key)) is int:
            fields.append(f"{key}={data[key]}")
    if kind == "role_completed":
        cost = _parse_cost_usd(data.get("cost_usd"))
        fields.append(f"cost_usd={cost if cost is not None else 'unknown'}")
    return " ".join(fields)


def _repair_section(
    store: StateStore,
    run: dict[str, Any],
    events: list[dict[str, Any]],
    tasks: list[dict[str, Any]],
    lang: str,
    *,
    repair_states: dict[tuple[str, str], Any] | None = None,
) -> list[str]:
    run_id = run["id"]
    rows = []
    nodes = set()
    for event in events:
        kind = event["kind"]
        if kind == "repair_authorization" or (
            kind not in ("role_invoked", "role_completed") and not kind.startswith(("review_", "repair_"))
        ):
            continue
        data = _parse_json_payload(event.get("payload_json"))
        summary = repair_event_summary(kind, data)
        if not summary:
            continue
        tid, mid = event.get("task_id"), event.get("milestone_id")
        if tid or mid:
            nodes.add(("task", tid) if tid else ("milestone", mid))
        rows.append(f"- {_inline_code_text(tid or mid or run_id)} {_inline_code_text(summary)}")
    if not rows:
        return []
    zh = lang == "zh"
    usage = compute_repair_usage(events)
    lines = ["", "## 评审与修复" if zh else "## Review and repair", ""]
    for key, label in (("cumulative", "运行累计" if zh else "Run total"),
                       ("period", "当前计量周期" if zh else "Current period")):
        meter = usage[key]
        missing = meter["unreported_cost_invocations"]
        cost = _format_cost_usd(meter["reported_cost_usd"]) if meter["invocations"] > missing else "—"
        lines.append(f"- {label} · {meter['invocations']} {'次调用' if zh else 'calls'} · "
                     f"{meter['model_minutes']} min · "
                     f"{'已上报费用' if zh else 'reported cost'} "
                     f"{cost} · {missing} {'次未上报' if zh else 'unreported'}")
    lines.append("- " + " · ".join(f"{k}={v}" for k, v in usage["calls"].items() if k != "invocations"))
    index = ReviewEvidence(Path(run["repo_path"]), run_id, events)
    parents = {t["id"]: t["milestone_id"] for t in tasks}
    resolved_repair_states = (
        repair_states if repair_states is not None else (store.list_repair_states(run_id) if nodes else {})
    )
    for kind, target in sorted(nodes):
        state = resolved_repair_states.get((kind, target))
        if state:
            lines.append(f"- {_inline_code_text(target)} · cycle={state.cycle} · valid_rejects={state.valid_rejects}"
                         f" · {'修复预算' if zh else 'repair budget'} {state.repairs_used}/{state.repair_limit}")
            mid = parents.get(target) if kind == "task" else target
            for accepted in state.reviews:
                record = index.lookup(accepted, state.node, mid)
                if record["status"] != "available":
                    label = "评审证据缺口" if zh else "Review evidence gap"
                    lines.append(f"- {label} · {_inline_code_text(target)} · "
                                 f"{_inline_code_text(record['review_id'])} · {record['status']}")
    return [*lines, "", *rows, ""]


_REJECTING_VERDICTS = frozenset({"MINOR_FIX", "MAJOR_REWORK"})


def _with_v1_reject_history(tasks: list[dict[str, Any]], events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Report every accepted rejection of a v1 task, across cycles.

    On a repair-contract run ``tasks.review_reject_count`` mirrors ``valid_rejects``: the rejections since the last
    pass, reset to 0 when the task passes. The report counts history instead, from the accepted reviews recorded as
    ``review_issues_updated`` with their effective verdict. Invalid outputs, corrections and amendment requests do
    not count. The stored column keeps its meaning for other readers.
    """
    rejects: dict[str, int] = defaultdict(int)
    for event in events:
        if event["kind"] == "review_issues_updated" and event.get("task_id"):
            if _parse_json_payload(event.get("payload_json")).get("verdict") in _REJECTING_VERDICTS:
                rejects[event["task_id"]] += 1
    return [{**t, "review_reject_count": rejects.get(t["id"], 0)} for t in tasks]


def generate_battle_report(
    store: StateStore,
    run_id: str,
    lang: str = "en",
    *,
    data: dict[str, Any] | None = None,
) -> str:
    """Compile structured run telemetry into a shareable Markdown battle report."""
    report_data = data if data is not None else store.get_battle_report_data(run_id)
    if not report_data:
        raise ValueError(f"Run '{run_id}' not found")

    locale = normalize_report_lang(lang)
    run = report_data["run"]
    milestones = report_data["milestones"]
    tasks = report_data["tasks"]
    events = report_data["events"]
    # Keep the existing metric window while reading the full allocation history.
    recent_events = events[-2000:]

    telemetry = compute_run_telemetry(
        store, run_id, run=run, milestones=milestones, tasks=tasks, events=events,
    )
    elapsed_sec = telemetry["elapsed_sec"]
    panel_lines = _panel_section(events, lang=locale)
    if report_data["repair_contract"] == Contract.V1:
        tasks = _with_v1_reject_history(tasks, events)

    total_tasks = len(tasks)
    passed_tasks = sum(1 for t in tasks if t["status"] == "PASSED")
    escalated_tasks = sum(1 for t in tasks if t["escalated"])
    routine_tasks = [t for t in tasks if t["tier"] == "routine"]
    routine_first_pass = sum(
        1
        for t in routine_tasks
        if t["status"] == "PASSED" and t["review_reject_count"] == 0 and not t["escalated"]
    )
    gate_catches = sum(1 for e in recent_events if e["kind"] == "mechanical_gate_caught")
    whitelist_catches = sum(1 for e in recent_events if e["kind"] == "whitelist_violation")
    quota_hits = [e for e in recent_events if e["kind"] == "quota_rate_limited"]
    billing_hits = sum(_parse_json_payload(e.get("payload_json")).get("quota_kind") == "billing_exhausted"
                       for e in quota_hits)
    cooldown_hits = len(quota_hits) - billing_hits
    passed_ms = sum(1 for m in milestones if m["status"] == "PASSED")

    routine_rate = (
        f"{(routine_first_pass / len(routine_tasks)) * 100:.1f}%"
        if routine_tasks
        else ("暂无" if locale == "zh" else "N/A")
    )

    if locale == "zh":
        mode_zh = {"overnight": "通宵无人值守", "panel": "专家会诊"}.get(run["mode"], "交互式")
        status_zh = _STATUS_ZH.get(str(run["status"]), str(run["status"]))
        lines: list[str] = [
            f"# VibeBaton 运行战报 — `{run_id}`",
            "",
            f"- **运行状态**：`{status_zh}`",
            f"- **执行模式**：`{mode_zh}`",
            f"- **累计耗时**：`{elapsed_sec:.1f}s`",
            f"- **里程碑通过**：`{passed_ms}/{len(milestones)}`",
            f"- **任务通过**：`{passed_tasks}/{total_tasks}`",
            "",
            "## 效率与防线战绩",
            "",
            "| 核心指标 | 数值 | 实战意义 |",
            "| :--- | :--- | :--- |",
            f"| 机械门禁本地拦截 | **{gate_catches}** | 在消耗上层高阶评审额度前，先由自动化测试就地拦住缺陷 |",
            f"| 路径白名单越界拦截 | **{whitelist_catches}** | 自动回滚越界改动，防止并发任务互相踩踏污染 |",
            f"| 常规执行器首次通过率 | **{routine_rate}** | 常规批量任务一次性通过逐项评审验收的比例 |",
            f"| 熔断自动升级次数 | **{escalated_tasks}** | 连续返修受阻的棘手任务自动接力交给 L2 专家接管完成 |",
            f"| 限流冷却自动续跑 | **{cooldown_hits}** | 遭遇 429 配额窗口后自动退避等待并无缝续跑 |",
        ]
        if billing_hits:
            lines.append(f"| 账户额度耗尽 | **{billing_hits}** | 服务商报告余额不足或已达到消费上限 |")
    else:
        lines = [
            f"# VibeBaton Run Report — `{run_id}`",
            "",
            f"- **Status**: `{run['status']}`",
            f"- **Mode**: `{run['mode']}`",
            f"- **Elapsed Time**: `{elapsed_sec:.1f}s`",
            f"- **Milestones**: `{passed_ms}/{len(milestones)}` passed",
            f"- **Tasks**: `{passed_tasks}/{total_tasks}` passed",
            "",
            "## Efficiency & Guardrail Highlights",
            "",
            "| Metric | Value | Why It Matters |",
            "| :--- | :--- | :--- |",
            f"| Mechanical Gate Catches | **{gate_catches}** | Defects fixed locally before spending upper-tier AI review quota |",
            f"| Path Whitelist Catches | **{whitelist_catches}** | Out-of-scope edits blocked & auto-reverted |",
            f"| Bulk Worker First-Pass Rate | **{routine_rate}** | Routine tasks accepted by micro-review without rework |",
            f"| Circuit-Breaker Escalations | **{escalated_tasks}** | Tough tasks automatically handed off to Specialist tier |",
            f"| Subscription Cooldowns Handled | **{cooldown_hits}** | Rate-limit windows survived automatically without failing the run |",
        ]
        if billing_hits:
            lines.append(f"| Billing Limits Reached | **{billing_hits}** | Provider reported insufficient balance or a spending limit |")
    lines.extend(panel_lines)
    lines.extend(_report_breakdown(telemetry, tasks, locale))
    if run.get("summary"):
        heading = "## 运行总结" if locale == "zh" else "## Summary"
        lines.extend(["", heading, "", _localized_summary(str(run["summary"]), locale)])

    summary_index = len(lines) - 1 if run.get("summary") else None
    lines.extend(_repair_section(store, run, events, tasks, locale, repair_states=report_data["repair_states"]))
    lines.extend(_human_interventions_section(events, lang=locale))
    lines.extend(
        _review_separation_inactive_section(
            store, run_id, lang=locale, review_separation=report_data["review_separation"],
        )
    )
    lines.extend(_review_separation_waiver_section(events, lang=locale))
    lines.extend(_known_limitations_section(events, lang=locale))
    lines.extend(_smart_allocation_summary(events, lang=locale))
    lines.extend(_token_cost_section(telemetry["billing"], telemetry["models"], lang=locale))
    lines.extend(_conflict_section(telemetry.get("conflicts"), lang=locale))
    # Event summaries can include bare IDs and historical provider/model or provider:model references.
    return "\n".join(
        line if index == summary_index else _DSH_PROVIDER_REFERENCE_RE.sub(
            lambda match: display_provider_name(match[0], locale), line,
        )
        for index, line in enumerate(lines)
    ) + "\n"


def _report_breakdown(telemetry: dict[str, Any], tasks: list[dict[str, Any]], lang: str) -> list[str]:
    """Both report languages use the same stages, models and task totals."""
    zh = lang == "zh"
    lines: list[str] = []

    def role_label(role: str) -> str:
        return _escape_cell(_ROLE_ZH.get(role, role)) if zh else f"`{_escape_cell(role)}`"

    def status_label(status: str) -> str:
        return _escape_cell(_STATUS_ZH.get(status, status) if zh else status)

    if telemetry["stages"]:
        lines.extend([
            "", "## 分阶段耗时拆解" if zh else "## Stage & Milestone Timing", "",
            "| 阶段 | 名称 | 状态 | 任务进度 | 挂钟耗时 | 任务并发累计耗时 |" if zh else
            "| Stage | Title | Status | Tasks | Wall Time | Parallel Task Sum |",
            "| :--- | :--- | :--- | :---: | :---: | :---: |",
        ])
        for stage in telemetry["stages"]:
            title = "DAG 架构规划拆解" if zh and stage["kind"] == "planning" else _escape_cell(stage["title"])
            task_col = f"{stage['passed_tasks']}/{stage['total_tasks']}" if stage["kind"] == "milestone" else "—"
            sum_col = f"{float(stage['task_sum_sec']):.1f}s" if stage["kind"] == "milestone" else "—"
            lines.append(
                f"| `{_escape_cell(stage['id'])}` | {title} | `{status_label(stage['status'])}` | "
                f"{task_col} | {float(stage['wall_sec']):.1f}s | {sum_col} |"
            )

    if telemetry["models"]:
        lines.extend([
            "", "## 模型调用与耗时统计" if zh else "## Model Calls & Runtime", "",
            "| 逻辑角色 | 服务商 | 模型 | 调用次数 | 累计运行耗时 | 单次均值 | 耗时占比 |" if zh else
            "| Role | Provider | Model | Calls | Total Runtime | Avg / Call | Share |",
            "| :--- | :--- | :--- | :---: | :---: | :---: | :---: |",
        ])
        for model in telemetry["models"]:
            provider = display_provider_name(str(model["provider"]), "zh") if zh else model["display_provider"]
            lines.append(
                f"| {role_label(model['role'])} | {_escape_cell(provider)} | `{_escape_cell(model['model'])}` | "
                f"{model['calls']} | {float(model['duration_sec']):.1f}s | "
                f"{float(model['avg_sec']):.1f}s | {float(model['share_pct']):.1f}% |"
            )

    lines.extend([
        "", "## 任务明细清单" if zh else "## Task Breakdown", "",
        "| 任务 | 层级 | 最终执行角色 | 状态 | 自愈次数 | 评审打回 | 是否升级 | 耗时 |" if zh else
        "| Task | Tier | Final Role | Status | Self-Heals | Rejects | Escalated | Duration |",
        "| :--- | :--- | :--- | :--- | :---: | :---: | :---: | :---: |",
    ])
    for task in tasks:
        tier = _TIER_ZH.get(task["tier"], task["tier"]) if zh else task["tier"]
        escalated = ("是" if zh else "Yes") if task["escalated"] else ("否" if zh else "No")
        lines.append(
            f"| `{_escape_cell(task['id'])}` {_escape_cell(task['title'])} | {_escape_cell(tier)} | "
            f"{role_label(task['current_role'])} | `{status_label(task['status'])}` | "
            f"{task['self_heal_count']} | {task['review_reject_count']} | "
            f"{escalated} | {float(task['duration_sec']):.1f}s |"
        )
    return lines


_INTERVENTION_CATEGORY_LABELS: dict[str, tuple[tuple[str, str], ...]] = {
    "zh": (
        ("decision", "决策"),
        ("failure_action", "失败处置"),
        ("run_control", "运行控制"),
        ("outcome", "返工/回滚"),
        ("policy", "策略修改"),
        ("scope_extension", "放宽文件范围"),
    ),
    "en": (
        ("decision", "decisions"),
        ("failure_action", "failure actions"),
        ("run_control", "run control"),
        ("outcome", "rework or rollbacks"),
        ("policy", "policy changes"),
        ("scope_extension", "scope extensions"),
    ),
}


def _human_interventions_section(events: list[dict[str, Any]], *, lang: str = "en") -> list[str]:
    """Format the battle-report human-interventions section when total > 0."""
    summary = count_human_interventions(events)
    total = summary["total"]
    if total <= 0:
        return []

    locale = normalize_report_lang(lang)
    by_category = summary["by_category"]
    signoffs = summary["required_signoffs"]
    details = " · ".join(
        f"{label} {by_category[category]}"
        for category, label in _INTERVENTION_CATEGORY_LABELS[locale]
        if by_category[category] > 0
    )

    if locale == "zh":
        signoff_clause = f"；另有验收 {signoffs} 次" if signoffs > 0 else ""
        line = f"- 人工介入 {total} 次（{details}）{signoff_clause}。不含在 Studio 外手动改文件或操作 Git。"
        return ["", "## 人工介入", "", line]

    intervention_word = "intervention" if total == 1 else "interventions"
    if signoffs > 0:
        signoff_word = "sign-off" if signoffs == 1 else "sign-offs"
        signoff_clause = f"; plus {signoffs} required {signoff_word}"
    else:
        signoff_clause = ""
    line = (
        f"- {total} human {intervention_word} ({details}){signoff_clause}. "
        "Excludes files edited or Git commands run outside Studio."
    )
    return ["", "## Human interventions", "", line]


_OPENCODE_WAIVER_REFERENCE_RE = re.compile(r"opencode(?:[-_ ]?(?:cli|go))?", re.IGNORECASE)
_EMOJI_RE = re.compile("[\U0001F000-\U0001FAFF\u2600-\u27BF\uFE0E\uFE0F\u200D]")


def _first_waiver_text(*values: object) -> str:
    for value in values:
        if isinstance(value, str) and value.strip():
            return value
    return ""


def _waiver_display_value(value: str, *, lang: str) -> str:
    text = _EMOJI_RE.sub("", _inline_code_text(value))
    text = _DSH_PROVIDER_REFERENCE_RE.sub(
        lambda match: display_provider_name(match[0], lang), text,
    )
    text = _OPENCODE_WAIVER_REFERENCE_RE.sub("DSH", text)
    if lang == "en":
        text = text.encode("ascii", errors="backslashreplace").decode("ascii")
    return text or ("n/a" if lang == "en" else "—")


def _review_separation_inactive_section(
    store: StateStore,
    run_id: str,
    *,
    lang: str,
    review_separation: tuple[str, Any] | None = None,
) -> list[str]:
    """Say when the chosen separation policy had no effect on this run, and which models did not count."""
    policy, snapshot = (
        review_separation if review_separation is not None else store.load_review_separation_snapshot(run_id)
    )
    if policy == "relaxed" or snapshot.active:
        return []
    zh = lang == "zh"
    lines = ["", "## 评审职责分离未执行" if zh else "## Review Separation Not Enforced", "",
             f"- 已选策略 `{policy}`，但就绪且能核实型号的模型不足：需要两个不同的评审模型和一个执行模型。" if zh else
             f"- Policy `{policy}` was chosen, but too few models were ready and identified: "
             "it needs two different reviewers and one executor."]
    for reason, specs in excluded_specs(snapshot, int(zh)):
        names = ("、" if zh else ", ").join(f"`{_waiver_display_value(spec, lang=lang)}`" for spec in specs)
        lines.append(f"- 未计入（{reason}）：{names}" if zh else f"- Not counted, {reason}: {names}")
    return lines


def _review_separation_waiver_section(events: list[dict[str, Any]], *, lang: str = "en") -> list[str]:
    """List each explicit human one-time review-separation waiver."""
    waivers = [event for event in events if event.get("kind") == "review_separation_waived"]
    if not waivers:
        return []

    locale = normalize_report_lang(lang)
    zh = locale == "zh"
    count_line = (
        f"- 单次评审分离豁免：**{len(waivers)}** 次"
        if zh else
        f"- One-time review separation {'waiver' if len(waivers) == 1 else 'waivers'}: **{len(waivers)}**"
    )
    lines = ["", "## 评审职责分离豁免" if zh else "## Review Separation Waivers", "", count_line]
    labels = ("节点", "轮次", "purpose", "模型", "操作者") if zh else ("Node", "Round", "purpose", "Model", "Actor")
    separator = " · " if zh else "; "
    for event in waivers:
        payload = _parse_json_payload(event.get("payload_json"))
        node = _first_waiver_text(
            payload.get("node_id"), payload.get("node"), event.get("task_id"), event.get("milestone_id"),
        )
        raw_round = payload.get("round")
        round_text = str(raw_round) if type(raw_round) is int and raw_round >= 0 else ""
        purpose = _first_waiver_text(payload.get("purpose"))
        model = _first_waiver_text(payload.get("model_key"), payload.get("model"))
        actor = _first_waiver_text(payload.get("actor"), payload.get("operator"), event.get("actor"))
        values = [
            _waiver_display_value(value, lang=locale)
            for value in (node, round_text, purpose, model, actor)
        ]
        lines.append(
            "- " + separator.join(
                f"{label} `{value}`" for label, value in zip(labels, values, strict=True)
            )
        )
    return lines


def _known_limitations_section(events: list[dict[str, Any]], *, lang: str = "en") -> list[str]:
    """List the non-blocking known limitations from each target's latest review."""
    latest: dict[str, dict[str, Any]] = {}
    for event in events:
        if event["kind"] == "review_known_limitations":
            payload = _parse_json_payload(event.get("payload_json"))
            latest[str(payload.get("target_id") or "")] = payload
    rows: list[str] = []
    for target, payload in latest.items():
        items = payload.get("items")
        for item in items if isinstance(items, list) else []:
            if not isinstance(item, dict) or not str(item.get("message") or "").strip():
                continue
            where = _inline_code_text(item.get("file") or "")
            if where and item.get("line") is not None:
                where += f":{item['line']}"
            location = f" `{where}`" if where else ""
            rows.append(f"- **{_escape_bold_text(target)}**{location} {' '.join(str(item['message']).split())}")
    if not rows:
        return []
    title = "## 已知限制（评审未阻断）" if normalize_report_lang(lang) == "zh" else "## Known limitations (not blocking)"
    return ["", title, "", *rows]


def _smart_allocation_summary(events: list[dict[str, Any]], *, lang: str = "en") -> list[str]:
    allocations: dict[str, dict[str, Any]] = {}
    profiles: set[str] = set()
    step_ups: list[dict[str, Any]] = []
    for event in events:
        if event["kind"] == "task_allocated":
            allocation = _parse_json_payload(event.get("payload_json"))
            if not all(isinstance(allocation.get(key), str) for key in (
                "task_id", "budget_profile", "provider", "model", "reason",
            )) or not isinstance(allocation.get("pinned"), bool):
                continue
            allocations[allocation["task_id"]] = allocation
            profiles.add(allocation["budget_profile"])
        elif event["kind"] == "task_step_up":
            step_up = _parse_json_payload(event.get("payload_json"))
            if all(key in step_up for key in ("task_id", "attempt", "from", "to")):
                step_ups.append(step_up)

    if not allocations and not step_ups:
        return []

    locale = normalize_report_lang(lang)
    profile_text = ", ".join(f"`{profile}`" for profile in sorted(profiles)) or (
        "未指定" if locale == "zh" else "unavailable"
    )
    pinned_count = sum(allocation["pinned"] for allocation in allocations.values())

    if locale == "zh":
        lines = [
            "", "## 智能配给摘要", "",
            f"- 预算档位：{profile_text}",
            f"- 人工锁定任务数：`{pinned_count}`",
        ]
        if allocations:
            lines.extend(["", "| 任务 | 服务商 | 模型 | 配给原因 |", "| :--- | :--- | :--- | :--- |"])
            for task_id, allocation in allocations.items():
                provider_label = display_provider_name(str(allocation["provider"]), "zh")
                cells = (f"`{task_id}`", provider_label, f"`{allocation['model']}`", str(allocation["reason"]))
                lines.append("| " + " | ".join(_escape_cell(c) for c in cells) + " |")
        if step_ups:
            lines.extend(["", "**运行期阶梯升档记录**", ""])
            for event in step_ups:
                lines.append(
                    f"- `{event['task_id']}` 第 {event['attempt']} 次尝试 — `{event['from']}` → `{event['to']}`"
                )
        return lines

    lines = [
        "", "## Smart Allocation Summary", "",
        f"- Budget profile {profile_text}",
        f"- Pinned tasks `{pinned_count}`",
    ]
    if allocations:
        lines.extend(["", "| Task | Provider | Model | Reason |", "| :--- | :--- | :--- | :--- |"])
        for task_id, allocation in allocations.items():
            cells = (
                f"`{task_id}`", f"`{allocation['provider']}`", f"`{allocation['model']}`", allocation["reason"],
            )
            lines.append("| " + " | ".join(_escape_cell(c) for c in cells) + " |")
    if step_ups:
        lines.extend(["", "**Step-ups**", ""])
        for event in step_ups:
            lines.append(f"- `{event['task_id']}` attempt {event['attempt']} — `{event['from']}` → `{event['to']}`")
    return lines
