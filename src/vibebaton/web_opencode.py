"""HTTP handlers for OpenCode API configuration, model discovery, usage export, and budget policies."""

from __future__ import annotations

import hashlib
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING

from . import credentials, opencode_api, studio_settings

if TYPE_CHECKING:
    from .web_server import _CanvasHTTPServer


class QuotaCache:
    """One short-lived meter snapshot per Studio instance, invalidated when account or plan changes."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._identity: tuple[bytes, bool] | None = None
        self._until = 0.0
        self._data: dict[str, object] = {}

    def read(self, credentials_path: Path, *, refresh: bool) -> dict[str, object]:
        key = opencode_api.resolve_opencode_api_key(credentials_path)
        if not key:
            return {}
        go = studio_settings.load_opencode_use_go(credentials_path)
        identity = (hashlib.sha256(key.encode()).digest(), go)
        with self._lock:
            if refresh or identity != self._identity or time.time() >= self._until:
                fetch = opencode_api.fetch_go_quota if go else opencode_api.fetch_console_quota
                self._data = fetch(key)
                self._identity = identity
                self._until = time.time() + 60
                reset_at = self._data.get("reset_at")
                if isinstance(reset_at, (int, float)):
                    self._until = min(self._until, reset_at)
            return self._data.copy()


def get_status(server: _CanvasHTTPServer) -> tuple[int, dict[str, object]]:
    """Return OPENCODE_API_KEY status, Go mode flag, ``/v2/me`` info, and cached model count."""
    key = opencode_api.resolve_opencode_api_key(server.credentials_path)
    use_go = studio_settings.load_opencode_use_go(server.credentials_path)
    cached = opencode_api.load_cached_models(use_go=use_go, credentials_path=server.credentials_path)
    cached_at = opencode_api.load_cache_timestamp(use_go=use_go, credentials_path=server.credentials_path)

    me: dict[str, object] | None = None
    me_error = ""
    if key:
        try:
            me = opencode_api.fetch_me(key)
        except opencode_api.OpenCodeApiError as exc:
            me_error = exc.message

    return 200, {
        "configured": bool(key),
        "api_key_masked": credentials.mask_secret(key),
        "use_go": use_go,
        "me": me,
        "me_error": me_error,
        "models_count": len(cached),
        "models_cached_at": cached_at,
    }


def put_settings(server: _CanvasHTTPServer, body: dict[str, object]) -> tuple[int, dict[str, object]]:
    """Update ``opencode_use_go`` and/or ``OPENCODE_API_KEY``."""
    from .web_server import _BadRequest

    if "use_go" in body and not isinstance(body["use_go"], bool):
        raise _BadRequest("use_go must be a boolean")
    if "api_key" in body:
        key = body["api_key"]
        if not isinstance(key, str) or "\0" in key:
            raise _BadRequest("api_key must be a string without NUL characters")

    with server.config_lock:
        if "use_go" in body:
            try:
                studio_settings.save_opencode_use_go(server.credentials_write_path(), body["use_go"])
            except ValueError as exc:
                raise _BadRequest(str(exc)) from exc
        if "api_key" in body:
            try:
                credentials.save_credentials(
                    {opencode_api.OPENCODE_API_KEY_ENV: str(body["api_key"])},
                    credentials_path=server.credentials_write_path(),
                )
            except ValueError as exc:
                raise _BadRequest(str(exc)) from exc
            except (OSError, RuntimeError):
                return 500, {"error": "OpenCode API key could not be saved"}
        server.provider_probe_cache.invalidate(server.credentials_path)
        try:
            server.loader.reload(force=True)
        except Exception:
            pass

    return get_status(server)


def get_models(server: _CanvasHTTPServer, query: dict[str, list[str]]) -> tuple[int, dict[str, object]]:
    """List OpenCode chat models for Go or pay-as-you-go mode."""
    refresh = query.get("refresh", ["0"])[0].lower() in ("1", "true", "yes")
    if "use_go" in query:
        raw_go = query["use_go"][0].lower()
        use_go = raw_go in ("1", "true", "yes")
    else:
        use_go = studio_settings.load_opencode_use_go(server.credentials_path)

    key = opencode_api.resolve_opencode_api_key(server.credentials_path)
    try:
        payload = opencode_api.fetch_models(
            key,
            use_go=use_go,
            credentials_path=server.credentials_path,
            force_refresh=refresh,
        )
    except opencode_api.OpenCodeApiError as exc:
        status = exc.status_code if 400 <= exc.status_code < 600 else 502
        return status, {"error": exc.message, "code": exc.code}
    return 200, payload


def get_usage(server: _CanvasHTTPServer, query: dict[str, list[str]]) -> tuple[int, dict[str, object]]:
    """Fetch aggregated CSV usage export and budget policies from OpenCode Console."""
    from .web_server import _BadRequest

    range_str = query.get("range", ["30d"])[0]
    if range_str not in ("7d", "30d", "90d"):
        raise _BadRequest("range must be 7d, 30d, or 90d")

    key = opencode_api.resolve_opencode_api_key(server.credentials_path)
    if not key:
        return 200, {
            "configured": False,
            "range": range_str,
            "usage": None,
            "usage_error": "OPENCODE_API_KEY is not configured",
            "budget_policies": [],
            "budget_error": "",
        }

    usage: dict[str, object] | None = None
    usage_error = ""
    try:
        usage = opencode_api.fetch_usage_export(key, range_str=range_str)
    except opencode_api.OpenCodeApiError as exc:
        usage_error = exc.message

    budget_policies: list[dict[str, object]] = []
    budget_error = ""
    try:
        budget_policies = opencode_api.fetch_budget_policies(key)
    except opencode_api.OpenCodeApiError as exc:
        budget_error = exc.message

    return 200, {
        "configured": True,
        "range": range_str,
        "usage": usage,
        "usage_error": usage_error,
        "budget_policies": budget_policies,
        "budget_error": budget_error,
    }
