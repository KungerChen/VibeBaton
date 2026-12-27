"""Studio action definitions and process-local confirmation cards.

Register a definition with a JSON schema, canonical parameter validation and a
read-only preview. Execute through the shared REST helper under the action's
declared server locks. The budget profile action shows the complete pattern.
"""

from __future__ import annotations

import logging
from _thread import LockType
from collections.abc import Callable, Mapping
from contextlib import nullcontext
from copy import deepcopy
from dataclasses import dataclass, field, replace
from functools import partial, wraps
from inspect import signature
from pathlib import Path
from threading import Lock
from time import time
from typing import TYPE_CHECKING, Literal, TypedDict
from uuid import uuid4

from .assistant_memory import LogEntry, append_log_entries
from .config import ALLOWED_BUDGET_PROFILES

if TYPE_CHECKING:
    from .assistant import SessionMode, SessionRegistry
    from .config import HotReloadConfig
    from .rfc_format import Locale
    from .web_server import _CanvasHTTPServer


Scope = Literal["project", "run", "device"]
LockMode = Literal["all", "launch_only", "none_after_check"]
CardStatus = Literal["pending", "executing", "executed", "stale", "dismissed", "failed"]
CardResponse = tuple[int, dict[str, object]]
StaleReason = Literal["workspace_changed", "state_changed"]

_logger = logging.getLogger(__name__)


