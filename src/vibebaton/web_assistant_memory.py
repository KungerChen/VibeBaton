"""HTTP contracts for managing Studio assistant memory, logs and exports."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from . import assistant_config
from .assistant_memory import (
    InvalidId, InvalidMemory, MemoryChanged, MemoryStore, count_skipped, used_chars,
)

if TYPE_CHECKING:
    from .web_server import _CanvasHTTPServer


ExpectedWorkspace = tuple[str, int] | None
JsonResponse = tuple[int, dict[str, object] | list[dict[str, object]]]
_SESSION_ID = re.compile(r"[0-9a-f]{32}")


def _workspace(server: _CanvasHTTPServer) -> dict[str, object]:
    return {"path": str(server.repo_path), "generation": server.workspace_generation}


def _workspace_changed(
    server: _CanvasHTTPServer, expected: ExpectedWorkspace,
) -> JsonResponse | None:
    """Reject a request from a tab bound to another workspace or generation. Caller holds config_lock."""
    if expected is None or expected == (str(server.repo_path), server.workspace_generation):
        return None
    return 409, {
        "code": "WORKSPACE_CHANGED",
        "error": "The workspace changed before the request could be completed",
    }


def _invalid_id(exc: InvalidId) -> JsonResponse:
    return 400, {"code": "INVALID_ID", "error": str(exc)}


def _invalid_session_id() -> JsonResponse:
    return 400, {
        "code": "INVALID_SESSION_ID",
        "error": "session_id must be 32 lowercase hexadecimal characters",
    }


def _session_id_invalid(session_id: object) -> bool:
    return not isinstance(session_id, str) or _SESSION_ID.fullmatch(session_id) is None


def get_memory(server: _CanvasHTTPServer, expected_workspace: ExpectedWorkspace = None) -> JsonResponse:
    with server.config_lock:
        stale = _workspace_changed(server, expected_workspace)
        if stale is not None:
            return stale
        store = MemoryStore(server.repo_path)
        limit = assistant_config.load(server.assistant_config_path).advanced.memory_inject_chars
        items = store.list_items()
        workspace = _workspace(server)
    return 200, {
        "items": items,
        "used_chars": used_chars(items),
        "limit_chars": limit,
        "skipped_count": count_skipped(items, limit),
        "workspace": workspace,
    }


def patch_memory(
    server: _CanvasHTTPServer, item_id: str, body: dict[str, object],
) -> JsonResponse:
    from .assistant import _has_suspected_secret
    from .web_server import _BadRequest, _expected_workspace

    expected_workspace = _expected_workspace(body)
    expected_updated_at = body.get("expected_updated_at")
    content, tags = body.get("content"), body.get("tags")

    with server.config_lock:
        stale = _workspace_changed(server, expected_workspace)
        if stale is not None:
            return stale
        for field, value in (("content", content), ("tags", tags)):
            if field in body and value is None:
                return 400, {"code": "INVALID_MEMORY", "error": f"{field} must not be null"}
        if not isinstance(expected_updated_at, str) or not expected_updated_at:
            raise _BadRequest("expected_updated_at is required")
        if isinstance(content, str) and _has_suspected_secret(content, server.credentials_path, server.loader.current):
            return 400, {"code": "SECRET_DETECTED", "error": "Remove the suspected secret before saving the memory item"}
        try:
            item = MemoryStore(server.repo_path).update_item(
                item_id, expected_updated_at=expected_updated_at, content=content, tags=tags,
            )
        except InvalidId as exc:
            return _invalid_id(exc)
        except MemoryChanged as exc:
            return 409, {"code": "MEMORY_CHANGED", "error": str(exc)}
        except InvalidMemory as exc:
            return 400, {"code": "INVALID_MEMORY", "error": str(exc)}
    if item is None:
        return 404, {"error": "Memory item not found"}
    return 200, {"item": item}


def delete_memory(
    server: _CanvasHTTPServer, item_id: str, expected_workspace: ExpectedWorkspace = None,
) -> JsonResponse:
    with server.config_lock:
        stale = _workspace_changed(server, expected_workspace)
        if stale is not None:
            return stale
        try:
            deleted = MemoryStore(server.repo_path).delete_items([item_id])
        except InvalidId as exc:
            return _invalid_id(exc)
    return 200, {"deleted": deleted}


def delete_memory_batch(server: _CanvasHTTPServer, body: dict[str, object]) -> JsonResponse:
    from .web_server import _BadRequest, _expected_workspace

    expected_workspace = _expected_workspace(body)
    ids = body.get("ids")
    with server.config_lock:
        stale = _workspace_changed(server, expected_workspace)
        if stale is not None:
            return stale
        if not isinstance(ids, list):
            raise _BadRequest("ids must be a JSON array")
        try:
            deleted = MemoryStore(server.repo_path).delete_items(ids)
        except InvalidId as exc:
            return _invalid_id(exc)
    return 200, {"deleted": deleted}


def clear_memory(server: _CanvasHTTPServer, body: dict[str, object]) -> JsonResponse:
    from .web_server import _expected_workspace

    expected_workspace = _expected_workspace(body)
    with server.config_lock:
        stale = _workspace_changed(server, expected_workspace)
        if stale is not None:
            return stale
        deleted = MemoryStore(server.repo_path).clear()
    return 200, {"deleted": deleted}


def get_logs(server: _CanvasHTTPServer, expected_workspace: ExpectedWorkspace = None) -> JsonResponse:
    with server.config_lock:
        stale = _workspace_changed(server, expected_workspace)
        if stale is not None:
            return stale
        sessions = MemoryStore(server.repo_path).list_sessions()
    return 200, [dict(session) for session in sessions]


def get_log(
    server: _CanvasHTTPServer, session_id: str, expected_workspace: ExpectedWorkspace = None,
) -> JsonResponse:
    with server.config_lock:
        stale = _workspace_changed(server, expected_workspace)
        if stale is not None:
            return stale
        if _session_id_invalid(session_id):
            return _invalid_session_id()
        records = MemoryStore(server.repo_path).read_session(session_id)
    return 200, [dict(record) for record in records]


def delete_log(
    server: _CanvasHTTPServer, session_id: str, expected_workspace: ExpectedWorkspace = None,
) -> JsonResponse:
    with server.config_lock:
        stale = _workspace_changed(server, expected_workspace)
        if stale is not None:
            return stale
        if _session_id_invalid(session_id):
            return _invalid_session_id()
        deleted = MemoryStore(server.repo_path).delete_session(session_id)
    return 200, {"deleted": deleted}


def delete_log_record(
    server: _CanvasHTTPServer, session_id: str, record_id: str, expected_workspace: ExpectedWorkspace = None,
) -> JsonResponse:
    with server.config_lock:
        stale = _workspace_changed(server, expected_workspace)
        if stale is not None:
            return stale
        if _session_id_invalid(session_id):
            return _invalid_session_id()
        try:
            deleted = MemoryStore(server.repo_path).delete_record(session_id, record_id)
        except InvalidId as exc:
            return _invalid_id(exc)
    return 200, {"deleted": deleted}


_MAX_EXPORT_BYTES = 8 * 1024 * 1024


def _export_error(message: str) -> tuple[int, dict[str, object]]:
    return 400, {"code": "INVALID_EXPORT", "error": message}


def _export_ids(value: object) -> list[str] | None:
    if value is None:
        return []
    if not isinstance(value, (list, tuple)) or any(not isinstance(item, str) for item in value):
        return None
    return list(dict.fromkeys(value))


def post_export(server: _CanvasHTTPServer, body: dict[str, object]) -> tuple[int, dict[str, object]]:
    from . import assistant_export, case_export

    scope = body.get("scope")
    if scope not in ("all", "selected"):
        return _export_error("scope must be all or selected")
    fmt = body.get("format")
    if fmt not in ("markdown", "json"):
        return _export_error("format must be markdown or json")
    redacted = body.get("redacted", True)
    if not isinstance(redacted, bool):
        return _export_error("redacted must be a boolean")
    memory_ids = _export_ids(body.get("memory_ids"))
    session_ids = _export_ids(body.get("session_ids"))
    if memory_ids is None or session_ids is None:
        return _export_error("memory_ids and session_ids must be lists of strings")
    if scope == "selected" and not memory_ids and not session_ids:
        return 400, {"code": "EMPTY_SELECTION", "error": "Select at least one memory item or chat session"}

    expected = body.get("expected_workspace")
    expected_workspace: tuple[str, int] | None = None
    if expected is not None:
        if not (isinstance(expected, dict)
                and isinstance(expected.get("path"), str) and expected["path"]
                and type(expected.get("generation")) is int and expected["generation"] >= 1):
            return _export_error("expected_workspace must contain a path and a positive integer generation")
        expected_workspace = (expected["path"], expected["generation"])

    with server.config_lock:
        if expected_workspace is not None and expected_workspace != (str(server.repo_path), server.workspace_generation):
            return 409, {"code": "WORKSPACE_CHANGED", "error": "The workspace changed before the export could be built"}
        store = MemoryStore(server.repo_path)
        context = (
            case_export._RedactionContext(
                repo_path=server.repo_path,
                literal_secrets=case_export._literal_secret_patterns(
                    None, server.credentials_path, server.loader.current,
                ),
            )
            if redacted else None
        )

    filename, content = assistant_export.build_export(
        store, scope, memory_ids, session_ids, fmt, redacted, context,
    )
    if len(content.encode("utf-8")) > _MAX_EXPORT_BYTES:
        return 413, {"code": "EXPORT_TOO_LARGE", "error": "The export exceeds 8 MiB"}
    return 200, {"filename": filename, "content": content}
