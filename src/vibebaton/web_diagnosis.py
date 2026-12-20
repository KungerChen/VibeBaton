"""HTTP handlers for failure diagnosis; web_server routes to these functions.

Handlers return ``(status, body)``. Request errors raise the
dispatcher's ``_BadRequest`` (400) or ``_LineageError`` (409 with a code).
"""

from __future__ import annotations

import asyncio
import json
import threading
import tomllib
from collections.abc import Callable
from dataclasses import asdict
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from . import diagnosis, model_catalog
from .config import BatonConfig, DiagnosisSettings, HotReloadConfig
from .db import RetriedTasks, StateStore
from .diagnosis import DiagnosisError, DiagnosisSkipped
from .schemas import RunStatus

# Serializes the in-progress check with the start event across request threads.
_START_LOCK = threading.Lock()
_SETTINGS_KEYS = ("auto_on_failure", "auto_apply")
_RETRY_KEYS = (
    "note", "note_source", "diagnosis_id", "idempotency_key", "scope_extension", "gate_timeout_sec", "retry_model",
    "retry_task_ids",
)


def _not_found(run_id: str) -> tuple[int, dict[str, Any]]:
    return 404, {"error": f"Unknown run {run_id!r}"}


def _locale_and_style(payload: dict[str, Any]) -> tuple[str, dict[str, str] | None]:
    from .web_server import _BadRequest

    locale = payload.get("locale")
    if locale not in ("zh", "en"):
        raise _BadRequest("locale must be zh or en")
    style = payload.get("expression_style")
    if style is None:
        return locale, None
    try:
        return locale, diagnosis.validate_expression_style(style)
    except DiagnosisError as exc:
        raise _BadRequest(str(exc)) from exc


def get_run_diagnosis(store: StateStore, run_id: str, request_path: str) -> tuple[int, dict[str, Any]]:
    run = store.get_run(run_id)
    if run is None:
        return _not_found(run_id)
    selected = parse_qs(urlsplit(request_path).query).get("diagnosis_id", [None])[-1]
    try:
        overview = diagnosis.diagnosis_overview(store, Path(run["repo_path"]), run_id, diagnosis_id=selected)
    except DiagnosisError as exc:
        return 404, {"error": str(exc), "code": "UNKNOWN_DIAGNOSIS"}
    return 200, {"run_id": run_id, **overview}


def _finish_in_background(
    store: StateStore, config: BatonConfig, repo: Path, start: diagnosis.DiagnosisStart, credentials_path: Path,
) -> None:
    # finish_failure_diagnosis records its own outcome event, crashes included.
    asyncio.run(diagnosis.finish_failure_diagnosis(
        store, config, repo, start, credentials_path=credentials_path,
    ))


