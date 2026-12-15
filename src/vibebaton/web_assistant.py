"""HTTP handlers for Studio assistant settings, model discovery, chat, and cards."""

from __future__ import annotations

import http.client
import json
import math
from contextlib import closing
from dataclasses import asdict
from pathlib import Path
from typing import TYPE_CHECKING, cast

from . import assistant_config, assistant_profile, credentials, model_catalog, web_assistant_profile
from .assistant import (
    CUSTOM_API_PROVIDER, InvalidMessage, ModelOption, SessionBusy, SessionMode, UsageLedger, answer,
    cli_model_options, http_model_options, resolve_api_config, stop,
)
from .assistant_actions import ActionContext, CardResponse, confirm_card, dismiss_card, refresh_card
from .assistant_cli import _read_only_provider
from .assistant_config import ApiConfig, AssistantConfig, _non_secret_url
from .assistant_probe import decide_tier, probe_endpoint
from .assistant_tools import AssistantView
from .assistant_transport import TransportError, _endpoint_address, chat_completions
from .config import BatonConfig
from .http_provider import resolve_http_api_key
from .workflow_recommend import ProviderReadiness, build_readiness_snapshot

if TYPE_CHECKING:
    from .web_server import _CanvasHTTPServer, _CanvasRequestHandler


_API_KEY = CUSTOM_API_PROVIDER.api_key_env
_MODELS_TIMEOUT_SEC = 10.0
_MAX_MODELS_BYTES = 2 * 1024 * 1024


def _config_response(server: _CanvasHTTPServer, config: AssistantConfig) -> dict[str, object]:
    key = resolve_http_api_key(CUSTOM_API_PROVIDER, server.credentials_path)
    return {**config.to_dict(), "api_key_masked": credentials.mask_secret(key)}


def get_config(server: _CanvasHTTPServer) -> tuple[int, dict[str, object]]:
    """Return the settings document with the custom credential's masked display value."""
    with server.config_lock:
        config = assistant_config.load(server.assistant_config_path)
        return 200, _config_response(server, config)


def _apply_settings(config: AssistantConfig, body: dict[str, object]) -> AssistantConfig:
    from .web_server import _BadRequest

    document = config.to_dict()
    if "mode" in body:
        document["mode"] = body["mode"]
    if "show_thinking" in body:
        if not isinstance(body["show_thinking"], bool):
            raise _BadRequest("show_thinking must be a boolean")
        document["show_thinking"] = body["show_thinking"]
    for section in ("cli", "api", "advanced"):
        if section in body:
            edits = body[section]
            if not isinstance(edits, dict):
                raise _BadRequest(f"{section} must be a JSON object")
            document[section] = {**asdict(getattr(config, section)), **edits}
    return AssistantConfig.from_dict(document)


def _reject_key_in_settings(config: AssistantConfig, *keys: str | None) -> None:
    from .web_server import _BadRequest

    api, cli = config.api, config.cli
    texts = (api.source, api.base_url, api.model, api.effort or "", *api.headers, *api.headers.values(),
             cli.provider, cli.model, cli.effort or "")
    if any(key and key in text for key in keys for text in texts):
        raise _BadRequest("Enter the credential in api_key only")


def put_config(server: _CanvasHTTPServer, body: dict[str, object]) -> tuple[int, dict[str, object]]:
    """Apply settings fields and an optional write-only API key. An empty key clears it."""
    from .web_server import _BadRequest

    with server.config_lock:
        current = assistant_config.load(server.assistant_config_path)
        updated = _apply_settings(current, body)
        key_update = body if "api_key" in body else cast(dict[str, object], body.get("api", {}))
        current_key = resolve_http_api_key(CUSTOM_API_PROVIDER, server.credentials_path)
        previous_credential: tuple[Path, str] | None = None
        if "api_key" in key_update:
            key = key_update["api_key"]
            if not isinstance(key, str) or "\0" in key:
                raise _BadRequest("api_key must be a string without NUL characters")
            _reject_key_in_settings(updated, key, current_key)
            try:
                path = server.credentials_write_path()
                old_key = credentials._read_local_credentials(path, (_API_KEY,)).get(_API_KEY, "")
                credentials.save_credentials({_API_KEY: key}, credentials_path=path)
            except ValueError as exc:
                raise _BadRequest(str(exc)) from exc
            except (OSError, RuntimeError):
                return 500, {"error": "Local credentials could not be saved"}
            previous_credential = path, old_key
        else:
            _reject_key_in_settings(updated, current_key)

        try:
            assistant_config.save(updated, server.assistant_config_path)
        except (OSError, ValueError):
            if previous_credential is not None:
                path, old_key = previous_credential
                try:
                    credentials.save_credentials({_API_KEY: old_key}, credentials_path=path)
                except (OSError, ValueError, RuntimeError):
                    return 500, {"error": "Assistant settings could not be saved or the previous credential restored"}
            return 500, {"error": "Assistant settings could not be saved"}
        finally:
            if previous_credential is not None:
                server.provider_probe_cache.invalidate(server.credentials_path)

        return 200, _config_response(server, updated)