class ActionError(ValueError):
    """An action refusal with a stable reason for the caller."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class PreviewRow(TypedDict):
    label: str
    before: object
    after: object


@dataclass(frozen=True)
class Preview:
    rows: list[PreviewRow]
    notes: list[str]
    fingerprint: object
    relaxing: bool


Execute = Callable[..., tuple[int, dict[str, object]]]


@dataclass(frozen=True)
class ActionContext:
    server: _CanvasHTTPServer
    session_id: str
    language: Locale
    turn_generation: int
    session_mode: SessionMode = "project"


@dataclass(frozen=True)
class ActionDef:
    """The preview captures the same state that fingerprint reads at confirmation.

    Validation normalizes model input. Preview and fingerprint only read state.
    Execute accepts the validated parameters, the context and the card that
    authorized the run; a two-parameter executor is adapted to ignore the card.
    Lock order is card, launch, then config. With ``none_after_check``, prepare
    under the server locks and run the slow step after releasing them.
    """

    name: str
    params_schema: dict[str, object]
    scope: Scope
    validate: Callable[[Mapping[str, object], ActionContext], dict[str, object]]
    preview: Callable[[dict[str, object], ActionContext], Preview]
    fingerprint: Callable[[dict[str, object], ActionContext], object]
    execute: Execute
    lock_mode: LockMode
    # True when the route that does the same thing over HTTP is limited to the local desktop.
    local_desktop_only: bool = False
    description: str = ""


ACTIONS: dict[str, ActionDef] = {}
LOCAL_DESKTOP_ONLY_MESSAGE = "This action is restricted to the local desktop Studio."


def _card_aware(execute: Execute) -> Execute:
    """Give a legacy two-parameter executor the shared card-aware call shape."""
    if len(signature(execute).parameters) >= 3:
        return execute

    @wraps(execute)
    def execute_without_card(
        params: dict[str, object], ctx: ActionContext, card: object = None,
    ) -> tuple[int, dict[str, object]]:
        return execute(params, ctx)

    return execute_without_card


def register_action(action: ActionDef) -> ActionDef:
    if action.name in ACTIONS:
        raise ValueError(f"Duplicate assistant action {action.name!r}")
    action = replace(action, execute=_card_aware(action.execute))
    ACTIONS[action.name] = action
    return action


@dataclass(frozen=True)
class Card:
    session_id: str
    action: str
    params: dict[str, object]
    scope: Scope
    rows: list[PreviewRow]
    notes: list[str]
    workspace_path: str
    workspace_generation: int
    fingerprint: object
    after_repo_read: bool
    relaxing: bool = False
    card_id: str = field(default_factory=lambda: uuid4().hex)
    status: CardStatus = "pending"
    receipt: dict[str, object] | None = None
    reason: str | None = None
    created_at: float = field(default_factory=time)
    replayed: bool = False
    language: Locale = "en"
    session_mode: SessionMode = "project"


_CardOutcome = tuple[CardResponse, Card | None]


_TRANSITIONS: dict[CardStatus, tuple[CardStatus, ...]] = {
    "pending": ("executing", "stale", "dismissed"),
    "executing": ("executed", "failed"),
}


@dataclass
class _CardEntry:
    card: Card
    lock: LockType = field(default_factory=Lock)
    write_log: Callable[[Card], None] | None = None

    def record(self, card: Card | None) -> None:
        if card is not None and self.write_log is not None:
            self.write_log(card)


def display_workspace_path(path: Path) -> str:
    """Keep the workspace path recognizable while shortening its home prefix."""
    home = Path.home().resolve()
    if path.is_relative_to(home):
        return str(Path("~") / path.relative_to(home))
    return str(path)


class CardRegistry:
    """Process-local cards. Returned cards are independent snapshots.

    For confirmation, acquire ``lock_for(card_id)``, then look up the card again.
    Check ``replay`` before any work and hold the card lock through the terminal
    ``mark``. The dismiss operation takes the same lock.
    """

    def __init__(self) -> None:
        self._lock = Lock()
        self._cards: dict[str, _CardEntry] = {}

    def create(
        self,
        *,
        session_id: str,
        action: str,
        params: dict[str, object],
        scope: Scope,
        preview: Preview,
        workspace_path: Path,
        workspace_generation: int,
        after_repo_read: bool,
        language: Locale = "en",
        session_mode: SessionMode = "project",
        replaces: str | None = None,
        write_log: Callable[[Card], None] | None = None,
    ) -> Card:
        """Publish a card. Refresh callers hold the source card's lock."""
        # Allocate once so the card and any write keyed by it share the id.
        card = Card(
            card_id=uuid4().hex,
            session_id=session_id, action=action, params=params, scope=scope,
            rows=preview.rows, notes=preview.notes, workspace_path=display_workspace_path(workspace_path),
            workspace_generation=workspace_generation, fingerprint=preview.fingerprint,
            after_repo_read=after_repo_read, relaxing=preview.relaxing, language=language,
            session_mode=session_mode,
        )
        entry = _CardEntry(deepcopy(card), write_log=write_log)
        with self._lock:
            # A refresh can publish only while its source still belongs to a live session.
            if replaces is not None:
                source = self._cards.get(replaces)
                if source is None:
                    raise ActionError("unknown_card")
                if source.card.status == "pending":
                    reason = (
                        "workspace_changed" if source.card.workspace_generation != workspace_generation else "state_changed"
                    )
                    source.card = replace(source.card, status="stale", reason=reason)
            self._cards[card.card_id] = entry
        return card

    def get(self, card_id: str) -> Card | None:
        with self._lock:
            entry = self._cards.get(card_id)
            return deepcopy(entry.card) if entry is not None else None

    def _entry_for(self, card_id: str) -> _CardEntry | None:
        with self._lock:
            return self._cards.get(card_id)

    def lock_for(self, card_id: str) -> LockType | None:
        entry = self._entry_for(card_id)
        return entry.lock if entry is not None else None

    def _dismiss_with_status(self, card_id: str) -> tuple[Card | None, bool]:
        entry = self._entry_for(card_id)
        if entry is None:
            return None, False
        with entry.lock:
            card = self.get(card_id)
            if card is None or card.status != "pending":
                return card, False
            card = self.mark(card_id, "dismissed")
        if card is None:
            return None, False
        entry.record(card)
        return card, True

    def dismiss(self, card_id: str) -> Card | None:
        card, _ = self._dismiss_with_status(card_id)
        return card

    def mark(
        self,
        card_id: str,
        status: CardStatus,
        *,
        receipt: dict[str, object] | None = None,
        reason: str | None = None,
    ) -> Card | None:
        """Transition a card while the caller holds its lock."""
        with self._lock:
            entry = self._cards.get(card_id)
            if entry is None:
                return None
            if status not in _TRANSITIONS.get(entry.card.status, ()):
                raise ActionError("invalid_card_transition")
            entry.card = replace(entry.card, status=status, receipt=deepcopy(receipt), reason=reason)
            return deepcopy(entry.card)

    def replay(self, card_id: str) -> Card | None:
        """Return the original terminal result for a repeated confirmation."""
        card = self.get(card_id)
        if card is not None and card.status in ("executed", "failed"):
            return replace(card, replayed=True)
        return None

    def reap_session(self, session_id: str) -> int:
        """SessionRegistry removal hook for an expired or discarded session."""
        with self._lock:
            retired = [card_id for card_id, entry in self._cards.items() if entry.card.session_id == session_id]
            for card_id in retired:
                del self._cards[card_id]
            return len(retired)