def post_run_diagnosis(
    store: StateStore, config: BatonConfig, run_id: str, payload: dict[str, Any],
    *, credentials_path: Path, provider_ready: Callable[[str], bool],
    dispatch: Callable[[diagnosis.DiagnosisStart], None] | None = None,
) -> tuple[int, dict[str, Any]]:
    """Start a manual diagnosis with the captured workspace and return 202."""
    from .web_server import _BadRequest, _LineageError

    locale, style = _locale_and_style(payload)
    model = payload.get("model")
    if model is not None and (not isinstance(model, str) or not model.strip()):
        raise _BadRequest("model must be a non-empty provider:model string or null")
    run = store.get_run(run_id)
    if run is None:
        return _not_found(run_id)
    if run["status"] != RunStatus.FAILED.value:
        if diagnosis.phase_limit_paused(store, run_id):
            raise _LineageError("RUN_LIMIT_REACHED", f"Run {run_id} has reached its limits")
        raise _LineageError("RUN_NOT_FAILED", f"Run {run_id} is {run['status']}, not FAILED")
    repo = Path(run["repo_path"])
    target = None
    if model is not None:
        failed = diagnosis.failed_models(diagnosis.failure_facts(store, run_id))
        try:
            target = diagnosis.pick_diagnosis_target(config, repo, failed, model)
        except DiagnosisError as exc:
            raise _BadRequest(str(exc)) from exc

    with _START_LOCK:
        if any(entry["status"] == "running" for entry in diagnosis.list_diagnoses(store, run_id)):
            raise _LineageError("DIAGNOSIS_IN_PROGRESS", f"Run {run_id} already has a diagnosis in progress")
        try:
            start = diagnosis.start_failure_diagnosis(
                store, config, repo, run_id, trigger="manual", target=target, locale=locale,
                expression_style=style, credentials_path=credentials_path, provider_ready=provider_ready,
            )
        except DiagnosisSkipped as exc:
            if exc.reason == "limit_reached":
                raise _LineageError("RUN_LIMIT_REACHED", f"Run {run_id} has reached its limits") from exc
            raise _LineageError("NO_READ_ONLY_TARGET", "No ready model can run a read-only diagnosis") from exc
        except DiagnosisError as exc:
            raise _LineageError("RUN_NOT_FAILED", str(exc)) from exc
    if dispatch:
        dispatch(start)
    else:
        threading.Thread(
            target=_finish_in_background, args=(store, config, repo, start, credentials_path),
            name=f"diagnosis-{run_id}", daemon=True,
        ).start()
    return 202, {
        "run_id": run_id, "diagnosis_id": start.diagnosis_id, "status": "running",
        "target": start.target["spec"], "heterogeneous": start.target["heterogeneous"],
    }


def post_diagnosis_chat(
    store: StateStore, config: BatonConfig, run_id: str, payload: dict[str, Any],
    *, credentials_path: Path,
) -> tuple[int, dict[str, Any]]:
    """Run a follow-up and save its history with the captured workspace."""
    from .web_server import _BadRequest, _LineageError

    diagnosis_id = payload.get("diagnosis_id")
    if not isinstance(diagnosis_id, str) or not diagnosis_id:
        raise _BadRequest("diagnosis_id must be a non-empty string")
    message = payload.get("message")
    if not isinstance(message, str) or not message.strip() or len(message) > diagnosis.MAX_CHAT_MESSAGE_CHARS:
        raise _BadRequest(f"message must be non-empty text of at most {diagnosis.MAX_CHAT_MESSAGE_CHARS} characters")
    locale, style = _locale_and_style(payload)
    run = store.get_run(run_id)
    if run is None:
        return _not_found(run_id)
    try:
        reply = diagnosis.run_diagnosis_chat(
            store, config, Path(run["repo_path"]), run_id, diagnosis_id, message, locale=locale,
            expression_style=style, credentials_path=credentials_path,
        )
    except DiagnosisSkipped as exc:
        raise _LineageError("RUN_LIMIT_REACHED", f"Run {run_id} has reached its limits") from exc
    except DiagnosisError as exc:
        if exc.code == "diagnosis_stale":
            raise _LineageError("DIAGNOSIS_STALE", str(exc)) from exc
        if exc.code == "unknown_diagnosis":
            return 404, {"error": str(exc), "code": "UNKNOWN_DIAGNOSIS"}
        return 502, {"error": str(exc), "code": "PROVIDER_ERROR"}
    return 200, reply


def retry_options(payload: dict[str, Any]) -> dict[str, Any]:
    """The optional /retry fields that were sent; ``{}`` keeps the plain retry."""
    from .web_server import _BadRequest

    unknown = sorted(set(payload) - set(_RETRY_KEYS))
    if unknown:
        raise _BadRequest(f"Unknown retry field(s): {', '.join(unknown)}")
    if "retry_task_ids" in payload:
        targets = payload["retry_task_ids"]
        if not isinstance(targets, list) or not targets:
            raise _BadRequest("retry_task_ids must be a nonempty array of task IDs")
    return {key: payload[key] for key in _RETRY_KEYS if key in payload
            and (key == "retry_model" or payload[key] is not None)}