def post_probe(server: _CanvasHTTPServer, body: dict[str, object]) -> tuple[int, dict[str, object]]:
    """Probe the saved API selection with optional API field overrides from the form."""
    from .web_server import _BadRequest

    overrides = body.get("api", body)
    if not isinstance(overrides, dict):
        raise _BadRequest("api must be a JSON object")

    with server.config_lock:
        config = assistant_config.load(server.assistant_config_path)
        config = _apply_settings(config, {"api": overrides})
        resolved = resolve_api_config(config.api, server.loader.current)
        if resolved is None:
            raise _BadRequest("api.source must name an HTTP provider or be custom")
        api, provider = resolved
        key = resolve_http_api_key(provider, server.credentials_path)
        if not api.base_url.strip() or not api.model.strip():
            raise _BadRequest("The assistant API address and model are required")
        if key and (key in api.base_url or key in api.model):
            raise _BadRequest("Enter the credential in api_key only")
        repo_root = server.repo_path
        ledger = _usage_ledger(server, repo_root)

    outcome = probe_endpoint(api, key)
    record = outcome.record
    try:
        for call in outcome.calls:
            ledger.append(channel="api", provider=api.source, model=api.model, workspace_path=repo_root,
                          tokens=call.usage)
    except OSError:
        return 500, {"error": "Assistant usage could not be recorded"}
    # Merge into the latest file after the network call so concurrent edits survive.
    with server.config_lock:
        config = assistant_config.load(server.assistant_config_path)
        config.probes[api.base_url, api.model] = record
        try:
            assistant_config.save(config, server.assistant_config_path)
        except (OSError, ValueError):
            return 500, {"error": "The assistant probe result could not be saved"}

    return 200, {
        "base_url": api.base_url,
        "model": api.model,
        "probe": asdict(record),
        "tier": decide_tier(record, "api", cli_ready=False),
        "effort_fallback": outcome.effort_fallback,
    }


def _custom_models(api: ApiConfig, key: str | None) -> list[ModelOption] | None:
    from .web_server import _BadRequest

    try:
        scheme, host, port, path = _endpoint_address(api.base_url, "models")
    except TransportError as exc:
        raise _BadRequest(exc.reason) from exc
    from . import anthropic_messages
    from .studio_settings import anthropic_workspace_headers

    headers = {"accept": "application/json"}
    if anthropic_messages.is_anthropic_api(api.base_url):
        headers.update((name.lower(), value) for name, value in api.headers.items())
        headers = anthropic_messages.apply_anthropic_headers(
            headers, api_key=key, url=api.base_url, lowercase=True,
        )
    else:
        if key:
            headers["authorization"] = f"Bearer {key}"
        headers.update((name.lower(), value) for name, value in api.headers.items())
        headers.update(anthropic_workspace_headers(api.base_url, None, headers))
    connection = http.client.HTTPSConnection if scheme == "https" else http.client.HTTPConnection
    try:
        with closing(connection(host, port, timeout=_MODELS_TIMEOUT_SEC)) as client:
            client.request("GET", path, headers=headers)
            with client.getresponse() as response:
                if response.status in (404, 405):
                    return None
                if not 200 <= response.status < 300:
                    raise TransportError(f"Model listing failed (HTTP {response.status})")
                raw = response.read(_MAX_MODELS_BYTES + 1)
        if len(raw) > _MAX_MODELS_BYTES:
            raise TransportError("The endpoint model list is too large")
        payload = json.loads(raw)
    except (OSError, ValueError, http.client.HTTPException, RecursionError):
        raise TransportError("The endpoint did not return a usable model list") from None
    if not isinstance(payload, dict) or not isinstance(rows := payload.get("data"), list):
        raise TransportError("The endpoint did not return a usable model list")
    model_ids = dict.fromkeys(
        model_id for row in rows
        if isinstance(row, dict) and isinstance(model_id := row.get("id"), str) and model_id.strip()
        and (not key or key not in model_id)
    )
    return [{"id": model_id, "label": model_id, "efforts": []} for model_id in model_ids]


