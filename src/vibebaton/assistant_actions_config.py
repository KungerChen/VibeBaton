"""Project configuration and memory actions for the Studio assistant.

Importing this module registers its actions in ``assistant_actions.ACTIONS``.
Previews read the live configuration and memory state; confirmed execution
delegates to the same locked REST helpers used by the matching routes.
"""

from __future__ import annotations

import re

from collections.abc import Mapping

from . import assistant_config, model_catalog
from .approval_policy import ALLOWED_APPROVAL_GATES, APPROVAL_PRESETS, normalize_gates, resolve_preset_name
from .assistant_actions import ActionContext, ActionDef, ActionError, Preview, PreviewRow, register_action
from .assistant_memory import MAX_ITEMS, InvalidMemory, MemoryStore, validate_content, validate_tags
from .config import _parse_limits

APPROVAL_POLICY_ACTION = "set_project_approval_policy"
LIMITS_ACTION = "set_project_limits"
MEMORY_ACTION = "save_memory"
ROLE_MODEL_ACTION = "set_role_model"

_LIMIT_KEYS = ("max_invocations", "max_model_minutes", "max_reported_cost_usd")


def _current_gates(ctx: ActionContext) -> list[str]:
    return list(normalize_gates(ctx.server.loader.current.policies.require_human_approval_at))


def _validate_approval_policy(params: Mapping[str, object], ctx: ActionContext) -> dict[str, object]:
    keys = set(params)
    if keys == {"preset"}:
        preset = params["preset"]
        try:
            if not isinstance(preset, str):
                raise ValueError("preset must be a string")
            gates = resolve_preset_name(preset)
        except ValueError as exc:
            raise ActionError("invalid_approval_policy") from exc
    elif keys == {"gates"}:
        try:
            gates = normalize_gates(params["gates"])
        except ValueError as exc:
            raise ActionError("invalid_approval_policy") from exc
    else:
        raise ActionError("invalid_params")
    return {"gates": list(gates)}


def _approval_policy_fingerprint(params: dict[str, object], ctx: ActionContext) -> list[str]:
    return _current_gates(ctx)


def _preview_approval_policy(params: dict[str, object], ctx: ActionContext) -> Preview:
    before = _current_gates(ctx)
    after = list(params["gates"])
    label = "审批关卡" if ctx.language == "zh" else "Approval gates"
    return Preview(
        rows=[{"label": label, "before": before, "after": after}],
        notes=[],
        fingerprint=before,
        relaxing=bool(set(before) - set(after)),
    )


def _execute_approval_policy(params: dict[str, object], ctx: ActionContext) -> tuple[int, dict[str, object]]:
    from .web_server import _post_config_roles_locked

    gates = list(params["gates"])
    return _post_config_roles_locked(ctx.server, {"policies": {"approval_policy": gates}})


def _current_limit_values(ctx: ActionContext) -> list[int | float]:
    limits = ctx.server.loader.current.limits
    return [limits.max_invocations, limits.max_model_minutes, limits.max_reported_cost_usd]


def _resolved_limit_values(params: Mapping[str, object], ctx: ActionContext) -> dict[str, object]:
    limits = ctx.server.loader.current.limits
    values: dict[str, object] = {
        "max_invocations": limits.max_invocations,
        "max_model_minutes": limits.max_model_minutes,
        "max_reported_cost_usd": limits.max_reported_cost_usd,
    }
    for key in _LIMIT_KEYS:
        if key in params:
            value = params[key]
            values[key] = 0 if value is None else value
    return values


def _limit_relaxes(before: int | float, after: int | float) -> bool:
    """Zero means unlimited: clearing a finite limit to zero or raising it relaxes it."""
    return before > 0 and (after == 0 or after > before)


def _validate_limits(params: Mapping[str, object], ctx: ActionContext) -> dict[str, object]:
    if set(params) - set(_LIMIT_KEYS):
        raise ActionError("invalid_limits")
    normalized = {key: 0 if value is None else value for key, value in params.items()}
    try:
        settings = _parse_limits(normalized)
    except ValueError as exc:
        raise ActionError("invalid_limits") from exc
    return {key: getattr(settings, key) for key in normalized}


def _limits_fingerprint(params: dict[str, object], ctx: ActionContext) -> tuple[int | float, ...]:
    return tuple(_current_limit_values(ctx))


