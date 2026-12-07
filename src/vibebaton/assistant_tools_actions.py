"""Proposal-only tools shared by Studio assistant answer channels.

Dispatch decoded requests through call_tool with a turn-aware ToolContext.
The tools queue client events and return summaries for the model. Apply a
proposed change through its card's confirmation route.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from urllib.parse import quote, unquote

from . import assistant_actions
from .assistant_action_fence import ACTION_FENCE_INFO, ActionBlock
from .assistant_actions import ActionDef, ActionError
from .assistant_boundaries import (
    BOUNDARY_CREDENTIALS, BOUNDARY_ENGINE_STATE, BOUNDARY_FINAL_MERGE,
    BOUNDARY_OUTSIDE_WORKSPACE, BOUNDARY_RUN_IN_PROGRESS, boundary_text,
)
from .assistant_routes import validate_route
from .assistant_tools import REGISTRY, ToolContext, ToolDef, ToolResult, call_tool, reject


_CARD_LIMIT = 3
_CARD_LIMIT_REASON = "A single answer can generate at most three confirmation cards."
_CARD_COPY_FIELDS = frozenset({
    "summary", "title", "description", "label", "rows", "notes", "scope", "before", "after",
})
_BOUNDARY_CODES = (
    BOUNDARY_ENGINE_STATE, BOUNDARY_CREDENTIALS, BOUNDARY_OUTSIDE_WORKSPACE,
    BOUNDARY_FINAL_MERGE, BOUNDARY_RUN_IN_PROGRESS,
)


def _proposal_tool(action: ActionDef) -> ToolDef:
    name = f"propose_{action.name}"

    def handler(context: ToolContext, arguments: Mapping[str, object]) -> ToolResult:
        turn = context.turn
        if turn is None or turn.action_context is None:
            return reject(name, "Action proposals require a Studio chat turn.")
        if turn.card_count >= _CARD_LIMIT:
            return reject(name, _CARD_LIMIT_REASON)

        # Presentation fields belong to the preview. The action validator checks the remaining parameters.
        params = {key: value for key, value in arguments.items() if key not in _CARD_COPY_FIELDS}
        ctx = turn.action_context
        try:
            card = assistant_actions.propose(
                action.name, params, ctx, ctx.server.card_registry, after_repo_read=turn.after_repo_read,
            )
        except ActionError as exc:
            return reject(name, exc.reason)

        turn.card_count += 1
        turn.events.append(("card", assistant_actions.card_to_event(card)))
        return ToolResult(ok=True, data={
            "message": ("已生成确认卡，等待用户确认。" if ctx.language == "zh"
                        else "Confirmation card generated, waiting for the user."),
            "scope": card.scope,
            "rows": card.rows,
        })

    return ToolDef(name=name, description=f"Propose {action.name} for user confirmation.",
                   parameters=action.params_schema, handler=handler)


def _open_view(context: ToolContext, arguments: Mapping[str, object]) -> ToolResult:
    if not {"route"} <= arguments.keys() <= {"route", "navigate_now"}:
        return reject("open_view", "Provide the route and, optionally, navigate_now.")
    navigate_now = arguments.get("navigate_now", False)
    if not isinstance(navigate_now, bool):
        return reject("open_view", "navigate_now must be true or false.")
    try:
        route, label_zh, label_en = validate_route(arguments["route"])
    except ValueError as exc:
        return reject("open_view", str(exc))
    if context.turn is None:
        return reject("open_view", "Navigation links require a Studio chat turn.")
    from .assistant_tools_run import _RunEvidenceStore

    run = re.fullmatch(r"#/run/([^/]+)/[a-z]+", route)
    # A link must lead somewhere real: a run route names a run recorded in this workspace.
    if run and _RunEvidenceStore(context.store).get_run(unquote(run.group(1))) is None:
        return reject("open_view", "That run is not recorded in this workspace. Use list_runs to find the run.")

    label = label_zh if context.view.get("locale") == "zh" else label_en
    payload: dict[str, object] = {"route": route, "label": label}
    if navigate_now:
        payload["navigate_now"] = True
    context.turn.events.append(("navigate", payload))
    return ToolResult(ok=True, data=payload)


def _report_boundary(context: ToolContext, arguments: Mapping[str, object]) -> ToolResult:
    code = arguments.get("code")
    if arguments.keys() != {"code"} or not isinstance(code, str) or code not in _BOUNDARY_CODES:
        return reject("report_boundary", "Provide one of the registered boundary codes.")
    if context.turn is None:
        return reject("report_boundary", "Boundary notices require a Studio chat turn.")

    text = boundary_text(code, context.view.get("locale", "en"))
    route = text["entry_route"]
    if "{run_id}" in route:
        run_id = context.view.get("run_id")
        text["entry_route"] = route.replace("{run_id}", quote(run_id, safe="")) if run_id else "#/blueprint"
    payload: dict[str, object] = {"code": code, **text}
    context.turn.events.append(("boundary", payload))
    return ToolResult(ok=True, data=payload)


def dispatch_fenced_proposal(context: ToolContext, block: ActionBlock) -> bool:
    """Dispatch a decoded block. Return False when the answer needs a format notice."""
    if "action" in block:
        action = block["action"]
        if action not in assistant_actions.ACTIONS:
            return False
        result = call_tool(f"propose_{action}", context, block.get("params"))
        return result.ok or result.data.get("reason") in (_CARD_LIMIT_REASON, "workspace_changed")
    if "boundary" in block:
        return call_tool("report_boundary", context, {"code": block["boundary"]}).ok
    if "open_view" in block:
        arguments: dict[str, object] = {"route": block["open_view"]}
        if block.get("navigate_now"):
            arguments["navigate_now"] = True
        return call_tool("open_view", context, arguments).ok
    return False


def fence_instructions() -> str:
    """Describe the fence format and list parameters from the action registry."""
    signatures: list[str] = []
    for name, action in sorted(assistant_actions.ACTIONS.items()):
        properties = action.params_schema["properties"]
        required = action.params_schema.get("required", [])
        assert isinstance(properties, dict) and isinstance(required, list)
        params = ", ".join(key if key in required else f"{key}?" for key in properties)
        signatures.append(f"{name}({params})")
    codes = ", ".join(code for code in _BOUNDARY_CODES if code != BOUNDARY_RUN_IN_PROGRESS)
    return (
        f"Put each JSON proposal in its own fence. Offer at most {_CARD_LIMIT} action proposals.\n"
        f"```{ACTION_FENCE_INFO}\n"
        '{"action":"set_budget_profile","params":{"profile":"eco"}}\n'
        "```\n"
        '{"boundary":"BOUNDARY_CREDENTIALS"} and {"open_view":"#/blueprint"} use the same fence format.\n'
        f"Boundary codes are {codes}.\n"
        "Use {} for empty params and choose either preset or gates for approval policies.\n"
        "Actions and params (? marks optional fields)\n"
        + "\n".join(signatures)
    )


TOOLS: dict[str, ToolDef] = {
    tool.name: tool for tool in map(_proposal_tool, assistant_actions.ACTIONS.values())
}
TOOLS.update({
    "open_view": ToolDef(
        name="open_view",
        description="Offer a link to a Studio view, such as #/blueprint or #/settings/project.",
        parameters={"type": "object", "properties": {
            "route": {"type": "string"},
            "navigate_now": {
                "type": "boolean",
                "description": "True only when the user explicitly asks to go there now; Studio then opens it "
                               "after a short countdown the user can cancel. Otherwise only a link is shown.",
            },
        }, "required": ["route"], "additionalProperties": False},
        handler=_open_view,
    ),
    "report_boundary": ToolDef(
        name="report_boundary",
        description="Show the Studio boundary notice and its safe alternative.",
        parameters={"type": "object", "properties": {"code": {"type": "string", "enum": list(_BOUNDARY_CODES)}},
                    "required": ["code"], "additionalProperties": False},
        handler=_report_boundary,
    ),
})
REGISTRY.update(TOOLS)