def _cli_options(
    project: BatonConfig, catalog: list[model_catalog.ModelCatalogEntry], readiness: tuple[ProviderReadiness, ...],
) -> list[dict[str, object]]:
    """Ready CLIs whose configured command has a read-only launcher, with their models."""
    by_provider = cli_model_options(project, catalog)
    options: list[dict[str, object]] = []
    for check in readiness:
        name = check.provider_id
        if not (check.provider_ready and check.credential_ready) or name not in by_provider:
            continue
        try:
            read_only, tool = _read_only_provider(project.providers[name])
        except ValueError:
            continue
        options.append({
            "name": name,
            "tool": tool,
            "args": list(read_only.command[1:]),
            "models": by_provider[name],
        })
    return options


def get_models(server: _CanvasHTTPServer) -> tuple[int, dict[str, object]]:
    """List model choices and the workspace readiness rows used by the offline guide."""
    from .studio_settings import cli_scan_max_age_sec
    from .web_server import _BadRequest, _model_catalog_cache_path

    with server.config_lock:
        api = assistant_config.load(server.assistant_config_path).api
        config = server.loader.current
        repo_root, generation = server.repo_path, server.workspace_generation
        key = resolve_http_api_key(CUSTOM_API_PROVIDER, server.credentials_path) if api.source == "custom" else None

    catalog = model_catalog.get_model_catalog(cache_path=_model_catalog_cache_path(server.credentials_path))["models"]
    providers = http_model_options(config, catalog)
    from . import opencode_api, studio_settings

    use_go = studio_settings.load_opencode_use_go(server.credentials_path)
    oc_cached = opencode_api.load_cached_models(use_go=use_go, credentials_path=server.credentials_path)
    if not oc_cached and api.source == opencode_api.OPENCODE_PROVIDER_ID:
        oc_key = opencode_api.resolve_opencode_api_key(server.credentials_path)
        try:
            fetched = opencode_api.fetch_models(oc_key, use_go=use_go, credentials_path=server.credentials_path)
            oc_cached = [opencode_api.OpenCodeModel.from_dict(m) for m in fetched.get("models", []) if isinstance(m, dict)]
        except opencode_api.OpenCodeApiError:
            pass
    oc_options: list[ModelOption] = [
        {"id": m.id, "label": m.name or m.id, "efforts": list(m.efforts)}
        for m in oc_cached
    ]
    if oc_options:
        providers[opencode_api.OPENCODE_PROVIDER_ID] = oc_options
    else:
        providers.setdefault(opencode_api.OPENCODE_PROVIDER_ID, [])

    provider_options = [
        {"name": name, "base_url": _non_secret_url(provider.base_url), "models": providers.get(name, [])}
        for name, provider in config.providers.items() if provider.type == "http"
    ]
    if opencode_api.OPENCODE_PROVIDER_ID not in config.providers:
        provider_options.append({
            "name": opencode_api.OPENCODE_PROVIDER_ID,
            "base_url": opencode_api.OPENCODE_GO_INFERENCE_BASE if use_go else opencode_api.OPENCODE_INFERENCE_BASE,
            "models": providers.get(opencode_api.OPENCODE_PROVIDER_ID, []),
        })
    try:
        readiness = build_readiness_snapshot(
            repo_root, config, server.credentials_path, models=catalog,
            scan_max_age_sec=cli_scan_max_age_sec(server.credentials_path),
        ).providers
    except Exception:  # noqa: BLE001 - preserve the HTTP choices if a local readiness check fails.
        readiness = ()
    models = providers.get(api.source)
    models_error = ""
    models_status = 200
    if api.source == "custom" and api.base_url.strip():
        try:
            models = _custom_models(api, key)
        except _BadRequest as exc:
            # A malformed saved address cannot list models, but the local CLI
            # and workspace provider choices must stay available.
            models = None
            models_error = str(exc)
            models_status = 400
        except TransportError as exc:
            # Keep the local CLI and workspace provider choices available while
            # reporting why the saved custom endpoint has no model list.
            models = None
            models_error = exc.reason
            models_status = 502

    body: dict[str, object] = {
        "workspace": {"path": str(repo_root), "generation": generation},
        "source": api.source,
        "providers": provider_options,
        "clis": _cli_options(config, catalog, readiness),
        "readiness": [asdict(check) for check in readiness],
        "models": models or [],
        "allow_manual": not models,
    }
    if models_error:
        body["error"] = models_error
        return models_status, body
    return 200, body