def _preview_limits(params: dict[str, object], ctx: ActionContext) -> Preview:
    before = _current_limit_values(ctx)
    resolved = _parse_limits(_resolved_limit_values(params, ctx))
    after = [resolved.max_invocations, resolved.max_model_minutes, resolved.max_reported_cost_usd]
    labels = (
        ("调用上限", "Max invocations"),
        ("模型时长上限（分钟）", "Max model minutes"),
        ("报告费用上限（USD）", "Max reported cost (USD)"),
    )
    rows = [
        {"label": labels[index][0 if ctx.language == "zh" else 1],
         "before": before[index], "after": after[index]}
        for index in range(len(_LIMIT_KEYS))
    ]
    return Preview(
        rows=rows,
        notes=[],
        fingerprint=tuple(before),
        relaxing=any(_limit_relaxes(before[index], after[index]) for index in range(len(_LIMIT_KEYS))),
    )


def _execute_limits(params: dict[str, object], ctx: ActionContext) -> tuple[int, dict[str, object]]:
    from .web_server import _put_config_limits_locked

    return _put_config_limits_locked(ctx.server, _resolved_limit_values(params, ctx))


def _validate_role_model(params: Mapping[str, object], ctx: ActionContext) -> dict[str, object]:
    keys = set(params)
    if not {"role", "model"} <= keys or keys - {"role", "model", "provider"}:
        raise ActionError("invalid_params")
    role = params["role"]
    model = params["model"]
    if not isinstance(role, str) or not isinstance(model, str) or not model.strip():
        raise ActionError("invalid_model")
    config = ctx.server.loader.current
    if role not in config.roles:
        raise ActionError("unknown_role")
    validated: dict[str, object] = {"role": role, "model": model.strip()}
    if "provider" in params:
        provider = params["provider"]
        if not isinstance(provider, str) or (
            provider not in config.providers and provider != "host_native"
        ):
            raise ActionError("invalid_provider")
        validated["provider"] = provider
    return validated


def _normalize_role_spec(params: dict[str, object], ctx: ActionContext) -> dict[str, object]:
    from .web_server import _catalog_models

    config = ctx.server.loader.current
    role = config.roles[str(params["role"])]
    provider = params.get("provider", role.provider)
    catalog = _catalog_models(ctx.server) or model_catalog.BUNDLED_MODELS
    return model_catalog.normalize_spec_string(
        str(params["model"]), catalog, default_provider=str(provider),
    )


def _current_role_values(params: Mapping[str, object], ctx: ActionContext) -> tuple[str, str]:
    role = ctx.server.loader.current.roles[str(params["role"])]
    return role.provider, role.model


def _role_model_fingerprint(params: dict[str, object], ctx: ActionContext) -> tuple[str, str]:
    """The provider changes the normalization outcome, so the card tracks both values."""
    return _current_role_values(params, ctx)


def _preview_role_model(params: dict[str, object], ctx: ActionContext) -> Preview:
    before_provider, before = _current_role_values(params, ctx)
    normalized = _normalize_role_spec(params, ctx)
    after = str(normalized["spec"])
    rows: list[PreviewRow] = []
    if "provider" in params and params["provider"] != before_provider:
        rows.append({
            "label": "服务商" if ctx.language == "zh" else "Provider",
            "before": before_provider,
            "after": params["provider"],
        })
    rows.append({
        "label": "角色模型" if ctx.language == "zh" else "Role model",
        "before": before,
        "after": after,
    })
    role = params["role"]
    notes = [f"目标角色 {role}" if ctx.language == "zh" else f"Target role {role}"]
    if normalized["changed"]:
        notes.append(
            f"模型规格已规范化为 {after}"
            if ctx.language == "zh"
            else f"Model spec normalized to {after}"
        )
    return Preview(
        rows=rows,
        notes=notes,
        fingerprint=(before_provider, before),
        relaxing=False,
    )


def _execute_role_model(params: dict[str, object], ctx: ActionContext) -> tuple[int, dict[str, object]]:
    from .web_server import _put_config_role_locked

    body: dict[str, object] = {"model": params["model"]}
    if "provider" in params:
        body["provider"] = params["provider"]
    return _put_config_role_locked(ctx.server, str(params["role"]), body)


def _memory_snapshot(ctx: ActionContext) -> tuple[int, int]:
    """Return used code points and the item count; unreadable storage reads as empty."""
    try:
        items = MemoryStore(ctx.server.repo_path).list_items()
        return sum(len(item["content"]) for item in items), len(items)
    except Exception:
        # The card must stay confirmable even when the store is missing or damaged.
        return 0, 0


