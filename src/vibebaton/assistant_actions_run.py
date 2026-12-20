"""Run-level assistant actions for pause, resume and approval policy.

Previews only read the run store. A run without a recorded policy uses the
project default for its before values and never initializes a baseline.
Confirmed execution delegates to the same locked helpers as the run routes.
"""

from __future__ import annotations

from collections.abc import Mapping

from .approval_policy import APPROVAL_PRESETS, normalize_gates, resolve_preset_name
from .assistant_actions import ActionContext, ActionDef, ActionError, Card, Preview, register_action
from .config import approval_policy_of
from .schemas import RunStatus

PAUSE_ACTION = "pause_run"
RESUME_ACTION = "resume_run"
APPROVAL_POLICY_ACTION = "set_run_approval_policy"
RESOLVE_DECISION_ACTION = "resolve_decision"
EXECUTE_RECOVERY_ACTION = "execute_recovery"


def _workspace_run_id(params: Mapping[str, object], ctx: ActionContext) -> str:
    run_id = params.get("run_id")
    if not isinstance(run_id, str) or not run_id:
        raise ActionError("invalid_params")
    if ctx.server.store.get_run(run_id) is None:
        raise ActionError("unknown_run")
    return run_id


def _run_status(params: dict[str, object], ctx: ActionContext) -> str | None:
    run = ctx.server.store.get_run(str(params["run_id"]))
    return run["status"] if run is not None else None


def _status_fingerprint(params: dict[str, object], ctx: ActionContext) -> str | None:
    return _run_status(params, ctx)


def _target_run_note(params: dict[str, object], ctx: ActionContext) -> str:
    label = "目标运行" if ctx.language == "zh" else "Target run"
    return f"{label} {params['run_id']}"


def _status_preview(params: dict[str, object], ctx: ActionContext, after: RunStatus) -> Preview:
    before = _run_status(params, ctx)
    label = "运行状态" if ctx.language == "zh" else "Run status"
    return Preview(
        rows=[{"label": label, "before": before, "after": after.value}],
        notes=[_target_run_note(params, ctx)], fingerprint=before, relaxing=False,
    )


def _validate_run_control(params: Mapping[str, object], ctx: ActionContext) -> dict[str, object]:
    if params.keys() != {"run_id"}:
        raise ActionError("invalid_params")
    return {"run_id": _workspace_run_id(params, ctx)}


def _preview_pause_run(params: dict[str, object], ctx: ActionContext) -> Preview:
    return _status_preview(params, ctx, RunStatus.PAUSED)


def _preview_resume_run(params: dict[str, object], ctx: ActionContext) -> Preview:
    return _status_preview(params, ctx, RunStatus.RUNNING)


def _execute_pause_run(
    params: dict[str, object], ctx: ActionContext, card: Card | None = None,
) -> tuple[int, dict[str, object]]:
    from .web_server import _post_run_control_locked

    return _post_run_control_locked(ctx.server, str(params["run_id"]), {"action": "pause"})


def _execute_resume_run(
    params: dict[str, object], ctx: ActionContext, card: Card | None = None,
) -> tuple[int, dict[str, object]]:
    from .web_server import _post_run_control_locked

    return _post_run_control_locked(ctx.server, str(params["run_id"]), {"action": "resume"})


def _current_policy(params: dict[str, object], ctx: ActionContext) -> tuple[list[str], int]:
    snapshot = ctx.server.store.effective_approval_policy_snapshot(str(params["run_id"]))
    if snapshot is None:
        return list(approval_policy_of(ctx.server.loader.current.policies)["gates"]), 0
    return list(snapshot.policy.gates), snapshot.policy.version


def _policy_version(params: dict[str, object], ctx: ActionContext) -> int:
    return _current_policy(params, ctx)[1]


def _validate_run_approval_policy(params: Mapping[str, object], ctx: ActionContext) -> dict[str, object]:
    if "run_id" not in params:
        raise ActionError("invalid_params")
    run_id = _workspace_run_id(params, ctx)
    keys = set(params)
    if keys == {"run_id", "preset"}:
        preset = params["preset"]
        try:
            if not isinstance(preset, str):
                raise ValueError("preset must be a string")
            gates = normalize_gates(list(resolve_preset_name(preset)))
        except ValueError as exc:
            raise ActionError("invalid_approval_policy") from exc
    elif keys == {"run_id", "gates"}:
        try:
            gates = normalize_gates(params["gates"])
        except ValueError as exc:
            raise ActionError("invalid_approval_policy") from exc
    else:
        raise ActionError("invalid_params")
    return {"run_id": run_id, "gates": list(gates)}


def _run_approval_policy_fingerprint(params: dict[str, object], ctx: ActionContext) -> int:
    return _policy_version(params, ctx)


def _preview_run_approval_policy(params: dict[str, object], ctx: ActionContext) -> Preview:
    before, version = _current_policy(params, ctx)
    after = list(params["gates"])
    label = "审批关卡" if ctx.language == "zh" else "Approval gates"
    return Preview(
        rows=[{"label": label, "before": before, "after": after}],
        notes=[_target_run_note(params, ctx)],
        fingerprint=version,
        relaxing=bool(set(before) - set(after)),
    )


