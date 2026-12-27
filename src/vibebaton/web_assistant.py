"""HTTP handlers for Studio assistant settings, model discovery, chat, and cards."""

from __future__ import annotations

import http.client
import json
import math
import time
from collections.abc import Mapping, Sequence
from contextlib import closing
from dataclasses import asdict, replace
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, cast

from . import assistant_config, assistant_profile, cli_registry, credentials, model_catalog, web_assistant_profile
from .assistant import (
    CUSTOM_API_PROVIDER, InvalidMessage, ModelOption, SessionBusy, SessionMode, UsageLedger, answer, preview_persona,
    cli_model_options, effective_cli_providers, effective_http_providers, http_model_options, resolve_api_config, stop,
)
from .assistant_actions import ActionContext, CardResponse, confirm_card, dismiss_card, refresh_card
from .assistant_cli import _read_only_provider
from .assistant_config import ApiConfig, AssistantConfig, _non_secret_url
from .assistant_probe import decide_tier, probe_endpoint
from .assistant_telemetry import _usage_lock
from .assistant_tools import AssistantView
from .assistant_transport import TransportError, _endpoint_address, chat_completions
from .config import BatonConfig, ProviderConfig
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
    for section in ("cli", "api", "custom", "advanced"):
        if section in body:
            edits = body[section]
            if not isinstance(edits, dict):
                raise _BadRequest(f"{section} must be a JSON object")
            document[section] = {**asdict(getattr(config, section)), **edits}
            # An address sent with the selection itself also belongs to the saved endpoint.
            if section == "api" and document["api"]["source"] == "custom":
                document["custom"] = {**asdict(config.custom), **{k: edits[k] for k in ("base_url", "headers") if k in edits}}
    return AssistantConfig.from_dict(document)