def card_to_event(card: Card) -> dict[str, object]:
    """Publish the card fields that the client displays or uses to address it."""
    return {
        "card_id": card.card_id, "action": card.action, "scope": card.scope,
        "rows": deepcopy(card.rows), "notes": card.notes.copy(),
        "workspace_path": card.workspace_path, "workspace_generation": card.workspace_generation,
        "after_repo_read": card.after_repo_read, "relaxing": card.relaxing,
        "status": card.status, "receipt": deepcopy(card.receipt), "reason": card.reason,
        "created_at": card.created_at, "replayed": card.replayed,
    }


def card_log_entry(event: Mapping[str, object]) -> LogEntry:
    """Project a card event onto the fields needed to follow its lifecycle."""
    summary = {field: event[field] for field in ("card_id", "action", "scope", "rows", "status")}
    if event.get("reason") is not None:
        summary["reason"] = event["reason"]
    return LogEntry(role="card", card=summary)


def _append_card_log(server: _CanvasHTTPServer, workspace: Path, source: HotReloadConfig, card: Card) -> None:
    try:
        append_log_entries(workspace, card.session_id, [card_log_entry(card_to_event(card))],
                           server=server, project_config=source.current)
    except Exception:
        _logger.warning("Could not save the assistant card log")


def propose(
    action: str,
    params: object,
    ctx: ActionContext,
    registry: CardRegistry,
    *,
    after_repo_read: bool,
) -> Card:
    """Build a fresh card against the workspace that started this turn."""
    with ctx.server.config_lock:
        return _propose_locked(action, params, ctx, registry, after_repo_read=after_repo_read)


def _propose_locked(
    action: str,
    params: object,
    ctx: ActionContext,
    registry: CardRegistry,
    *,
    after_repo_read: bool,
    replaces: str | None = None,
) -> Card:
    server = ctx.server
    if server.workspace_generation != ctx.turn_generation:
        raise ActionError("workspace_changed")
    definition = ACTIONS.get(action)
    if definition is None:
        raise ActionError("unknown_action")
    if not isinstance(params, dict):
        raise ActionError("invalid_params")
    validated = definition.validate(params, ctx)
    preview = definition.preview(validated, ctx)
    # Dismiss has no server argument. Bind the source workspace when publishing the card.
    write_log = None
    if ctx.session_mode == "project":
        write_log = partial(_append_card_log, server, server.repo_path, server.loader)
    return registry.create(
        session_id=ctx.session_id, action=definition.name, scope=definition.scope,
        params=validated, preview=preview, workspace_path=server.repo_path,
        workspace_generation=ctx.turn_generation, after_repo_read=after_repo_read,
        language=ctx.language, session_mode=ctx.session_mode, replaces=replaces, write_log=write_log,
    )


def _card_not_found() -> CardResponse:
    return 404, {"error": "Assistant card not found"}


def _session_busy() -> CardResponse:
    return 409, {"code": "SESSION_BUSY", "error": "An answer is already active in this session"}


def _stale_card(registry: CardRegistry, card: Card, reason: StaleReason) -> _CardOutcome:
    if card.status == "pending" and registry.mark(card.card_id, "stale", reason=reason) is None:
        return _card_not_found(), None
    return (409, {"code": "CARD_STALE", "reason": reason}), replace(card, status="stale", reason=reason)