def _policy_write_guards(
    card: Card | str | None, params: dict[str, object], ctx: ActionContext,
) -> tuple[str, int]:
    """Return the idempotency key and expected version for the policy write.

    A card supplies both values. A bare card id is accepted for callers that
    only kept the id; the current version then stands in for the rechecked
    card fingerprint.
    """
    if isinstance(card, Card):
        return card.card_id, int(card.fingerprint)
    if isinstance(card, str) and card:
        return card, _policy_version(params, ctx)
    raise ActionError("card_required")


def _execute_run_approval_policy(
    params: dict[str, object], ctx: ActionContext, card: Card | str | None = None,
) -> tuple[int, dict[str, object]]:
    from .web_server import _post_run_approval_policy_locked

    idempotency_key, expected_version = _policy_write_guards(card, params, ctx)
    return _post_run_approval_policy_locked(ctx.server, str(params["run_id"]), {
        "gates": list(params["gates"]),
        "expected_policy_version": expected_version,
        "idempotency_key": idempotency_key,
    })


register_action(ActionDef(
    name=PAUSE_ACTION,
    params_schema={
        "type": "object",
        "properties": {"run_id": {"type": "string"}},
        "required": ["run_id"],
        "additionalProperties": False,
    },
    scope="run",
    validate=_validate_run_control,
    preview=_preview_pause_run,
    fingerprint=_status_fingerprint,
    execute=_execute_pause_run,
    lock_mode="launch_only",
))

register_action(ActionDef(
    name=RESUME_ACTION,
    params_schema={
        "type": "object",
        "properties": {"run_id": {"type": "string"}},
        "required": ["run_id"],
        "additionalProperties": False,
    },
    scope="run",
    validate=_validate_run_control,
    preview=_preview_resume_run,
    fingerprint=_status_fingerprint,
    execute=_execute_resume_run,
    lock_mode="launch_only",
    description=(
        "Propose resuming a simply paused run. For failed or interrupted runs that need a verified "
        "unified recovery plan (retry, handoff return, diagnosis, or interrupted resume), use propose_execute_recovery."
    ),
))

register_action(ActionDef(
    name=APPROVAL_POLICY_ACTION,
    params_schema={
        "type": "object",
        "properties": {
            "run_id": {"type": "string"},
            "preset": {"type": "string", "enum": list(APPROVAL_PRESETS),
                       "description": "A named preset. Give either preset or gates, not both."},
            "gates": {"type": "array", "items": {"type": "string"},
                      "description": "Explicit gate names. Give either preset or gates, not both."},
        },
        "required": ["run_id"],
        "additionalProperties": False,
    },
    scope="run",
    validate=_validate_run_approval_policy,
    preview=_preview_run_approval_policy,
    fingerprint=_run_approval_policy_fingerprint,
    execute=_execute_run_approval_policy,
    lock_mode="launch_only",
))


def _open_decision_row(
    ctx: ActionContext, run_id: str, decision_id: str,
) -> tuple[dict[str, object], dict[str, object], int]:
    store = ctx.server.store
    run = store.get_run(run_id)
    if run is None:
        raise ActionError("unknown_run")
    if run["status"] == RunStatus.READY_FOR_FINAL_GATE.value:
        raise ActionError("final_gate_excluded")
    if run["status"] == RunStatus.SUPERSEDED.value or run["archived_at"] is not None:
        raise ActionError("run_terminal")
    state = store.get_decision_state(run_id)
    if state is None:
        raise ActionError("decision_not_open")
    row = next((d for d in state["open_decisions"] if d["decision_id"] == decision_id), None)
    if row is None:
        raise ActionError("decision_not_open")
    return run, dict(row), int(state["policy_version"])


def _validate_resolve_decision(params: Mapping[str, object], ctx: ActionContext) -> dict[str, object]:
    keys = set(params)
    if not {"run_id", "decision_id", "decision"} <= keys or keys - {"run_id", "decision_id", "decision", "note"}:
        raise ActionError("invalid_params")
    run_id = _workspace_run_id(params, ctx)
    decision_id, decision = params["decision_id"], params["decision"]
    note = params.get("note", "")
    if not isinstance(decision_id, str) or not decision_id.strip() or decision not in ("approve", "reject"):
        raise ActionError("invalid_params")
    if not isinstance(note, str):
        raise ActionError("invalid_params")
    _open_decision_row(ctx, run_id, decision_id)
    return {"run_id": run_id, "decision_id": decision_id, "decision": decision, "note": note}


def _resolve_decision_fingerprint(params: dict[str, object], ctx: ActionContext) -> tuple[str, int]:
    _, row, version = _open_decision_row(ctx, str(params["run_id"]), str(params["decision_id"]))
    return str(row["decision_id"]), version