def retry_replay(
    store: StateStore, run_id: str, options: dict[str, Any], *, handoff_mode: bool = False,
) -> dict[str, Any] | None:
    """The response to a retry whose idempotency_key was already used, or ``None``."""
    key = options.get("idempotency_key")
    retried = diagnosis.find_retry_replay(store.get_events(run_id, limit=-1), key) if key is not None else None
    if retried is None:
        return None
    run = store.get_run(run_id)
    if run is None:
        return None
    if (retried.get("mode") == "handoff") != handoff_mode:
        mode = "non-handoff retry" if handoff_mode else "handoff"
        raise DiagnosisError("idempotency_key_conflict", f"idempotency_key was already used for a {mode}.")
    if handoff_mode:
        diagnosis.check_handoff_replay(retried, options.get("rerun_failed_tasks"))
    else:
        diagnosis.check_retry_replay(retried, options.get("retry_task_ids"), options.get("retry_model"))
    return {"run_id": run_id, "status": run["status"], "retried_tasks": retried.get("task_ids") or [],
            "applied": retried.get("applied"), "replayed": True}


def retry_failed_run(
    store: StateStore, run_id: str, options: dict[str, Any], cfg: BatonConfig | None = None,
    *, before_retry: Callable[[], None] | None = None, resume_message: str | None = None,
) -> RetriedTasks:
    """``store.retry_failed_run`` with a rejected option as 400, or 409 DIAGNOSIS_STALE."""
    from .web_server import _BadRequest, _LineageError

    try:
        return store.retry_failed_run(
            run_id, cfg=cfg, before_retry=before_retry, resume_message=resume_message, **options,
        )
    except DiagnosisError as exc:
        if exc.code == "diagnosis_stale":
            raise _LineageError("DIAGNOSIS_STALE", str(exc)) from exc
        raise _BadRequest(str(exc)) from exc


def _available_diagnosis_models(config: BatonConfig, credentials_path: Path | None) -> list[dict[str, Any]]:
    """List configured read-only models from the model catalog cache and role definitions."""
    from .web_server import _model_catalog_cache_path

    read_only_providers = {
        name for name, provider in config.providers.items() if diagnosis.read_only_capable(provider)
    }
    if not read_only_providers:
        return []
    catalog = model_catalog.get_model_catalog(cache_path=_model_catalog_cache_path(credentials_path))["models"]
    entries: list[dict[str, Any]] = []
    seen: set[str] = set()
    for model in catalog:
        for provider in model["providers"]:
            if provider not in read_only_providers:
                continue
            effort = model.get("provider_defaults", {}).get(provider, model["default_effort"])
            spec = f"{provider}:{model['id']}@{effort}" if effort else f"{provider}:{model['id']}"
            if spec in seen:
                continue
            seen.add(spec)
            entries.append({
                "provider": provider,
                "model": model["id"],
                "effort": effort,
                "spec": spec,
                "label": model["label"],
            })
    for role in config.roles.values():
        role_entries = [(role.provider, role.model), *((fb.provider, fb.model) for fb in role.fallback)]
        for provider_name, raw_model in role_entries:
            cleaned = raw_model.strip()
            if not cleaned or provider_name not in read_only_providers:
                continue
            spec = f"{provider_name}:{cleaned}"
            if spec in seen:
                continue
            seen.add(spec)
            model_id, sep, effort = cleaned.partition("@")
            entries.append({
                "provider": provider_name,
                "model": model_id,
                "effort": effort if sep else "",
                "spec": spec,
                "label": cleaned,
            })
    return entries


def get_diagnosis_config(server: Any) -> tuple[int, dict[str, Any]]:
    with server.config_lock:
        loader = server.loader
        config = loader.current
        credentials_path = server.credentials_path
        # A later save echoes this identity so it cannot land in a workspace switched to since.
        workspace = {"path": str(server.repo_path), "generation": server.workspace_generation}
    return 200, {
        **asdict(config.diagnosis),
        "available_models": _available_diagnosis_models(config, credentials_path),
        "config_path": str(loader.path),
        "workspace": workspace,
    }


