"""HTTP contracts for the local Studio assistant persona."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from . import assistant_profile

if TYPE_CHECKING:
    from .web_server import _CanvasHTTPServer


_USAGE_LEDGER_NAME = "assistant_usage.jsonl"


def _usage_path(server: _CanvasHTTPServer) -> Path:
    """Return the ledger path the assistant actually appends to."""
    from .web_assistant import _usage_ledger
    from .web_server import _BadRequest

    try:
        return _usage_ledger(server, server.repo_path).path
    except _BadRequest:
        # No ledger is selectable; this path can only overlap entries the
        # workspace and settings-file checks already reject.
        return server.assistant_config_path.parent / _USAGE_LEDGER_NAME


def _path_available(server: _CanvasHTTPServer) -> bool:
    """Check the resolved file and the directory entry the atomic replace installs."""
    profile, usage = server.assistant_profile_path, _usage_path(server)
    if not assistant_profile.profile_path_available(
        profile, server.assistant_config_path, server.credentials_path, usage, server.repo_path,
    ):
        return False
    try:
        entry = profile.parent.resolve() / profile.name
        workspace = server.repo_path.resolve()
    except (OSError, RuntimeError, ValueError):
        return False
    return not entry.is_relative_to(workspace)


def _profile_response(
    profile: assistant_profile.AssistantProfile, path_available: bool,
) -> dict[str, object]:
    return {"profile": profile.to_dict(), "path_available": path_available, "scope": "local"}


def get_profile(server: _CanvasHTTPServer, locale: str = "en") -> tuple[int, dict[str, object]]:
    """Return the local persona without ever creating its file."""
    with server.config_lock:
        path_available = _path_available(server)
        profile = (assistant_profile.load_profile(server.assistant_profile_path, locale)
                   if path_available else assistant_profile.DEFAULT_PROFILE(locale))
    return 200, _profile_response(profile, path_available)


def put_profile(server: _CanvasHTTPServer, body: dict[str, object]) -> tuple[int, dict[str, object]]:
    """Validate and atomically replace the local persona outside the workspace."""
    from .assistant import _has_suspected_secret

    document = body.get("profile") if isinstance(body.get("profile"), dict) else body

    with server.config_lock:
        if not _path_available(server):
            return 409, {
                "code": "PROFILE_PATH_UNAVAILABLE",
                "error": "The assistant profile requires a separate file outside the workspace",
            }
        # The persona and personalization pages each send their own fields; keep the ones left out.
        stored = assistant_profile.load_profile(server.assistant_profile_path).to_dict()
        kept = {key: stored[key] for key in ("traits", "call_me", "about_me", "instructions") if key in stored}
        try:
            profile = assistant_profile.validate_profile({**kept, **document})
        except ValueError as exc:
            return 400, {"code": "VALIDATION", "error": str(exc)}
        check_text = "\n".join(filter(None, (
            assistant_profile.render_persona_section(profile),
            profile.name, profile.personality, profile.call_me, profile.about_me, profile.instructions,
        )))
        if check_text and _has_suspected_secret(check_text, server.credentials_path, server.loader.current):
            return 400, {"code": "SECRET_DETECTED", "error": "Remove the suspected secret before saving the assistant profile"}
        try:
            assistant_profile.save_profile(server.assistant_profile_path, profile)
        except (OSError, ValueError):
            return 500, {"error": "The assistant profile could not be saved"}
    return 200, _profile_response(profile, True)