def _execute_card(registry: CardRegistry, card: Card, definition: ActionDef, ctx: ActionContext) -> _CardOutcome:
    from .db import ActiveRunError, DecisionConflictError, RunTerminalError
    from .git_ops import GitError
    from .web_server import _BadRequest

    try:
        status, body = definition.execute(card.params, ctx, card)
    except (ActionError, _BadRequest, DecisionConflictError, RunTerminalError, ActiveRunError, GitError) as exc:
        reason = str(exc)
    except Exception:
        _logger.exception("Assistant action %s failed", card.action)
        reason = "action_execution_failed"
    else:
        if status == 200:
            registry.mark(card.card_id, "executed", receipt=body)
            return (200, {"status": "executed", "receipt": body}), replace(card, status="executed")
        detail = body.get("reason") or body.get("error")
        reason = detail if isinstance(detail, str) and detail else "action_execution_failed"

    registry.mark(card.card_id, "failed", reason=reason)
    return (409, {"code": "CARD_FAILED", "reason": reason}), replace(card, status="failed", reason=reason)


def _refused_for_remote(card: Card, local_desktop: bool) -> CardResponse | None:
    """A remote caller may not run, replace or cancel a desktop-only card; it stays as it is for the desktop."""
    if local_desktop or not ACTIONS[card.action].local_desktop_only:
        return None
    return 403, {"error": LOCAL_DESKTOP_ONLY_MESSAGE, "code": "LOCAL_DESKTOP_ONLY"}


def confirm_card(
    server: _CanvasHTTPServer, registry: CardRegistry, sessions: SessionRegistry, card_id: str,
    *, local_desktop: bool,
) -> CardResponse:
    """Confirm once and hold the card lock until the result can be replayed."""
    sessions.reclaim_idle()
    entry = registry._entry_for(card_id)
    if entry is None:
        return _card_not_found()
    with entry.lock:
        card = registry.get(card_id)
        if card is None:
            return _card_not_found()
        refused = _refused_for_remote(card, local_desktop)
        if refused is not None:
            return refused  # before anything else, replays included
        response, outcome = _confirm_locked(server, registry, sessions, card)
    entry.record(outcome)
    if outcome is not None and outcome.status in ("executed", "failed", "stale"):
        sessions.note_card_outcome(outcome.session_id, outcome.action, outcome.status, outcome.rows, outcome.reason)
    return response


def _confirm_locked(
    server: _CanvasHTTPServer, registry: CardRegistry, sessions: SessionRegistry, card: Card,
) -> _CardOutcome:
    if card.status == "dismissed":
        return (409, {"code": "CARD_DISMISSED"}), None
    if card.status in ("executed", "failed"):
        response: dict[str, object] = {"status": card.status, "replayed": True}
        if card.status == "executed":
            response["receipt"] = card.receipt
        else:
            response["reason"] = card.reason
        if card.action == "switch_workspace":
            # The immutable receipt describes the first switch. The current selection can be newer.
            with server.config_lock:
                response["workspace"] = {"path": str(server.repo_path), "generation": server.workspace_generation}
        return (200, response), None
    if sessions.session_busy(card.session_id):
        return _session_busy(), None

    definition = ACTIONS[card.action]
    ctx = ActionContext(server, card.session_id, card.language, card.workspace_generation, card.session_mode)
    config_guard = nullcontext() if definition.lock_mode == "launch_only" else server.config_lock
    with server._launch_lock, config_guard:
        if server.workspace_generation != card.workspace_generation:
            return _stale_card(registry, card, "workspace_changed")
        if card.status == "stale":
            return _stale_card(registry, card, "state_changed")
        try:
            current = definition.fingerprint(card.params, ctx)
        except (FileNotFoundError, KeyError, ValueError):
            return _stale_card(registry, card, "state_changed")
        if current != card.fingerprint:
            return _stale_card(registry, card, "state_changed")
        if sessions.session_busy(card.session_id):
            return _session_busy(), None
        if registry.mark(card.card_id, "executing") is None:
            return _card_not_found(), None
        if definition.lock_mode != "none_after_check":
            return _execute_card(registry, card, definition, ctx)
    return _execute_card(registry, card, definition, ctx)


