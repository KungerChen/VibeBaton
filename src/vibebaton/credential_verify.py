"""Check a stored API key against its service with one read-only request.

Each check lists models (a GET that changes nothing and costs nothing) and judges the key by
the HTTP status alone. The response body is never read into the result, and the key never
appears in it.
"""

from __future__ import annotations

import http.client
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Literal, TypedDict

from . import __version__, assistant_config, studio_settings
from .config import BatonConfig
from .credentials import SUPPORTED_KEYS, _credential_value, _read_local_credentials, default_credentials_path

VerifyStatus = Literal["valid", "invalid", "unknown", "not_set", "unsupported"]


class VerifyResult(TypedDict):
    provider_key: str
    status: VerifyStatus
    http_status: int | None
    endpoint: str
    reason: str


_ANTHROPIC_VERSION = "2023-06-01"
# Known services: (models URL, header style). Header styles are below in _headers.
_KNOWN: dict[str, tuple[str, str]] = {
    "OPENAI_API_KEY": ("https://api.openai.com/v1/models", "bearer"),
    "ANTHROPIC_API_KEY": ("https://api.anthropic.com/v1/models", "anthropic"),
    "GEMINI_API_KEY": ("https://generativelanguage.googleapis.com/v1beta/models", "google"),
    "DEEPSEEK_API_KEY": ("https://api.deepseek.com/models", "bearer"),
    # The DSH gateway key: presets/dsh-headless-opencode-go.patch.yml points dsh at OpenCode Go.
    "OPENCODE_API_KEY": ("https://opencode.ai/inference/go/v1/models", "bearer"),
    # The long-lived Claude Code token is an OAuth bearer token for the same API.
    "CLAUDE_CODE_OAUTH_TOKEN": ("https://api.anthropic.com/v1/models", "anthropic_oauth"),
}

# Returns the HTTP status and, for error responses, the start of the body (read only to classify, never returned).
Opener = Callable[[urllib.request.Request, float], tuple[int, str]]
# Cloudflare-fronted services (OpenCode) block Python's default agent with error 1010.
_USER_AGENT = f"VibeBaton/{__version__}"


def _headers(style: str, key: str) -> dict[str, str]:
    if style == "anthropic":
        return {"x-api-key": key, "anthropic-version": _ANTHROPIC_VERSION}
    if style == "anthropic_oauth":
        return {"authorization": f"Bearer {key}", "anthropic-version": _ANTHROPIC_VERSION,
                "anthropic-beta": "oauth-2025-04-20"}
    if style == "google":
        return {"x-goog-api-key": key}
    return {"authorization": f"Bearer {key}"}


def _models_url(base_url: str) -> str:
    return base_url.rstrip("/") + "/models"


def _endpoint_for(
    key_name: str, cfg: BatonConfig | None, assistant_path: Path | None,
) -> tuple[str, str] | tuple[str, str, dict[str, str]] | None:
    """Where to check a key: an HTTP provider in baton.toml first, then the assistant endpoint, then known services."""
    if cfg is not None:
        for provider in cfg.providers.values():
            if provider.type == "http" and provider.api_key_env == key_name and provider.base_url:
                # The provider's own headers (such as anthropic-workspace-id) go with the check, as with real calls.
                return _models_url(provider.base_url), "bearer", dict(provider.headers)
    if key_name == "VIBEBATON_ASSISTANT_API_KEY":
        try:
            base_url = assistant_config.load(assistant_path).api.base_url
        except (OSError, ValueError):
            base_url = ""
        return (_models_url(base_url), "bearer") if base_url else None
    return _KNOWN.get(key_name)


_DEFAULT_URLOPEN = urllib.request.urlopen


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[override]
        parts = urllib.parse.urlsplit(newurl)
        if parts.scheme.lower() not in ("http", "https") or not parts.hostname:
            if fp is not None and hasattr(fp, "close"):
                fp.close()
            raise ValueError("Credential verification redirected to an unsupported URL.")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _open(request: urllib.request.Request, timeout: float) -> tuple[int, str]:
    open_url = (
        urllib.request.build_opener(_SafeRedirectHandler()).open
        if urllib.request.urlopen is _DEFAULT_URLOPEN
        else urllib.request.urlopen
    )
    try:
        with open_url(request, timeout=timeout) as response:
            return int(response.status), ""
    except urllib.error.HTTPError as exc:
        with exc:
            try:
                body = exc.read(2048).decode("utf-8", "replace")
            except OSError:
                body = ""
            return int(exc.code), body


def verify_credential(
    key_name: str,
    *,
    cfg: BatonConfig | None,
    credentials_path: Path | None = None,
    assistant_path: Path | None = None,
    timeout_sec: float = 10.0,
    opener: Opener = _open,
) -> VerifyResult:
    """Return whether the service accepts the stored key. Network failures are reported as unknown."""

    def result(status: VerifyStatus, endpoint: str = "", http_status: int | None = None, reason: str = "") -> VerifyResult:
        return {"provider_key": key_name, "status": status, "http_status": http_status,
                "endpoint": endpoint, "reason": reason}

    if key_name not in SUPPORTED_KEYS:
        return result("unsupported", reason="unknown_key")
    try:
        local = _read_local_credentials(default_credentials_path(credentials_path), (key_name,))
    except (OSError, ValueError, RuntimeError):
        local = {}
    key, _ = _credential_value(key_name, local)
    if not key:
        return result("not_set")
    target = _endpoint_for(key_name, cfg, assistant_path)
    if target is None:
        return result("unsupported", reason="no_endpoint")
    url, style = target[0], target[1]
    extra = target[2] if len(target) > 2 else {}
    if not url.startswith("https://") and not url.startswith("http://"):
        return result("unsupported", reason="no_endpoint")
    if style != "anthropic_oauth":
        # An organization-scoped Anthropic key names its workspace; the OAuth token is bound to its user.
        extra = {**studio_settings.anthropic_workspace_headers(url, credentials_path, extra), **extra}
    headers = {**extra, **_headers(style, key), "user-agent": _USER_AGENT}
    if urllib.parse.urlsplit(url).hostname == studio_settings.ANTHROPIC_API_HOST:
        # The native models endpoint needs a version header even when a provider authenticates with Bearer.
        headers.setdefault("anthropic-version", _ANTHROPIC_VERSION)
    request = urllib.request.Request(url, method="GET")
    for name, value in headers.items():
        request.add_unredirected_header(name, value)
    try:
        code, body = opener(request, timeout_sec)
    except (urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException, ValueError):
        return result("unknown", url, reason="network")
    if 200 <= code < 300:
        return result("valid", url, code)
    if code in (401, 403):
        return result("invalid", url, code, "rejected")
    if code == 400 and "anthropic-workspace-id" in body:
        # Anthropic authenticated the key, then asked which workspace an unscoped key should use.
        return result("unknown", url, code, "workspace_required")
    if code == 429:
        return result("unknown", url, code, "rate_limited")
    return result("unknown", url, code, "unexpected_status")