def put_diagnosis_config(server: Any, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    """Write [diagnosis] the way PUT /api/config/limits writes [limits]."""
    from .web_server import (
        _BadRequest, _editable_config_path, _expected_workspace, _LineageError, _replace_config_file,
        _set_toml_table_literals,
    )

    expected_ws = _expected_workspace(payload)
    payload = {key: value for key, value in payload.items() if key != "expected_workspace"}
    unknown = set(payload) - {*(_SETTINGS_KEYS), "model"}
    if unknown or not set(_SETTINGS_KEYS).issubset(payload) or any(type(payload[key]) is not bool for key in _SETTINGS_KEYS):
        raise _BadRequest("Send auto_on_failure and auto_apply (booleans), and optional model (provider:model or null)")

    has_model = "model" in payload
    requested_model: str | None = None
    if has_model:
        raw_model = payload["model"]
        if raw_model is not None:
            if not isinstance(raw_model, str):
                raise _BadRequest("model must be a provider:model string or null")
            requested_model = raw_model.strip() or None

    with server.config_lock:
        if expected_ws is not None and expected_ws != (str(server.repo_path), server.workspace_generation):
            raise _LineageError("WORKSPACE_CHANGED", "The workspace changed before the diagnosis settings could be saved")
        loader = server.loader
        if loader.path.suffix.lower() != ".toml":
            raise _BadRequest("Diagnosis settings editing requires a TOML configuration")
        current_cfg = loader.current
        if has_model:
            next_model = requested_model
            if next_model is not None:
                provider_name, separator, model_name = next_model.partition(":")
                if not separator or provider_name not in current_cfg.providers or not model_name.strip():
                    raise _BadRequest("model must name a configured provider and model")
                if not diagnosis.read_only_capable(current_cfg.providers[provider_name]):
                    raise _BadRequest(f"{provider_name} has no read-only mode for a diagnosis")
                next_model = f"{provider_name}:{model_name.strip()}"
        else:
            next_model = current_cfg.diagnosis.model

        settings = DiagnosisSettings(
            auto_on_failure=payload["auto_on_failure"],
            auto_apply=payload["auto_apply"],
            model=next_model,
        )
        literals: dict[str, str | None] = {
            "auto_on_failure": "true" if settings.auto_on_failure else "false",
            "auto_apply": "true" if settings.auto_apply else "false",
            "model": (
                json.dumps(next_model, ensure_ascii=False).replace("\x7f", r"\u007f")
                if next_model is not None else None
            ),
        }

        try:
            config_path = _editable_config_path(server.repo_path, loader.path)
            if loader.path != config_path and config_path.exists():
                return 409, {"error": "A different repo-local baton.toml already exists"}
            original = loader.path.read_bytes().decode("utf-8")
            try:
                updated = _set_toml_table_literals(original, "diagnosis", literals, create=True)
                expected_toml = tomllib.loads(original, parse_float=str)
                table = expected_toml.setdefault("diagnosis", {})
                if not isinstance(table, dict):
                    raise TypeError("diagnosis is not a TOML table")
                table["auto_on_failure"] = settings.auto_on_failure
                table["auto_apply"] = settings.auto_apply
                if settings.model is not None:
                    table["model"] = settings.model
                else:
                    table.pop("model", None)
                if tomllib.loads(updated, parse_float=str) != expected_toml:
                    raise ValueError("The edit did not change exactly the [diagnosis] keys")
            except (TypeError, ValueError) as exc:
                raise _BadRequest(f"Cannot edit diagnosis settings ({exc})") from exc
            _replace_config_file(config_path, updated.encode("utf-8"))
            if loader.path != config_path:
                loader = HotReloadConfig(config_path)
            config = loader.reload(force=True)
        except OSError as exc:
            return 500, {"error": f"Cannot save the diagnosis settings ({exc})"}
        if config.diagnosis != settings:
            return 500, {"error": "Reloaded diagnosis settings did not match the request"}
        server.loader = loader
        credentials_path = server.credentials_path
        workspace = {"path": str(server.repo_path), "generation": server.workspace_generation}
    return 200, {
        **asdict(config.diagnosis),
        "available_models": _available_diagnosis_models(config, credentials_path),
        "config_path": str(loader.path),
        "workspace": workspace,
    }
