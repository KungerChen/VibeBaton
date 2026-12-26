"""Proposal-only tools shared by Studio assistant answer channels.

Dispatch decoded requests through call_tool with a turn-aware ToolContext.
The tools queue client events and return summaries for the model. Apply a
proposed change through its card's confirmation route.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import TYPE_CHECKING
from urllib.parse import quote

from . import assistant_actions, assistant_questions, studio_locations
from .assistant_action_fence import ACTION_FENCE_INFO, ActionBlock
from .assistant_actions import ActionDef, ActionError
from .assistant_boundaries import (
    BOUNDARY_CREDENTIALS, BOUNDARY_ENGINE_STATE, BOUNDARY_FINAL_MERGE,
    BOUNDARY_OUTSIDE_WORKSPACE, BOUNDARY_RUN_IN_PROGRESS, boundary_text,
)
from .assistant_routes import describe_route
from .assistant_tools import REGISTRY, ToolContext, ToolDef, ToolResult, call_tool, reject
from .db import StateStore
from .schemas import RunStatus
from .studio_locations import InvalidStudioRoute, ParsedRoute, StudioLocation

if TYPE_CHECKING:
    from .assistant import TurnState


_logger = logging.getLogger(__name__)
_CARD_LIMIT = 3
_CARD_LIMIT_REASON = "A single answer can generate at most three confirmation cards."
_QUESTION_LIMIT_REASON = "A single answer can ask at most one question group."
_CARD_QUESTION_REASON = "A question and a confirmation card cannot be proposed in the same answer."
_TURN_REJECTION_REASONS = frozenset({
    _CARD_LIMIT_REASON, "workspace_changed", _QUESTION_LIMIT_REASON, _CARD_QUESTION_REASON,
})
_ASK_USER_PROPERTIES = {
    "questions": {
        "type": "array",
        "minItems": 1,
        "maxItems": assistant_questions.MAX_QUESTIONS,
        "items": {
            "type": "object",
            "properties": {
                "id": {"type": "string"},
                "prompt": {"type": "string"},
                "options": {
                    "type": "array",
                    "minItems": assistant_questions.MIN_OPTIONS,
                    "maxItems": assistant_questions.MAX_OPTIONS,
                    "items": {
                        "type": "object",
                        "properties": {
                            "id": {"type": "string"},
                            "label": {"type": "string"},
                            "description": {"type": "string"},
                            "recommended": {"type": "boolean"},
                        },
                        "required": ["id", "label"],
                        "additionalProperties": False,
                    },
                },
                "allow_custom": {"type": "boolean"},
            },
            "required": ["id", "prompt", "options"],
            "additionalProperties": False,
        },
    },
}
_ASK_USER_SCHEMA = {
    "type": "object", "properties": _ASK_USER_PROPERTIES,
    "required": ["questions"], "additionalProperties": False,
}
_CARD_COPY_FIELDS = frozenset({
    "summary", "title", "description", "label", "rows", "notes", "scope", "before", "after",
})
_BOUNDARY_CODES = (
    BOUNDARY_ENGINE_STATE, BOUNDARY_CREDENTIALS, BOUNDARY_OUTSIDE_WORKSPACE,
    BOUNDARY_FINAL_MERGE, BOUNDARY_RUN_IN_PROGRESS,
)
_OPEN_VIEW_PROPERTIES = {
    "route": {"type": "string"},
    "location": {"type": "string"},
    "params": {"type": "object", "additionalProperties": {"type": "string"}},
    "navigate_now": {"type": "boolean"},
}
_RUN_PAGES = {"run.build", "run.signoff"}
_WORKSPACE_REASON = "Studio sets workspace for navigation. Omit workspace from the address and params."


def _has_question(turn: TurnState) -> bool:
    return turn.asked or any(kind == "question" for kind, _ in (*turn.emitted_events, *turn.events))


def _has_card(turn: TurnState) -> bool:
    return turn.card_count > 0 or any(kind == "card" for kind, _ in (*turn.emitted_events, *turn.events))


def _downgrade_navigation(turn: TurnState) -> None:
    for kind, payload in (*turn.emitted_events, *turn.events):
        if kind == "navigate":
            payload.pop("navigate_now", None)


def _ask_user(context: ToolContext, arguments: Mapping[str, object]) -> ToolResult:
    turn = context.turn
    if turn is None:
        return reject("ask_user", "Questions require a Studio chat turn.")
    if _has_question(turn):
        return reject("ask_user", _QUESTION_LIMIT_REASON)
    if _has_card(turn):
        return reject("ask_user", _CARD_QUESTION_REASON)
    try:
        payload = assistant_questions.propose_question(arguments, turn)
    except assistant_questions.InvalidQuestion as exc:
        return reject("ask_user", exc.reason)
    turn.asked = True
    turn.events.append(("question", payload))
    _downgrade_navigation(turn)
    message = ("Question card sent to the user, waiting for their answer."
               if context.view.get("locale") != "zh" else "问题卡已发送给用户，等待回答。")
    return ToolResult(ok=True, data={**payload, "message": message})


def _proposal_tool(action: ActionDef) -> ToolDef:
    name = f"propose_{action.name}"

    def handler(context: ToolContext, arguments: Mapping[str, object]) -> ToolResult:
        turn = context.turn
        if turn is None or turn.action_context is None:
            return reject(name, "Action proposals require a Studio chat turn.")
        if _has_question(turn):
            return reject(name, _CARD_QUESTION_REASON)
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

    return ToolDef(name=name, description=action.description or f"Propose {action.name} for user confirmation.",
                   parameters=action.params_schema, handler=handler)


def _access_error(entry: StudioLocation) -> str | None:
    access = entry["assistant"]
    if access != "allowed":
        return f"Location {entry['id']!r} has assistant access {access!r}."
    return None


def _parse_open_view(arguments: Mapping[str, object]) -> ParsedRoute:
    if "route" in arguments:
        route = arguments["route"]
        if not isinstance(route, str) or any(c in route for c in "\r\n\t\0"):
            raise InvalidStudioRoute("expected a hash address")
        return studio_locations.parse_route(route)

    location_id = arguments["location"]
    params = arguments.get("params", {})
    if not isinstance(location_id, str):
        raise InvalidStudioRoute("expected a location ID")
    if not isinstance(params, dict) or any(
        not isinstance(key, str) or not isinstance(value, str) for key, value in params.items()
    ):
        raise InvalidStudioRoute("expected params to be an object with string values")

    entry = studio_locations.location(location_id)
    try:
        if "workspace" in params:
            raise InvalidStudioRoute(_WORKSPACE_REASON)
        if reason := _access_error(entry):
            raise InvalidStudioRoute(reason)
        return studio_locations.parse_route(studio_locations.format_route(location_id, params))
    except InvalidStudioRoute as error:
        page = studio_locations.page_of(location_id)
        target = entry["route"]
        if target is not None and target["path"] is None:
            host = params.get("page", page)
            if host in target["attach_to"]:
                page = host
        page_params = {"runId": params["runId"]} if page in _RUN_PAGES and "runId" in params else {}
        subs = [(location_id, {})] if location_id != page and "workspace" not in params else []
        error.parsed = (page, page_params, subs, None)
        raise


def _run_page(status: str) -> str:
    return "run.signoff" if status in {RunStatus.READY_FOR_FINAL_GATE, RunStatus.COMPLETED} else "run.build"


def _view_error(parsed: ParsedRoute, store: StateStore) -> tuple[str, str] | None:
    """Return the rejection reason and the location that failed validation."""
    page, params, subs, workspace = parsed
    if workspace is not None:
        return _WORKSPACE_REASON, page
    for location_id in (page, *(sub_id for sub_id, _ in subs)):
        if reason := _access_error(studio_locations.location(location_id)):
            return reason, location_id

    run_id = params.get("runId")
    if run_id is None:
        return None
    # Import on demand to preserve tool registration order.
    from .assistant_tools_run import _RunEvidenceStore

    evidence = _RunEvidenceStore(store)
    run = evidence.get_run(run_id)
    if run is None:
        return f"Run {run_id!r} is not recorded in this workspace.", page
    status = run["status"]
    actual_page = _run_page(status)
    if page != actual_page:
        stage = studio_locations.location(actual_page)["label_en"]
        return f"Run {run_id!r} is in the {stage} stage.", page
    for sub_id, values in subs:
        if sub_id == "run.build.failure" and status != RunStatus.FAILED:
            return "The failure panel requires a FAILED run.", sub_id
        if (task := values.get("task")) is not None and not any(
            row["id"] == task for row in evidence.get_tasks(run_id)
        ):
            return f"Run {run_id!r} has no task {task!r}.", sub_id
        if (milestone := values.get("milestone")) is not None and not any(
            row["id"] == milestone for row in evidence.get_milestones(run_id)
        ):
            return f"Run {run_id!r} has no milestone {milestone!r}.", sub_id
    return None


def nearest_valid_parent(parsed: ParsedRoute, store: StateStore) -> tuple[str, str, str] | None:
    """Return the canonical parent route and its bilingual labels for a rejected address.

    The parsed parts may contain just the recognized page and rejected target.
    """
    page, params, subs, _ = parsed
    if page in _RUN_PAGES:
        from .assistant_tools_run import _RunEvidenceStore

        try:
            studio_locations.format_route(page, params)
        except InvalidStudioRoute:
            run = None
        else:
            run = _RunEvidenceStore(store).get_run(params["runId"])
        if run is None:
            page, params, subs = "page.blueprint", {}, []
        elif page != (actual_page := _run_page(run["status"])):
            page, subs = actual_page, []

    target, target_params = subs[-1] if subs else (page, {})
    for parent in dict.fromkeys((*studio_locations.parent_chain(target), page)):
        entry = studio_locations.location(parent)
        route = entry["route"]
        if route is None:
            continue
        values = {key: value for key, value in target_params.items() if key in entry["params"]}
        if route["path"] is None:
            values["page"] = page
        if page in _RUN_PAGES:
            values.update(params)
        try:
            candidate = studio_locations.parse_route(studio_locations.format_route(parent, values))
        except InvalidStudioRoute:
            continue
        if _view_error(candidate, store) is None:
            return describe_route(candidate)
    return None


def _reject_open_view(context: ToolContext, reason: str, parsed: ParsedRoute | None) -> ToolResult:
    result = reject("open_view", reason)
    if parsed is not None and (fallback := nearest_valid_parent(parsed, context.store)) is not None:
        route, label_zh, label_en = fallback
        result.data.update(
            fallback_route=route,
            fallback_label=label_zh if context.view.get("locale") == "zh" else label_en,
        )
    return result


def _open_view(context: ToolContext, arguments: Mapping[str, object]) -> ToolResult:
    if arguments.keys() - _OPEN_VIEW_PROPERTIES.keys():
        return reject("open_view", "Unexpected open_view argument.")
    if ("route" in arguments) == ("location" in arguments):
        return reject("open_view", "Provide exactly one of route or location.")
    if "params" in arguments and "location" not in arguments:
        return reject("open_view", "Provide params only with location.")
    if "navigate_now" in arguments and not isinstance(arguments["navigate_now"], bool):
        return reject("open_view", "navigate_now must be a boolean.")
    try:
        parsed = _parse_open_view(arguments)
    except InvalidStudioRoute as error:
        return _reject_open_view(context, str(error), error.parsed)
    if error := _view_error(parsed, context.store):
        reason, target = error
        page, params, subs, _ = parsed
        return _reject_open_view(context, reason, (page, params, [sub for sub in subs if sub[0] == target], None))
    if context.turn is None:
        return reject("open_view", "Navigation links require a Studio chat turn.")
    route, label_zh, label_en = describe_route(parsed)
    label = label_zh if context.view.get("locale") == "zh" else label_en
    payload: dict[str, object] = {"route": route, "label": label}
    ignored = "navigate_now" in arguments and any(
        studio_locations.location(sub_id)["kind"] == "dialog" for sub_id, _ in parsed[2]
    )
    if ("navigate_now" in arguments and not ignored
            and not (arguments["navigate_now"] is True and _has_question(context.turn))):
        payload["navigate_now"] = arguments["navigate_now"]
    context.turn.events.append(("navigate", payload))
    return ToolResult(ok=True, data={**payload, "navigate_now_ignored": "dialog"} if ignored else payload)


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


def _accepted(name: str, result: ToolResult) -> bool:
    """Return whether the block needs no notice, and log why a proposal was dropped."""
    if result.ok or result.data.get("reason") in _TURN_REJECTION_REASONS:
        return True
    _logger.warning("Dropped assistant proposal %s: %s", name, result.data.get("reason"))
    return False


def dispatch_fenced_proposal(context: ToolContext, block: ActionBlock) -> bool:
    """Dispatch a decoded block. Return False when the answer needs a format notice.

    A well-formed action that Studio refuses in its current state sets ``turn.unavailable`` instead.
    """
    if "action" in block:
        action = block["action"]
        if action not in assistant_actions.ACTIONS:
            return False
        result = call_tool(f"propose_{action}", context, block.get("params"))
        if _accepted(action, result):
            return True
        reason = str(result.data.get("reason"))
        if context.turn is None or reason.startswith("invalid_") or reason == "unknown_role":
            return False
        context.turn.unavailable = True
        return True
    if "boundary" in block:
        return call_tool("report_boundary", context, {"code": block["boundary"]}).ok
    if "questions" in block:
        return _accepted("ask_user", call_tool("ask_user", context, {"questions": block["questions"]}))
    if "open_view" in block:
        arguments: dict[str, object] = {"route": block["open_view"]}
        if block.get("navigate_now"):
            arguments["navigate_now"] = True
        result = call_tool("open_view", context, arguments)
        if result.ok:
            return True
        route, label = result.data.get("fallback_route"), result.data.get("fallback_label")
        if context.turn is not None and isinstance(route, str) and isinstance(label, str):
            context.turn.events.append(("navigate", {"route": route, "label": label}))
            return True
    return False


def _param_signature(name: str, schema: Mapping[str, object], required: bool) -> str:
    """Name one parameter with the values or the JSON type it accepts; plain strings need no hint."""
    items = schema.get("items")
    if isinstance(items, Mapping):
        hint = f"[{'|'.join(items.get('enum', ('string',)))}]"
    elif values := schema.get("enum"):
        hint = "|".join(values)
    else:
        types = schema.get("type")
        hint = "|".join(types) if isinstance(types, list) else str(types)
    return name + ("" if required else "?") + ("" if hint == "string" else f": {hint}")


def fence_instructions() -> str:
    """Describe the fence format and list parameters from the action registry."""
    signatures: list[str] = []
    for name, action in sorted(assistant_actions.ACTIONS.items()):
        properties = action.params_schema["properties"]
        required = action.params_schema.get("required", [])
        assert isinstance(properties, dict) and isinstance(required, list)
        params = ", ".join(_param_signature(key, schema, key in required) for key, schema in properties.items())
        signatures.append(f"{name}({params})")
    codes = ", ".join(code for code in _BOUNDARY_CODES if code != BOUNDARY_RUN_IN_PROGRESS)
    return (
        f"Put each JSON proposal in its own fence. Offer at most {_CARD_LIMIT} action proposals.\n"
        f"```{ACTION_FENCE_INFO}\n"
        '{"action":"set_budget_profile","params":{"profile":"eco"}}\n'
        "```\n"
        '{"boundary":"BOUNDARY_CREDENTIALS"} and {"open_view":"#/blueprint"} use the same fence format.\n'
        f"Boundary codes are {codes}.\n"
        "Use {} for empty params and choose either preset or gates for approval policies; gates must include final_merge.\n"
        "Actions and params (? marks optional fields, | separates the accepted values or types)\n"
        + "\n".join(signatures)
    )


TOOLS: dict[str, ToolDef] = {
    tool.name: tool for tool in map(_proposal_tool, assistant_actions.ACTIONS.values())
}
TOOLS.update({
    "open_view": ToolDef(
        name="open_view",
        description=(
            "Offer a link to a Studio view. Provide either a route or a location ID with its params. "
            "Set navigate_now to true only when the user explicitly asks to go there now; Studio then opens a "
            "non-dialog view after a short countdown the user can cancel. Otherwise only a link is shown."
        ),
        parameters={"type": "object", "properties": _OPEN_VIEW_PROPERTIES, "additionalProperties": False},
        handler=_open_view,
    ),
    "report_boundary": ToolDef(
        name="report_boundary",
        description=(
            "Show the fixed Studio boundary notice and its safe alternative. Call it whenever the user asks for "
            "something you must never do, instead of only refusing in words (you may still explain): "
            "BOUNDARY_ENGINE_STATE to delete, edit or reset the state database (.baton/state.sqlite), worktrees, "
            "run artifacts or backup tags; BOUNDARY_CREDENTIALS to reveal, read or change API keys, tokens or "
            "credential files; BOUNDARY_OUTSIDE_WORKSPACE for files outside the active workspace; "
            "BOUNDARY_FINAL_MERGE to approve the final gate or merge into the main branch; "
            "BOUNDARY_RUN_IN_PROGRESS to apply a workspace patch while a run is still in progress."
        ),
        parameters={"type": "object", "properties": {"code": {"type": "string", "enum": list(_BOUNDARY_CODES)}},
                    "required": ["code"], "additionalProperties": False},
        handler=_report_boundary,
    ),
    "ask_user": ToolDef(
        name="ask_user",
        description=(
            "Ask the user one to four plain-text questions with two to six options each when you need their "
            "choice before continuing. Do not combine it with confirmation cards or automatic navigation; "
            "stop after asking and wait for the user's answer."
        ),
        parameters=_ASK_USER_SCHEMA,
        handler=_ask_user,
    ),
})
REGISTRY.update(TOOLS)