def refresh_card(
    server: _CanvasHTTPServer, registry: CardRegistry, sessions: SessionRegistry, card_id: str,
    *, local_desktop: bool,
) -> CardResponse:
    """Create a replacement against the current state of the same workspace."""
    sessions.reclaim_idle()
    entry = registry._entry_for(card_id)
    if entry is None:
        return _card_not_found()
    with entry.lock:
        card = registry.get(card_id)
        if card is None:
            return _card_not_found()
        refused = _refused_for_remote(card, local_desktop)
        if refused is not None:
            return refused
        if card.status not in ("pending", "stale"):
            return 409, {
                "code": "CARD_NOT_REFRESHABLE",
                "status": card.status,
                "error": f"Assistant card in status '{card.status}' cannot be refreshed",
            }
        with server.config_lock:
            if Path(display_workspace_path(server.repo_path)) != Path(card.workspace_path):
                response, outcome = _stale_card(registry, card, "workspace_changed")
            else:
                ctx = ActionContext(server, card.session_id, card.language, server.workspace_generation, card.session_mode)
                try:
                    fresh = _propose_locked(card.action, card.params, ctx, registry,
                                            after_repo_read=card.after_repo_read, replaces=card_id)
                except ActionError as exc:
                    if exc.reason == "unknown_card":
                        return _card_not_found()
                    return 409, {"code": "CARD_FAILED", "reason": exc.reason}
                response, outcome = (200, card_to_event(fresh)), fresh
    entry.record(outcome)
    return response


def dismiss_card(
    registry: CardRegistry, sessions: SessionRegistry, card_id: str, *, local_desktop: bool,
) -> CardResponse:
    sessions.reclaim_idle()
    pending = registry.get(card_id)
    refused = None if pending is None else _refused_for_remote(pending, local_desktop)
    if refused is not None:
        return refused
    card, transitioned = registry._dismiss_with_status(card_id)
    if card is None:
        return _card_not_found()
    if transitioned:
        sessions.note_card_outcome(card.session_id, card.action, card.status, card.rows)
    return 200, {"status": card.status}


def _validate_budget_profile(params: Mapping[str, object], ctx: ActionContext) -> dict[str, object]:
    profile = params.get("profile")
    if params.keys() != {"profile"} or not isinstance(profile, str) or profile not in ALLOWED_BUDGET_PROFILES:
        raise ActionError("invalid_profile")
    return {"profile": profile}


def _budget_profile_fingerprint(params: dict[str, object], ctx: ActionContext) -> str:
    return ctx.server.loader.current.policies.budget_profile


def _preview_budget_profile(params: dict[str, object], ctx: ActionContext) -> Preview:
    before = _budget_profile_fingerprint(params, ctx)
    label = "预算档位" if ctx.language == "zh" else "Budget profile"
    return Preview(
        rows=[{"label": label, "before": before, "after": params["profile"]}],
        notes=[], fingerprint=before, relaxing=False,
    )


def _execute_budget_profile(
    params: dict[str, object], ctx: ActionContext, card: Card | None = None,
) -> tuple[int, dict[str, object]]:
    from .web_server import _put_config_budget_locked

    return _put_config_budget_locked(ctx.server, {"budget_profile": params["profile"]})


register_action(ActionDef(
    name="set_budget_profile",
    params_schema={
        "type": "object",
        "properties": {"profile": {"type": "string", "enum": list(ALLOWED_BUDGET_PROFILES)}},
        "required": ["profile"],
        "additionalProperties": False,
    },
    scope="project",
    validate=_validate_budget_profile,
    preview=_preview_budget_profile,
    fingerprint=_budget_profile_fingerprint,
    execute=_execute_budget_profile,
    lock_mode="all",
))


# These modules register definitions using the contracts above at import time.
from . import assistant_actions_config, assistant_actions_run, assistant_actions_workspace  # noqa: E402, F401