def _usage_ledger(server: _CanvasHTTPServer, repo_root: Path) -> UsageLedger:
    from .web_server import _BadRequest

    filename = "assistant_usage.jsonl"
    settings_paths = {server.assistant_config_path, server.credentials_path}
    for config_dir in (server.assistant_config_path.parent, assistant_config._config_path(None).parent):
        ledger = UsageLedger(config_dir / filename)
        if ledger.path not in settings_paths and not ledger.path.is_relative_to(repo_root):
            return ledger
    raise _BadRequest("Assistant usage requires a separate file outside the workspace")


def _token_count(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0


def summarize_usage(path: Path) -> dict[str, int | float]:
    """Aggregate the local ledger without returning any recorded message text.

    The current file and its one rotation backup are both read. Malformed rows
    are skipped so a partially written append cannot fail the settings page.
    """
    calls = prompt_tokens = completion_tokens = unreported_calls = 0
    reported_cost = 0.0
    for ledger_path in (path.with_name(path.name + ".1"), path):
        try:
            stream = ledger_path.open("r", encoding="utf-8", errors="replace")
        except OSError:
            continue
        with stream:
            for line in stream:
                try:
                    row = json.loads(line)
                except (ValueError, RecursionError):
                    continue
                if not isinstance(row, dict):
                    continue
                if not ({"channel", "provider", "model", "tokens", "reported_cost_usd",
                         "stopped", "time"} & row.keys()):
                    continue
                calls += 1
                tokens = row.get("tokens")
                if isinstance(tokens, dict):
                    prompt_tokens += _token_count(tokens.get("prompt_tokens"))
                    completion_tokens += _token_count(tokens.get("completion_tokens"))
                cost = row.get("reported_cost_usd")
                if (isinstance(cost, (int, float)) and not isinstance(cost, bool)
                        and math.isfinite(cost) and cost >= 0):
                    reported_cost += float(cost)
                else:
                    unreported_calls += 1
    if not math.isfinite(reported_cost):
        reported_cost = 0.0
    return {
        "calls": calls,
        "tokens": prompt_tokens + completion_tokens,
        "reported_cost_usd": round(reported_cost, 6),
        "unreported_calls": unreported_calls,
    }


def get_usage(server: _CanvasHTTPServer) -> tuple[int, dict[str, int | float]]:
    """Return cumulative assistant call, token and reported-cost totals."""
    ledger = _usage_ledger(server, server.repo_path)
    return 200, summarize_usage(ledger.path)


def _chat_view(value: object) -> AssistantView:
    from .web_server import _BadRequest

    if not isinstance(value, dict):
        raise _BadRequest("view must be a JSON object")
    view: dict[str, str] = {}
    for name in ("route", "run_id", "task_id"):
        field = value.get(name)
        if field is not None:
            if not isinstance(field, str):
                raise _BadRequest(f"view.{name} must be a string or null")
            view[name] = field
    locale = value.get("locale")
    if locale == "zh":
        view["locale"] = "zh"
    elif locale == "en":
        view["locale"] = "en"
    elif locale is not None:
        raise _BadRequest("view.locale must be en or zh")
    return cast(AssistantView, view)


def post_chat(handler: _CanvasRequestHandler, body: dict[str, object]) -> None:
    """Open SSE only after the question is accepted. An omitted ID starts a new chat."""
    from .web_server import _BadRequest, _expected_workspace

    session_id = body.get("session_id")
    if session_id is not None and (not isinstance(session_id, str) or not session_id.strip()):
        raise _BadRequest("session_id must be a non-empty string or null")
    mode = body.get("mode")
    if "mode" in body and mode not in ("project", "temporary"):
        raise _BadRequest("mode must be project or temporary")
    message = body.get("message")
    if not isinstance(message, str):
        raise _BadRequest("message must be a string")
    view = _chat_view(body.get("view", {}))
    locale = view.get("locale", "en")
    expected = _expected_workspace(body)
    server = handler.server
    with server.config_lock:
        repo_root, generation = server.repo_path, server.workspace_generation
        workspace_changed = expected is not None and expected != (str(repo_root), generation)
        if not workspace_changed:
            config = assistant_config.load(server.assistant_config_path)
            store, project = server.store, server.loader.current
            ledger = _usage_ledger(server, repo_root)
            registry = server.assistant_sessions
            registry.idle_hours = config.advanced.session_idle_hours
            if session_id is None:
                session = registry.create(mode=cast(SessionMode, mode or "project"))
            else:
                session = registry.get(session_id)
            mode_mismatch = session is not None and mode is not None and session.mode != mode
            profile = None
            if session is not None and not mode_mismatch and web_assistant_profile._path_available(server):
                profile = assistant_profile.load_profile(server.assistant_profile_path, locale)
    if workspace_changed:
        handler._send_json(409, {"code": "WORKSPACE_CHANGED", "error": "The workspace changed before the message was accepted"})
        return
    if session is None:
        handler._send_json(404, {"error": "Assistant session not found"})
        return
    if mode_mismatch:
        handler._send_json(400, {"code": "MODE_MISMATCH", "error": "The requested mode does not match the session mode"})
        return

    opened, disconnected = False, False

    def emit(event: str, data: dict[str, object]) -> None:
        nonlocal opened, disconnected
        if disconnected:
            return
        try:
            if not opened:
                handler.close_connection = True
                handler.send_response(200)
                handler.send_header("Content-Type", "text/event-stream")
                handler.send_header("Cache-Control", "no-cache")
                handler.send_header("Connection", "close")
                handler._send_cors_headers()
                handler.end_headers()
                opened = True
            handler._write_sse(event, data)
        except ConnectionError:
            disconnected = True
            if event not in ("done", "error"):
                stop(session)

    try:
        answer(session, message, view, config, chat_completions, store, repo_root, ledger, emit,
               project_config=project, credentials_path=server.credentials_path,
               action_context=ActionContext(server, session.session_id, locale, generation), profile=profile)
    except InvalidMessage as exc:
        if session_id is None:
            registry.discard(session.session_id)
        raise _BadRequest(str(exc)) from exc
    except SessionBusy as exc:
        handler._send_json(409, {"error": str(exc), "code": "SESSION_BUSY"})


def post_chat_stop(server: _CanvasHTTPServer, session_id: str) -> tuple[int, dict[str, object]]:
    session = server.assistant_sessions.get(session_id)
    if session is None:
        return 404, {"error": "Assistant session not found"}
    return 200, {"stopped": stop(session), "session_id": session_id}


def post_card_confirm(server: _CanvasHTTPServer, card_id: str, *, local_desktop: bool = True) -> CardResponse:
    return confirm_card(
        server, server.card_registry, server.assistant_sessions, card_id, local_desktop=local_desktop,
    )


def post_card_refresh(server: _CanvasHTTPServer, card_id: str, *, local_desktop: bool = True) -> CardResponse:
    return refresh_card(
        server, server.card_registry, server.assistant_sessions, card_id, local_desktop=local_desktop,
    )


def post_card_dismiss(server: _CanvasHTTPServer, card_id: str, *, local_desktop: bool = True) -> CardResponse:
    return dismiss_card(server.card_registry, server.assistant_sessions, card_id, local_desktop=local_desktop)