def _validate_memory(params: Mapping[str, object], ctx: ActionContext) -> dict[str, object]:
    if ctx.session_mode == "temporary":
        raise ActionError("temporary_conversation")
    if set(params) - {"content", "tags"} or "content" not in params:
        raise ActionError("invalid_params")
    try:
        content = validate_content(params["content"])
        tags = validate_tags(params.get("tags", ()))
    except InvalidMemory as exc:
        raise ActionError("invalid_memory") from exc
    validated: dict[str, object] = {"content": content}
    if "tags" in params:
        validated["tags"] = tags
    return validated


def _memory_fingerprint(params: dict[str, object], ctx: ActionContext) -> bool:
    return _memory_snapshot(ctx)[1] >= MAX_ITEMS


def _preview_memory(params: dict[str, object], ctx: ActionContext) -> Preview:
    used, count = _memory_snapshot(ctx)
    limit = assistant_config.load(ctx.server.assistant_config_path).advanced.memory_inject_chars
    content = str(params["content"])
    index = 0 if ctx.language == "zh" else 1
    labels = (
        ("将保存的记忆", "Memory to save"),
        ("记忆占用", "Memory usage"),
    )
    return Preview(
        rows=[
            {"label": labels[0][index], "before": "", "after": content},
            {"label": labels[1][index], "before": f"{used} / {limit}",
             "after": f"{used + len(content)} / {limit}"},
        ],
        notes=[],
        fingerprint=count >= MAX_ITEMS,
        relaxing=False,
    )


def _execute_memory(params: dict[str, object], ctx: ActionContext) -> tuple[int, dict[str, object]]:
    from .web_server import _save_memory_locked

    # A card comes from a conversation; record which one (a manual entry records none).
    body: dict[str, object] = {"content": params["content"]}
    if re.fullmatch(r"[0-9a-f]{32}", ctx.session_id):
        body["source_session_id"] = ctx.session_id
    if "tags" in params:
        body["tags"] = params["tags"]
    return _save_memory_locked(ctx.server, body)


register_action(ActionDef(
    name=APPROVAL_POLICY_ACTION,
    params_schema={
        "type": "object",
        "properties": {
            "preset": {"type": "string", "enum": list(APPROVAL_PRESETS),
                       "description": "A named preset. Give either preset or gates, not both."},
            "gates": {"type": "array", "items": {"type": "string", "enum": list(ALLOWED_APPROVAL_GATES)},
                      "description": "Explicit gate names. Give either preset or gates, not both."},
        },
        "additionalProperties": False,
    },
    scope="project",
    validate=_validate_approval_policy,
    preview=_preview_approval_policy,
    fingerprint=_approval_policy_fingerprint,
    execute=_execute_approval_policy,
    lock_mode="all",
))

register_action(ActionDef(
    name=LIMITS_ACTION,
    params_schema={
        "type": "object",
        "properties": {
            "max_invocations": {"type": ["integer", "null"], "minimum": 0},
            "max_model_minutes": {"type": ["number", "null"], "minimum": 0},
            "max_reported_cost_usd": {"type": ["number", "null"], "minimum": 0},
        },
        "additionalProperties": False,
    },
    scope="project",
    validate=_validate_limits,
    preview=_preview_limits,
    fingerprint=_limits_fingerprint,
    execute=_execute_limits,
    lock_mode="all",
))

register_action(ActionDef(
    name=ROLE_MODEL_ACTION,
    params_schema={
        "type": "object",
        "properties": {
            "role": {"type": "string"},
            "model": {"type": "string"},
            "provider": {"type": "string"},
        },
        "required": ["role", "model"],
        "additionalProperties": False,
    },
    scope="project",
    validate=_validate_role_model,
    preview=_preview_role_model,
    fingerprint=_role_model_fingerprint,
    execute=_execute_role_model,
    lock_mode="all",
))

register_action(ActionDef(
    name=MEMORY_ACTION,
    params_schema={
        "type": "object",
        "properties": {
            "content": {"type": "string", "minLength": 1, "maxLength": 2000},
            "tags": {
                "type": "array",
                "items": {"type": "string", "maxLength": 32},
                "maxItems": 8,
            },
        },
        "required": ["content"],
        "additionalProperties": False,
    },
    scope="project",
    validate=_validate_memory,
    preview=_preview_memory,
    fingerprint=_memory_fingerprint,
    execute=_execute_memory,
    lock_mode="all",
))