def _preview_resolve_decision(params: dict[str, object], ctx: ActionContext) -> Preview:
    _, row, version = _open_decision_row(ctx, str(params["run_id"]), str(params["decision_id"]))
    target = row.get("task_id") or row.get("milestone_id") or params["run_id"]
    label = "待决策处理" if ctx.language == "zh" else "Decision resolution"
    return Preview(
        rows=[{"label": label, "before": f"pending (v{version})", "after": str(params["decision"])}],
        notes=[f"{params['run_id']} · {params['decision_id']} · {target}"],
        fingerprint=(str(row["decision_id"]), version),
        relaxing=False,
    )


def _execute_resolve_decision(
    params: dict[str, object], ctx: ActionContext, card: Card | None = None,
) -> tuple[int, dict[str, object]]:
    from .web_server import _resolve_decision_locked

    if card is None:
        raise ActionError("card_required")
    _, version = card.fingerprint
    run_id, decision_id = str(params["run_id"]), str(params["decision_id"])
    _, row, _ = _open_decision_row(ctx, run_id, decision_id)
    task_id = str(row["task_id"]) if row.get("task_id") else None
    return _resolve_decision_locked(
        ctx.server, run_id, str(params["decision"]),
        note=str(params.get("note", "")),
        decision_id=decision_id,
        expected_policy_version=int(version),
        idempotency_key=card.card_id,
        task_id=task_id,
    )


def _recovery_plan(ctx: ActionContext, run_id: str) -> dict[str, object]:
    from . import web_recovery

    try:
        plan = web_recovery._plan(web_recovery._Workspace.capture(ctx.server), run_id)
    except Exception as exc:
        raise ActionError("recovery_unavailable") from exc
    return plan.view


def _validate_execute_recovery(params: Mapping[str, object], ctx: ActionContext) -> dict[str, object]:
    if params.keys() != {"run_id", "plan_id"}:
        raise ActionError("invalid_params")
    run_id = _workspace_run_id(params, ctx)
    plan_id = params["plan_id"]
    if not isinstance(plan_id, str) or not plan_id.strip():
        raise ActionError("invalid_params")
    view = _recovery_plan(ctx, run_id)
    if not view.get("can_execute") or view.get("plan_id") != plan_id:
        raise ActionError("recovery_not_ready")
    return {"run_id": run_id, "plan_id": plan_id}


def _execute_recovery_fingerprint(params: dict[str, object], ctx: ActionContext) -> str:
    view = _recovery_plan(ctx, str(params["run_id"]))
    if not view.get("can_execute"):
        raise ValueError("recovery_not_ready")
    return str(view["plan_id"])


def _preview_execute_recovery(params: dict[str, object], ctx: ActionContext) -> Preview:
    view = _recovery_plan(ctx, str(params["run_id"]))
    label = "恢复操作" if ctx.language == "zh" else "Recovery action"
    return Preview(
        rows=[{"label": label, "before": str(view.get("state") or ""), "after": str(view.get("action") or "")}],
        notes=[str(view.get("next_step") or ""), str(view.get("preserved") or "")],
        fingerprint=str(view["plan_id"]),
        relaxing=False,
    )


def _execute_recovery_action(
    params: dict[str, object], ctx: ActionContext, card: Card | None = None,
) -> tuple[int, dict[str, object]]:
    from .web_server import _execute_recovery_locked

    return _execute_recovery_locked(
        ctx.server, str(params["run_id"]), str(params["plan_id"]), locale=ctx.language,
    )


register_action(ActionDef(
    name=RESOLVE_DECISION_ACTION,
    params_schema={
        "type": "object",
        "properties": {
            "run_id": {"type": "string"},
            "decision_id": {"type": "string"},
            "decision": {"type": "string", "enum": ["approve", "reject"]},
            "note": {"type": "string"},
        },
        "required": ["run_id", "decision_id", "decision"],
        "additionalProperties": False,
    },
    scope="run",
    validate=_validate_resolve_decision,
    preview=_preview_resolve_decision,
    fingerprint=_resolve_decision_fingerprint,
    execute=_execute_resolve_decision,
    lock_mode="all",
    local_desktop_only=True,
    description=(
        "Propose approving or rejecting an open non-final-gate run decision via confirmation card. "
        "Strictly excludes final-gate (/finalize) approval and rollback."
    ),
))

register_action(ActionDef(
    name=EXECUTE_RECOVERY_ACTION,
    params_schema={
        "type": "object",
        "properties": {
            "run_id": {"type": "string"},
            "plan_id": {"type": "string"},
        },
        "required": ["run_id", "plan_id"],
        "additionalProperties": False,
    },
    scope="run",
    validate=_validate_execute_recovery,
    preview=_preview_execute_recovery,
    fingerprint=_execute_recovery_fingerprint,
    execute=_execute_recovery_action,
    lock_mode="all",
    local_desktop_only=True,
    description=(
        "Propose executing a fresh, verified unified recovery plan (bound to plan_id) via confirmation card. "
        "Distinct from propose_resume_run, which only resumes a simply paused run."
    ),
))