def _reject_key_in_settings(config: AssistantConfig, *keys: str | None) -> None:
    from .web_server import _BadRequest

    api, cli, custom = config.api, config.cli, config.custom
    texts = (custom.base_url, *custom.headers, *custom.headers.values(), *custom.models, api.source, api.base_url, api.model, api.effort or "", *api.headers, *api.headers.values(),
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
    options_by_id: dict[str, ModelOption] = {}
    for row in rows:
        if not isinstance(row, dict) or not isinstance(model_id := row.get("id"), str) or not model_id.strip():
            continue
        if key and key in model_id:
            continue
        if model_id in options_by_id:
            continue
        option: ModelOption = {"id": model_id, "label": model_id, "efforts": []}
        for cw_key in ("context_window", "context_length", "max_model_len", "max_context_length"):
            cw_val = row.get(cw_key)
            if isinstance(cw_val, int) and not isinstance(cw_val, bool) and cw_val > 0:
                option["context_window"] = cw_val
                break
        options_by_id[model_id] = option
    return list(options_by_id.values())


def _cli_options(
    project: BatonConfig, catalog: list[model_catalog.ModelCatalogEntry], readiness: tuple[ProviderReadiness, ...],
    *, providers: Mapping[str, ProviderConfig] | None = None, opencode_models: Sequence[ModelOption] = (),
) -> list[dict[str, object]]:
    """Ready CLIs whose configured command has a read-only launcher, with their models."""
    source_providers = providers if providers is not None else project.providers
    by_provider = cli_model_options(project, catalog, providers=source_providers)
    options: list[dict[str, object]] = []
    for check in readiness:
        name = check.provider_id
        if not (check.provider_ready and check.credential_ready) or name not in by_provider:
            continue
        try:
            read_only, tool = _read_only_provider(source_providers[name])
        except ValueError:
            continue
        models = list(by_provider[name])
        if name == "opencode_cli" and opencode_models:
            # HTTP discovery supplies model IDs, but its window belongs only to HTTP.
            seen = {item["id"] for item in models}
            for cached in opencode_models:
                if cached["id"] not in seen:
                    seen.add(cached["id"])
                    models.append({"id": cached["id"], "label": cached["label"], "efforts": list(cached["efforts"])})
        options.append({
            "name": name,
            "tool": tool,
            "args": list(read_only.command[1:]),
            "models": models,
        })
    return options


def get_models(server: _CanvasHTTPServer) -> tuple[int, dict[str, object]]:
    """List model choices and the workspace readiness rows used by the offline guide."""
    from .studio_settings import cli_scan_max_age_sec
    from .web_server import _BadRequest, _model_catalog_cache_path

    with server.config_lock:
        assistant = assistant_config.load(server.assistant_config_path)
        api, custom = assistant.api, assistant.custom
        config = server.loader.current
        repo_root, generation = server.repo_path, server.workspace_generation
        key = resolve_http_api_key(CUSTOM_API_PROVIDER, server.credentials_path) if custom.base_url else None

    from . import opencode_api, studio_settings

    catalog = model_catalog.get_model_catalog(cache_path=_model_catalog_cache_path(server.credentials_path))["models"]
    include_sources = ({api.source} - {"custom"}) | {opencode_api.OPENCODE_PROVIDER_ID}
    http_providers = effective_http_providers(config, server.credentials_path, include_sources=include_sources)
    providers = http_model_options(config, catalog, providers=http_providers)

    use_go = studio_settings.load_opencode_use_go(server.credentials_path)
    oc_cached = opencode_api.load_cached_models(use_go=use_go, credentials_path=server.credentials_path)
    if not oc_cached and api.source == opencode_api.OPENCODE_PROVIDER_ID:
        oc_key = opencode_api.resolve_opencode_api_key(server.credentials_path)
        try:
            fetched = opencode_api.fetch_models(oc_key, use_go=use_go, credentials_path=server.credentials_path)
            oc_cached = [opencode_api.OpenCodeModel.from_dict(m) for m in fetched.get("models", []) if isinstance(m, dict)]
        except opencode_api.OpenCodeApiError:
            pass
    catalog_options = {item["id"]: item for item in providers.get(opencode_api.OPENCODE_PROVIDER_ID, [])}
    oc_options: list[ModelOption] = []
    for m in oc_cached:
        opt: ModelOption = {"id": m.id, "label": m.name or m.id, "efforts": list(m.efforts)}
        if isinstance(m.context_window, int) and m.context_window > 0:
            opt["context_window"] = m.context_window
        elif fallback := catalog_options.get(m.id, {}).get("context_window"):
            opt["context_window"] = fallback
        oc_options.append(opt)
    if oc_options:
        providers[opencode_api.OPENCODE_PROVIDER_ID] = oc_options
    else:
        providers.setdefault(opencode_api.OPENCODE_PROVIDER_ID, [])

    provider_options = [
        {
            "name": name,
            "base_url": (
                (opencode_api.OPENCODE_GO_INFERENCE_BASE if use_go else opencode_api.OPENCODE_INFERENCE_BASE)
                if name == opencode_api.OPENCODE_PROVIDER_ID and name not in config.providers
                else _non_secret_url(provider.base_url)
            ),
            "models": providers.get(name, []),
            "configured": bool(resolve_http_api_key(provider, server.credentials_path)),
        }
        for name, provider in http_providers.items()
    ]
    provider_options.sort(key=lambda item: not item["configured"])
    cli_providers = effective_cli_providers(config)
    try:
        scan = cli_registry.scan_host_clis(
            repo_root, config, server.credentials_path,
            max_age_sec=cli_scan_max_age_sec(server.credentials_path),
        )
        readiness = build_readiness_snapshot(
            repo_root, config, server.credentials_path, scan_result=scan, models=catalog,
        ).providers
        if set(cli_providers) - set(config.providers):
            cli_readiness = build_readiness_snapshot(
                repo_root,
                replace(config, providers={**config.providers, **cli_providers}),
                server.credentials_path,
                scan_result=scan,
                models=catalog,
            ).providers
        else:
            cli_readiness = readiness
    except Exception:  # noqa: BLE001 - preserve the HTTP choices if a local readiness check fails.
        readiness = ()
        cli_readiness = ()
    models = providers.get(api.source)
    models_error = ""
    models_status = 200
    if custom.base_url.strip():
        try:
            models = _custom_models(ApiConfig(base_url=custom.base_url, headers=custom.headers), key)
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
        listed = models or [ModelOption(id=name, label=name, efforts=[]) for name in custom.models]
        provider_options.insert(0, {"name": "custom", "base_url": custom.base_url, "models": listed, "configured": True,
                                    **({"error": models_error} if models_error else {})})
        # Another selected provider still works when this service does not answer.
        models = listed if api.source == "custom" else providers.get(api.source)
        if api.source != "custom" or listed:
            models_error, models_status = "", 200

    body: dict[str, object] = {
        "workspace": {"path": str(repo_root), "generation": generation},
        "source": api.source,
        "providers": provider_options,
        "clis": _cli_options(
            config, catalog, cli_readiness, providers=cli_providers, opencode_models=oc_options,
        ),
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


def summarize_usage(path: Path, since: float | None = None, until: float = math.inf) -> dict[str, object]:
    """Aggregate the local ledger, in total and per model, without returning any recorded message text.

    The ledger covers every project on this computer. The current file and its one rotation backup
    are both read. Malformed rows are skipped so a partially written append cannot fail the settings page.
    """
    models: dict[tuple[str, str], dict[str, object]] = {}
    with _usage_lock:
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
                    if since is not None:
                        try:
                            if not since <= datetime.fromisoformat(str(row.get("time"))).timestamp() < until:
                                continue
                        except (ValueError, OSError, OverflowError):
                            continue
                    provider, model = (value if isinstance(value, str) else "" for value in (row.get("provider"), row.get("model")))
                    entry = models.setdefault((provider, model), {
                        "provider": provider, "model": model, "calls": 0, "input_tokens": 0, "output_tokens": 0,
                        "reported_cost_usd": 0.0, "unreported_calls": 0,
                    })
                    entry["calls"] = cast(int, entry["calls"]) + 1
                    tokens = row.get("tokens")
                    if isinstance(tokens, dict):
                        entry["input_tokens"] = cast(int, entry["input_tokens"]) + _token_count(tokens.get("prompt_tokens"))
                        entry["output_tokens"] = cast(int, entry["output_tokens"]) + _token_count(tokens.get("completion_tokens"))
                    cost = row.get("reported_cost_usd")
                    if (isinstance(cost, (int, float)) and not isinstance(cost, bool)
                            and math.isfinite(cost) and cost >= 0):
                        entry["reported_cost_usd"] = cast(float, entry["reported_cost_usd"]) + float(cost)
                    else:
                        entry["unreported_calls"] = cast(int, entry["unreported_calls"]) + 1
    rows = sorted(models.values(), key=lambda row: -(cast(int, row["input_tokens"]) + cast(int, row["output_tokens"])))
    for row in rows:
        cost = cast(float, row["reported_cost_usd"])
        row["reported_cost_usd"] = round(cost, 6) if math.isfinite(cost) else 0.0
    total_cost = math.fsum(cast(float, row["reported_cost_usd"]) for row in rows)
    return {
        "calls": sum(cast(int, row["calls"]) for row in rows),
        "tokens": sum(cast(int, row["input_tokens"]) + cast(int, row["output_tokens"]) for row in rows),
        "reported_cost_usd": round(total_cost, 6) if math.isfinite(total_cost) else 0.0,
        "unreported_calls": sum(cast(int, row["unreported_calls"]) for row in rows),
        "models": rows,
    }


def get_usage(server: _CanvasHTTPServer, query: dict[str, list[str]] | None = None) -> tuple[int, dict[str, object]]:
    """Return assistant calls, tokens and reported costs, optionally of the last ``days`` or from ``since`` until ``until``."""
    from .web_server import _BadRequest

    days, since, until = ((query or {}).get(name, [""])[0] for name in ("days", "since", "until"))
    if days and not (days.isascii() and days.isdigit() and len(days) <= 4 and 1 <= int(days) <= 3650):
        raise _BadRequest("days must be a whole number from 1 to 3650")
    start, end = time.time() - int(days) * 86_400 if days else None, math.inf
    if since or until:
        try:
            start, end = float(since), float(until)
        except ValueError:
            start = end = math.nan
        # NaN and infinity fail this comparison too. The upper bound is the year 10000, which no ledger row can reach.
        if days or not 0 <= start < end <= 253_402_300_800:
            raise _BadRequest("since and until must be given together and without days, in Unix seconds, since before until")
    ledger = _usage_ledger(server, server.repo_path)
    return 200, summarize_usage(ledger.path, start, end)


def post_profile_preview(server: _CanvasHTTPServer, body: dict[str, object]) -> tuple[int, dict[str, object]]:
    """Answer one fixed sample question with an unsaved persona, using the assistant's current model."""
    from .web_server import _BadRequest

    locale = "zh" if body.get("locale") == "zh" else "en"
    try:
        profile = assistant_profile.validate_profile(body.get("profile"))
    except ValueError as exc:
        raise _BadRequest(str(exc)) from exc
    with server.config_lock:
        repo_root, project = server.repo_path, server.loader.current
        config = assistant_config.load(server.assistant_config_path)
        ledger = _usage_ledger(server, repo_root)
    try:
        text, provider, model = preview_persona(
            profile, config, chat_completions, repo_root, ledger, project, server.credentials_path, locale)
    except InvalidMessage as exc:
        raise _BadRequest(str(exc)) from exc
    except TransportError as exc:
        return 502, {"error": exc.reason}
    return 200, {"text": text, "provider": provider, "model": model}


def get_quota(
    server: _CanvasHTTPServer, query: dict[str, list[str]], local_desktop: bool = True,
) -> tuple[int, dict[str, object]]:
    """Expose only numeric quota facts. Engine error summaries can contain private provider text."""
    from . import agy_quota, opencode_api, pty_quota_probe, quota_parser, studio_settings
    from .assistant_telemetry import summarize_provider_usage
    from .web_server import _BadRequest

    provider = query.get("provider", [""])[0].strip()
    if not provider or len(provider) > 256:
        raise _BadRequest("A provider is required")
    refresh = query.get("refresh", ["0"])[0] == "1"
    with server.config_lock:
        store, path, root = server.store, server.credentials_path, server.repo_path
    result: dict[str, object] = {
        "provider": provider, "source": "none", "remaining_percent": None, "reset_at": None,
        "cooldown_until": None, "requests": None, "monthly_cost_usd": None, "unlimited": False,
        "fetched_at": None, "sync_failed": False, "groups": [], "local_ledger": None,
        "probe_timeout": False,
    }
    resolved = False
    if provider in (opencode_api.OPENCODE_PROVIDER_ID, "opencode", "opencode_cli", "dsh_opencode"):
        try:
            snapshot = server.assistant_quota.read(path, refresh=refresh)
        except opencode_api.OpenCodeApiError:
            # The local cooldown remains valid even if remote metering is unavailable.
            result["sync_failed"] = True
        else:
            if snapshot:
                result.update(snapshot)
                result["source"] = "official_api"
                result["fetched_at"] = int(time.time())
                resolved = True
    elif provider == agy_quota.PROVIDER_ID:
        cache = getattr(server, "assistant_agy_quota", agy_quota.AGY_QUOTA_CACHE)
        snapshot = cache.read(refresh=refresh, allow_spawn=local_desktop)
        if snapshot["source"] == agy_quota.SOURCE_OFFICIAL_CLI:
            result.update(snapshot)
            resolved = True
        else:
            result["sync_failed"] = bool(snapshot["sync_failed"])
    elif provider in ("claude_sub", "codex_sub"):
        snapshot = quota_parser.get_passive_quota_snapshot(provider)
        windows: list[dict[str, object]] = [] if snapshot is None else [
            {"window": item["window"], "remaining_percent": item["remaining_percent"], "reset_at": item["reset_at"]}
            for item in snapshot["windows"]
        ]
        probe_settings = studio_settings.pty_quota_probe_settings(path)
        if probe_settings["enabled"]:
            probe_cache = getattr(server, "assistant_pty_quota", pty_quota_probe.PTY_QUOTA_CACHE)
            interval_sec = int(probe_settings["interval_minutes"]) * 60
            auto_probe = bool(probe_settings["auto_probe"])
            should_probe = local_desktop and (
                refresh or (auto_probe and probe_cache.is_stale(provider, interval_sec))
            )
            if should_probe:
                probe = probe_cache.read(
                    provider, refresh=refresh, allow_spawn=True,
                    max_age_sec=None if refresh else interval_sec,
                )
            else:
                probe = probe_cache.read(provider, allow_spawn=False)
            if probe.get("probe_timeout"):
                result["probe_timeout"] = True
            # Re-read passive stream quota after waiting on PTY probe so newer stream events always win.
            snapshot = quota_parser.get_passive_quota_snapshot(provider)
            windows = [] if snapshot is None else [
                {"window": item["window"], "remaining_percent": item["remaining_percent"], "reset_at": item["reset_at"]}
                for item in snapshot["windows"]
            ]
            pty_windows = [] if probe["source"] != pty_quota_probe.SOURCE_PTY_PROBE else [
                {"window": item["window"], "remaining_percent": item["remaining_percent"], "reset_at": item["reset_at"]}
                for group in probe["groups"] for item in group["windows"]
            ]
            newer_pty = (
                probe["source"] == pty_quota_probe.SOURCE_PTY_PROBE and bool(pty_windows)
                and (snapshot is None or int(cast(int, probe["fetched_at"])) > int(snapshot["fetched_at"]))
            )
            if newer_pty:
                result.update(
                    source=pty_quota_probe.SOURCE_PTY_PROBE,
                    remaining_percent=probe["remaining_percent"],
                    reset_at=probe["reset_at"],
                    fetched_at=probe["fetched_at"],
                    groups=probe["groups"],
                )
                resolved = True
        if windows and result["source"] != pty_quota_probe.SOURCE_PTY_PROBE:
            lowest = min(windows, key=lambda item: float(cast(float, item["remaining_percent"])))
            result.update(
                source="stream_event", remaining_percent=lowest["remaining_percent"],
                reset_at=lowest["reset_at"], fetched_at=snapshot["fetched_at"],
                groups=[{"id": "default", "windows": windows}],
            )
            resolved = True
    with server.config_lock:
        deadline = server.assistant_cooldowns.get((root, provider), 0)
        if deadline > time.time():
            result["cooldown_until"] = max(deadline, float(cast(float, result["cooldown_until"]) or 0))
        else:
            server.assistant_cooldowns.pop((root, provider), None)
    quota = store.get_provider_quota(provider)
    if quota:
        for name in ("cooldown_until", "reset_at"):
            stamp = quota.get(name)
            if isinstance(stamp, (int, float)) and math.isfinite(stamp) and stamp > 0:
                result[name] = max(stamp, float(cast(float, result[name]) or 0))
        if quota.get("quota_kind") == "billing_exhausted":
            result.update(remaining_percent=0, unlimited=False)
    if not resolved:
        ledger = _usage_ledger(server, root)
        summary = summarize_provider_usage(ledger.path, provider)
        result["local_ledger"] = summary
        result["fetched_at"] = int(time.time())
        has_signal = (
            cast(int, summary["calls"]) > 0 or result["cooldown_until"] is not None
            or result["remaining_percent"] is not None
        )
        result["source"] = "local_ledger" if has_signal else "none"
    return 200, result


def get_chat_telemetry(
    server: _CanvasHTTPServer, session_id: str, expected_workspace: tuple[str, int] | None = None,
) -> tuple[int, dict[str, object]]:
    from .assistant import session_telemetry

    with server.config_lock:
        root, generation = server.repo_path, server.workspace_generation
        if expected_workspace is not None and expected_workspace != (str(root), generation):
            return 409, {"code": "WORKSPACE_CHANGED", "error": "The workspace changed before loading telemetry"}
        session = server.assistant_sessions.get(session_id)
        if session is None:
            return 404, {"error": "Assistant session not found"}
        try:
            snapshot = session_telemetry(
                session, repo_root=root, workspace_generation=generation,
            )
        except InvalidMessage as exc:
            return 409, {"code": "WORKSPACE_CHANGED", "error": str(exc)}
    return 200, snapshot


def post_chat_compact(
    server: _CanvasHTTPServer, session_id: str, body: dict[str, object],
) -> tuple[int, dict[str, object]]:
    from .assistant import compact_session
    from .web_server import _expected_workspace

    expected = _expected_workspace(body)
    with server.config_lock:
        root, generation = server.repo_path, server.workspace_generation
        if expected is not None and expected != (str(root), generation):
            return 409, {"code": "WORKSPACE_CHANGED", "error": "The workspace changed before compaction"}
        session = server.assistant_sessions.get(session_id)
        if session is None:
            return 404, {"error": "Assistant session not found"}
        config = assistant_config.load(server.assistant_config_path)
        project, credentials_path = server.loader.current, server.credentials_path
        ledger = _usage_ledger(server, root)
    try:
        return 200, compact_session(
            session, config, chat_completions, root, ledger, project_config=project,
            credentials_path=credentials_path, workspace_generation=generation,
        )
    except SessionBusy as exc:
        return 409, {"code": "SESSION_BUSY", "error": str(exc)}
    except InvalidMessage as exc:
        return 409, {"code": "INVALID_CONTEXT", "error": str(exc)}
    except TransportError as exc:
        return 502, {"code": "MODEL_ERROR", "error": exc.reason}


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
        if event == "error":
            provider, wait = data.get("provider"), data.get("retry_after_sec")
            if isinstance(provider, str) and type(wait) in (int, float) and math.isfinite(wait) and wait > 0:
                # Assistant errors must not pause the workflow scheduler sharing this provider.
                with server.config_lock:
                    key = (repo_root, provider)
                    server.assistant_cooldowns[key] = max(server.assistant_cooldowns.get(key, 0), time.time() + wait)
        if disconnected:
            return
        revoked = getattr(handler, "_stream_access_revoked", None)
        if callable(revoked) and revoked():
            disconnected = True
            handler.close_connection = True
            if event not in ("done", "error"):
                stop(session)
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


def post_card_confirm(server: _CanvasHTTPServer, card_id: str, *, local_desktop: bool) -> CardResponse:
    return confirm_card(
        server, server.card_registry, server.assistant_sessions, card_id, local_desktop=local_desktop,
    )


def post_card_refresh(server: _CanvasHTTPServer, card_id: str, *, local_desktop: bool) -> CardResponse:
    return refresh_card(
        server, server.card_registry, server.assistant_sessions, card_id, local_desktop=local_desktop,
    )


def post_card_dismiss(server: _CanvasHTTPServer, card_id: str, *, local_desktop: bool) -> CardResponse:
    return dismiss_card(server.card_registry, server.assistant_sessions, card_id, local_desktop=local_desktop)
