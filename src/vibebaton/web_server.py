"""Local HTTP API and static hosting for the VibeBaton canvas."""

from __future__ import annotations

import asyncio
import gzip
import hashlib
import ipaddress
import json
import math
import mimetypes
import os
import queue
import re
import select
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
import traceback
import uuid
from concurrent.futures import Future
from contextlib import AbstractContextManager, ExitStack, contextmanager, nullcontext, suppress
from copy import deepcopy
from dataclasses import asdict, dataclass, replace
from decimal import Decimal, InvalidOperation
from functools import lru_cache, partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from time import monotonic
from typing import Any, Callable, Iterable, Iterator, Literal, Mapping, NotRequired, Protocol, Sequence, TypedDict, cast
from urllib.parse import parse_qs, unquote, urlsplit

from vibebaton import RESOURCE_ROOT
from . import (
    __version__, agy_quota, assistant_config, brainstorm, case_export, cli_registry, credentials, diagnosis, dispatch_policy,
    evidence, guided_session,
    handoff, live_output, model_catalog, model_upgrades, panel_ranking, presets, pricing, pty_quota_probe,
    rfc_format, run_queries, scene_mode, signoff_diff,
    studio_settings,
    studio_storage,
    studio_startup,
    translation, web_assistant, web_assistant_memory, web_assistant_profile, web_auth, web_diagnosis, web_opencode,
    web_notifications, web_unattended, web_workspace_create,
)
from .approval_policy import (
    ApprovalPolicy, normalize_gates, resolve_launch_policy, resolve_preset_name, validate_idempotency_key,
)
from .assistant import SessionRegistry, _has_suspected_secret
from .assistant_actions import CardRegistry
from .assistant_memory import InvalidId, InvalidMemory, MemoryFull, MemoryStore
from .assistant_profile import default_profile_path
from .blocking import blocked_scope
from .brainstorm import RFC_RELATIVE_PATH, auto_select_l0_model, brainstorm_turn, confirm_blueprint
from .cli_runner import windows_system_binary
from .config import (
    ALLOWED_BUDGET_PROFILES,
    BatonConfig,
    HotReloadConfig,
    PricingSettings,
    RoleConfig,
    UnattendedSettings,
    WorktreeSettings,
    _load_raw_mapping,
    _parse_limits,
    approval_policy_of,
    build_model_catalog,
    find_config_path,
    validate_worktree_paths,
)
from .db import (
    DECISION_DETAIL_KEYS,
    ActiveRunError,
    DecisionConflictError,
    DecisionKind,
    DecisionState,
    RetriedTasks,
    RunDecision,
    RunNotFailedError,
    RunTerminalError,
    StateStore,
    run_directory,
)
from .engine import OrchestrationEngine, StopRunTimeoutError, record_model_upgrades
from .gates import detect_editable_venv_warnings, read_gate_live_log, run_gate_suite
from .regression_lock import regression_source
from .panel import customize_panel_plan, panel_settings_from_plan
from .panel_cross_review import build_confirmation_snapshot, validate_snapshot
from .git_ops import (
    GIT_TIMEOUT_SEC,
    GitError,
    resolve_git_executable,
    _attach_shared_node_modules,
    _detach_shared_node_modules,
    _sanitized_git_env,
    apply_worktree_presets,
    backup_tag_name,
    create_backup_tag,
    detach_worktree_presets,
    detect_worktree_preset_candidates,
    effective_worktree_presets,
    ensure_commit_identity,
    ensure_runtime_excluded,
    integrate_in_isolated_worktree,
    is_git_repository,
    launch_base,
    squash_in_isolated_worktree,
    resolve_ref_sha,
    restore_stashed_changes,
    revert_range,
    stash_uncommitted_changes,
    uncommitted_entries,
    uncommitted_paths,
)
from .git_ops import probe_git as _git
from .graph_engine import SCENARIOS, simulate_graph
from .graph_schema import GraphValidationResult, WorkflowGraph, validate_graph
from .interventions import count_human_interventions
from .mcp_server import _spawn_detached_daemon
from .model_speed import split_speed
from .notifier import AttentionEvent, AttentionNotifier, workspace_key
from .report import (
    compute_run_telemetry, derive_briefing, derive_inbox, generate_battle_report, list_scope_deferrals, run_elapsed_sec,
)
from .unattended import PreviewChanged
from .rfc_checker import (
    REVISED_BLUEPRINT, check_rfc_readiness, extract_verification_commands, generate_structured_rfc, line_notes,
    original_line_notes, split_note, with_request,
)
from .schemas import (
    CriterionBinding, PlanDAG, RunStatus, SchemaValidationError, TaskSpec, TaskStatus, TaskTier, is_worktree_id,
)
from . import review_repair as rr
from . import review_separation as rs
from .workflow_recommend import (
    SHIPPED_ROLE_SPECS, LaunchSelectionError, ReadinessSnapshot, RoleFallbackWarning, RoleReadiness, _lineup_valid,
    _ready_providers, build_readiness_snapshot, can_do_role, describe_unready_provider, estimate_project_size,
    evaluate_role_readiness, normalize_lineup, plan_flow, provider_hints, recommend_workflow, rescan_auth_decision,
    role_defaults, validate_launch_selection,
)

_DESKTOP_LOGIN_PATH = "/api/remote-auth/desktop-login"
# Planning, review and final-gate seats never execute tasks; every other configured role may be a task assignee.
_NON_EXECUTION_ROLES = frozenset({"tactical_planner", "micro_orchestrator", "milestone_reviewer",
                                  "brainstorm_and_final_gate"})

# Capture groups are passed to the handler as positional arguments. The full
# request target, including the query string, remains available in self.path.
ROUTES: list[tuple[str, re.Pattern[str], str]] = [
    ("GET", re.compile(r"/api/health"), "_get_health"),
    ("GET", re.compile(r"/api/remote-auth/session"), "_get_remote_auth_session"),
    ("POST", re.compile(r"/api/remote-auth/login"), "_post_remote_auth_login"),
    ("POST", re.compile(_DESKTOP_LOGIN_PATH), "_post_remote_auth_desktop_login"),
    ("POST", re.compile(r"/api/remote-auth/logout"), "_post_remote_auth_logout"),
    ("GET", re.compile(r"/api/remote-auth/config"), "_get_remote_auth_config"),
    ("PUT", re.compile(r"/api/remote-auth/config"), "_put_remote_auth_config"),
    ("POST", re.compile(r"/api/remote-auth/pair"), "_post_remote_auth_pair"),
    ("POST", re.compile(r"/api/remote-auth/revoke"), "_post_remote_auth_revoke"),
    ("GET", re.compile(r"/api/presets"), "_get_presets"),
    ("GET", re.compile(r"/api/presets/([^/]+)"), "_get_preset"),
    ("POST", re.compile(r"/api/graph/validate"), "_post_graph_validate"),
    ("POST", re.compile(r"/api/graph/simulate"), "_post_graph_simulate"),
    ("GET", re.compile(r"/api/config/roles"), "_get_config_roles"),
    ("POST", re.compile(r"/api/config/roles"), "_post_config_roles"),
    ("PUT", re.compile(r"/api/config/unattended"), "_put_config_unattended"),
    ("POST", re.compile(r"/api/unattended/preview"), "_post_unattended_preview"),
    ("PUT", re.compile(r"/api/config/roles/([^/]+)"), "_put_config_role"),
    ("PUT", re.compile(r"/api/config/review-separation"), "_put_review_separation"),
    ("PUT", re.compile(r"/api/config/budget"), "_put_config_budget"),
    ("PUT", re.compile(r"/api/config/limits"), "_put_config_limits"),
    ("PATCH", re.compile(r"/api/config/limits"), "_patch_config_limits"),
    ("GET", re.compile(r"/api/config/diagnosis"), "_get_config_diagnosis"),
    ("PUT", re.compile(r"/api/config/diagnosis"), "_put_config_diagnosis"),
    ("GET", re.compile(r"/api/assistant/config"), "_get_assistant_config"),
    ("PUT", re.compile(r"/api/assistant/config"), "_put_assistant_config"),
    ("POST", re.compile(r"/api/assistant/probe"), "_post_assistant_probe"),
    ("GET", re.compile(r"/api/assistant/models"), "_get_assistant_models"),
    ("GET", re.compile(r"/api/assistant/usage"), "_get_assistant_usage"),
    ("GET", re.compile(r"/api/assistant/quota"), "_get_assistant_quota"),
    ("GET", re.compile(r"/api/assistant/chat/([^/]+)/telemetry"), "_get_assistant_chat_telemetry"),
    ("POST", re.compile(r"/api/assistant/chat/([^/]+)/compact"), "_post_assistant_chat_compact"),
    ("POST", re.compile(r"/api/assistant/chat"), "_post_assistant_chat"),
    ("POST", re.compile(r"/api/assistant/chat/([^/]+)/stop"), "_post_assistant_chat_stop"),
    ("POST", re.compile(r"/api/assistant/cards/([^/]+)/confirm"), "_post_assistant_card_confirm"),
    ("POST", re.compile(r"/api/assistant/cards/([^/]+)/refresh"), "_post_assistant_card_refresh"),
    ("POST", re.compile(r"/api/assistant/cards/([^/]+)/dismiss"), "_post_assistant_card_dismiss"),
    ("GET", re.compile(r"/api/assistant/memory"), "_get_assistant_memory"),
    ("POST", re.compile(r"/api/assistant/memory"), "_post_assistant_memory"),
    ("PATCH", re.compile(r"/api/assistant/memory/([^/]+)"), "_patch_assistant_memory"),
    ("DELETE", re.compile(r"/api/assistant/memory/([^/]+)"), "_delete_assistant_memory"),
    ("POST", re.compile(r"/api/assistant/memory/delete"), "_post_assistant_memory_delete"),
    ("POST", re.compile(r"/api/assistant/memory/clear"), "_post_assistant_memory_clear"),
    ("GET", re.compile(r"/api/assistant/logs"), "_get_assistant_logs"),
    ("GET", re.compile(r"/api/assistant/logs/([^/]+)"), "_get_assistant_log"),
    ("DELETE", re.compile(r"/api/assistant/logs/([^/]+)"), "_delete_assistant_log"),
    ("DELETE", re.compile(r"/api/assistant/logs/([^/]+)/([^/]+)"), "_delete_assistant_log_record"),
    ("POST", re.compile(r"/api/assistant/export"), "_post_assistant_export"),
    ("GET", re.compile(r"/api/assistant/profile"), "_get_assistant_profile"),
    ("PUT", re.compile(r"/api/assistant/profile"), "_put_assistant_profile"),
    ("POST", re.compile(r"/api/assistant/profile/preview"), "_post_assistant_profile_preview"),
    ("GET", re.compile(r"/api/pricing"), "_get_pricing"),
    ("POST", re.compile(r"/api/pricing/sync"), "_post_pricing_sync"),
    ("PUT", re.compile(r"/api/pricing/custom"), "_put_pricing_custom"),
    ("GET", re.compile(r"/api/models/catalog"), "_get_models_catalog"),
    ("POST", re.compile(r"/api/models/upgrades"), "_post_models_upgrades"),
    ("POST", re.compile(r"/api/models/upgrades/dismiss"), "_post_models_upgrades_dismiss"),
    ("POST", re.compile(r"/api/config/role-models"), "_post_config_role_models"),
    ("POST", re.compile(r"/api/models/catalog/sync"), "_post_models_catalog_sync"),
    ("POST", re.compile(r"/api/doctor/role"), "_post_doctor_role"),
    ("GET", re.compile(r"/api/credentials"), "_get_credentials"),
    ("POST", re.compile(r"/api/credentials"), "_post_credentials"),
    ("POST", re.compile(r"/api/credentials/verify"), "_post_credentials_verify"),
    ("GET", re.compile(r"/api/opencode/status"), "_get_opencode_status"),
    ("PUT", re.compile(r"/api/opencode/settings"), "_put_opencode_settings"),
    ("GET", re.compile(r"/api/opencode/models"), "_get_opencode_models"),
    ("GET", re.compile(r"/api/opencode/usage"), "_get_opencode_usage"),
    ("GET", re.compile(r"/api/attention/dismissed"), "_get_attention_dismissed"),
    ("POST", re.compile(r"/api/attention/dismiss"), "_post_attention_dismiss"),
    ("GET", re.compile(r"/api/notifications/settings"), "_get_notification_settings"),
    ("PUT", re.compile(r"/api/notifications/settings"), "_put_notification_settings"),
    ("POST", re.compile(r"^/api/notifications/test$"), "_post_notifications_test"),
    ("GET", re.compile(r"/api/lineup-profiles"), "_get_lineup_profiles"),
    ("POST", re.compile(r"/api/lineup-profiles/last-used"), "_post_lineup_last_used"),
    ("POST", re.compile(r"/api/lineup-profiles"), "_post_lineup_profile"),
    ("DELETE", re.compile(r"/api/lineup-profiles/([^/]+)"), "_delete_lineup_profile"),
    ("POST", re.compile(r"/api/rfc/check"), "_post_rfc_check"),
    ("GET", re.compile(r"/api/rfc/check-hints"), "_get_rfc_check_hints"),
    ("POST", re.compile(r"/api/rfc/format"), "_post_rfc_format"),
    ("POST", re.compile(r"/api/rfc/brainstorm"), "_post_rfc_brainstorm"),
    ("GET", re.compile(r"/api/cli-registry"), "_get_cli_registry"),
    ("POST", re.compile(r"/api/cli-registry/scan"), "_post_cli_registry_scan"),
    ("GET", re.compile(r"/api/studio-settings"), "_get_studio_settings"),
    ("PUT", re.compile(r"/api/studio-settings"), "_put_studio_settings"),
    ("GET", re.compile(r"/api/studio-settings/storage"), "_get_studio_storage"),
    ("PUT", re.compile(r"/api/studio-settings/storage"), "_put_studio_storage"),
    ("POST", re.compile(r"/api/studio-settings/storage/(pick|open)"), "_post_studio_storage"),
    ("GET", re.compile(r"/api/studio-settings/regression"), "_get_regression_settings"),
    ("PUT", re.compile(r"/api/studio-settings/regression"), "_put_regression_settings"),
    ("GET", re.compile(r"/api/studio-settings/pty-quota"), "_get_pty_quota_settings"),
    ("PUT", re.compile(r"/api/studio-settings/pty-quota"), "_put_pty_quota_settings"),
    ("POST", re.compile(r"/api/studio/restart"), "_post_studio_restart"),
    ("GET", re.compile(r"/api/scene-mode"), "_get_scene_mode"),
    ("PUT", re.compile(r"/api/scene-mode"), "_put_scene_mode"),
    ("GET", re.compile(r"/api/anthropic-workspace"), "_get_anthropic_workspace"),
    ("PUT", re.compile(r"/api/anthropic-workspace"), "_put_anthropic_workspace"),
    ("POST", re.compile(r"/api/cli-registry/install"), "_post_cli_registry_install"),
    ("POST", re.compile(r"/api/cli-registry/login"), "_post_cli_registry_login"),
    ("GET", re.compile(r"/api/workspace/info"), "_get_workspace_info"),
    ("GET", re.compile(r"/api/workspace/launch-base"), "_get_workspace_launch_base"),
    ("POST", re.compile(r"/api/workspace/select"), "_post_workspace_select"),
    ("POST", re.compile(r"/api/workspace/create"), "_post_workspace_create"),
    ("POST", re.compile(r"/api/workspace/browse"), "_post_workspace_browse"),
    ("POST", re.compile(r"/api/workspace/open"), "_post_workspace_open"),
    ("POST", re.compile(r"/api/workspace/init-git"), "_post_workspace_init_git"),
    ("GET", re.compile(r"/api/workspace/worktree-presets"), "_get_workspace_worktree_presets"),
    ("PUT", re.compile(r"/api/workspace/worktree-presets"), "_put_workspace_worktree_presets"),
    ("POST", re.compile(r"/api/workspace/stash/restore"), "_post_workspace_stash_restore"),
    ("GET", re.compile(r"/api/guided/session"), "_get_guided_session"),
    ("PUT", re.compile(r"/api/guided/session"), "_put_guided_session"),
    ("POST", re.compile(r"/api/guided/session/reset(?:/(brainstorm))?"), "_post_guided_session_reset"),
    ("GET", re.compile(r"/api/guided/l0-models"), "_get_guided_l0_models"),
    ("POST", re.compile(r"/api/guided/recommend"), "_post_guided_recommend"),
    ("POST", re.compile(r"/api/guided/propose-bindings"), "_post_guided_propose_bindings"),
    ("POST", re.compile(r"/api/brainstorm/chat"), "_post_brainstorm_chat"),
    ("POST", re.compile(r"/api/brainstorm/confirm"), "_post_brainstorm_confirm"),
    ("GET", re.compile(r"/api/inbox-briefing$"), "_get_inbox_briefing"),
    ("GET", re.compile(r"/api/inbox"), "_get_inbox"),
    ("GET", re.compile(r"/api/briefing"), "_get_briefing"),
    ("POST", re.compile(r"/api/briefing/seen"), "_post_briefing_seen"),
    ("GET", re.compile(r"/api/runs"), "_get_runs"),
    ("GET", re.compile(r"/api/runs/latest"), "_get_latest_run"),
    ("GET", re.compile(r"/api/runs/stream"), "_get_run_stream"),
    ("GET", re.compile(r"/api/runs/([^/]+)/report"), "_get_run_report"),
    ("GET", re.compile(r"/api/runs/([^/]+)/case-export"), "_get_run_case_export"),
    ("GET", re.compile(r"/api/runs/([^/]+)/tasks/([^/]+)"), "_get_run_task"),
    ("GET", re.compile(r"/api/runs/([^/]+)/handoffs"), "_get_run_handoffs"),
    ("GET", re.compile(r"/api/runs/([^/]+)/relay-timeline"), "_get_run_relay_timeline"),
    ("GET", re.compile(r"/api/runs/([^/]+)/artifacts/([^/]+)"), "_get_run_artifact"),
    ("GET", re.compile(r"/api/runs/([^/]+)/gate-logs/([^/]+)"), "_get_run_gate_log"),
    ("GET", re.compile(r"/api/runs/([^/]+)/live-output"), "_get_run_live_output"),
    ("GET", re.compile(r"/api/runs/([^/]+)/approval"), "_get_run_approval"),
    ("GET", re.compile(r"/api/runs/([^/]+)/panel-trace"), "_get_run_panel_trace"),
    ("GET", re.compile(r"/api/runs/([^/]+)/evidence"), "_get_run_evidence"),
    ("GET", re.compile(r"/api/runs/([^/]+)/diff"), "_get_run_diff"),
    ("POST", re.compile(r"/api/runs/([^/]+)/node-models/preview"), "_preview_node_models"),
    ("GET", re.compile(r"/api/runs/([^/]+)/node-models"), "_get_run_node_models"),
    ("GET", re.compile(r"/api/runs/([^/]+)/rfc"), "_get_run_rfc"),
    ("GET", re.compile(r"/api/runs/([^/]+)/diagnosis"), "_get_run_diagnosis"),
    ("GET", re.compile(r"/api/runs/([^/]+)/recovery"), "_get_run_recovery"),
    ("POST", re.compile(r"/api/runs/([^/]+)/recovery"), "_post_run_recovery"),
    ("GET", re.compile(r"/api/runs/([^/]+)/handoff"), "_get_run_handoff"),
    ("POST", re.compile(r"/api/runs/([^/]+)/handoff"), "_post_run_handoff"),
    ("POST", re.compile(r"/api/runs/([^/]+)/diagnosis"), "_post_run_diagnosis"),
    ("POST", re.compile(r"/api/runs/([^/]+)/diagnosis/chat"), "_post_run_diagnosis_chat"),
    ("GET", re.compile(r"/api/runs/([^/]+)"), "_get_run"),
    ("POST", re.compile(r"/api/runs"), "_post_run_start"),
    ("POST", re.compile(r"/api/runs/start"), "_post_run_start"),
    ("POST", re.compile(r"/api/runs/review-preview"), "_preview_launch_review"),
    ("POST", re.compile(r"/api/runs/repair-preview"), "_post_run_repair_preview"),
    ("POST", re.compile(r"/api/runs/([^/]+)/control"), "_post_run_control"),
    ("POST", re.compile(r"/api/runs/([^/]+)/retry"), "_post_run_retry"),
    ("POST", re.compile(r"/api/runs/([^/]+)/resolve"), "_post_run_resolve"),
    ("PUT", re.compile(r"/api/runs/([^/]+)/node-models"), "_put_run_node_models"),
    ("POST", re.compile(r"/api/runs/([^/]+)/approval-policy"), "_post_run_approval_policy"),
    ("POST", re.compile(r"/api/runs/([^/]+)/finalize"), "_post_run_finalize"),
    ("PATCH", re.compile(r"/api/runs/([^/]+)/phase-limits"), "_patch_phase_limits"),
    ("POST", re.compile(r"/api/runs/([^/]+)/outlier"), "_post_outlier"),
    ("POST", re.compile(r"/api/runs/([^/]+)/request-changes"), "_post_run_request_changes"),
    ("POST", re.compile(r"/api/runs/([^/]+)/criterion-bindings/confirm"), "_post_run_confirm_criterion_binding"),
    ("POST", re.compile(r"/api/runs/([^/]+)/rollback"), "_post_run_rollback"),
    ("POST", re.compile(r"/api/runs/([^/]+)/translations"), "_post_run_translations"),
    ("POST", re.compile(r"/api/runs/([^/]+)/stop-and-replan"), "_post_run_stop_and_replan"),
    ("POST", re.compile(r"/api/runs/([^/]+)/archive"), "_post_run_archive"),
    ("POST", re.compile(r"/api/runs/([^/]+)/unarchive"), "_post_run_unarchive"),
]

_TOML_KEY_PART = r"""(?:[\w-]+|"(?:[^"\\]|\\.)*"|'[^']*')"""
_TOML_KEY_ASSIGNMENT = re.compile(
    rf"""(?P<assignment>[ \t]*(?P<key>{_TOML_KEY_PART}(?:[ \t]*\.[ \t]*{_TOML_KEY_PART})*)[ \t]*=[ \t]*)"""
)
_TOML_STRING_KEY_LINE = re.compile(
    _TOML_KEY_ASSIGNMENT.pattern
    + r"""(?:"{3}(?:[^\\]|\\.)*?"{3,5}|'{3}.*?'{3,5}|"(?:[^"\\]|\\.)*"|'[^']*'|[^#"']*?)"""
    r"""(?P<suffix>[ \t]*(?:#.*)?)"""
)
_TOML_LINE_TOKEN = re.compile(
    r"""(?P<multiline>"{3}|'{3})|"(?:[^"\\]|\\.)*"|'[^']*'|(?P<comment>#)|(?P<bracket>[\[\]])"""
)
_TOML_MULTILINE_END = {'"""': re.compile(r'\\.|"{3,5}'), "'''": re.compile(r"'{3,5}")}
_PROBE_TTL_SEC = 60.0
_DISMISSED_ALERTS_LOCK = threading.Lock()
_BRIEFING_CURSORS_LOCK = threading.RLock()
_SESSION_LOCKS_LOCK = threading.Lock()
_SESSION_LOCKS: dict[Path, threading.RLock] = {}
_SESSION_RESET_EPOCHS: dict[Path, int] = {}
_MAX_DISMISSED_ALERTS = 50
_MAX_BRIEFING_WORKSPACES = 50
_MAX_BRIEFING_RUNS = 50
_RUN_PLAN_MAX_BYTES = 2 * 1024 * 1024
_MAX_JSON_BODY_BYTES = 8 * 1024 * 1024
_BODY_READ_TIMEOUT_SEC = 30.0
# A refused request is not worth more than this; a larger or slower body just loses the connection.
_REFUSED_BODY_MAX_BYTES = 64 * 1024
_REFUSED_BODY_TIMEOUT_SEC = 2.0


def _dismissed_alerts_path(credentials_path: Path | None) -> Path:
    base = credentials.default_credentials_path(credentials_path)
    return base.parent / "dismissed_alerts.json"


def _briefing_cursors_path(credentials_path: Path | None) -> Path:
    base = credentials.default_credentials_path(credentials_path)
    return base.parent / "briefing_cursors.json"


def _model_catalog_cache_path(credentials_path: Path | None) -> Path:
    base = credentials.default_credentials_path(credentials_path)
    return base.parent / "model_catalog_cache.json"


def _catalog_probe_kwargs(server: Any, *, include_vendor: bool = True) -> dict[str, Any]:
    cli_probe = getattr(server, "cli_model_probe", model_catalog.probe_cli_models)
    real_cli = cli_probe is model_catalog.probe_cli_models
    fetcher = getattr(server, "pricing_fetcher", None)
    kwargs: dict[str, Any] = {
        "cli_probe": cli_probe,
        # Ask the real CLIs for their declared efforts only alongside the real model probe.
        "declared_probe": getattr(server, "cli_declared_probe", None) or (
            model_catalog.probe_cli_declared_efforts if real_cli else None
        ),
        "speed_probe": getattr(server, "cli_speed_probe", None) or (
            model_catalog.probe_cli_speed_tiers if real_cli else None
        ),
    }
    if include_vendor:
        vendor_probe = getattr(server, "vendor_model_probe", None)
        if vendor_probe is None and real_cli and fetcher is None:
            vendor_probe = lambda: model_catalog.probe_vendor_api_models(credentials_path=server.credentials_path)
        kwargs["vendor_probe"] = vendor_probe
    return kwargs


# Files that do not make a folder a project yet (for the blueprint size estimate).
_SCAFFOLD_NAMES = re.compile(r"^(?:\.git|\.baton|\.gitignore|\.gitattributes|readme(?:\..*)?|license(?:\..*)?)$", re.IGNORECASE)


def _repo_is_empty(repo: Path) -> bool:
    try:
        return not any(not _SCAFFOLD_NAMES.match(entry.name) for entry in repo.iterdir())
    except OSError:
        return False


def _with_l0_choice(recommendation: dict[str, Any], selected: object, readiness: ReadinessSnapshot) -> dict[str, Any]:
    """A small project's lean team keeps the L0 model the user picked in the L0 switcher (if it is ready)."""
    lineup = recommendation.get("lineup")
    l0 = "brainstorm_and_final_gate"
    if recommendation.get("reason_code") != "small_eco" or not isinstance(selected, str) or not isinstance(lineup, dict):
        return recommendation
    if l0 not in lineup.get("roles", {}) or l0 in readiness.chosen_roles:
        return recommendation
    ready = {p.provider_id for p in readiness.providers if p.provider_ready and p.credential_ready}
    normalized = model_catalog.normalize_spec_string(selected, readiness.catalog or ())
    if normalized["provider"] not in ready or normalized["reason"] == "unverifiable":
        return recommendation
    lineup = {**lineup, "roles": {**lineup["roles"], l0: normalized["provider"]},
              "model_overrides": {**lineup["model_overrides"], l0: normalized["spec"]}}
    return {**recommendation, "lineup": lineup}


def _setup_lineup(session: dict[str, Any]) -> dict[str, Any] | None:
    """The team setup handed over: today's recommendation, or the one remembered from the last run."""
    setup = _json_object(session["workflow"].get("guided_selected_lineup"))
    if not isinstance(setup.get("roles"), dict) or not setup["roles"]:
        return None
    overrides = setup.get("model_overrides")
    return {"roles": setup["roles"], "model_overrides": overrides if isinstance(overrides, dict) else {},
            **({"customized": True, "remembered": True} if setup.get("customized") is True else {})}


def _recommendation_base_lineup(session: dict[str, Any]) -> dict[str, Any] | None:
    """Prefer a team edited for this run. Any other starts again from setup, without the settings laid over it."""
    saved = session["workflow"]["lineup"]
    edited = saved.get("customized") is True and not saved.get("remembered")
    return (None if edited else _setup_lineup(session)) or (saved if saved["roles"] else None)


def _standing_lineup(session: dict[str, Any], readiness: ReadinessSnapshot) -> dict[str, Any] | None:
    """The recommended team this blueprint has already, unless role settings, the budget or its own tools ask for another."""
    saved = session["workflow"]["lineup"]
    laid = _json_object(session["workflow"].get("guided_settings_roles"))
    chosen, specs = readiness.chosen_roles, saved["model_overrides"]
    if (session["active_stage"] in ("build", "signoff")  # that team belongs to a run
            or any(specs.get(role) != spec for role, spec in chosen.items())
            or any(specs.get(role) in _json_object(own) for role, own in laid.items() if role not in chosen)
            or saved.get("remembered") or saved.get("budget") != readiness.budget_profile or not _lineup_valid(saved, readiness)):
        return None
    return saved


_LINEUP_PROFILES_LOCK = threading.Lock()
_MAX_LINEUP_PROFILES = 50


def _lineup_profiles_path(credentials_path: Path | None) -> Path:
    base = credentials.default_credentials_path(credentials_path)
    return base.parent / "lineup_profiles.json"


def _sanitize_str_map(raw: object) -> dict[str, str]:
    if not isinstance(raw, Mapping):
        return {}
    return {
        key.strip(): val.strip()
        for key, val in raw.items()
        if isinstance(key, str) and key.strip() and isinstance(val, str) and val.strip()
    }


def _sanitize_panelists(raw: object) -> list[dict[str, str]]:
    if not isinstance(raw, list):
        return []
    result: list[dict[str, str]] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, Mapping):
            continue
        member_id = str(item.get("id", "")).strip()
        perspective = str(item.get("perspective", "")).strip()
        provider = str(item.get("provider", "")).strip()
        model = str(item.get("model", "")).strip()
        if not member_id or member_id in seen or not perspective or not provider or not model:
            continue
        seen.add(member_id)
        result.append({
            "id": member_id,
            "perspective": perspective,
            "provider": provider,
            "model": model,
        })
    return result


def _normalize_panelists(
    panelists: Sequence[Mapping[str, str]], catalog: Sequence[Any],
) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    normalized = []
    corrections = []
    for item in panelists:
        norm = model_catalog.normalize_spec_string(item["model"], catalog, item["provider"])
        normalized.append({**item, "provider": norm["provider"], "model": norm["spec"]})
        before = f"{item['provider']}:{item['model']}"
        after = f"{norm['provider']}:{norm['spec']}"
        if before != after and norm["reason"] != "ok":
            corrections.append({"role": item["id"], "before": before, "after": after, "reason": norm["reason"]})
    return normalized, corrections


def _lineup_store(
    profiles: list[dict[str, Any]], last: dict[str, Any] | None, *, require_profile: bool = False,
) -> dict[str, Any]:
    """Keep the last team's actual selections even when its saved profile disappears."""
    if last and (pid := last.get("profile_id")):
        profile = next((p for p in profiles if p["id"] == pid), None)
        if not profile and require_profile:
            raise _LineageError("LINEUP_PROFILE_STALE", "The selected lineup profile no longer exists")
        last = {**last, "profile_id": pid if profile else None, "profile_name": profile and profile["name"]}
    return {"profiles": profiles, "last_used": last}


def _read_lineup_store(path: Path) -> dict[str, Any]:
    empty: dict[str, Any] = {"profiles": [], "last_used": None}
    invalid = _SessionIOError("Saved lineup profiles are malformed", code="LINEUP_STORE_INVALID")
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return empty
    except (ValueError, RecursionError) as exc:
        raise invalid from exc
    except OSError as exc:
        raise _SessionIOError("Saved lineup profiles could not be read", code="LINEUP_STORE_IO_ERROR") from exc
    if not isinstance(raw, dict) or not isinstance(raw.get("profiles", []), list):
        raise invalid
    def read_team(item: Any) -> dict[str, Any]:
        if not isinstance(item, dict) or not (roles := _sanitize_str_map(item.get("roles"))):
            raise invalid
        updated_at = item.get("updated_at")
        team: dict[str, Any] = {
            "roles": roles,
            "model_overrides": _sanitize_str_map(item.get("model_overrides")),
            "updated_at": float(updated_at) if isinstance(updated_at, (int, float)) and math.isfinite(updated_at) else 0.0,
        }
        if panelists := _sanitize_panelists(item.get("panelists")):
            team["panelists"] = panelists
        return team

    profiles: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for item in raw.get("profiles", []):
        team = read_team(item)
        pid, name = item.get("id"), item.get("name")
        if not isinstance(pid, str) or not pid.strip() or pid.strip() in seen_ids:
            raise invalid
        if not isinstance(name, str) or not name.strip():
            raise invalid
        seen_ids.add(pid.strip())
        profiles.append({"id": pid.strip(), "name": name.strip(), **team})
    last = raw.get("last_used")
    last_used = None
    if last is not None:
        last_used = read_team(last)
        for key in ("profile_id", "profile_name"):
            value = last.get(key)
            last_used[key] = value.strip() if isinstance(value, str) and value.strip() else None
        if isinstance(last.get("panel_auto_team"), bool):
            last_used["panel_auto_team"] = last["panel_auto_team"]
    return _lineup_store(profiles, last_used)


@contextmanager
def _locked_lineup_store(path: Path, *, write: bool = True) -> Iterator[dict[str, Any]]:
    """Serialize read/modify/replace across Studio instances, keeping GET free of file writes."""
    with _LINEUP_PROFILES_LOCK, ExitStack() as stack:
        if write:
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            # The JSON file itself is replaced, so the lock needs a stable path.
            lock = stack.enter_context(path.with_name(f".{path.name}.lock").open("a+b"))
            if os.name == "nt":
                import msvcrt

                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
            else:
                import fcntl

                fcntl.flock(lock, fcntl.LOCK_EX)
        yield _read_lineup_store(path)


def _normalize_store_entry(entry: dict[str, Any], catalog: Sequence[Any]) -> tuple[dict[str, Any], tuple[dict[str, str], ...]]:
    fixed, changes = normalize_lineup(
        {"roles": dict(entry["roles"]), "model_overrides": dict(entry["model_overrides"])}, catalog,
    )
    normalized = {**entry, "model_overrides": fixed["model_overrides"]}
    if panelists := entry.get("panelists"):
        normalized["panelists"], panelist_changes = _normalize_panelists(panelists, catalog)
        changes += tuple(panelist_changes)
    return normalized, changes


def _correct_lineup_store(path: Path, catalog: Sequence[Any], *, persist: bool = True) -> dict[str, Any]:
    """Read the saved teams, put every effort its tool does not offer back in range, and optionally save the fix.

    The result carries ``corrections`` ({where, role, before, after, reason}) so the page can say once
    what changed; an unchanged store is not rewritten.
    """
    with _locked_lineup_store(path, write=persist) as store:
        corrections: list[dict[str, str]] = []
        profiles = []
        for profile in store["profiles"]:
            fixed, changes = _normalize_store_entry(profile, catalog)
            profiles.append(fixed)
            corrections.extend({"where": profile["name"], **change} for change in changes)
        last_used = store["last_used"]
        if isinstance(last_used, dict):
            last_used, changes = _normalize_store_entry(last_used, catalog)
            corrections.extend({"where": "last_used", **change} for change in changes)
        next_store = {"profiles": profiles, "last_used": last_used}
        if corrections and persist:
            _write_lineup_store(path, next_store)
    return {**next_store, "corrections": corrections}


def _replace_file_with_retry(src: Path, dst: Path, timeout: float = 0.25) -> None:
    deadline = monotonic() + timeout
    while True:
        try:
            Path(src).replace(dst)
            return
        except PermissionError as exc:
            if getattr(exc, "winerror", None) not in (5, 32) or monotonic() >= deadline:
                raise
            time.sleep(0.01)


def _write_lineup_store(path: Path, data: Mapping[str, Any]) -> None:
    temp_file = tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False)
    temp_path = Path(temp_file.name)
    try:
        with temp_file:
            json.dump(dict(data), temp_file, ensure_ascii=False, indent=2)
            temp_file.write("\n")
            temp_file.flush()
            os.fsync(temp_file.fileno())
        _replace_file_with_retry(temp_path, path)
    finally:
        with suppress(OSError):
            temp_path.unlink(missing_ok=True)


def _expected_lineup_time(payload: Mapping[str, Any]) -> float | None:
    if "updated_at" in payload and type(payload["updated_at"]) not in (int, float):
        raise _BadRequest("updated_at must be a timestamp")
    return payload.get("updated_at")


def _check_lineup_version(entry: dict[str, Any] | None, expected: float | None) -> None:
    if expected is not None and (entry is None or entry.get("updated_at") != expected):
        raise _LineageError("LINEUP_PROFILE_STALE", "The selected lineup has changed")


def _next_lineup_time(entry: dict[str, Any] | None) -> float:
    # Two saves in one clock tick must still have distinct versions.
    now = time.time()
    return max(now, math.nextafter(entry["updated_at"], math.inf)) if entry else now


def _save_lineup_profile(
    path: Path,
    name: str,
    roles: dict[str, str],
    model_overrides: dict[str, str],
    profile_id: str | None = None,
    panelists: list[dict[str, str]] | None = None, *, create_only: bool = False,
    expected_updated_at: float | None = None,
) -> dict[str, Any]:
    clean_name = name.strip()
    if not clean_name:
        raise _BadRequest("Profile name must be a non-empty string")
    if not roles:
        raise _BadRequest("roles must be a non-empty mapping")
    clean_panelists = _sanitize_panelists(panelists) if panelists is not None else None
    with _locked_lineup_store(path) as store:
        profiles: list[dict[str, Any]] = store["profiles"]
        named = next((p for p in profiles if p["name"].casefold() == clean_name.casefold()), None)
        existing = named
        if create_only and named is not None:
            raise _LineageError("LINEUP_NAME_TAKEN", "Another lineup profile already uses this name")
        if profile_id:
            if create_only:
                raise _BadRequest("A new lineup cannot specify an existing profile id")
            existing = next((p for p in profiles if p["id"] == profile_id), None)
            if existing is None:
                raise _LineageError("LINEUP_PROFILE_STALE", "The selected lineup profile no longer exists")
            if named is not None and named["id"] != profile_id:
                raise _LineageError("LINEUP_NAME_TAKEN", "Another lineup profile already uses this name")
        _check_lineup_version(existing, expected_updated_at)
        entry: dict[str, Any] = {
            "id": existing["id"] if existing is not None else f"profile-{uuid.uuid4().hex[:8]}",
            "name": clean_name,
            "roles": dict(roles),
            "model_overrides": dict(model_overrides),
            "updated_at": _next_lineup_time(existing),
        }
        if clean_panelists is None and existing is not None:
            clean_panelists = existing.get("panelists")
        if clean_panelists:
            entry["panelists"] = clean_panelists
        updated_profiles = [entry, *(p for p in profiles if p["id"] != entry["id"])][:_MAX_LINEUP_PROFILES]
        next_store = _lineup_store(updated_profiles, store["last_used"])
        _write_lineup_store(path, next_store)
    return {"profile": entry, **next_store}


def _delete_lineup_profile(path: Path, profile_id: str, expected_updated_at: float | None = None) -> dict[str, Any] | None:
    with _locked_lineup_store(path) as store:
        profiles = store["profiles"]
        target = next((p for p in profiles if p["id"] == profile_id), None)
        _check_lineup_version(target, expected_updated_at)
        if target is None:
            return None
        profiles.remove(target)
        next_store = _lineup_store(profiles, store["last_used"])
        _write_lineup_store(path, next_store)
    return next_store


def _save_last_used_lineup(
    path: Path,
    roles: dict[str, str],
    model_overrides: dict[str, str],
    profile_id: str | None = None,
    profile_name: str | None = None,
    panelists: list[dict[str, str]] | None = None,
    panel_auto_team: bool | None = None,
    *, expected_updated_at: float | None = None,
) -> dict[str, Any]:
    if not roles:
        raise _BadRequest("roles must be a non-empty mapping")
    clean_panelists = _sanitize_panelists(panelists) if panelists is not None else None
    with _locked_lineup_store(path) as store:
        prev_last = store["last_used"] or {}
        _check_lineup_version(prev_last, expected_updated_at)
        last_used: dict[str, Any] = {
            "roles": dict(roles),
            "model_overrides": dict(model_overrides),
            "profile_id": profile_id.strip() if isinstance(profile_id, str) and profile_id.strip() else None,
            "profile_name": profile_name.strip() if isinstance(profile_name, str) and profile_name.strip() else None,
            "updated_at": _next_lineup_time(prev_last),
        }
        kept_panelists = clean_panelists if clean_panelists is not None else _sanitize_panelists(prev_last.get("panelists"))
        if kept_panelists:
            last_used["panelists"] = kept_panelists
        if isinstance(panel_auto_team, bool):
            last_used["panel_auto_team"] = panel_auto_team
        elif isinstance(prev_last.get("panel_auto_team"), bool):
            last_used["panel_auto_team"] = prev_last["panel_auto_team"]
        next_store = _lineup_store(store["profiles"], last_used, require_profile=True)
        _write_lineup_store(path, next_store)
    return next_store


def _read_dismissed_alerts(path: Path) -> list[str]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, OSError, ValueError, RecursionError):
        return []
    if not isinstance(raw, list):
        return []
    return [item for item in raw if isinstance(item, str) and item]


def _record_dismissed_alert(path: Path, fingerprint: str, limit: int = _MAX_DISMISSED_ALERTS) -> list[str]:
    with _DISMISSED_ALERTS_LOCK:
        items = [item for item in _read_dismissed_alerts(path) if item != fingerprint]
        items.append(fingerprint)
        items = items[-limit:]
        path.parent.mkdir(parents=True, exist_ok=True)
        temp_file = tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False)
        temp_path = Path(temp_file.name)
        try:
            with temp_file:
                json.dump(items, temp_file, indent=2)
                temp_file.write("\n")
                temp_file.flush()
                os.fsync(temp_file.fileno())
            _replace_file_with_retry(temp_path, path)
        finally:
            with suppress(OSError):
                temp_path.unlink(missing_ok=True)
        return items


def _read_briefing_cursors(path: Path) -> dict[str, dict[str, Any]]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, OSError, ValueError, RecursionError):
        return {}
    if not isinstance(raw, dict):
        return {}

    def valid_at(value: object) -> bool:
        if not isinstance(value, (int, float)) or isinstance(value, bool):
            return False
        try:
            return math.isfinite(value) and value > 0
        except (OverflowError, TypeError):
            return False

    cursors: dict[str, dict[str, Any]] = {}
    for workspace, entry in raw.items():
        if not isinstance(workspace, str) or not workspace or not isinstance(entry, dict):
            continue
        event_id = entry.get("event_id")
        at = entry.get("at")
        if type(event_id) is not int or event_id < 0 or not valid_at(at):
            continue

        raw_runs = entry.get("runs", {})
        if not isinstance(raw_runs, dict):
            raw_runs = {}
        runs: dict[str, dict[str, Any]] = {}
        for run_id, run_entry in raw_runs.items():
            if not isinstance(run_id, str) or not run_id or not isinstance(run_entry, dict):
                continue
            run_event_id = run_entry.get("event_id")
            run_at = run_entry.get("at")
            if type(run_event_id) is not int or run_event_id < 0 or not valid_at(run_at):
                continue
            runs[run_id] = {"event_id": run_event_id, "at": float(run_at)}
        cursors[workspace] = {"event_id": event_id, "at": float(at), "runs": runs}
    return cursors


def _record_briefing_seen(
    path: Path,
    workspace: str,
    newest_event_id: int,
    now: float,
    *,
    run_id: str | None = None,
) -> dict[str, Any] | None:
    with _BRIEFING_CURSORS_LOCK:
        cursors = _read_briefing_cursors(path)
        if run_id is None:
            prev = cursors.get(workspace)
            next_event_id = max(prev["event_id"], newest_event_id) if prev else newest_event_id
            next_at = max(prev["at"], now) if prev else now
            ahead_runs = (
                {rid: r for rid, r in prev["runs"].items() if r["event_id"] > next_event_id}
                if prev
                else {}
            )
            entry = {"event_id": next_event_id, "at": float(next_at), "runs": ahead_runs}
        else:
            prev = cursors.get(workspace)
            if prev is None:
                return None
            runs = dict(prev["runs"])
            prev_run = runs.get(run_id)
            run_event_id = max(
                prev_run["event_id"] if prev_run else 0,
                prev["event_id"],
                newest_event_id,
            )
            run_at = max(prev_run["at"] if prev_run else 0.0, now)
            runs[run_id] = {"event_id": run_event_id, "at": float(run_at)}

            pruned_runs = {run_id: runs[run_id]}
            remaining_runs = [
                (candidate_id, candidate)
                for candidate_id, candidate in runs.items()
                if candidate_id != run_id and candidate["event_id"] > prev["event_id"]
            ]
            remaining_runs.sort(
                key=lambda item: item[1]["at"],
                reverse=True,
            )
            for candidate_id, candidate in remaining_runs[: _MAX_BRIEFING_RUNS - 1]:
                pruned_runs[candidate_id] = candidate
            entry = {"event_id": prev["event_id"], "at": prev["at"], "runs": pruned_runs}

        cursors[workspace] = entry
        bounded_cursors = {workspace: entry}
        other_workspaces = sorted(
            ((key, value) for key, value in cursors.items() if key != workspace),
            key=lambda item: item[1]["at"],
            reverse=True,
        )
        for key, value in other_workspaces[: _MAX_BRIEFING_WORKSPACES - 1]:
            bounded_cursors[key] = value

        path.parent.mkdir(parents=True, exist_ok=True)
        temp_file = tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False)
        temp_path = Path(temp_file.name)
        try:
            with temp_file:
                json.dump(bounded_cursors, temp_file, indent=2)
                temp_file.write("\n")
                temp_file.flush()
                os.fsync(temp_file.fileno())
            _replace_file_with_retry(temp_path, path)
        finally:
            with suppress(OSError):
                temp_path.unlink(missing_ok=True)
        return entry


_STATIC_MIME_TYPES = {
    ".html": "text/html",
    ".js": "text/javascript",
    ".css": "text/css",
    ".svg": "image/svg+xml",
    ".json": "application/json",
    ".png": "image/png",
    ".ico": "image/x-icon",
    ".map": "application/json",
    ".woff2": "font/woff2",
}
_COMPRESSED_SUFFIXES = frozenset((".html", ".js", ".css", ".svg", ".json"))
_COMPRESS_MIN_BYTES = 1024
_BUILD_NOTICE = b"""<!doctype html>
<html lang="en">
<meta charset="utf-8">
<title>VibeBaton Canvas</title>
<h1>Build the VibeBaton Canvas</h1>
<p>Run <code>cd web &amp;&amp; npm.cmd run build</code> from the project root,
then reload this page.</p>
</html>
"""


@lru_cache(maxsize=128)
def _gzip_static(body: bytes) -> bytes:
    return gzip.compress(body, 6)


def _accepts_gzip(header: str | None) -> bool:
    for part in (header or "").lower().split(","):
        name, _, weight = part.partition(";")
        if name.strip() == "gzip":
            return re.fullmatch(r"q=0(\.0*)?", weight.replace(" ", "")) is None
    return False


class _BadRequest(ValueError):
    """A request error serialized by the dispatcher as a JSON 400."""


def _expected_workspace(payload: Mapping[str, Any]) -> tuple[str, int] | None:
    """Parse the optional path and generation used to bind a request to a workspace."""
    if "expected_workspace" not in payload:
        return None
    expected = payload["expected_workspace"]
    if isinstance(expected, dict):
        path, generation = expected.get("path"), expected.get("generation")
        if isinstance(path, str) and path and type(generation) is int and generation >= 1:
            return path, generation
    raise _BadRequest("expected_workspace must contain a path and a positive integer generation")


# These handlers check the expected workspace inside their own lock.
_SELF_GUARDED_WORKSPACE_HANDLERS = frozenset({
    "_post_run_control", "_post_run_approval_policy", "_post_run_translations", "_post_run_start",
    "_preview_launch_review", "_post_run_repair_preview", "_get_run_recovery", "_post_run_recovery",
    "_post_run_diagnosis", "_post_run_diagnosis_chat", "_post_workspace_open", "_get_run_case_export",
    "_get_briefing",
})
# A request that carries any of these came through a proxy or tunnel, even one on this machine.
_RELAY_HEADERS = ("X-Forwarded-For", "X-Forwarded-Host", "Forwarded", "X-Real-IP")
_LOCAL_DESKTOP_ONLY_HANDLERS = frozenset({
    "_put_notification_settings",
    "_post_run_recovery",
    "_get_remote_auth_config",
    "_put_remote_auth_config",
    "_post_remote_auth_pair",
    "_post_remote_auth_revoke",
    "_post_credentials",
    "_put_opencode_settings",
    "_post_cli_registry_install",
    "_post_cli_registry_login",
    "_post_workspace_browse",
    "_post_workspace_select",
    "_post_workspace_create",
    "_post_workspace_open",
    "_post_workspace_init_git",
    "_post_workspace_stash_restore",
    # The assistant configuration stores the API key and names the endpoint the server will call.
    "_put_assistant_config",
    "_post_assistant_probe",
    "_post_assistant_profile_preview",
    "_post_studio_restart",
    "_get_studio_storage",
    "_put_studio_storage",
    "_post_studio_storage",
    "_get_regression_settings",
    "_put_regression_settings",
    "_get_pty_quota_settings",
    "_put_pty_quota_settings",
    "_put_anthropic_workspace",
    "_put_studio_settings",
})


def _expected_workspace_query(query: str) -> tuple[str, int] | None:
    values = parse_qs(query, keep_blank_values=True).get("expected_workspace")
    if values is None:
        return None
    if len(values) != 1:
        raise _BadRequest("Provide exactly one expected_workspace")
    try:
        value = _load_json(values[0])
    except (ValueError, RecursionError) as exc:
        raise _BadRequest("Invalid expected_workspace JSON") from exc
    return _expected_workspace({"expected_workspace": value})


class _BodyReadError(Exception):
    def __init__(self, status: int, message: str, *, code: str | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.code = code


class _SessionIOError(Exception):
    """The run or request could not persist its Guided session."""

    def __init__(self, message: str, *, code: str = "SESSION_IO_ERROR", **details: Any) -> None:
        super().__init__(message)
        self.code = code
        self.details = details


def _session_lock(repo: Path) -> threading.RLock:
    # Multiple in-process servers can point at the same workspace.
    path = repo.resolve()  # Can be slow, so other workspaces must not wait for it.
    with _SESSION_LOCKS_LOCK:
        return _SESSION_LOCKS.setdefault(path, threading.RLock())


def _load_guided_session(repo: Path) -> dict[str, Any]:
    try:
        return guided_session.load_session(repo, strict_size=True)
    except ValueError as exc:
        raise _BadRequest(str(exc)) from exc
    except OSError as exc:
        raise _SessionIOError(f"Guided session could not be read: {exc}") from exc


def _save_guided_session(repo: Path, session: dict[str, Any], *, derived: bool = False) -> int:
    """Save under the session lock. A ``derived`` record is no edit, so it keeps the revision that windows compare."""
    try:
        (guided_session.save_session if derived else guided_session.commit_session)(repo, session)
    except ValueError as exc:
        raise _BadRequest(str(exc)) from exc
    except OSError as exc:
        raise _SessionIOError(f"Guided session could not be saved: {exc}") from exc
    return session["revision"]


def _set_session_stage_in(repo: Path, run_id: str, stage: str, *, recovered_rfc: str = "",
                          never_started: Callable[[dict[str, Any]], bool] = lambda draft: False) -> None:
    with _session_lock(repo):
        session = _load_guided_session(repo)
        if session["active_run_id"] != run_id:
            return
        draft = session["brainstorm"]
        held = draft["latest_rfc_draft"].strip()
        # A repeated call must not undo what was written at the blueprint stage since.
        if stage == "blueprint" and recovered_rfc and (session["active_stage"] != stage or not held):
            revision = _json_object(draft.get("guided_revision"))
            if session.pop("displaced_draft", False) or never_started(draft):
                session["kept_draft"] = draft
                draft = session["brainstorm"] = {**guided_session.default_session()["brainstorm"],
                                                 "selected_l0_model": draft["selected_l0_model"]}
                held = ""
            if recovered_rfc.strip() != held:
                draft["latest_rfc_draft"] = recovered_rfc
            words = ""
            if revision.get("run_id") == run_id:  # the page saved the older draft with the request
                words = str(revision.get("requested_changes") or "")
                draft["guided_revision"] = json.dumps(
                    {**revision, "prior_rfc": draft["latest_rfc_draft"], "in_editor": True}, ensure_ascii=False)
                draft["guided_input"] = f"{words}\n\n{revision.get('line_annotations') or ''}".strip()
            if words or draft.get("guided_pasted_rfc"):
                # The editor may hold an older text than the chat, and no model writes the request into it.
                draft["guided_pasted_rfc"] = with_request(draft["latest_rfc_draft"], words)
        session["active_stage"] = stage
        session["open_human_gate"] = None
        session["open_drawer"] = None
        _save_guided_session(repo, session)


def _check_brainstorm_unchanged(repo: Path, epoch: int, current: Mapping[str, Any] = {},
                                previous: Mapping[str, Any] = {}, *, teams: Sequence[object] = ()) -> None:
    """Refuse a late result after a reset or when the given drafts or teams differ. The caller holds the session lock."""
    if _SESSION_RESET_EPOCHS.get(repo.resolve(), 0) != epoch or any(current.get(field) != previous.get(field) for field in (
        "messages", "checklist", "latest_rfc_draft", "has_online_draft",
    )) or any(team != teams[0] for team in teams):
        raise _LineageError("BRAINSTORM_SESSION_CHANGED",
                            "The brainstorm session changed during this turn; reload it before retrying")


def _merge_session_update(current: dict[str, Any], update: dict[str, Any],
                          *, path: tuple[str, ...] = ()) -> dict[str, Any]:
    """Merge object fields; arrays replace and lineup map entries can be removed."""
    result = deepcopy(current)
    for key, value in update.items():
        if path == ("workflow", "lineup") and key in ("roles", "model_overrides") and isinstance(value, dict):
            mapping = deepcopy(result[key]) if value else {}
            for name, choice in value.items():
                if choice is None:
                    mapping.pop(name, None)
                else:
                    mapping[name] = choice
            result[key] = mapping
        elif isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = _merge_session_update(result[key], value, path=(*path, key))
        else:
            result[key] = deepcopy(value)
    return result


class _UnsupportedMediaType(_BadRequest):
    """A request body that is not declared as JSON; serialized as a JSON 415."""


_LOOPBACK_HOSTNAMES = frozenset({"localhost", "127.0.0.1", "::1"})


def _is_socket_closed(conn: socket.socket) -> bool:
    try:
        readable, _, _ = select.select([conn], [], [], 0)
        if not readable:
            return False
        return conn.recv(1, socket.MSG_PEEK) == b""
    except OSError:
        return True


def _is_loopback_hostname(hostname: str | None) -> bool:
    return hostname is not None and hostname.lower().rstrip(".") in _LOOPBACK_HOSTNAMES


def _redact_login_codes(text: str) -> str:
    """Hide the values of the desktop and pair query parameters, however their names are spelled."""

    def redact(match: re.Match[str]) -> str:
        name = match.group(1)
        return f"{name}=REDACTED" if unquote(name).strip().lower() in ("desktop", "pair") else match.group(0)

    return re.sub(r"(?<=[?&;])([^=&;\s]*)=([^&;\s]*)", redact, text)


def _allowed_origin(origin: str | None, request_host: str | None = None) -> bool:
    """Only pages from this server (same origin as the request's Host) or VIBEBATON_DEV_ORIGINS may call the API."""
    if not origin:
        return False
    try:
        parts = urlsplit(origin)
        if parts.scheme not in {"http", "https"} or parts.hostname is None:
            return False
    except ValueError:
        return False
    if request_host and parts.netloc.lower() == request_host.strip().lower():
        return True
    dev_origins = {entry.strip().rstrip("/").lower() for entry in os.environ.get("VIBEBATON_DEV_ORIGINS", "").split(",")}
    dev_origins.discard("")
    return origin.strip().rstrip("/").lower() in dev_origins


class _ProviderProbe(Protocol):
    def __call__(
        self,
        config: BatonConfig,
        /,
        *,
        provider: str | None = None,
        role: str | None = None,
        model: str | None = None,
        credentials_path: Path | None = None,
    ) -> credentials.ProbeResult: ...


_ProviderProbeKey = tuple[Path, str, tuple[str, ...] | None]


class _ProviderProbeCache:
    """Share provider probes and refresh an expired result off the request thread."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._entries: dict[_ProviderProbeKey, tuple[float, credentials.ProbeResult]] = {}
        self._refreshing: dict[_ProviderProbeKey, Future[credentials.ProbeResult]] = {}

    def _refresh(
        self,
        key: _ProviderProbeKey,
        config: BatonConfig,
        probe: _ProviderProbe,
        pending: Future[credentials.ProbeResult],
    ) -> None:
        credentials_path, provider, _ = key
        try:
            result = probe(config, provider=provider, credentials_path=credentials_path)
        except Exception as exc:
            with self._lock:
                if self._refreshing.get(key) is pending:
                    del self._refreshing[key]
            pending.set_exception(exc)
            return

        with self._lock:
            # An invalidation can detach this probe while it is still running with old credentials.
            if self._refreshing.get(key) is pending:
                self._entries[key] = (monotonic() + _PROBE_TTL_SEC, result)
                del self._refreshing[key]
        pending.set_result(result)

    def check(
        self,
        config: BatonConfig,
        providers: Iterable[str],
        credentials_path: Path,
        probe: _ProviderProbe, *, wait_for_cold: bool = True,
    ) -> dict[str, credentials.ProbeResult]:
        checks: dict[str, credentials.ProbeResult] = {}
        cold: dict[str, Future[credentials.ProbeResult]] = {}
        start: list[tuple[_ProviderProbeKey, Future[credentials.ProbeResult]]] = []
        with self._lock:
            now = monotonic()
            for provider in providers:
                provider_config = config.providers.get(provider)
                command = tuple(provider_config.command) if provider_config is not None else None
                key = (credentials_path, provider, command)
                entry = self._entries.get(key)
                if entry is not None:
                    checks[provider] = entry[1]
                    if entry[0] > now:
                        continue
                pending = self._refreshing.get(key)
                if pending is None:
                    pending = Future()
                    self._refreshing[key] = pending
                    start.append((key, pending))
                if entry is None and wait_for_cold:
                    cold[provider] = pending

        for key, pending in start:
            threading.Thread(target=self._refresh, args=(key, config, probe, pending),
                             name="vibebaton-provider-probe", daemon=True).start()
        checks.update((provider, pending.result()) for provider, pending in cold.items())
        return checks

    def invalidate(self, credentials_path: Path) -> None:
        with self._lock:
            self._entries = {key: entry for key, entry in self._entries.items() if key[0] != credentials_path}
            self._refreshing = {key: pending for key, pending in self._refreshing.items() if key[0] != credentials_path}


_PROCESS_PROVIDER_PROBES = _ProviderProbeCache()


class _OpenDecision(TypedDict):
    decision_id: str
    decision_kind: DecisionKind
    milestone_id: str | None
    task_id: str | None
    candidate_sha: str | None
    reason: NotRequired[str]
    provider: NotRequired[str]
    login_cmd: NotRequired[str | None]
    api_key_env: NotRequired[str | None]
    command: NotRequired[str]
    environment_error: NotRequired[str]
    purpose: NotRequired[str]
    cycle: NotRequired[int]
    candidate_id: NotRequired[str]
    repair_paths: NotRequired[dict[str, Any]]
    repair_paths_digest: NotRequired[str]
    prompt: NotRequired[str]


class _RunApprovalState(TypedDict):
    approval_policy: dict[str, object] | None
    open_decisions: list[_OpenDecision]


class _RunSnapshot(_RunApprovalState):
    run: dict[str, Any] | None
    milestones: list[dict[str, Any]]
    tasks: list[dict[str, Any]]
    events: list[dict[str, Any]]
    quotas: list[dict[str, Any]]
    telemetry: dict[str, Any] | None
    human_interventions: NotRequired[dict[str, Any]]
    unattended: NotRequired[dict[str, Any]]
    decision_blocking: NotRequired[dict[str, dict[str, int]]]


def _parse_finite_float(token: str) -> float:
    value = float(token)
    if not math.isfinite(value):
        raise ValueError("JSON numbers must be finite")
    return value


def _load_json(
    data: str | bytes | bytearray,
    *,
    parse_float: Callable[[str], float | Decimal] = _parse_finite_float,
) -> Any:
    return json.loads(data, parse_constant=_parse_finite_float, parse_float=parse_float)


def _text_field(payload: Mapping[str, Any], key: str, *, default: str | None = None) -> str:
    value = payload.get(key, default)
    if not isinstance(value, str) or (default is None and not value.strip()):
        expected = "a non-empty string" if default is None else "a string"
        raise _BadRequest(f"{key} must be {expected}")
    return value


def _criterion_binding_fields(row: object, label: str) -> tuple[int, str, list[str]]:
    if not isinstance(row, dict):
        raise _BadRequest(f"{label} must be an object")
    index, text, commands = row.get("criterion_index"), row.get("criterion_text"), row.get("gate_commands")
    if type(index) is not int or index < 1:
        raise _BadRequest(f"{label}.criterion_index must be a positive integer")
    if not isinstance(text, str) or not text.strip() or len(text) > 4000:
        raise _BadRequest(f"{label}.criterion_text must be a non-empty string of at most 4000 characters")
    if (not isinstance(commands, list) or not commands
            or any(not isinstance(command, str) or not command.strip() for command in commands)):
        raise _BadRequest(f"{label}.gate_commands must be a non-empty list of non-empty strings")
    try:
        text.encode("utf-8")
        for command in commands:
            command.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise _BadRequest(f"{label} must contain valid UTF-8 text") from exc
    return index, text, commands


_OMITTED_CRITERION_BINDINGS = object()


def _request_flag(payload: dict[str, Any], key: str) -> bool:
    value = payload.get(key, False)
    if not isinstance(value, bool):
        raise _BadRequest(f"{key} must be a boolean")
    return value


def _blocked_subscription_providers(lineup: dict[str, Any], config: BatonConfig,
                                    panel: dict[str, Any] | None = None) -> list[str]:
    providers: list[str] = []
    for role, provider in lineup.get("roles", {}).items():
        providers.append(provider)
        role_config = config.roles.get(role)
        if role_config is not None:
            providers.extend(target.provider for target in role_config.fallback)
    if panel is not None:
        providers.extend(member["provider"] for member in panel["members"])
        providers.append(panel["synthesizer_provider"])
    return sorted({
        provider for provider in providers
        if isinstance(provider, str) and not dispatch_policy.is_confirmed_subscription_provider(
            provider, vars(config.providers[provider]) if provider in config.providers else None,
        )
    })


def _launch_scenes(payload: dict[str, Any], lineup: dict[str, Any] | None) -> scene_mode.SceneTable | None:
    if "scenes" not in payload:
        return None
    if lineup is None:
        raise _BadRequest("scenes requires a lineup")
    try:
        return scene_mode.validate_scene_table(payload["scenes"])
    except ValueError as exc:
        raise _BadRequest(str(exc)) from exc


def _launch_criterion_bindings(rows: object, rfc_text: str) -> list[dict[str, Any]]:
    if not isinstance(rows, list) or len(rows) > 200:
        raise _BadRequest("criterion_bindings must be a list of at most 200 bindings")
    allowed = set(extract_verification_commands(rfc_text))
    bindings = []
    seen: set[tuple[int, str]] = set()
    for offset, row in enumerate(rows):
        label = f"criterion_bindings[{offset}]"
        index, text, commands = _criterion_binding_fields(row, label)
        source = row.get("source")
        if source not in ("human_confirmed", "human_edited"):
            raise _BadRequest(f"{label}.source must be human_confirmed or human_edited")
        if (index, text) in seen:
            raise _BadRequest(f"{label} duplicates a criterion binding")
        for command in commands:
            if command not in allowed:
                raise _BadRequest(f"{label} names a command that is not a verification command of the RFC: {command}")
        seen.add((index, text))
        bindings.append(CriterionBinding(f"AC-{index}", index, text, commands, source, confirmed=True).to_dict())
    return bindings


_EXECUTOR_EXIT_WAIT_SEC = 10.0
# Client-supplied command fields are never executed; they are only logged as ignored.
_IGNORED_INSTALL_FIELDS = ("argv", "command", "install_cmd")


def _git_stdout(repo: Path, *args: str) -> str:
    """Run git in ``repo`` and return stdout, raising GitError on any failure."""
    result = _git(repo, *args)
    if result is None or result.returncode != 0:
        detail = "git could not be started" if result is None else (result.stderr or result.stdout).strip()
        raise GitError(f"git {' '.join(args)} failed: {detail}")
    return result.stdout


class _LineageError(Exception):
    """A non-destructive, machine-readable lifecycle rejection."""

    def __init__(self, code: str, message: str, **details: Any) -> None:
        super().__init__(message)
        self.code, self.details = code, details


_REPAIR_SNAPSHOT_KEYS = frozenset({
    "version", "workspace", "allow_repair_effort_step_up", "lineup_digest", "scenes_digest", "plans",
})


def _confirmed_repair_snapshot(value: object) -> dict[str, Any]:
    """Check the shape of a repair_snapshot echoed by a launch. Its content is compared after a rebuild."""
    try:
        if not isinstance(value, dict) or value.keys() != _REPAIR_SNAPSHOT_KEYS:
            raise ValueError("fields")
        workspace, plans = value["workspace"], value["plans"]
        if (type(value["version"]) is not int or type(value["allow_repair_effort_step_up"]) is not bool
                or not isinstance(value["lineup_digest"], str) or not isinstance(value["scenes_digest"], str)
                or not isinstance(workspace, dict) or workspace.keys() != {"path", "generation"}
                or not isinstance(workspace["path"], str) or type(workspace["generation"]) is not int
                or not isinstance(plans, dict) or not plans):
            raise ValueError("types")
        for key, plan in plans.items():
            if not isinstance(key, str) or not isinstance(plan, dict):
                raise ValueError("plans")
            rr.decode_repair_snapshot(plan)
    except (AttributeError, KeyError, TypeError, ValueError, SchemaValidationError) as exc:
        raise _BadRequest("repair_snapshot is malformed") from exc
    return value


def _same_repair_snapshot(confirmed: dict[str, Any], current: dict[str, Any]) -> bool:
    """Compare every authorizing field of two typed previews. Timestamps carry no authority."""
    if any(confirmed[key] != current[key] for key in _REPAIR_SNAPSHOT_KEYS - {"plans"}):
        return False
    if confirmed["plans"].keys() != current["plans"].keys():
        return False
    return not any(rr.repair_snapshot_changed(rr.decode_repair_snapshot(confirmed["plans"][key]),
                                              rr.decode_repair_snapshot(current["plans"][key]))
                   for key in current["plans"])


class _KeyedLaunchStore(StateStore):
    """Attach a launch key to the engine's insert in the same SQLite transaction.

    The connection-local trigger applies only to this run ID and disappears on
    close. Existing engine admission, snapshot cleanup and DB uniqueness rules
    remain in force without changing their public signatures.
    """

    def __init__(self, store: StateStore, run_id: str, request_id: str) -> None:
        self.db_path = store.db_path
        self.workspace = store.workspace
        self.run_id = run_id
        self.request_id = request_id

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        with super()._connect() as conn:
            run_literal, key_literal = conn.execute("SELECT quote(?), quote(?)", (self.run_id, self.request_id)).fetchone()
            conn.execute(
                "CREATE TEMP TRIGGER keyed_launch_insert AFTER INSERT ON main.runs "
                f"WHEN NEW.id = {run_literal} BEGIN "
                f"UPDATE runs SET launch_request_id = {key_literal} WHERE id = NEW.id; END"
            )
            yield conn


def _checked_out_locations(repo: Path, branch: str) -> list[Path]:
    entries = _git_stdout(repo, "worktree", "list", "--porcelain", "-z").split("\0\0")
    paths: list[Path] = []
    for entry in entries:
        fields = entry.split("\0")
        if f"branch refs/heads/{branch}" in fields:
            paths.extend(Path(field[9:]).resolve() for field in fields if field.startswith("worktree "))
    return paths


@dataclass
class _ApprovalRefUpdate:
    backup_tag: str
    reflog_message: str
    checkout_started: bool = False
    publication: Literal["not_started", "unknown", "rejected", "published"] = "not_started"


def _move_base_ref(repo: Path, branch: str, expected: str, target: str,
                   *, verify_run: tuple[str, str] | None = None,
                   approval_update: _ApprovalRefUpdate | None = None) -> None:
    """Move a base ref with compare-and-swap and synchronize our checkout."""
    _git_stdout(repo, "check-ref-format", f"refs/heads/{branch}")
    locations = _checked_out_locations(repo, branch)
    if any(path != repo.resolve() for path in locations):
        raise _LineageError("BASE_CHECKED_OUT", f"{branch} is checked out in another worktree")
    dirty = uncommitted_paths(repo)
    if dirty:
        raise _LineageError("DIRTY_WORKTREE", f"Commit or stash uncommitted changes first: {', '.join(dirty)}",
                            dirty_files=dirty, dirty_entries=uncommitted_entries(repo))
    on_base = repo.resolve() in locations
    if on_base:
        if approval_update is not None:
            approval_update.checkout_started = True
        # Materialize the exact target before publishing its ref. Git's normal
        # checkout overwrites ignored files unless explicitly told to protect them.
        _git_stdout(repo, "checkout", "-q", "--no-overwrite-ignore", "--detach", target)
    try:
        try:
            if verify_run is None:
                _git_stdout(repo, "update-ref", f"refs/heads/{branch}", target, expected)
            else:
                run_branch, run_sha = verify_run
                run_ref = f"refs/heads/{run_branch}"
                _git_stdout(repo, "check-ref-format", run_ref)
                transaction = (f"start\nverify {run_ref} {run_sha}\n"
                               f"update refs/heads/{branch} {target} {expected}\nprepare\ncommit\n")
                win_no_window = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)} if sys.platform == "win32" else {}
                argv = ["git", "-C", str(repo), "update-ref", "--stdin"]
                if approval_update is not None:
                    # Record ownership in the same Git transaction as the ref update.
                    argv.extend(["--create-reflog", "-m", approval_update.reflog_message])
                    approval_update.publication = "unknown"
                result = subprocess.run(argv,
                                        input=transaction.encode("utf-8"), capture_output=True,
                                        env=_sanitized_git_env(), timeout=GIT_TIMEOUT_SEC,
                                        check=False, **win_no_window)
                if result.returncode:
                    if approval_update is not None and result.returncode > 0:
                        approval_update.publication = "rejected"
                    raise GitError((result.stderr or result.stdout).decode("utf-8", errors="replace").strip())
                if approval_update is not None:
                    approval_update.publication = "published"
        except GitError as exc:
            if verify_run is not None:
                try:
                    actual_run = resolve_ref_sha(repo, f"refs/heads/{verify_run[0]}")
                except GitError:
                    actual_run = None
                if actual_run != verify_run[1]:
                    raise _LineageError("RUN_STALE", "Run branch changed during approval") from exc
            raise _LineageError("BASE_MOVED", f"{branch} changed during the operation; retry") from exc
    finally:
        if on_base:
            _git_stdout(repo, "checkout", "-q", "--no-overwrite-ignore", branch)


@contextmanager
def _hold_verified_ref(
    repo: Path, ref: str, sha: str, *,
    on_moved: Callable[[str | None], _LineageError] | None = None, lock_timeout_ms: int = 5000,
) -> Iterator[None]:
    """Keep ``ref`` locked at ``sha`` for the body, with a conflict if it no longer points there."""
    win_no_window = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)} if sys.platform == "win32" else {}
    with tempfile.TemporaryFile() as diagnostics:
        # Wait out a short-lived lock (gc, pack-refs) instead of mistaking it for a moved base.
        git = subprocess.Popen(
            [resolve_git_executable(), "-C", str(repo), "-c", f"core.filesRefLockTimeout={lock_timeout_ms}", "update-ref", "--stdin"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=diagnostics,
            env=_sanitized_git_env(), **win_no_window,
        )
        assert git.stdin is not None and git.stdout is not None
        try:
            git.stdin.write(f"start\nverify {ref} {sha}\nprepare\n".encode("utf-8"))
            git.stdin.flush()
            replies: queue.Queue[bytes] = queue.Queue()
            reader = threading.Thread(
                target=lambda: [replies.put(git.stdout.readline()) for _ in range(2)], daemon=True,
            )
            reader.start()
            try:
                lines = [replies.get(timeout=GIT_TIMEOUT_SEC) for _ in range(2)]
            except queue.Empty as exc:
                raise GitError(f"Timed out verifying {ref}.") from exc
            if [line.strip() for line in lines] != [b"start: ok", b"prepare: ok"]:
                actual = _git(repo, "rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}")
                actual_sha = actual.stdout.strip() if actual is not None and actual.returncode == 0 else None
                if actual_sha == sha:
                    diagnostics.seek(0)
                    detail = diagnostics.read().decode("utf-8", errors="replace").strip()
                    raise GitError(f"Could not lock {ref}: {detail}")
                if on_moved is not None:
                    raise on_moved(actual_sha)
                raise _LineageError("BASE_MOVED", "Base changed after the approval was published; retry approval")
            yield
        finally:
            # EOF aborts the verify-only transaction and releases the ref lock.
            with suppress(OSError):
                git.stdin.close()
            try:
                git.wait(timeout=GIT_TIMEOUT_SEC)
            except subprocess.TimeoutExpired:
                git.kill()
                git.wait()
            git.stdout.close()


async def _rollback_owned_base_ref(
    repo: Path, ref: str, expected: str, published: str, reflog_message: str,
) -> None:
    """Lock the ref with a Git CAS before checking which process published it."""
    win_no_window = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)} if sys.platform == "win32" else {}
    # Git and its hooks can write diagnostics while stdout carries the protocol.
    # Spool stderr to a file so even a verbose hook can finish during prepare.
    with tempfile.TemporaryFile() as diagnostics:
        git = await asyncio.create_subprocess_exec(
            resolve_git_executable(), "-C", str(repo), "update-ref", "--stdin",
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=diagnostics,
            env=_sanitized_git_env(), **win_no_window,
        )
        assert git.stdin is not None and git.stdout is not None

        def failure(message: str, output: bytes) -> GitError:
            diagnostics.seek(0)
            detail = (diagnostics.read() or output).decode("utf-8", errors="replace").strip()
            return GitError(f"{message}: {detail}")

        try:
            git.stdin.write(f"start\nupdate {ref} {expected} {published}\nprepare\n".encode("utf-8"))
            await git.stdin.drain()
            start = await asyncio.wait_for(git.stdout.readline(), GIT_TIMEOUT_SEC)
            prepared = await asyncio.wait_for(git.stdout.readline(), GIT_TIMEOUT_SEC)
            if start.strip() != b"start: ok" or prepared.strip() != b"prepare: ok":
                git.stdin.close()
                output, _ = await asyncio.wait_for(git.communicate(), GIT_TIMEOUT_SEC)
                raise failure("Could not prepare base ref rollback", start + prepared + output)

            latest = _git_stdout(repo, "reflog", "show", "-1", "--format=%gs", ref).rstrip("\r\n")
            owns_ref = latest == reflog_message
            output, _ = await asyncio.wait_for(
                git.communicate(b"commit\n" if owns_ref else b"abort\n"), GIT_TIMEOUT_SEC,
            )
            if not owns_ref:
                raise GitError("Could not confirm ownership of the latest base ref update.")
            if git.returncode != 0 or output.strip() != b"commit: ok":
                raise failure("Could not commit base ref rollback", output)
        except TimeoutError as exc:
            raise GitError("Timed out waiting for the base ref rollback transaction.") from exc
        finally:
            if git.returncode is None:
                # EOF lets Git abort a prepared transaction and clean up its lock.
                git.stdin.close()
                try:
                    await asyncio.wait_for(git.wait(), GIT_TIMEOUT_SEC)
                except TimeoutError:
                    with suppress(ProcessLookupError):
                        git.kill()
                    await git.wait()


def _restore_approval_base(
    repo: Path, base: str, expected: str, published: str, update: _ApprovalRefUpdate,
) -> dict[str, Any]:
    """Compensate a failed publication without requiring a clean checkout."""
    base_ref = f"refs/heads/{base}"
    problems: dict[str, Any] = {}

    def read_base() -> str | None:
        try:
            return _git_stdout(repo, "rev-parse", "--verify", base_ref).strip()
        except GitError as exc:
            problems["ref_read_error"] = str(exc)
            return None

    actual = read_base()
    may_have_published = update.publication in ("unknown", "published")
    rollback_checkout = False
    if may_have_published and actual == published and published != expected:
        try:
            asyncio.run(_rollback_owned_base_ref(repo, base_ref, expected, published, update.reflog_message))
            rollback_checkout = True
        except (GitError, OSError, subprocess.SubprocessError) as exc:
            problems["ref_rollback_error"] = str(exc)
        actual = read_base()
    elif may_have_published and actual is not None and actual not in (expected, published):
        problems["ref_rollback_error"] = "Base ref points to a different commit."

    if actual == expected and update.checkout_started:
        try:
            # A two-tree checkout preserves local changes and does not rerun post-checkout.
            head_ref = _git(repo, "symbolic-ref", "-q", "HEAD")
            if head_ref is not None and head_ref.returncode == 0 and head_ref.stdout.strip() == base_ref:
                if rollback_checkout:
                    _git_stdout(repo, "read-tree", "-m", "-u", published, expected)
            elif head_ref is not None and head_ref.returncode == 1 and resolve_ref_sha(repo, "HEAD") == published:
                _git_stdout(repo, "read-tree", "-m", "-u", published, expected)
                _git_stdout(repo, "symbolic-ref", "HEAD", base_ref)
            else:
                raise GitError("HEAD changed during checkout. Inspect the current branch and working tree.")
        except GitError as exc:
            problems["checkout_restore_error"] = str(exc)

    if not problems and actual == expected:
        return {}
    return {
        "base_branch": base, "expected_head": expected, "published_head": published,
        "actual_head": actual, "backup_tag": update.backup_tag, **problems,
        "guidance": "Inspect the base history and git status. Review the recorded SHAs before restoring "
                    "the checkout or reverting the approval. Preserve subsequent commits and local files.",
    }


def _lineage_gate_commands(store: StateStore, chain: list[dict[str, Any]]) -> list[str]:
    """Collect the task and milestone commands recorded for the entire chain."""
    commands: list[str] = []
    try:
        for run in chain:
            for task in store.get_tasks(run["id"]):
                spec = json.loads(task["spec_json"])
                if not isinstance(spec, dict):
                    raise ValueError("Task specification is not an object")
                command = spec.get("verify_cmd")
                if command is not None and not isinstance(command, str):
                    raise ValueError("Task verify_cmd is not a string")
                if command and command.strip():
                    commands.append(command)
            for milestone in store.get_milestones(run["id"]):
                gates = json.loads(milestone["gate_commands_json"])
                if not isinstance(gates, list) or any(not isinstance(cmd, str) for cmd in gates):
                    raise ValueError("Milestone gate_commands is not a string list")
                commands.extend(cmd for cmd in gates if cmd.strip())
    except (KeyError, TypeError, ValueError) as exc:
        raise _LineageError("INVALID_GATES", f"Cannot read configured gates: {exc}") from exc
    # A command repeated by tasks and milestones gives the same result on one commit: run it once.
    return list(dict.fromkeys(commands))


def _gate_integrated_commit(
    repo: Path, sha: str, commands: list[str], worktree_root: Path, timeout_sec: int,
    *, background: bool = False, credentials_path: Path | None = None,
    on_command_start: Callable[[int, int, str], Path | None] | None = None,
    worktree_settings: WorktreeSettings | None = None,
) -> list[dict[str, Any]]:
    """Run the recorded commands against the exact integrated commit."""
    worktree_root.mkdir(parents=True, exist_ok=True)
    cleanup_errors: list[str] = []

    def cleanup(action: Callable[[], object]) -> None:
        try:
            action()
        except (OSError, subprocess.SubprocessError, RuntimeError) as exc:
            if not background:
                raise
            cleanup_errors.append(str(exc))

    def remove_worktree() -> None:
        if worktree_settings is not None and worktree_settings.explicit:
            detach_worktree_presets(worktree, worktree_settings)
        _detach_shared_node_modules(worktree)
        _git_stdout(repo, "worktree", "remove", "--force", "--", str(worktree))

    try:
        with ExitStack() as stack:
            temp_dir = tempfile.TemporaryDirectory(prefix="baton-gates-", dir=worktree_root)
            stack.callback(cleanup, temp_dir.cleanup)
            worktree = Path(temp_dir.name) / "worktree"
            _git(repo, "worktree", "prune")
            _git_stdout(repo, "worktree", "add", "--detach", "--", str(worktree), sha)
            stack.callback(cleanup, remove_worktree)
            apply_worktree_presets(repo, worktree, worktree_settings)
            try:
                with regression_source(integrated_sha=sha, project=repo, credentials_path=credentials_path):
                    suite = asyncio.run(run_gate_suite(
                        commands, workdir=worktree, timeout_sec=timeout_sec, on_command_start=on_command_start,
                        capture_command_errors=background,
                    ))
            except (OSError, subprocess.SubprocessError) as exc:
                raise _LineageError("GATE_EXECUTION_FAILED", f"Could not run configured gates: {exc}") from exc
            results = [asdict(result) for result in suite.results]
            if environment_error := suite.environment_error:
                raise _LineageError(
                    "GATE_EXECUTION_FAILED", f"Could not run configured gates: {environment_error}", gates=results,
                )
            if not suite.passed:
                raise _LineageError("GATE_FAILED", "Integrated result failed its configured gates", gates=results)
    except _LineageError as exc:
        if cleanup_errors:
            exc.details["worktree_cleanup_error"] = {"worktree": str(worktree), "errors": cleanup_errors}
        raise
    if cleanup_errors:
        raise _LineageError(
            "GIT_ERROR", cleanup_errors[0], gates=results,
            worktree_cleanup_error={"worktree": str(worktree), "errors": cleanup_errors},
        )
    return results


def _lineage_approval_result(
    run_id: str, approved: Mapping[str, Any], changed_files: list[str], gates: list[dict[str, Any]],
) -> dict[str, Any]:
    target = approved["merged_commit"]
    result: dict[str, Any] = {
        "ok": True, "run_id": run_id, "action": "approve", "status": "COMPLETED",
        "backup_tag": approved["backup_tag"], "base_branch": approved["base_branch"],
        "base_head": target, "merged_commit": target, "changed_files": changed_files,
        "reintegrated": approved["drifted"], "gates": gates,
    }
    if "stashed" in approved:
        result["stashed"] = approved["stashed"]
    return result


def _check_lineage_approval_in_conn(
    conn: sqlite3.Connection, run: dict[str, Any], token: str | None,
) -> None:
    run_id = run["id"]
    current = conn.execute("SELECT status, result_sha FROM runs WHERE id = ? AND archived_at IS NULL", (run_id,)).fetchone()
    stop = conn.execute("SELECT 1 FROM run_stop_requests WHERE run_id = ?", (run_id,)).fetchone()
    owner = conn.execute("SELECT token FROM run_execution_locks WHERE run_id = ?", (run_id,)).fetchone()
    if (not current or current["status"] != RunStatus.READY_FOR_FINAL_GATE.value
            or current["result_sha"] != run["result_sha"] or stop or (owner["token"] if owner else None) != token):
        raise _LineageError("RUN_STALE", "Run changed during approval")
    StateStore._check_phase_limits(conn, run_id, require_settled=True)


def _record_final_gate_receipts(
    store: StateStore, run_id: str, gates: list[dict[str, Any]], *, background: bool,
) -> None:
    if not gates:
        return
    if not background:
        evidence.record_gate_receipts(store, run_id, "final", run_id, gates)
        return

    def write_batch() -> None:
        with store._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            evidence.record_gate_receipts(store, run_id, "final", run_id, gates, conn=conn)

    _retry_approval_write(write_batch)


def _integrated_target(repo: Path, base_head: str, result_sha: str, worktree_root: Path) -> str:
    integrated = integrate_in_isolated_worktree(repo, base_head, result_sha, worktree_root=worktree_root)
    if integrated["conflicts"]:
        raise _LineageError("INTEGRATION_CONFLICT", "Run conflicts with the current base",
                            conflicts=integrated["conflicts"], base_head=base_head)
    if not integrated["integrated_sha"]:
        raise _LineageError("INTEGRATION_FAILED", "Integration returned no commit")
    return integrated["integrated_sha"]


def _continue_lineage_approval(
    repo: Path, store: StateStore, chain: list[dict[str, Any]], run: dict[str, Any],
    commands: list[str] | _LineageError, worktree_root: Path, gate_timeout_sec: int,
    stashed: dict[str, Any] | None, token: str, *,
    note: str, base_head: str, result_sha: str, commit_guard: AbstractContextManager[object],
    confirmed_target: str | None = None,
    approval_id: str | None = None, credentials_path: Path | None = None,
    on_command_start: Callable[[int, int, str], Path | None] | None = None,
    worktree_settings: WorktreeSettings | None = None,
) -> dict[str, Any]:
    run_id, base = run["id"], run["base_ref"]
    run_branch = OrchestrationEngine.run_branch(run_id)
    drifted = base_head != resolve_ref_sha(repo, chain[0]["start_sha"])
    gates: list[dict[str, Any]] = []
    target = result_sha
    if drifted:
        target = confirmed_target or _integrated_target(repo, base_head, result_sha, worktree_root)
        if isinstance(commands, _LineageError):
            raise commands
        try:
            gates = _gate_integrated_commit(
                repo, target, commands, worktree_root, gate_timeout_sec,
                background=approval_id is not None, on_command_start=on_command_start,
                worktree_settings=worktree_settings, credentials_path=credentials_path,
            )
        except _LineageError as exc:
            _record_final_gate_receipts(store, run_id, exc.details.get("gates") or [],
                                        background=approval_id is not None)
            raise
        _record_final_gate_receipts(store, run_id, gates, background=approval_id is not None)

    changed = _git_stdout(repo, "diff", "--name-only", base_head, target).splitlines()
    approval_update = None
    committed = False

    try:
        with commit_guard, ExitStack() as base_hold:
            try:
                with store._connect() as conn:
                    conn.execute("BEGIN IMMEDIATE")
                    _check_lineage_approval_in_conn(conn, run, token)
                    _validate_run_branch(repo, run)
                    if resolve_ref_sha(repo, f"refs/heads/{base}") != base_head:
                        raise _LineageError("BASE_MOVED", "Base changed during integration; retry approval")
                    backup_tag = create_backup_tag(repo, run_id, base_head)
                    approved: dict[str, Any] = {
                        "backup_tag": backup_tag, "base_branch": base,
                        "dev_branch": run_branch, "merged_commit": target,
                        "pre_merge_head": base_head, "drifted": drifted,
                    }
                    if stashed is not None:
                        approved["stashed"] = stashed
                    if approval_id is not None:
                        approved.update(approval_id=approval_id, changed_files=changed)
                        approval_update = _ApprovalRefUpdate(backup_tag, f"VibeBaton approval {uuid.uuid4().hex}")
                    _move_base_ref(repo, base, base_head, target, verify_run=(run_branch, result_sha),
                                   approval_update=approval_update)
                    if approval_update is not None:
                        # Checkout hooks may move the base again; hold it at target until the success commit.
                        base_hold.enter_context(_hold_verified_ref(repo, f"refs/heads/{base}", target))
                    now = time.time()
                    conn.execute("UPDATE runs SET status = ?, updated_at = ?, finished_at = ? WHERE id = ?",
                                 (RunStatus.COMPLETED.value, now, now, run_id))
                    conn.execute("INSERT INTO events (run_id, kind, actor, message, payload_json, created_at) "
                                 "VALUES (?, ?, ?, ?, ?, ?)",
                                 (run_id, "final_gate_approved", "human", note, json.dumps(approved), now))
                    result = _lineage_approval_result(run_id, approved, changed, gates)
                committed = True
            except BaseException as exc:
                base_hold.close()
                if approval_update is not None and (
                    approval_update.publication != "not_started" or approval_update.checkout_started
                ):
                    recovery = _restore_approval_base(repo, base, base_head, target, approval_update)
                    if recovery:
                        mapped = _error_body(exc, store)
                        if mapped is None:
                            traceback.print_exception(exc)
                        body = dict(mapped[1]) if mapped else {}
                        code = body.pop("code", "INTERNAL_ERROR")
                        error = body.pop("error", "Internal server error")
                        raise _LineageError(code, error, **body, base_recovery=recovery) from exc
                raise
    except BaseException:
        if not committed or approval_id is None:
            raise
        traceback.print_exc()
    return result


def _approval_checkout(repo: Path) -> tuple[str | None, str]:
    ref = _git_stdout(repo, "rev-parse", "--symbolic-full-name", "HEAD").strip()
    head = _git_stdout(repo, "rev-parse", "--verify", "HEAD").strip()
    return (None if ref == "HEAD" else ref), head


def _approval_stash_guidance(repo: Path, stashed: dict[str, Any], approved: dict[str, Any]) -> str | None:
    """A successful approval may itself have advanced the original checkout."""
    if "source_head" not in stashed:
        return None
    source = stashed.get("source_ref")
    expected = stashed["source_head"]
    if source and source == f"refs/heads/{approved.get('base_branch')}" and approved.get("merged_commit"):
        expected = approved["merged_commit"]
    if _approval_checkout(repo) == (source, expected):
        return None
    return f"Check out {source or 'detached HEAD'} at {expected} before restoring stash {stashed['stash_sha']}."


def _pending_approval_stash(repo: Path, approved: dict[str, Any]) -> dict[str, Any] | None:
    stashed = approved.get("stashed")
    if not stashed:
        return None
    try:
        if stashed["stash_sha"] not in _git_stdout(repo, "stash", "list", "--format=%H").splitlines():
            return None
        guidance = _approval_stash_guidance(repo, stashed, approved)
    except GitError as exc:
        guidance = str(exc)
    return {**stashed, "restore_allowed": False, "restore_guidance": guidance} if guidance else stashed


def _restore_approval_stash(repo: Path, store: StateStore, stashed: dict[str, Any]) -> str | None:
    try:
        with store._connect() as conn:
            # Serialize stash reflog mutations with the workspace restore endpoint.
            conn.execute("BEGIN IMMEDIATE")
            if "source_head" in stashed and _approval_checkout(repo) != (stashed["source_ref"], stashed["source_head"]):
                return "The checkout changed since the stash was created."
            result = restore_stashed_changes(repo, stashed["stash_sha"])
    except Exception as exc:
        return str(exc)
    if not result.get("ok"):
        return str(result.get("error") or "Restoring stashed changes produced conflicts.")
    return None


def _background_gate(receipt: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in receipt.items() if key not in ("scope", "target_id")}


def _retry_approval_write(write: Callable[[], None]) -> None:
    while True:
        try:
            write()
            return
        except sqlite3.OperationalError as exc:
            code = getattr(exc, "sqlite_errorcode", 0) & 0xFF
            if code not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                raise
            time.sleep(0.05)


def _record_background_approval_failure(
    repo: Path, store: StateStore, run_id: str, approval_id: str,
    stashed: dict[str, Any] | None, exc: BaseException, *, thread_start_failed: bool = False,
) -> None:
    restore_error = _restore_approval_stash(repo, store, stashed) if stashed is not None else None
    mapped = None if thread_start_failed else _error_body(exc, store)
    body = dict(mapped[1]) if mapped else {}
    code, error = body.pop("code", None), body.pop("error", None)
    if not code:
        code, error = "INTERNAL_ERROR", "Internal server error"
        if not thread_start_failed:
            traceback.print_exception(exc)
    if "gates" in body:
        body["gates"] = [
            _background_gate(evidence.receipt_payload("final", run_id, gate)) for gate in body["gates"]
        ]
    if stashed is not None:
        body["stashed"] = stashed
        if restore_error is not None:
            body["stash_restore_error"] = restore_error
            body["stash_restore_guidance"] = (
                f'Inspect the checkout and stash {stashed["stash_sha"]}. '
                "Restore it from the intended checkout after resolving any conflicts."
            )
    payload = {
        "approval_id": approval_id, "code": code, "error": error, "details": body,
    }
    _retry_approval_write(partial(store.log_event, run_id, "final_gate_failed", actor="engine", payload=payload))


def _workspace_info(repo: Path, *, config_path: Path | None = None) -> dict[str, Any]:
    # Loose abbreviation names the branch exactly as ``symbolic-ref --short`` does.
    probe = _git(repo, "rev-parse", "--is-inside-work-tree", "--abbrev-ref=loose", "--quiet", "--verify", "HEAD")
    lines = probe.stdout.split("\n") if probe is not None else []
    is_git = lines[0] == "true" if lines else is_git_repository(repo)
    branch = None
    has_commits = False
    if (is_git and len(lines) == 3 and lines[1] not in ("", "HEAD") and not lines[2]
            and probe.returncode == 0 and not probe.stderr):
        branch, has_commits = lines[1].strip() or None, True
    elif is_git:  # unborn, detached or ambiguous HEAD, or an unreliable combined answer
        head = _git(repo, "symbolic-ref", "--short", "-q", "HEAD")  # also names an unborn branch
        if head is not None and head.returncode == 0:
            branch = head.stdout.strip() or None
        verify = _git(repo, "rev-parse", "-q", "--verify", "HEAD")
        has_commits = verify is not None and verify.returncode == 0
    info: dict[str, Any] = {
        "path": str(repo),
        "workspace_key": workspace_key(repo),
        "is_git_repo": is_git,
        "branch": branch,
        "has_commits": has_commits,
        "has_rfc": (repo / RFC_RELATIVE_PATH).is_file(),
    }
    if config_path is not None:
        info["config_is_default"] = _is_example_config(config_path)
    return info


def _make_first_commit(repo: Path) -> str | None:
    """Give a repository without commits an empty root commit; return a short error, or None.

    The user's files are never staged. When git resolves no ``user.name``/``user.email`` (global or
    local), ``ensure_commit_identity`` writes a repo-local default identity first; an existing identity
    is never replaced.
    """
    ensure_commit_identity(repo)
    commit = _git(repo, "commit", "--allow-empty", "--only", "-q", "-m", "chore: initialize repository")
    if commit is None or commit.returncode != 0:
        detail = "git is not available" if commit is None else (commit.stderr or commit.stdout).strip()
        return f"The first commit failed: {detail[:300]}"
    return None


def _open_local_path(target: Path, *, reveal: bool = False) -> None:
    """Open a local file or reveal it inside the OS file manager without invoking a shell."""
    if sys.platform == "win32":
        if not reveal and target.is_file():
            # Opening by association would run a script or launcher (often model-written); show it in Explorer instead.
            pathext = os.environ.get("PATHEXT", "").split(";")
            executable = {"." + ext.strip(" .").lower() for ext in pathext if ext.strip(" .")}
            executable.update((
                ".js", ".jse", ".vbs", ".vbe", ".wsf", ".wsh", ".hta", ".lnk", ".url", ".scr", ".msi", ".msp", ".cpl",
                ".jar", ".ps1", ".psm1", ".reg", ".scf", ".pif", ".application", ".appref-ms",
                ".pyz", ".pyzw", ".pyc", ".chm", ".xll", ".msc", ".settingcontent-ms", ".library-ms", ".search-ms",
                ".searchconnector-ms", ".diagcab", ".appinstaller", ".msix", ".msixbundle", ".appx", ".appxbundle",
                ".inf", ".sct", ".wsc", ".xbap", ".vsto", ".gadget", ".psd1", ".ps1xml", ".psc1",
            ))
            name = target.name.lower().rstrip(". ")
            reveal = any(name.endswith(ext) for ext in executable)
        if reveal and target.is_file():
            subprocess.Popen([windows_system_binary("explorer"), f"/select,{target}"], shell=False)
        else:
            os.startfile(str(target))
    elif sys.platform == "darwin":
        argv = ["open", "-R", str(target)] if reveal and target.is_file() else ["open", str(target)]
        subprocess.Popen(argv, shell=False)
    else:
        open_target = target.parent if reveal and target.is_file() else target
        subprocess.Popen(["xdg-open", str(open_target)], shell=False)


def _pick_workspace_directory(initial_dir: Path, title: str = "Choose Project Folder — VibeBaton Studio") -> str | None:
    """Open the OS native folder picker dialog in front of active windows and return the path or None."""
    start = str(initial_dir)
    if sys.platform == "win32":
        # Prefer tkinter topmost hidden root; fall back to PowerShell Forms dialog if tkinter is absent.
        try:
            import tkinter as tk
            from tkinter import filedialog

            root = tk.Tk()
            try:
                root.withdraw()
                root.attributes("-topmost", True)
                root.update()
                chosen = filedialog.askdirectory(
                    parent=root,
                    initialdir=start,
                    title=title,
                    mustexist=True,
                )
            finally:
                root.destroy()
            return chosen.strip() or None
        except Exception:
            ps_script = (
                "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "
                "Add-Type -AssemblyName System.Windows.Forms; "
                "$dlg = New-Object System.Windows.Forms.FolderBrowserDialog; "
                "$dlg.Description = $env:VIBEBATON_DIALOG_TITLE; "
                "$dlg.UseDescriptionForTitle = $true; "
                "$dlg.SelectedPath = $env:VIBEBATON_INITIAL_DIR; "
                "$owner = New-Object System.Windows.Forms.Form -Property @{TopMost=$true}; "
                "if ($dlg.ShowDialog($owner) -eq [System.Windows.Forms.DialogResult]::OK) { "
                "Write-Output $dlg.SelectedPath }"
            )
            proc = subprocess.run(
                [windows_system_binary("powershell"), "-NoProfile", "-STA", "-Command", ps_script],
                env={**os.environ, "VIBEBATON_INITIAL_DIR": start, "VIBEBATON_DIALOG_TITLE": title},
                capture_output=True,
                text=True, encoding="utf-8", errors="replace",
                timeout=180,
                check=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),  # the dialog shows; its console does not
            )
            if proc.returncode == 0:
                picked = proc.stdout.strip()
                return picked or None
            return None
    if sys.platform == "darwin":
        script = (
            'on run argv\n'
            'POSIX path of (choose folder with prompt "Choose Project Folder" default location POSIX file (item 1 of argv))\n'
            'end run'
        )
        proc = subprocess.run(["osascript", "-e", script, start], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180, check=False)
        return proc.stdout.strip() or None if proc.returncode == 0 else None
    for cmd in (
        ["zenity", "--file-selection", "--directory", f"--filename={start}/"],
        ["kdialog", "--getexistingdirectory", start],
    ):
        if shutil.which(cmd[0]):
            proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180, check=False)
            return proc.stdout.strip() or None if proc.returncode == 0 else None
    raise RuntimeError("No native folder picker dialog is available on this host")


def _json_object(raw: object) -> dict[str, Any]:
    """Decode a stored JSON column, treating anything but an object as empty."""
    if isinstance(raw, dict):
        return raw
    try:
        value = json.loads(raw) if isinstance(raw, str) and raw else {}
    except (ValueError, RecursionError):
        return {}
    return value if isinstance(value, dict) else {}


def _validated_pricing_updates(updates: object) -> dict[str, dict[str, float] | None]:
    """Require JSON numbers before passing the rate table to the pricing writer."""
    if not isinstance(updates, dict):
        raise _BadRequest("updates must map model names to rate objects or null")

    validated: dict[str, dict[str, float] | None] = {}
    for model, row in updates.items():
        if row is None:
            validated[model] = None
            continue
        if not isinstance(row, dict):
            raise _BadRequest(f"Pricing for {model!r} must be an object or null")

        rates: dict[str, float] = {}
        for key, value in row.items():
            error = f"{key} for {model!r} must be a finite non-negative number"
            if isinstance(value, bool) or not isinstance(value, (int, Decimal)) or value < 0:
                raise _BadRequest(error)
            try:
                rate = float(value)
            except OverflowError as exc:
                raise _BadRequest(error) from exc
            if not math.isfinite(rate):
                raise _BadRequest(error)
            rates[key] = rate
        validated[model] = rates
    return validated


def _find_preset(preset_id: str) -> presets.PresetSummary:
    for summary in presets.list_presets():
        if summary.id == preset_id:
            return summary
    raise FileNotFoundError(f"Unknown preset ID {preset_id!r}")


def _role_payload(role: RoleConfig) -> dict[str, Any]:
    return {
        "provider": role.provider,
        "model": role.model,
        "fallback": [asdict(target) for target in role.fallback],
    }


_SECRET_OPTION = re.compile(r"--?(?:(?:api|access|auth|client|refresh|secret)[-_])*(?:key|token|secret|password|cookie)$", re.I)
_SECRET_HEADER = re.compile(r"^(authorization|proxy-authorization|x-api-key|cookie):", re.I)


def _display_command(command: list[str], literals: tuple[re.Pattern[str], ...]) -> list[str]:
    shown = []
    mask_next = False
    for token in command:
        option, equals, _ = token.partition("=")
        if mask_next:
            shown.append("[REDACTED]")
            mask_next = False
        elif _SECRET_OPTION.fullmatch(option):
            shown.append(option + ("=[REDACTED]" if equals else ""))
            mask_next = not equals
        elif header := _SECRET_HEADER.match(token):
            shown.append(f"{header[0]} [REDACTED]")
        else:
            shown.append(case_export._replace_secrets(token, literals)[0])
    return shown


def _provider_names_payload(config: BatonConfig) -> dict[str, dict[str, str]]:
    from . import dsh_profiles

    display_names = dsh_profiles.discovered_dsh_display_names()
    return {name: {"display_name": display_names[name]} if name in display_names else {} for name in config.providers}


def _config_roles_payload(config: BatonConfig, path: Path, credentials_path: Path | None = None) -> dict[str, Any]:
    literals = case_export._literal_secret_patterns(None, credentials_path, config)
    names = _provider_names_payload(config)
    return {
        "config_path": str(path),
        "providers": {
            name: {
                "max_concurrency": provider.max_concurrency,
                "command": _display_command(provider.command, literals),
                **({"billing_kind": provider.billing_kind} if provider.billing_kind is not None else {}),
                **names[name],
            }
            for name, provider in config.providers.items()
        },
        "roles": {name: _role_payload(role) for name, role in config.roles.items()},
    }


def _toml_multiline_end(text: str, offset: int, delimiter: str) -> int | None:
    return next((match.end() for match in _TOML_MULTILINE_END[delimiter].finditer(text, offset)
                 if match[0].startswith(delimiter)), None)


_TOML_STATEMENT_TOKEN = re.compile(_TOML_LINE_TOKEN.pattern + r"|(?P<brace>[{}])")


def _toml_statements(lines: list[str]) -> Iterator[tuple[int, int, int | None, int | None]]:
    """Yield the first and last lines of each statement plus any array/multiline closing offset."""
    array_depth = 0
    brace_depth = 0
    multiline = ""
    first = 0
    for index, raw_line in enumerate(lines):
        line = raw_line.removesuffix("\r")
        array_end = None
        multiline_end = None
        offset = 0
        while offset < len(line):
            if multiline:
                closing = _toml_multiline_end(line, offset, multiline)
                if closing is None:
                    break
                offset = closing
                multiline = ""
                if array_depth == 0 and brace_depth == 0:
                    multiline_end = closing
                continue
            token = _TOML_STATEMENT_TOKEN.search(line, offset)
            if token is None or token["comment"]:
                break
            offset = token.end()
            if token["multiline"]:
                multiline = token["multiline"]
            elif token["bracket"]:
                array_depth += 1 if token["bracket"] == "[" else -1
                if array_depth == 0 and brace_depth == 0:
                    array_end = offset
            elif token["brace"]:
                brace_depth += 1 if token["brace"] == "{" else -1
        if array_depth == 0 and brace_depth == 0 and not multiline:
            yield first, index, array_end, multiline_end
            first = index + 1


def _toml_header_path(header: str) -> tuple[str, ...]:
    """Let tomllib distinguish quoted dots and escaped names from path separators."""
    node = tomllib.loads(header)
    path = []
    while isinstance(node, dict) and node:
        name, node = next(iter(node.items()))
        path.append(name)
    return tuple(path)


def _toml_field_path(table: tuple[str, ...], key: str) -> tuple[str, ...]:
    return table + (_toml_header_path(f"[{key}]") if "." in key or key.startswith(('"', "'")) else (key,))


_TOML_QUOTED_KEY_ASSIGNMENT = re.compile(
    r"""(?P<assignment>[ \t]*(?P<key>"(?:[^"\\]|\\.)+"|'[^']+')[ \t]*=[ \t]*)"""
)


def _match_toml_key_assignment(line: str) -> re.Match[str] | None:
    return _TOML_KEY_ASSIGNMENT.match(line) or _TOML_QUOTED_KEY_ASSIGNMENT.match(line)


def _toml_skip_string(text: str, start: int) -> int:
    if text.startswith('"""', start):
        closing = _toml_multiline_end(text, start + 3, '"""')
        return closing if closing is not None else len(text)
    if text.startswith("'''", start):
        closing = _toml_multiline_end(text, start + 3, "'''")
        return closing if closing is not None else len(text)
    if text[start] == '"':
        pos = start + 1
        while pos < len(text):
            if text[pos] == "\\":
                pos += 2
                continue
            if text[pos] == '"':
                return pos + 1
            pos += 1
        return len(text)
    if text[start] == "'":
        closing = text.find("'", start + 1)
        return closing + 1 if closing >= 0 else len(text)
    return start + 1


def _toml_inline_table_end(text: str, start: int) -> int | None:
    if start >= len(text) or text[start] != "{":
        return None
    pos, depth = start, 0
    while pos < len(text):
        ch = text[pos]
        if ch in "\"'":
            pos = _toml_skip_string(text, pos)
            continue
        if ch == "#":
            newline = text.find("\n", pos)
            if newline < 0:
                return None
            pos = newline + 1
            continue
        if ch in "{[":
            depth += 1
        elif ch in "}]":
            depth -= 1
            if depth == 0:
                return pos + 1
        pos += 1
    return None


def _toml_inline_table_fields(table_text: str) -> dict[tuple[str, ...], tuple[int, int]]:
    fields: dict[tuple[str, ...], tuple[int, int]] = {}
    if not (table_text.startswith("{") and table_text.endswith("}")):
        return fields
    pos, limit = 1, len(table_text) - 1
    while pos < limit:
        while pos < limit and (table_text[pos] in " \t\r\n," or table_text[pos] == "#"):
            if table_text[pos] == "#":
                newline = table_text.find("\n", pos)
                pos = newline + 1 if newline >= 0 else limit
            else:
                pos += 1
        if pos >= limit:
            break
        key_start = pos
        while pos < limit and table_text[pos] != "=":
            if table_text[pos] in "\"'":
                pos = _toml_skip_string(table_text, pos)
            else:
                pos += 1
        if pos >= limit or table_text[pos] != "=":
            break
        raw_key = table_text[key_start:pos].strip()
        pos += 1
        while pos < limit and table_text[pos] in " \t\r\n":
            pos += 1
        val_start, depth, val_end_cap = pos, 0, None
        while pos < limit:
            ch = table_text[pos]
            if ch in "\"'":
                pos = _toml_skip_string(table_text, pos)
                continue
            if ch == "#":
                if depth == 0 and val_end_cap is None:
                    val_end_cap = pos
                newline = table_text.find("\n", pos)
                pos = newline + 1 if newline >= 0 else limit
                continue
            if ch in "{[":
                depth += 1
            elif ch in "}]":
                if depth == 0:
                    break
                depth -= 1
            elif ch == "," and depth == 0:
                break
            pos += 1
        val_end = min(pos, val_end_cap) if val_end_cap is not None else pos
        while val_end > val_start and table_text[val_end - 1] in " \t\r\n":
            val_end -= 1
        if raw_key:
            fields[_toml_header_path(f"[{raw_key}]")] = (val_start, val_end)
        if pos < limit and table_text[pos] == ",":
            pos += 1
    return fields


def _toml_inline_leaf_spans(
    table_text: str, base_path: tuple[str, ...]
) -> dict[tuple[str, ...], tuple[int, int]]:
    leaves: dict[tuple[str, ...], tuple[int, int]] = {}
    for key_path, (val_start, val_end) in _toml_inline_table_fields(table_text).items():
        full_path = base_path + key_path
        val_text = table_text[val_start:val_end]
        if val_text.startswith("{"):
            for sub_path, (sub_start, sub_end) in _toml_inline_leaf_spans(val_text, full_path).items():
                leaves[sub_path] = (val_start + sub_start, val_start + sub_end)
        else:
            leaves[full_path] = (val_start, val_end)
    return leaves


def _set_toml_table_literals(
    text: str, table: str | tuple[str, ...], literals: dict[str, str | None], *, create: bool = False
) -> str:
    """Replace literal values in a TOML table while retaining its formatting."""
    pending = dict(literals)
    lines = text.split("\n")
    segments = tuple(table.split(".")) if isinstance(table, str) else table
    current: tuple[str, ...] | None = ()

    start = None
    replacements: list[tuple[int, int, str | None]] = []
    for first, last, array_end, multiline_end in _toml_statements(lines):
        line = lines[first].removesuffix("\r")
        if line.lstrip(" \t").startswith("["):
            current = None if line.lstrip().startswith("[[") else _toml_header_path(line)
            if current == segments:
                start = first
            continue
        if current is None:
            continue
        match = _match_toml_key_assignment(line)
        if match is None:
            continue
        path = _toml_field_path(current, match["key"])
        if path and path == segments[: len(path)] and line.startswith("{", match.end()):
            statement = "\n".join(lines[first : last + 1])
            table_end = _toml_inline_table_end(statement, match.end())
            if table_end is None:
                continue
            table_text = statement[match.end() : table_end]
            leaves = _toml_inline_leaf_spans(table_text, path)
            edits: list[tuple[int, int, str]] = []
            for key in list(pending):
                target_path = (*segments, key)
                if target_path in leaves and pending[key] is not None:
                    val_start, val_end = leaves[target_path]
                    val = pending.pop(key)
                    assert val is not None
                    edits.append((val_start, val_end, val))
            if edits:
                updated_table = table_text
                for val_start, val_end, val in sorted(edits, key=lambda item: item[0], reverse=True):
                    updated_table = updated_table[:val_start] + val + updated_table[val_end:]
                replacements.append((first, last + 1, match["assignment"] + updated_table + statement[table_end:]))
            continue
        if path[:-1] != segments or path[-1] not in pending:
            continue
        if pending[path[-1]] is None:
            pending.pop(path[-1])
            replacements.append((first, last + 1, None))
            continue
        if array_end is not None and line.startswith("[", match.end()):
            suffix = lines[last][array_end:]
        elif multiline_end is not None and (line.startswith('"""', match.end()) or line.startswith("'''", match.end())):
            suffix = lines[last][multiline_end:]
        elif first == last and (string_match := _TOML_STRING_KEY_LINE.fullmatch(line)):
            carriage_return = "\r" if lines[first].endswith("\r") else ""
            suffix = string_match["suffix"] + carriage_return
            match = string_match
        else:
            continue
        value = pending.pop(path[-1])
        assert value is not None
        replacements.append((first, last + 1, match["assignment"] + value + suffix))

    for first, end, replacement in reversed(replacements):
        if replacement is None:
            del lines[first:end]
        else:
            lines[first:end] = [replacement]
    if not any(v is not None for v in pending.values()):
        return "\n".join(lines)
    if start is None:
        text = "\n".join(lines)
        name = ".".join(segments)
        if not create:
            raise ValueError(f"Missing [{name}] section")
        newline = "\r\n" if "\r\n" in text else "\n"
        if text:
            text += newline if text.endswith("\n") else newline * 2
        assignments = [f"{key} = {value}" for key, value in pending.items() if value is not None]
        return text + newline.join([f"[{name}]", *assignments, ""])

    carriage_return = "\r" if lines[start].endswith("\r") else ""
    lines[start + 1 : start + 1] = [
        f"{key} = {value}{carriage_return}" for key, value in pending.items() if value is not None
    ]
    return "\n".join(lines)


def _toml_literal(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False).replace("\x7f", r"\u007f")


def _set_toml_table_keys(text: str, table: str | tuple[str, ...], updates: dict[str, Any], *, create: bool = False) -> str:
    """Replace scalar values or arrays in a TOML table while retaining its formatting."""
    literals = {key: None if value is None else _toml_literal(value) for key, value in updates.items()}
    return _set_toml_table_literals(text, table, literals, create=create)


def _set_toml_role_keys(text: str, role: str, updates: dict[str, str]) -> str:
    return _set_toml_table_keys(text, ("roles", role), updates)


def _is_example_config(config_path: Path) -> bool:
    example_path = (RESOURCE_ROOT / "baton.example.toml").resolve()
    return config_path.resolve() == example_path


def _editable_config_path(repo: Path, active_path: Path) -> Path:
    if not _is_example_config(active_path) and active_path.exists():
        return active_path
    path = (repo / ".baton" / "baton.toml").resolve()
    if not path.is_relative_to(repo):
        raise _BadRequest("The local configuration must be inside the repository")
    return path


def _replace_config_file(path: Path, contents: bytes) -> None:
    """Publish a complete TOML file so concurrent daemon reads see a valid version."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as temporary:
            temporary_path = Path(temporary.name)
            temporary.write(contents)
        if os.name != "nt" and path.exists():
            shutil.copymode(path, temporary_path)
        _replace_file_with_retry(temporary_path, path)
    finally:
        if temporary_path is not None:
            with suppress(OSError):
                temporary_path.unlink(missing_ok=True)


class _TomlEditFailure(Exception):
    """Failed locked edit response; ``args`` is the ``(status, body)`` tuple."""


def _edit_repo_toml_locked(
    server: Any, table: str | tuple[str, str] | None = None, fields: Mapping[str, Any] | None = None, *,
    edit: Callable[[str, dict[str, Any]], str] | None = None, mismatch: str, save_error: str,
    edit_error: str | None = None, reload_error: str | None = None, original: str | None = None,
) -> tuple[HotReloadConfig, BatonConfig]:
    """Validate, write and reload one TOML edit; the caller holds the workspace lock. Unmapped errors propagate."""
    loader, written = server.loader, False
    try:
        config_path = _editable_config_path(server.repo_path, loader.path)
        if loader.path != config_path and config_path.exists():
            raise _TomlEditFailure(409, {"error": "A different repo-local baton.toml already exists"})
        text = loader.path.read_bytes().decode("utf-8") if original is None else original
        try:
            if edit is None:
                updated = _set_toml_table_keys(text, table, fields, create=isinstance(table, str))
                expected = tomllib.loads(text, parse_float=str)
                section = expected.setdefault(table, {}) if isinstance(table, str) else expected[table[0]][table[1]]
                if not isinstance(section, dict): raise TypeError(f"{table if isinstance(table, str) else table[0]} is not a TOML table")
                for key, value in fields.items():
                    if value is None: section.pop(key, None)
                    else: section[key] = str(value) if isinstance(value, float) else value
            else:
                updated = edit(text, expected := tomllib.loads(text, parse_float=str))
            if tomllib.loads(updated, parse_float=str) != expected: raise ValueError(mismatch)
        except (TypeError, ValueError) as exc:
            if edit_error is None: raise
            raise _BadRequest(f"{edit_error} ({exc})") from exc
        _replace_config_file(config_path, updated.encode("utf-8"))
        written = True
        loader = HotReloadConfig(config_path) if loader.path != config_path else loader
        return loader, loader.reload(force=True)
    except Exception as exc:
        if not (written and reload_error or isinstance(exc, OSError)): raise
        raise _TomlEditFailure(500, {"error": f"{reload_error if written and reload_error else save_error} ({exc})"}) from exc


def _role_fallback_literals(text: str) -> dict[str, str]:
    """Keep the original array text, including comments and extra inline table fields."""
    lines = text.split("\n")
    arrays: dict[str, str] = {}
    current: tuple[str, ...] | None = ()
    for first, last, end, _multiline_end in _toml_statements(lines):
        line = lines[first].removesuffix("\r")
        if line.lstrip().startswith("["):
            current = _toml_header_path(line)
            if line.lstrip().startswith("[["):
                if current[:1] == ("roles",) and current[2:3] == ("fallback",):
                    raise ValueError("Use inline fallback arrays instead of [[roles.*.fallback]]")
                current = None
        elif current is not None:
            match = _match_toml_key_assignment(line)
            if not match:
                continue
            path = _toml_field_path(current, match["key"])
            if len(path) <= 2 and path[:1] == ("roles",) and line.startswith("{", match.end()):
                statement = "\n".join(lines[first : last + 1])
                table_end = _toml_inline_table_end(statement, match.end())
                if table_end is not None:
                    table_text = statement[match.end() : table_end]
                    for leaf_path, (val_start, val_end) in _toml_inline_leaf_spans(table_text, path).items():
                        if len(leaf_path) == 3 and leaf_path[0] == "roles" and leaf_path[2] == "fallback":
                            arrays[leaf_path[1]] = table_text[val_start:val_end]
            elif end is not None and len(path) == 3 and path[0] == "roles" and path[2] == "fallback":
                literal = "\n".join([*lines[first:last], lines[last][:end]])
                arrays[path[1]] = literal[match.end():]
    return arrays


# The rest of a line after an entry: its comma and, captured, its comment.
_FALLBACK_NOTE = re.compile(r"(?:[ \t]*,)?([ \t]*(?:#[^\r\n]*)?)(?=\r?\n)")


def _splice(text: str, edits: Iterable[tuple[int, int, str]]) -> str:
    for start, end, value in sorted(edits, reverse=True):
        text = text[:start] + value + text[end:]
    return text


def _edit_fallback_literal(literal: str, edit: Callable[[dict[int, list[str]]], dict[int, list[str]]]) -> str:
    """Let ``edit`` replace top-level array entries by index. The caller verifies the entire parsed result."""
    index = depth = offset = 0
    spans = {}
    tokens = re.compile(_TOML_LINE_TOKEN.pattern + r"|[{},]")
    while token := tokens.search(literal, offset):
        value = token[0]
        offset = token.end()
        if token["comment"]:
            offset = literal.find("\n", offset)
            if offset < 0:
                break
            continue
        if token["multiline"]:
            offset = _toml_multiline_end(literal, offset, value)
        elif value == "{" and depth == 1:
            offset = _toml_inline_table_end(literal, token.start())
        if offset is None:
            raise ValueError("Unclosed fallback entry")
        if depth == 1 and value[0] in "{\"'":
            spans[index] = token.start(), offset
        elif value in "[{":
            depth += 1
        elif value in "]}":
            depth -= 1
        elif value == "," and depth == 1:
            index += 1
    # A comment at the end of a line belongs to its entry. It can move along only if no entry shares a line.
    notes = {i: _FALLBACK_NOTE.match(literal, end) for i, (_, end) in spans.items()}
    parts = {i: [span, notes[i].span(1)] if all(notes.values()) else [span] for i, span in spans.items()}
    changed = edit({i: [literal[start:end] for start, end in part] for i, part in parts.items()})
    return _splice(literal, ((*span, text) for i, texts in changed.items() for span, text in zip(parts[i], texts)))


def _edit_fallback_entry(entry: str, target: Mapping[str, str]) -> str:
    """Point one entry at another target, keeping its other fields and the way it is written."""
    if not entry.startswith("{"):
        return _toml_literal(target["model"])
    fields = _toml_inline_table_fields(entry)
    return _splice(entry, ((*fields[key,], _toml_literal(value)) for key, value in target.items() if (key,) in fields))


_ROLE_CHANGED = {"code": "ROLE_CHANGED",
                 "error": "The models of this role in baton.toml have changed. Check them and try again."}


def _reorder_role_targets(
    text: str, data: dict[str, Any], role: str, body: Mapping[str, Any], updates: Mapping[str, str],
) -> str:
    """Rearrange the primary and fallback targets the file has now. Nothing can be added or dropped."""
    table = data["roles"][role]
    entries = table.get("fallback", [])
    old = {key: table[key] for key in ("provider", "model")}
    known = {None: old, **{i: {key: entry[key] for key in old} for i, entry in enumerate(entries)
                           if isinstance(entry, dict) and entry.keys() >= old.keys()}}
    slots, taken = list(known)[1:], []
    for target in ({key: body.get(key, old[key]) for key in old}, *body["fallback"]):
        taken += [i for i, item in known.items() if item == target][:1]
        known = {i: item for i, item in known.items() if i not in taken}
    if known or len(taken) != 1 + len(body["fallback"]):
        raise _TomlEditFailure(409, _ROLE_CHANGED)
    promoted, *taken = taken
    literals = {key: _toml_literal(value) for key, value in updates.items()}
    table.update(updates)
    if taken != slots:
        # The old primary takes over the entry of the fallback that replaced it. The model of a fallback reaches the CLI
        # as it is written, so the provider in front of it has to go.
        old["model"] = old["model"].removeprefix(f"{old['provider']}:")
        table["fallback"] = list(entries)
        for slot, i in zip(slots, taken):
            table["fallback"][slot] = {**entries[promoted], **old} if i is None else entries[i]
        literals["fallback"] = _edit_fallback_literal(_role_fallback_literals(text)[role], lambda texts: {
            slot: [_edit_fallback_entry(texts[promoted][0], old), *texts[promoted][1:]] if i is None else texts[i]
            for slot, i in zip(slots, taken)})
    return _set_toml_table_literals(text, ("roles", role), literals)


def _upgrade_fingerprints(payload: Mapping[str, Any]) -> list[str]:
    selected = payload.get("fingerprints")
    if not isinstance(selected, list) or not selected or not all(
        isinstance(item, str) and re.fullmatch(r"model-upgrade:[^:\s]+:[^\s]+->[^\s]+", item)
        for item in selected
    ):
        raise _BadRequest("Expected a non-empty list of upgrade fingerprints")
    return selected


def _project_model_source(path: Path) -> tuple[str, str | None]:
    if path.suffix.lower() != ".toml":
        return "", "Project configuration is not TOML"
    original = path.read_bytes().decode("utf-8")
    example = RESOURCE_ROOT / "baton.example.toml"
    if _is_example_config(path) or original.replace("\r\n", "\n") == example.read_text(encoding="utf-8"):
        return "", "Using the example configuration"
    return original, None


def apply_role_model_upgrades(server: _CanvasHTTPServer, payload: Mapping[str, Any]) -> _JsonResponse:
    """Recompute eligible project slots under the workspace lock and publish one verified edit."""
    with server.config_lock:
        try:
            workspace = _expected_workspace(payload)
            if workspace is not None and workspace != (str(server.repo_path), server.workspace_generation):
                return 409, {"code": "WORKSPACE_CHANGED", "error": "The workspace changed before saving role models"}
            selected = "selected_slot_ids" in payload
            fingerprints = set() if selected else set(_upgrade_fingerprints(payload))
            path = server.loader.path
            original, skipped = _project_model_source(path)
            if skipped and not selected:
                return 200, {"changed": [], "skipped": skipped}
            if workspace is None and not selected:
                raise _BadRequest("expected_workspace is required")

            def save(changes):
                server.loader = _edit_repo_toml_locked(
                    server, edit=lambda text, data: edit(text, data, changes), original=original,
                    mismatch="The edit did not change exactly the selected role models",
                    save_error="Cannot save role models", reload_error="Cannot reload role models")[0]

            def edit(text, expected, slots):
                arrays = _role_fallback_literals(text)
                roles = expected.get("roles", {})
                literals: dict[str, dict[str, str]] = {}
                fallbacks: dict[str, dict[int, str]] = {}
                for slot in slots:
                    target = slot["to_spec"]
                    if slot["kind"] == "role":
                        name = slot["id"]
                        roles[name]["model"] = target
                        literals.setdefault(name, {})["model"] = json.dumps(target)
                    else:
                        name, number = slot["id"].rsplit(":", 1)
                        index = int(number)
                        entries = roles[name]["fallback"]
                        if isinstance(entries[index], str):
                            entries[index] = target
                        else:
                            entries[index]["model"] = target
                        fallbacks.setdefault(name, {})[index] = target
                for name, replacements in fallbacks.items():
                    literals.setdefault(name, {})["fallback"] = _edit_fallback_literal(arrays[name], lambda texts: {
                        i: [_edit_fallback_entry(texts[i][0], {"model": target})] for i, target in replacements.items()})
                updated = text
                for name, fields in literals.items():
                    updated = _set_toml_table_literals(updated, ("roles", name), fields)
                return updated

            roles = tomllib.loads(original).get("roles", {})
            uses = model_upgrades.project_uses(roles)
            models = _catalog_models(server)
            if selected:
                return model_upgrades.apply(server, payload, uses, models, save, _TomlEditFailure)
            changes = [u for u in model_catalog.model_upgrades(uses, models) if u["fingerprint"] in fingerprints]
            if len(changes) != len(fingerprints):
                raise ValueError("Unknown or stale project model upgrade")
            save([slot for u in changes for slot in u["slots"]])
            return 200, {"changed": [u["fingerprint"] for u in changes]}
        except _TomlEditFailure as exc:
            return exc.args
        except (ValueError, TypeError, KeyError, AttributeError) as exc:
            return 400, {"error": f"Cannot upgrade role models ({exc})"}
        except OSError as exc:
            return 500, {"error": f"Cannot save role models ({exc})"}


# Purpose-bound decisions expose their binding so a client can confirm an exact path request.
_DECISION_BINDING_KEYS = ("purpose", "cycle", "candidate_id", "repair_paths", "repair_paths_digest")


def _open_decision_payloads(
    store: StateStore,
    decisions: list[RunDecision],
    *,
    waiting_payloads: dict[str, dict[str, Any]] | None = None,
) -> list[_OpenDecision]:
    if not decisions:
        return []
    events = waiting_payloads if waiting_payloads is not None else store.waiting_decision_payloads(decisions[0]["run_id"])
    payloads: list[_OpenDecision] = []
    for row in decisions:
        event = events.get(row["decision_id"], {})
        payload = {
            "decision_id": row["decision_id"], "decision_kind": row["decision_kind"],
            "milestone_id": row["milestone_id"], "task_id": row["task_id"], "candidate_sha": row["candidate_sha"],
            **{key: event[key] for key in ("reason", "prompt", *DECISION_DETAIL_KEYS, *_DECISION_BINDING_KEYS) if key in event},
        }
        if event.get("reason") == "review_separation_unsatisfiable":
            payload["options"], payload["blocked_reviewers"] = rs.decision_choices(store, row, event)
            if "waive_once" in payload["options"]:
                payload["option_labels"] = {"waive_once": {
                    "zh": "仅本次允许同模型独立评审", "en": "Allow a separate review by the same model once",
                }}
        payloads.append(cast(_OpenDecision, payload))
    return payloads


def _run_approval_state(
    store: StateStore,
    state: DecisionState | None,
    *,
    waiting_payloads: dict[str, dict[str, Any]] | None = None,
) -> _RunApprovalState:
    policy = state["approval_policy"] if state else None
    return {
        "approval_policy": {key: policy[key] for key in ("gates", "preset", "version")} if policy else None,
        "open_decisions": (
            _open_decision_payloads(store, state["open_decisions"], waiting_payloads=waiting_payloads)
            if state
            else []
        ),
    }


def _approval_request_guards(payload: dict[str, Any], *, required: bool = False) -> tuple[int | None, str | None]:
    version, key = payload.get("expected_policy_version"), payload.get("idempotency_key")
    if (required or version is not None) and (type(version) is not int or version < 0):
        raise _BadRequest("expected_policy_version must be a non-negative integer")
    if required or key is not None:
        try:
            validate_idempotency_key(key)
        except ValueError as exc:
            raise _BadRequest(str(exc)) from exc
    return version, key


def _auth_approval_target(
    store: StateStore, run_id: str, *, decision_id: str | None, task_id: str | None,
    version: int | None, idempotency_key: str | None,
) -> tuple[str, dict[str, Any]] | None:
    """Find the single authentication decision targeted by a Web approval."""
    state = store.get_decision_state(run_id)
    if state is None or (version is not None and version != state["policy_version"]):
        return None
    targets = [
        row["decision_id"] for row in state["open_decisions"]
        if (task_id is None or row["task_id"] == task_id)
        and (decision_id is None or row["decision_id"] == decision_id)
    ]
    if not targets:
        return None
    events = store.waiting_decision_payloads(run_id)
    auth_targets = [target for target in targets if events.get(target, {}).get("reason") == "auth_expired"]
    if not auth_targets:
        return None
    if idempotency_key is not None:
        try:
            with store._connect() as conn:
                if store._read_idempotent_response(conn, run_id, idempotency_key, "run_status") is not None:
                    return None
        except ValueError as exc:
            raise _BadRequest(str(exc)) from exc
    if len(targets) != 1:
        raise DecisionConflictError("Select an open decision_id", state)
    target = auth_targets[0]
    return target, events[target]


def _run_snapshot(store: StateStore, run_id: str | None) -> _RunSnapshot:
    data = store.get_run_snapshot_data(run_id) if run_id else None
    if data is None:
        return {"run": None, "milestones": [], "tasks": [], "events": [], "quotas": [], "telemetry": None,
                "approval_policy": None, "open_decisions": []}
    approval = _run_approval_state(store, data.pop("decision_state"))
    run, events, milestones, tasks = data["run"], data["events"], data["milestones"], data["tasks"]
    telemetry = compute_run_telemetry(
        store, run["id"], run=run, milestones=milestones, tasks=tasks, events=events,
    )
    return {
        **cast(_RunSnapshot, data),
        "telemetry": telemetry,
        **web_unattended.checklist(store, run, events, approval["open_decisions"], telemetry),
        "human_interventions": cast(dict[str, Any], count_human_interventions(events)),
        **approval,
        # Kept beside open_decisions: those items are compared whole and shared with the approval routes.
        "decision_blocking": {
            decision["decision_id"]: blocked_scope(
                tasks, milestones, task_id=decision["task_id"], milestone_id=decision["milestone_id"],
            )
            for decision in approval["open_decisions"]
        },
    }


# The Studio keeps this many too (LIVE_EVENT_LIMIT in web/src/state/runStore.ts). The whole history of a long
# run is over 1 MB, and the stream sends a snapshot on every change.
STREAM_EVENT_LIMIT = 200
# The Studio overview reads these kinds from the whole run (OVERVIEW_EVENT_KINDS in ContextDrawer.tsx).
_OVERVIEW_EVENT_KINDS = ("scope_deferred", "scope_deferred_resolved", "plan_lint_reported", "plan_lint_failed")


def _recent_events(snapshot: _RunSnapshot) -> _RunSnapshot:
    return {**snapshot, "events": snapshot["events"][-STREAM_EVENT_LIMIT:]}


def _latest_run_snapshot(store: StateStore) -> _RunSnapshot:
    run = store.get_latest_run()
    return _run_snapshot(store, run["id"] if run is not None else None)


_TASK_STATUS_PHRASES = {
    "PENDING": "is waiting to start",
    "RUNNING": "is being worked on",
    "GATE_CHECKING": "is running its automated checks",
    "REVIEWING": "is being reviewed",
    "COOLDOWN": "is waiting for the model provider to cool down",
    "WAITING_HUMAN": "needs your decision",
    "PASSED": "is done and passed its checks",
    "FAILED": "failed",
    "SKIPPED": "was skipped",
}

_TASK_STATUS_PHRASES_ZH = {
    "PENDING": "正在等待开始",
    "RUNNING": "正在开发中",
    "GATE_CHECKING": "正在运行自动检查",
    "REVIEWING": "正在接受评审",
    "COOLDOWN": "正在等待模型服务商冷却",
    "WAITING_HUMAN": "需要你的决定",
    "PASSED": "已完成并通过了所有检查",
    "FAILED": "执行失败",
    "SKIPPED": "已跳过",
}

_TASK_VERDICT_PHRASES_ZH = {
    "PASS": "通过",
    "MINOR_FIX": "建议小幅修改",
    "MAJOR_REWORK": "需要返工",
    "PLAN_AMENDMENT": "需要调整计划",
}


def _resolve_rfc_path(repo: Path, supplied_path: str) -> Path:
    try:
        path = (repo / supplied_path).resolve()
        if path.is_relative_to(repo) and path.is_file():
            return path
    except (OSError, RuntimeError, ValueError) as exc:
        raise _BadRequest("Invalid RFC path") from exc
    raise _BadRequest("rfc_path must point to an existing file inside the repository")


def _read_run_rfc_snapshot(run: Mapping[str, Any], run_dir: Path) -> str | None:
    return run_queries.read_rfc_snapshot(run, run_dir)


def _read_run_plan(run: Mapping[str, Any], repo: Path | None = None) -> PlanDAG | None:
    plan_path = run.get("plan_path")
    raw_repo = repo if repo is not None else run.get("repo_path")
    if not plan_path or not raw_repo:
        return None
    try:
        repo_root = Path(raw_repo).resolve()
        raw = Path(plan_path)
        if not raw.is_absolute() and any(part == ".." for part in raw.parts):
            return None
        candidate = raw if raw.is_absolute() else (repo_root / raw)
        if candidate.is_symlink():
            return None
        resolved = candidate.resolve()
        if not resolved.is_relative_to(repo_root) or not resolved.is_file():
            return None
        rel = resolved.relative_to(repo_root)
        step = repo_root
        for part in rel.parts:
            step = step / part
            if step.is_symlink() or os.path.normcase(str(step.resolve())) != os.path.normcase(str(step)):
                return None
        if candidate.is_relative_to(repo_root) and os.path.normcase(str(resolved)) != os.path.normcase(str(candidate)):
            return None
        with resolved.open("rb") as handle:
            data = handle.read(_RUN_PLAN_MAX_BYTES + 1)
        if len(data) > _RUN_PLAN_MAX_BYTES:
            return None
        return PlanDAG.from_dict(_load_json(data))
    except (OSError, ValueError, TypeError, OverflowError, RecursionError):
        return None


def _save_ui_rfc(repo: Path, markdown: str) -> Path:
    try:
        contents = markdown.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise _BadRequest("rfc_markdown must be valid UTF-8 text") from exc
    directory = (repo / ".baton" / "ui_rfcs").resolve()
    if not directory.is_relative_to(repo):
        raise _BadRequest("The UI RFC directory must be inside the repository")
    directory.mkdir(parents=True, exist_ok=True)
    while True:
        path = directory / f"{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:4]}.md"
        try:
            output = path.open("xb")
        except FileExistsError:
            continue
        try:
            with output:
                output.write(contents)
        except OSError:
            path.unlink(missing_ok=True)
            raise
        return path


_JsonResponse = tuple[int, dict[str, Any]]


def _error_body(exc: BaseException, store: StateStore) -> _JsonResponse | None:
    if isinstance(exc, handoff.HandoffConflictError):
        exc = _LineageError(exc.code, exc.message, **(exc.details or {}))
    if isinstance(exc, _SessionIOError):
        return 500, {"error": str(exc), "code": exc.code, **exc.details}
    if isinstance(exc, _LineageError):
        return 409, {"error": str(exc), "code": exc.code, **exc.details}
    if isinstance(exc, DecisionConflictError):
        state = exc.latest_state
        return 409, {
            "error": str(exc), "code": "RUN_STATE_CONFLICT", "run_status": state["run_status"],
            "policy_version": state["policy_version"], **_run_approval_state(store, state),
        }
    if isinstance(exc, RunTerminalError):
        code = "RUN_SUPERSEDED" if exc.status == RunStatus.SUPERSEDED.value else "RUN_STALE"
        return 409, {"error": str(exc), "code": code}
    if isinstance(exc, ActiveRunError):
        return 409, {"error": str(exc), "code": "RUN_BUSY"}
    if isinstance(exc, RunNotFailedError):
        return 409, {"error": str(exc), "code": "RUN_NOT_FAILED"}
    if isinstance(exc, GitError):
        return 409, {"error": str(exc), "code": "GIT_ERROR"}
    return None


def _save_memory_locked(server: _CanvasHTTPServer, body: dict[str, Any]) -> _JsonResponse:
    """Save one item for the current workspace. The caller holds config_lock."""
    content = body.get("content")
    if isinstance(content, str) and _has_suspected_secret(content, server.credentials_path, server.loader.current):
        return 400, {"code": "SECRET_DETECTED", "error": "Remove the suspected secret before saving the memory item"}

    try:
        item = MemoryStore(server.repo_path).add_item(content, body.get("tags", ()), body.get("source_session_id"))
    except MemoryFull as exc:
        return 409, {"code": "MEMORY_FULL", "error": str(exc)}
    except InvalidId as exc:
        return 400, {"code": "INVALID_ID", "error": str(exc)}
    except InvalidMemory as exc:
        return 400, {"code": "INVALID_MEMORY", "error": str(exc)}
    return 200, {"item": item}


def _catalog_models(server: _CanvasHTTPServer) -> list[Any]:
    """The resolved model catalog (per-provider allowed efforts) every saved or launched spec is checked against."""
    cache = _model_catalog_cache_path(server.credentials_path)
    return model_catalog.get_model_catalog(cache_path=cache)["models"]


def _budget_config_payload(server: _CanvasHTTPServer, config: BatonConfig, *, catalog: bool = True) -> dict[str, Any]:
    checks = server.provider_checks(config, config.providers, wait_for_cold=catalog)
    return {
        "budget_profile": config.policies.budget_profile,
        "model_catalog": [capability.to_dict() for capability in build_model_catalog(config, checks)] if catalog else [],
    }


def _post_config_roles_locked(server: _CanvasHTTPServer, body: dict[str, Any]) -> _JsonResponse:
    policies = body.get("policies")
    if not isinstance(policies, dict) or "approval_policy" not in policies:
        raise _BadRequest("policies.approval_policy is required")
    raw_policy = policies["approval_policy"]
    try:
        if isinstance(raw_policy, str):
            raw_policy = list(resolve_preset_name(raw_policy))
        gates = list(normalize_gates(raw_policy))
    except ValueError as exc:
        raise _BadRequest(f"Invalid policies.approval_policy ({exc})") from exc

    return _save_defaults(server, "policies", {"require_human_approval_at": gates})


def _save_defaults(server: _CanvasHTTPServer, table: str, fields: dict, *, role: str | None = None,
                   edit: Callable[[str, dict[str, Any]], str] | None = None) -> _JsonResponse:
    if server.loader.path.suffix.lower() != ".toml":
        raise _BadRequest(f"Editing {table} requires a TOML configuration")
    try:
        loader, config = _edit_repo_toml_locked(
            server, ("roles", role) if role is not None else table, fields, edit=edit,
            mismatch=f"The edit did not change exactly the requested {table} keys", save_error=f"Cannot save {table}")
        actual = getattr(config, table) if role is None else config.roles[role]
    except _TomlEditFailure as exc:
        return exc.args
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise _BadRequest(f"Cannot edit {table} ({exc})") from exc
    if any(getattr(actual, key) != value for key, value in fields.items()):
        return 500, {"error": f"Reloaded {table} did not match the requested values"}
    server.loader = loader
    if role is not None:
        return 200, {"role_name": role, "role": _role_payload(actual), "config_path": str(loader.path)}
    if table == "limits":
        return 200, {"limits": fields, "config_path": str(loader.path)}
    if table == "unattended":
        return 200, fields
    if "review_separation" in fields:
        return 200, fields
    if "budget_profile" in fields:
        return 200, _budget_config_payload(server, config)
    policies_payload: dict[str, Any] = {"approval_policy": approval_policy_of(config.policies)}
    if config.policies.subscription_only:
        policies_payload["subscription_only"] = True
    return 200, {"policies": policies_payload}


def _put_config_role_locked(server: _CanvasHTTPServer, role: str, body: dict[str, Any]) -> _JsonResponse:
    loader = server.loader
    try:
        config = loader.current
    except (KeyError, ValueError, TypeError, AttributeError) as exc:
        raise _BadRequest(f"Invalid configuration ({exc})") from exc
    if role not in config.roles:
        return 404, {"error": f"Unknown role {role!r}"}
    # A change made from another primary than the file has now would overwrite the new one.
    primary = {"provider": config.roles[role].provider, "model": config.roles[role].model}
    if body.get("expected", primary) != primary:
        return 409, _ROLE_CHANGED
    model, order = body.get("model"), body.get("fallback", [])
    if ("model" in body or "fallback" not in body) and (not isinstance(model, str) or not model.strip()):
        raise _BadRequest("model must be a non-empty string")
    if not isinstance(order, list) or not all(isinstance(item, dict) and item.keys() == {"provider", "model"}
                                              and all(isinstance(value, str) for value in item.values()) for item in order):
        raise _BadRequest("fallback must list the provider and model of every target")
    updates: dict[str, str] = {}
    if "provider" in body:
        provider = body["provider"]
        if not isinstance(provider, str) or (
            provider not in config.providers and provider != "host_native"
        ):
            raise _BadRequest("provider must name a configured provider or host_native")
        updates["provider"] = provider

    if loader.path.suffix.lower() != ".toml":
        raise _BadRequest("Role editing requires a TOML configuration")
    effective_provider = updates.get("provider", config.roles[role].provider)
    if model is not None:
        updates["model"] = model.strip()
    # A role put back to its default keeps the shipped text: that is how it follows the recommendation again. So does a
    # target that only changes places.
    if (model is not None and "fallback" not in body
            and f"{effective_provider}:{model.strip()}" not in SHIPPED_ROLE_SPECS.get(role, ())):
        catalog = _catalog_models(server) or model_catalog.BUNDLED_MODELS
        updates["model"] = model_catalog.normalize_spec_string(
            model.strip(), catalog, default_provider=effective_provider,
        )["spec"]
    return _save_defaults(server, "roles", updates, role=role, edit=None if "fallback" not in body else (
        lambda text, data: _reorder_role_targets(text, data, role, body, updates)))


def _put_config_budget_locked(server: _CanvasHTTPServer, body: dict[str, Any]) -> _JsonResponse:
    profile = body.get("budget_profile")
    if not isinstance(profile, str) or profile not in ALLOWED_BUDGET_PROFILES:
        raise _BadRequest(f"budget_profile must be one of {', '.join(ALLOWED_BUDGET_PROFILES)}")

    return _save_defaults(server, "policies", {"budget_profile": profile})


def _put_config_limits_locked(server: _CanvasHTTPServer, body: dict[str, Any]) -> _JsonResponse:
    for key in ("max_invocations", "max_model_minutes", "max_reported_cost_usd"):
        if key not in body:
            raise _BadRequest(f"limits.{key} is required")
    try:
        settings = _parse_limits(body)
    except ValueError as exc:
        raise _BadRequest(str(exc)) from exc

    return _save_defaults(server, "limits", dict(max_invocations=settings.max_invocations,
                                               max_model_minutes=settings.max_model_minutes or 0.0,
                                               max_reported_cost_usd=settings.max_reported_cost_usd or 0.0))


def _worktree_presets_payload(
    repo: Path, config_path: Path, settings: WorktreeSettings, generation: int,
) -> dict[str, Any]:
    effective_shared, _ = effective_worktree_presets(settings)
    return {
        "workspace": {"path": str(repo), "generation": generation},
        "config_path": str(config_path),
        "explicit": settings.explicit,
        "shared_dirs": list(settings.shared_dirs),
        "copy_files": list(settings.copy_files),
        "effective_shared_dirs": [rel for rel in effective_shared if (repo / rel).is_dir()],
        "candidates": detect_worktree_preset_candidates(repo),
        "missing_shared_dirs": [rel for rel in settings.shared_dirs if not (repo / rel).is_dir()],
        "missing_copy_files": [rel for rel in settings.copy_files if not (repo / rel).is_file()],
        "editable_venv_warnings": detect_editable_venv_warnings(repo, settings.shared_dirs),
    }


def _put_worktree_presets(server: ThreadingHTTPServer, payload: dict[str, Any]) -> _JsonResponse:
    expected_workspace = _expected_workspace(payload)
    body = {key: value for key, value in payload.items() if key != "expected_workspace"}
    if set(body) != {"shared_dirs", "copy_files"}:
        raise _BadRequest("Send shared_dirs and copy_files arrays")
    raw_shared, raw_copy = body["shared_dirs"], body["copy_files"]
    if not isinstance(raw_shared, list) or any(not isinstance(item, str) for item in raw_shared):
        raise _BadRequest("shared_dirs must be a list of relative path strings")
    if not isinstance(raw_copy, list) or any(not isinstance(item, str) for item in raw_copy):
        raise _BadRequest("copy_files must be a list of relative path strings")
    try:
        settings = validate_worktree_paths(raw_shared, raw_copy)
    except ValueError as exc:
        raise _BadRequest(str(exc)) from exc

    with server.config_lock:
        if expected_workspace is not None and expected_workspace != (str(server.repo_path), server.workspace_generation):
            raise _LineageError("WORKSPACE_CHANGED", "The workspace changed before the worktree presets could be saved")
        if server.loader.path.suffix.lower() != ".toml":
            raise _BadRequest("Worktree presets editing requires a TOML configuration")
        try:
            loader, config = _edit_repo_toml_locked(
                server, "worktree", {"shared_dirs": settings.shared_dirs, "copy_files": settings.copy_files},
                mismatch="The edit did not change exactly the [worktree] keys", edit_error="Cannot edit worktree presets",
                save_error="Cannot save the worktree presets")
        except _TomlEditFailure as exc:
            return exc.args
        if config.worktree != settings:
            return 500, {"error": "Reloaded worktree presets did not match the request"}
        server.loader = loader
        return 200, _worktree_presets_payload(
            server.repo_path, loader.path, config.worktree, server.workspace_generation,
        )


def _await_executor_exit(store: StateStore, run_id: str) -> None:
    """Give an executor that is leaving a paused or waiting run a moment to finish."""
    deadline = time.monotonic() + _EXECUTOR_EXIT_WAIT_SEC
    while (store.has_run_executor(run_id) and not store.is_stop_requested(run_id)
           and time.monotonic() < deadline):
        time.sleep(0.1)


def _validate_run_branch(repo: Path, run: dict[str, Any]) -> str | None:
    """Return the verified result for this check only. Revalidate after any gate or wait."""
    if not run["start_sha"]:
        return None
    try:
        actual = resolve_ref_sha(repo, f"refs/heads/{OrchestrationEngine.run_branch(run['id'])}")
        result = resolve_ref_sha(repo, run["result_sha"]) if run["result_sha"] else None
        if result is not None and actual != result:
            raise _LineageError("RUN_STALE", "Run branch no longer matches its recorded result")
        return result
    except GitError as exc:
        raise _LineageError("RUN_STALE", f"Run branch or recorded result is unavailable: {exc}") from exc


def _spawn_run_daemon(server: _CanvasHTTPServer, run_id: str, failure_status: RunStatus,
                      *, resume_event_id: int | None = None) -> _JsonResponse:
    spawner = server.daemon_spawner or _spawn_detached_daemon
    try:
        if resume_event_id is not None:
            pid = server.store.launch_after_resolution(
                run_id, lambda: spawner(server.repo_path, server.loader.path, run_id),
                idempotency_key=None, event_id=resume_event_id, manual_resume=True).pid
        else:
            with server.store.daemon_launch(run_id, failure_status):
                pid = spawner(server.repo_path, server.loader.path, run_id)
    except OSError as exc:
        message = f"Detached daemon failed to start ({exc})"
        return 500, {"run_id": run_id, "error": message}
    return 200, {"daemon_pid": pid}


def _launch_resolved(server: _CanvasHTTPServer, run_id: str, key: str | None = None,
                     *, workspace: _RunReadWorkspace | None = None, decision_id: str | None = None,
                     event_id: int | None = None):
    spawner = server.daemon_spawner or _spawn_detached_daemon
    workspace = workspace or _RunReadWorkspace(server.store, server.repo_path, server.loader)
    return workspace.store.launch_after_resolution(
        run_id, lambda: spawner(workspace.repo, workspace.loader.path, run_id), idempotency_key=key,
        decision_id=decision_id, event_id=event_id,
    )


def _return_handoff_for_server(
    server: _CanvasHTTPServer, store: StateStore, run_id: str, key: str | None,
    note: str | None = None, rerun_failed_tasks: bool | None = None,
):
    repo, loader = server.repo_path, server.loader
    with store._connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = store._find_run_row(conn, run_id)
        if row is None:
            raise _UnknownRun(run_id)
        if row["archived_at"] is not None:
            raise RunTerminalError(run_id, "ARCHIVED")
        if row["status"] != RunStatus.FAILED.value:
            raise _LineageError("RUN_NOT_FAILED", f"Run {run_id} is {row['status']}, not FAILED")
        store._ensure_resume_admission(conn, row)
    if row["start_sha"]:
        _validate_run_branch(repo, dict(row))

    cfg = loader.current
    info = handoff.inspect_handoff(store, repo, cfg, run_id)
    if info is None:
        raise _LineageError("HANDOFF_UNAVAILABLE", "The run has no failed milestone available for handoff")
    if info["dirty"]:
        raise _LineageError("WORKTREE_DIRTY", "Takeover worktree has uncommitted changes",
                            dirty_files=info["dirty_files"])
    if not info["valid_base"]:
        raise _LineageError("INVALID_HANDOFF_BASE", "The takeover worktree is not based on the run branch")
    branch_name, head_sha, baseline_sha = info["branch_name"], info["head_sha"], info["baseline_sha"]

    def handoff_ref_conflict(actual_sha: str | None) -> _LineageError:
        if actual_sha == baseline_sha:
            return _LineageError("NO_HANDOFF_COMMIT", "Commit your changes in the takeover worktree before returning it")
        return _LineageError("INVALID_HANDOFF_BASE", "The milestone branch changed during handoff. Please refresh and try again.")

    if head_sha == baseline_sha:
        raise handoff_ref_conflict(head_sha)

    dev_branch = f"baton/runs/{run_id}" if row["start_sha"] else cfg.daemon.dev_branch
    with ExitStack() as ref_hold:
        def release_takeover() -> None:
            # Admission holds the SQLite writer lock. Keep the verified ref through its commit.
            ref_hold.enter_context(_hold_verified_ref(
                repo, f"refs/heads/{branch_name}", head_sha, on_moved=handoff_ref_conflict,
            ))
            dev_probe = _git(repo, "rev-parse", "--verify", "--end-of-options", f"refs/heads/{dev_branch}^{{commit}}")
            if dev_probe is not None and dev_probe.returncode == 0:
                dev_sha = dev_probe.stdout.strip()
                if not handoff._is_ancestor(repo, dev_sha, head_sha):
                    raise _LineageError(
                        "INVALID_HANDOFF_BASE", "The takeover worktree is not based on the run branch",
                    )
            handoff.cleanup_takeover_worktrees(store, repo, cfg, run_id, refuse_dirty=True)

        changed_files = handoff.changed_files_between(repo, baseline_sha, head_sha)
        try:
            retried = store.return_handoff_run(
                run_id, milestone_id=info["milestone_id"], branch_name=branch_name,
                baseline_sha=baseline_sha, handoff_sha=head_sha, note=note, idempotency_key=key,
                rerun_failed_tasks=rerun_failed_tasks, changed_files=changed_files,
                before_return=release_takeover, resume_message="Run resumed after manual handoff",
            )
        except diagnosis.DiagnosisError as exc:
            if not exc.code.startswith("handoff_"):
                raise
            # The handed-back commit cannot be attributed. Nothing was written or released.
            raise _LineageError(exc.code.upper(), str(exc), changed_files=list(changed_files)) from exc
    return info, retried


def _retry_failed_for_server(
    server: _CanvasHTTPServer, store: StateStore, run: dict[str, Any], options: dict[str, Any],
    *, workspace: _RunReadWorkspace | None = None,
    readiness_fn: Callable[[Path, BatonConfig], ReadinessSnapshot] | None = None,
):
    run_id = run["id"]
    repo, cfg = ((workspace.repo, workspace.loader.current) if workspace
                 else (server.repo_path, server.loader.current))
    handoff.assert_takeover_worktrees_clean(store, repo, cfg, run_id)
    if run["status"] != RunStatus.FAILED.value:
        raise _LineageError("RUN_NOT_FAILED", f"Run {run_id} is {run['status']}, not FAILED")
    if run["start_sha"]:
        _validate_run_branch(repo, run)
    if "retry_model" in options:
        needs_edits = (
            any(task["status"] == TaskStatus.FAILED.value for task in store.get_tasks(run_id))
            or any(milestone["status"] == TaskStatus.FAILED.value for milestone in store.get_milestones(run_id))
        )
        retry_model = diagnosis.validate_retry_model(options["retry_model"], cfg, needs_worktree_edits=needs_edits)
        provider = retry_model.partition(":")[0]
        if readiness_fn is not None:
            snapshot = readiness_fn(repo, cfg)
        else:
            try:
                cache = _model_catalog_cache_path(server.credentials_path)
                models = model_catalog.get_model_catalog(cache_path=cache)["models"]
                ranking = panel_ranking.read_panel_ranking(panel_ranking.resolve_ranking_cache_path(cache))
                snapshot = build_readiness_snapshot(
                    repo, cfg, server.credentials_path, models=models, panel_ranking=ranking, scan_max_age_sec=0.0,
                )
            except (OSError, ValueError) as exc:
                raise _SessionIOError(f"Provider readiness could not be checked: {exc}",
                                      code="READINESS_UNAVAILABLE") from exc
        if provider not in _ready_providers(snapshot):
            raise _LineageError("PROVIDER_NOT_READY", f"Provider {provider!r} is not ready")
    return web_diagnosis.retry_failed_run(
        store, run_id, options, cfg=cfg,
        before_retry=lambda: handoff.cleanup_takeover_worktrees(store, repo, cfg, run_id, refuse_dirty=True),
        resume_message="Run retry requested from the canvas",
    )


def _resolve_decision_locked(
    server: _CanvasHTTPServer,
    run_id: str,
    decision: str,
    *,
    note: str = "",
    decision_id: str,
    expected_policy_version: int,
    idempotency_key: str,
    task_id: str | None = None,
    reraise_conflicts: bool = False,
    observed_event_id: int | None = None,
) -> _JsonResponse:
    """Resolve one open non-final-gate decision with server._launch_lock and config_lock already held."""
    store = server.store
    run = store.get_run(run_id)
    if run is None:
        return 404, {"error": f"Unknown run {run_id!r}"}
    if run["status"] == RunStatus.SUPERSEDED.value or run["archived_at"] is not None:
        return 409, {"code": "RUN_TERMINAL", "error": f"Run {run_id} is terminal"}
    if run["status"] == RunStatus.READY_FOR_FINAL_GATE.value:
        return 409, {"code": "FINAL_GATE_EXCLUDED", "error": "Final gate approval/rollback is excluded from decision cards"}
    if decision not in ("approve", "reject"):
        return 400, {"error": "decision must be approve or reject"}
    if run["start_sha"]:
        try:
            _validate_run_branch(server.repo_path, run)
        except (_LineageError, GitError) as exc:
            return 409, {"code": "RUN_STATE_CONFLICT", "error": str(exc)}
    auth_target = None
    if decision == "approve":
        try:
            auth_target = _auth_approval_target(
                store, run_id, decision_id=decision_id, task_id=task_id,
                version=expected_policy_version, idempotency_key=idempotency_key,
            )
        except (DecisionConflictError, ValueError) as exc:
            return 409, {"code": "DECISION_CONFLICT", "error": str(exc)}
    if auth_target is not None:
        decision_id, event = auth_target
        if run["status"] == RunStatus.WAITING_HUMAN.value:
            _await_executor_exit(store, run_id)
        issue = rescan_auth_decision(event, server.repo_path, server.loader.current, server.credentials_path)
        if issue is not None:
            return 409, {"code": "PROVIDER_STILL_NOT_READY", **issue}
    try:
        result = store.resolve_decision(
            run_id, decision, note, decision_id=decision_id, expected_policy_version=expected_policy_version,
            idempotency_key=idempotency_key, task_id=task_id, require_idle_executor=auth_target is not None,
            observed_event_id=observed_event_id,
        )
    except (DecisionConflictError, ActiveRunError, RunTerminalError) as exc:
        if reraise_conflicts:
            raise
        return 409, {"code": "DECISION_CONFLICT", "error": str(exc)}
    except ValueError as exc:
        if reraise_conflicts:
            raise _BadRequest(str(exc)) from exc
        return 400, {"error": str(exc)}
    pid, run_status = None, result["run_status"]
    if result["should_start_daemon"]:
        pid, run_status, error = _launch_resolved(server, run_id, idempotency_key, decision_id=decision_id)
        if error is not None:
            return 500, {"run_id": run_id, "error": error}
    return 200, {"run_id": run_id, "decision_id": decision_id, "decision": decision, "status": run_status, "daemon_pid": pid}


def _execute_recovery_locked(
    server: _CanvasHTTPServer, run_id: str, plan_id: str, *, locale: str = "zh",
) -> _JsonResponse:
    """Execute one verified recovery plan with server._launch_lock and config_lock already held."""
    from . import web_recovery

    return web_recovery.execute_recovery_locked(server, run_id, plan_id, locale=locale)


def _post_run_control_locked(server: _CanvasHTTPServer, run_id: str, body: dict[str, Any], *,
                             observed_event_id: int | None = None) -> _JsonResponse:
    store = server.store
    action = body.get("action")
    if action == "resume" and observed_event_id is None:
        observed_event_id = store.latest_event_id(run_id)
    run = store.get_run(run_id)
    if run is None:
        return _run_not_found(run_id)
    if action not in ("pause", "resume"):
        raise _BadRequest("action must be pause or resume")
    server._ensure_no_local_background_approval(run_id)
    if run.get("archived_at") is not None:
        raise RunTerminalError(run_id, "ARCHIVED")
    if run["status"] == RunStatus.SUPERSEDED.value:
        raise RunTerminalError(run_id, run["status"])
    if action == "pause":
        store.pause_run(run_id, manual_request="Run pause requested from the canvas")
        return 200, {"run_id": run_id, "status": RunStatus.PAUSED.value}

    with store._connect() as conn:
        store._ensure_no_background_approval(conn, run_id)
    if run["status"] == RunStatus.PAUSED.value:
        # A resume right after a pause arrives while the old executor is still leaving.
        _await_executor_exit(store, run_id)
    if run["start_sha"]:
        _validate_run_branch(server.repo_path, run)
    event_id = store.resume_run(run_id, manual_request="Run resume requested from the canvas",
                                observed_event_id=observed_event_id)
    spawn_status, spawn_body = _spawn_run_daemon(server, run_id, RunStatus.PAUSED, resume_event_id=event_id)
    if spawn_status != 200:
        return spawn_status, spawn_body
    return 200, {"run_id": run_id, "status": RunStatus.RUNNING.value, "daemon_pid": spawn_body["daemon_pid"]}


def _post_run_approval_policy_locked(server: _CanvasHTTPServer, run_id: str, body: dict[str, Any]) -> _JsonResponse:
    store = server.store
    if store.get_decision_state(run_id) is None:
        return _run_not_found(run_id)
    version, idempotency_key = _approval_request_guards(body, required=True)
    try:
        gates = normalize_gates(body.get("gates"))
        result = store.append_policy_baseline(run_id, gates, version, idempotency_key, include_decisions=True)
    except (DecisionConflictError, RunTerminalError):
        raise
    except ValueError as exc:
        raise _BadRequest(str(exc)) from exc
    return 200, {
        "version": result["version"], "gates": result["gates"], "preset": result["preset"],
        "open_decisions": _open_decision_payloads(store, cast(list[RunDecision], result["open_decisions"])),
        "newly_exempt_decision_ids": result["newly_exempt_decision_ids"],
    }


def _workspace_pricing_settings(server: _CanvasHTTPServer) -> PricingSettings:
    """[pricing] with relative file paths anchored to the workspace, where runs (cwd=repo) resolve them."""
    settings = server.loader.current.pricing

    def anchored(raw: str) -> str:
        path = Path(raw).expanduser()
        return str(server.repo_path / path) if raw and not path.is_absolute() else raw

    return replace(settings, cache_path=anchored(settings.cache_path), custom_path=anchored(settings.custom_path))


class _UnknownRun(Exception):
    """The run was absent from the request's verified workspace."""


def _require_run(store: StateStore, run_id: str) -> dict[str, Any]:
    run = store.get_run(run_id)
    if run is None:
        raise _UnknownRun(run_id)
    return run


def _run_not_found(run_id: str) -> _JsonResponse:
    return 404, {"error": f"Unknown run {run_id!r}"}


def _node_model_options(
    store: StateStore, run_id: str, cfg: BatonConfig, snapshot: ReadinessSnapshot,
) -> dict[str, list[Any]]:
    """Executing and fixing need a worktree, so HTTP providers are offered for reviews only."""
    offered = scene_mode.target_options(snapshot)
    return {"execute": [option for option in offered if cfg.providers[option["provider"]].type != "http"],
            "review": rs.review_options(store, run_id, cfg, offered)}


def _node_models_body(
    store: StateStore, run: dict[str, Any], cfg: BatonConfig, snapshot: ReadinessSnapshot,
) -> dict[str, Any]:
    """Each node's current choice and whether it may still change, read without side effects."""
    run_id = run["id"]
    events = store.get_events_by_kinds(run_id, ("node_model_updated",))
    editable = run.get("archived_at") is None and run["status"] not in (RunStatus.COMPLETED.value, RunStatus.SUPERSEDED.value)
    settled = (TaskStatus.PASSED.value, TaskStatus.FAILED.value, TaskStatus.SKIPPED.value)

    def chosen(node_kind: str, target_id: str) -> dict[str, str | None]:
        models = diagnosis.node_models(events, node_kind, target_id)
        return {key: getattr(models, key) for key in diagnosis.NODE_MODEL_FIELDS[node_kind]}

    return {
        "run_id": run_id,
        "editable": editable,
        "tasks": [
            {"id": task["id"], "title": task["title"], "milestone_id": task["milestone_id"], "status": task["status"],
             "editable": editable and task["status"] in (TaskStatus.PENDING.value, TaskStatus.COOLDOWN.value), **chosen("task", task["id"])}
            for task in store.get_tasks(run_id)
        ],
        "milestones": [
            {"id": milestone["id"], "title": milestone["title"], "status": milestone["status"],
             "editable": editable and milestone["status"] not in settled, **chosen("milestone", milestone["id"])}
            for milestone in store.get_milestones(run_id)
        ],
        "options": _node_model_options(store, run_id, cfg, snapshot),
    }


def _post_workspace_init_git_locked(server: _CanvasHTTPServer) -> _JsonResponse:
    repo = server.repo_path
    info = _workspace_info(repo)
    created = not info["is_git_repo"]
    if not created:
        if not info["has_commits"]:  # an earlier init left no commit: repair in place, no re-init
            error = _make_first_commit(repo)
            if error:
                return 500, {"error": error}
        return 200, {**_workspace_info(repo), "created": False}
    init = _git(repo, "init", "-b", "main")
    if init is not None and init.returncode != 0:  # git < 2.28 has no -b
        init = _git(repo, "init")
        if init is not None and init.returncode == 0:
            init = _git(repo, "symbolic-ref", "HEAD", "refs/heads/main")
    if init is None or init.returncode != 0:
        detail = "git is not available" if init is None else (init.stderr or init.stdout).strip()
        return 500, {"error": f"git init failed: {detail}"}
    error = _make_first_commit(repo)
    if error:
        return 500, {"error": error}
    return 200, {**_workspace_info(repo), "created": created}


def _validate_workspace_path(raw: str) -> Path:
    if any(char in raw for char in "\0\r\n"):
        raise _BadRequest("path must not contain NUL or newline characters")
    candidate = Path(raw).expanduser()
    if not candidate.is_absolute():
        raise _BadRequest("path must be absolute")
    try:
        repo = candidate.resolve()
        is_dir = repo.is_dir()
    except (OSError, RuntimeError, ValueError) as exc:
        raise _BadRequest(f"path could not be resolved: {exc}") from exc
    if not is_dir:
        raise _BadRequest("path must be an existing directory")
    return repo


def _switch_workspace_locked(
    server: _CanvasHTTPServer, target: Path, *, include_config_default: bool = False, create: bool = False,
) -> _JsonResponse:
    """Rebind the workspace under the caller's launch and configuration locks."""
    with server._background_approvals_lock:
        if any(repo == server.repo_path for repo, _, _ in server._background_approvals):
            raise ActiveRunError("A final approval is running in the background for this repository")
    with server.store._connect() as conn:
        if server.store._live_background_approvals(conn):
            raise ActiveRunError("A final approval is running in the background for this repository")
    explicit = web_workspace_create.initialize(target) if create else getattr(server, "explicit_config_path", None)
    try:
        loader = HotReloadConfig(find_config_path(target, explicit))
        # Runs live in the workspace's own state DB, so the store and config follow the target.
        store = StateStore(target / loader.current.daemon.db_path, workspace=target)
    except (FileNotFoundError, OSError, sqlite3.Error, ValueError) as exc:
        raise _BadRequest(f"Workspace state could not be opened: {exc}") from exc
    config_path = loader.path if include_config_default else None
    info = _workspace_info(target, config_path=config_path)
    if create and not info["has_commits"]:
        raise OSError("Could not verify the first commit")
    if info["is_git_repo"]:
        ensure_runtime_excluded(target, loader.current)
    server.repo_path = target
    server.loader = loader
    server.store = store
    server.workspace_generation += 1
    return 200, {**info, "generation": server.workspace_generation}


def _current_workspace_info(server: _CanvasHTTPServer) -> dict[str, Any]:
    with server.config_lock:
        repo, generation, config_path = server.repo_path, server.workspace_generation, server.loader.path
    return {**_workspace_info(repo, config_path=config_path), "generation": generation}


@dataclass(frozen=True)
class _PreparedDoctorRole:
    config: BatonConfig
    probe: _ProviderProbe
    credentials_path: Path
    provider: str | None
    role: str | None
    model: str | None


def _post_doctor_role_locked(
    server: _CanvasHTTPServer, body: dict[str, Any],
) -> tuple[Literal[200], _PreparedDoctorRole]:
    provider = _text_field(body, "provider", default="").strip() or None
    role = _text_field(body, "role", default="").strip() or None
    model = _text_field(body, "model", default="").strip() or None
    if provider is None and role is None:
        raise _BadRequest("Provide a provider or role")
    return 200, _PreparedDoctorRole(
        server.loader.current, server.provider_probe, server.credentials_path, provider, role, model,
    )


def _run_doctor_role(prepared: _PreparedDoctorRole) -> tuple[int, credentials.ProbeResult]:
    result = prepared.probe(
        prepared.config, provider=prepared.provider, role=prepared.role, model=prepared.model,
        credentials_path=prepared.credentials_path,
    )
    return 200, result


@dataclass(frozen=True)
class _PreparedCliRegistryScan:
    repo_path: Path
    config: BatonConfig
    credentials_path: Path
    force: bool = False


def _post_cli_registry_scan_locked(
    server: _CanvasHTTPServer, repo_path: Path, force: bool = False,
) -> tuple[Literal[200], _PreparedCliRegistryScan]:
    return 200, _PreparedCliRegistryScan(repo_path, server.loader.current, server.credentials_path, force)


def _run_cli_registry_scan(prepared: _PreparedCliRegistryScan) -> _JsonResponse:
    max_age = 0.0 if prepared.force else studio_settings.cli_scan_max_age_sec(prepared.credentials_path)
    if prepared.force:
        # A runtime installed by hand from its download page only shows up once PATH is reread.
        cli_registry.refresh_windows_path()
        cli_registry.invalidate_scan_cache()
    registry = cli_registry.load_cli_registry()
    scan = cli_registry.scan_host_clis(prepared.repo_path, prepared.config, prepared.credentials_path,
                                       registry=registry, max_age_sec=max_age)
    # Computed after reading the scan cache and never stored in it: key readiness and prerequisites can
    # change without a rescan (a saved key, a refreshed PATH). Everything below shares one reading.
    from . import dsh_profiles

    facts = (scan, prepared.config, credentials.read_dsh_credential_refs())
    drivers = cli_registry.drivers_by_id(registry)
    discovered = {p.vibe_provider_id: p for p in dsh_profiles.discover_dsh_providers()}
    keys_needed = cli_registry.driver_keys_needed(*facts, drivers=drivers, discovered=discovered)
    ready = cli_registry.lineup_ready_providers(*facts, drivers=drivers, discovered=discovered)
    lineup = cli_registry.build_recommended_lineup(
        *facts, drivers=drivers, discovered=discovered, ready=ready, keys_needed=keys_needed)
    return 200, {
        "scan": {**scan, "drivers": [{**entry, "keys_needed": keys_needed.get(entry["id"], [])}
                                     for entry in scan["drivers"]]},
        "lineup": {**lineup, "providers_ready": ready},
        "prereqs": cli_registry.prereq_status(registry),
        "provider_display_names": dsh_profiles.discovered_dsh_display_names(discovered=discovered),
    }


def _scan_launch_host(repo: Path, config: BatonConfig, credentials_path: Path) -> cli_registry.CliScanResult:
    """Use the registry cache so tool refreshes and sign-in also update launch readiness."""
    max_age = studio_settings.cli_scan_max_age_sec(credentials_path)
    registry = cli_registry.load_cli_registry()
    if max_age > 0:
        drivers = registry["drivers"]
        http_keys, keys_present = cli_registry._scan_keys(drivers, config, credentials_path)
        key = (
            str(credentials_path),
            tuple((driver["id"], cli_registry.resolve_cli_binary(driver["binary"])) for driver in drivers),
            frozenset(keys_present), frozenset(http_keys),
        )
        with cli_registry._SCAN_CACHE_LOCK:
            cached = cli_registry._SCAN_CACHE.get(key)
        if cached is not None and time.monotonic() - cached[0] <= max_age:
            return deepcopy(cached[1])
    return cli_registry.scan_host_clis(repo, config, credentials_path, registry=registry, max_age_sec=max_age)


@dataclass(frozen=True)
class _RunReadWorkspace:
    store: StateStore
    repo: Path
    loader: HotReloadConfig


class _HandoffReadStore(run_queries.ReadOnlyRunStore):
    """Use the initialized store without reaping executor locks while reading failure facts."""

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        return handoff._read_run(self, run_id)


@dataclass(frozen=True)
class _BackgroundApproval:
    thread: threading.Thread
    stash_sha: str | None


class _CanvasHTTPServer(ThreadingHTTPServer):
    startup_runtime: dict | None = None
    startup_proof: str = ""
    allow_reuse_address = sys.platform != "win32"
    # The default backlog of 5 refuses connections when several Studio tabs open at once.
    request_queue_size = 128

    repo_path: Path
    loader: HotReloadConfig
    store: StateStore
    static_dir: Path
    daemon_spawner: Callable[[Path, Path, str], int] | None
    credentials_path: Path
    assistant_config_path: Path
    assistant_profile_path: Path
    notifier: AttentionNotifier
    provider_probe: _ProviderProbe
    provider_probe_cache: _ProviderProbeCache
    pricing_fetcher: pricing.PricingFetcher | None
    cli_model_probe: Callable[[], model_catalog.CliModels]
    folder_picker: Callable[[Path], str | None] | None
    remote_auth: web_auth.RemoteAuthManager
    exit_on_disconnect_sec: float | None
    restart_spawner: Callable[[Path, int], None] | None

    def server_bind(self) -> None:
        # On Windows SO_REUSEADDR lets a second server bind the same port while the old process keeps traffic;
        # SO_EXCLUSIVEADDRUSE ensures port collisions fail cleanly instead of serving stale bundles.
        if sys.platform == "win32" and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()

    def __init__(self, address: tuple[str, int]) -> None:
        self.shutdown_event = threading.Event()
        self.card_registry = CardRegistry()
        self.assistant_sessions = SessionRegistry(on_remove=self.card_registry.reap_session)
        self.assistant_quota = web_opencode.QuotaCache()
        self.assistant_agy_quota = agy_quota.AGY_QUOTA_CACHE
        self.assistant_pty_quota = pty_quota_probe.PTY_QUOTA_CACHE
        self.assistant_cooldowns: dict[tuple[Path, str], float] = {}
        self.config_lock = threading.Lock()
        self.upgrade_slots = {}
        self.workspace_generation = 1
        self._launch_lock = threading.Lock()
        self._background_approvals_lock = threading.Lock()
        self._background_approvals: dict[tuple[Path, str, str], _BackgroundApproval] = {}
        self._lifecycle_lock = threading.Lock()
        self._client_lifecycle_lock = threading.Lock()
        self._active_stream_clients = 0
        self._had_stream_client = False
        self._last_client_disconnected_at: float | None = None
        self._restart_requested = False
        self._shown_lineup_corrections: dict[Path, set[tuple[int, int, tuple[tuple[str, str, str, str, str], ...]]]] = {}
        self._serving = False
        self.exit_on_disconnect_sec = None
        self.restart_spawner = None
        super().__init__(address, _CanvasRequestHandler)

    def _note_stream_connected(self) -> None:
        with self._client_lifecycle_lock:
            self._active_stream_clients += 1
            self._had_stream_client = True
            self._last_client_disconnected_at = None

    def _note_stream_disconnected(self) -> None:
        with self._client_lifecycle_lock:
            self._active_stream_clients = max(0, self._active_stream_clients - 1)
            if self._active_stream_clients == 0:
                self._last_client_disconnected_at = monotonic()

    def _has_background_approvals(self) -> bool:
        with self._background_approvals_lock:
            return bool(self._background_approvals)

    def _should_auto_exit_on_disconnect(self) -> bool:
        grace = self.exit_on_disconnect_sec
        if grace is None or self._has_background_approvals():
            return False
        with self._client_lifecycle_lock:
            return (
                self._had_stream_client
                and self._active_stream_clients == 0
                and not self._restart_requested
                and self._last_client_disconnected_at is not None
                and (monotonic() - self._last_client_disconnected_at) >= grace
            )

    def join_background_approvals(self, timeout: float | None = None) -> None:
        deadline = None if timeout is None else monotonic() + timeout
        with self._background_approvals_lock:
            threads = [entry.thread for entry in self._background_approvals.values() if entry.thread.ident is not None]
        for thread in threads:
            thread.join(None if deadline is None else max(0, deadline - monotonic()))

    def _ensure_no_local_background_approval(self, run_id: str, *, repo_path: Path | None = None) -> None:
        with self._background_approvals_lock:
            if any(repo == (repo_path or self.repo_path) and active_run == run_id
                   for repo, active_run, _ in self._background_approvals):
                raise ActiveRunError(f"Run {run_id} has a final approval running in the background")

    def _release_approval(
        self, repo: Path, store: StateStore, run_id: str, token: str, approval_id: str | None,
    ) -> None:
        _retry_approval_write(partial(store.release_run_execution, run_id, token))
        if approval_id is not None:
            with self._background_approvals_lock:
                self._background_approvals.pop((repo, run_id, approval_id), None)

    def _run_background_approval(
        self, repo: Path, store: StateStore, run_id: str, token: str, approval_id: str,
        stashed: dict[str, Any] | None, continue_approval: Callable[[], dict[str, Any]],
    ) -> None:
        try:
            try:
                continue_approval()
            except BaseException as exc:
                _record_background_approval_failure(repo, store, run_id, approval_id, stashed, exc)
            else:
                _set_session_stage_in(repo, run_id, "signoff")
        except BaseException:
            traceback.print_exc()
        finally:
            try:
                self._release_approval(repo, store, run_id, token, approval_id)
            except Exception:
                traceback.print_exc()

    def provider_checks(
        self, config: BatonConfig, providers: Iterable[str], *, wait_for_cold: bool = True
    ) -> dict[str, credentials.ProbeResult]:
        return self.provider_probe_cache.check(config, providers, self.credentials_path, self.provider_probe,
                                               wait_for_cold=wait_for_cold)

    def credentials_write_path(self) -> Path:
        path = self.credentials_path.resolve()
        if path.is_relative_to(self.repo_path):
            raise ValueError("Credentials must be stored outside the repository")
        name = path.name.lower()
        if name == "baton.toml" or name.endswith(".baton.json"):
            raise ValueError("Credentials require a dedicated local store")
        return path

    def serve_forever(self, poll_interval: float = 0.5) -> None:
        try:
            with self._lifecycle_lock:
                if self.shutdown_event.is_set():
                    return
                self._serving = True
            super().serve_forever(poll_interval)
        finally:
            with self._lifecycle_lock:
                self._serving = False
                self.shutdown_event.set()

    def shutdown(self) -> None:
        # BaseServer.shutdown blocks until its serving loop exits.
        with self._lifecycle_lock:
            self.shutdown_event.set()
            serving = self._serving
        if serving:
            super().shutdown()


class _CanvasRequestHandler(BaseHTTPRequestHandler):
    server: _CanvasHTTPServer

    def handle_one_request(self) -> None:
        self._headers_sent = False
        self._json_body: bytes | None = None
        super().handle_one_request()

    def send_response(self, code: int, message: str | None = None) -> None:
        super().send_response(code, message)
        self._headers_sent = True
        # Same-origin checks cannot stop clickjacking, so no other site may frame Studio.
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Content-Security-Policy", "frame-ancestors 'none'")
        self.send_header("X-Content-Type-Options", "nosniff")

    def log_request(self, code: int | str = "-", size: int | str = "-") -> None:
        # Polling and SSE would print an access line every few seconds; keep failures unless VIBEBATON_ACCESS_LOG=1.
        if os.environ.get("VIBEBATON_ACCESS_LOG") == "1" or (isinstance(code, int) and code >= 400):
            self.log_message('"%s" %s %s', self.requestline, code, size)

    def log_message(self, format: str, *args: Any) -> None:
        # Access lines and error messages quoting a bad request line both pass through here.
        super().log_message(format, *(_redact_login_codes(arg) if isinstance(arg, str) else arg for arg in args))

    def _send_cors_headers(self) -> None:
        # Never a wildcard: only this server's own origin (or a listed dev origin) may read responses or pass a preflight.
        origin = self.headers.get("Origin")
        if not (self._host_allowed() and _allowed_origin(origin, self.headers.get("Host"))):
            return
        self.send_header("Access-Control-Allow-Origin", origin)
        self.send_header("Vary", "Origin")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, PUT, PATCH, DELETE, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")

    def _host_allowed(self) -> bool:
        """Reject DNS-rebinding requests whose Host is not loopback (or the explicitly bound host)."""
        host = self.headers.get("Host")
        if not host:
            return False
        try:
            hostname = urlsplit("//" + host).hostname
        except ValueError:
            return False
        if _is_loopback_hostname(hostname):
            return True
        if hostname is None:
            return False
        if self.server.remote_auth.is_enabled():
            return True
        normalized_host = hostname.lower().rstrip(".")
        allowed_bounds = {
            str(self.server.server_address[0]).strip().strip("[]").lower().rstrip("."),
            str(getattr(self.server, "bound_host", "")).strip().strip("[]").lower().rstrip("."),
        } - {"", "0.0.0.0", "::"}
        return normalized_host in allowed_bounds

    def _from_network_while_off(self) -> bool:
        """Whether another computer is asking although remote access is off.

        Turning it off ends pairing too, but the socket keeps its 0.0.0.0 bind until a restart, and any LAN
        peer can claim a loopback Host. A proxy the user runs on this computer still connects from loopback.
        """
        return (
            not web_auth.is_loopback_ip(self._client_ip())
            and not self.server.remote_auth.is_enabled()
            and os.environ.get("VIBEBATON_ALLOW_REMOTE") != "1"
        )

    def _forbidden_reason(self) -> str | None:
        if self._from_network_while_off():
            return "Remote access is off"
        if not self._host_allowed():
            return "Host header is not a loopback address"
        origin = self.headers.get("Origin")
        request_host = self.headers.get("Host")
        sec_fetch_site = (self.headers.get("Sec-Fetch-Site") or "").strip().lower()
        if self.command in {"POST", "PUT", "PATCH", "DELETE", "OPTIONS"}:
            if origin is not None and not _allowed_origin(origin, request_host):
                return "Cross-origin requests are not allowed"
            if sec_fetch_site == "cross-site" and not (origin and _allowed_origin(origin, request_host)):
                return "Cross-origin requests are not allowed"
        elif self.command == "GET" and sec_fetch_site == "cross-site" and not _allowed_origin(origin, request_host):
            try:
                path = unquote(urlsplit(self.path).path)
            except ValueError:
                path = ""
            if path == "/api" or path.startswith("/api/"):
                return "Cross-origin requests are not allowed"
        return None

    def _send_bytes(
        self,
        status: int,
        content_type: str,
        body: bytes,
        *,
        cors: bool = False,
        extra_headers: Mapping[str, str] | None = None,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        if extra_headers:
            for name, value in extra_headers.items():
                self.send_header(name, value)
        if cors:
            self._send_cors_headers()
        self.end_headers()
        self.wfile.write(body)

    def _send_json(
        self,
        status: int,
        payload: Mapping[str, Any] | list[credentials.CredentialStatus],
        *,
        extra_headers: Mapping[str, str] | None = None,
    ) -> None:
        data = dict(payload) if isinstance(payload, Mapping) else payload
        self._send_bytes(
            status,
            "application/json",
            json.dumps(data).encode("utf-8"),
            cors=True,
            extra_headers=extra_headers,
        )

    def _client_ip(self) -> str:
        raw_ip = self.client_address[0] if self.client_address else ""
        return web_auth.normalize_ip_address(str(raw_ip))

    def _is_loopback_direct(self) -> bool:
        if not web_auth.is_loopback_ip(self._client_ip()):
            return False
        if any(self.headers.get(name) is not None for name in _RELAY_HEADERS):
            return False
        host = self.headers.get("Host")
        if not host:
            return False
        try:
            hostname = urlsplit("//" + host).hostname
        except ValueError:
            return False
        return _is_loopback_hostname(hostname)

    def _is_trusted_local_request(self) -> bool:
        if not self._is_loopback_direct():
            return False
        if not self.server.remote_auth.is_enabled():
            return True
        session = self._current_remote_session()
        return session is not None and session["kind"] == "desktop"

    def _effective_client_ip(self) -> str:
        client_ip = self._client_ip()
        if web_auth.is_loopback_ip(client_ip):
            get_all = getattr(self.headers, "get_all", None)
            raw_values = (get_all("X-Forwarded-For") or []) if callable(get_all) else [self.headers.get("X-Forwarded-For") or ""]
            candidates = [part.strip() for header in raw_values for part in str(header).split(",") if part.strip()]
            if candidates:
                candidate = web_auth.normalize_ip_address(candidates[-1])
                try:
                    ipaddress.ip_address(candidate)
                    return candidate
                except ValueError:
                    return client_ip
        return client_ip

    def _is_https_request(self) -> bool:
        if web_auth.is_loopback_ip(self._client_ip()):
            xfp = (self.headers.get("X-Forwarded-Proto") or "").split(",", 1)[0].strip().lower()
            if xfp == "https":
                return True
        return False

    def _transport_allowed(self) -> bool:
        if self._is_loopback_direct() or self._is_https_request():
            return True
        if web_auth.is_tailscale_host_or_ip(self._effective_client_ip()):
            return True
        return self.server.remote_auth.allow_plaintext_lan

    def _remote_auth_required(self) -> bool:
        return self.server.remote_auth.is_enabled() and not self._is_trusted_local_request()

    def _stream_access_revoked(self) -> bool:
        if not self.server.remote_auth.is_enabled():
            return not self._is_loopback_direct() and os.environ.get("VIBEBATON_ALLOW_REMOTE") != "1"
        if self._remote_auth_required():
            return not self._transport_allowed() or self._current_remote_session() is None
        return False

    def _cookie_token(self) -> str | None:
        # Cookies are kept per host, not per port, so other local apps add theirs to this header.
        # Read only our pair; browsers list our Path=/ cookie after same-named ones with longer paths.
        # A client may also split cookies over several Cookie headers.
        token = None
        for raw_cookie in self.headers.get_all("Cookie") or []:
            for pair in raw_cookie.split(";"):
                name, sep, value = pair.partition("=")
                if sep and name.strip() == web_auth.COOKIE_NAME:
                    token = value.strip().strip('"')
        return token

    def _current_remote_session(self) -> dict[str, Any] | None:
        return self.server.remote_auth.verify_session_token(self._cookie_token())

    def _discard_request_body(self) -> None:
        """Take in a small body of a request that is about to be refused, then close the connection.

        Answering while the client is still sending can reset the connection on Windows; the client
        then sees a network error instead of the refusal.
        """
        self.close_connection = True
        try:
            remaining = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            return
        if not 0 < remaining <= _REFUSED_BODY_MAX_BYTES:
            return
        previous_timeout = self.connection.gettimeout()
        self.connection.settimeout(_REFUSED_BODY_TIMEOUT_SEC)
        try:
            while remaining > 0:
                chunk = self.rfile.read1(remaining)
                if not chunk:
                    break
                remaining -= len(chunk)
        except OSError:
            pass
        finally:
            self.connection.settimeout(previous_timeout)

    def _receive_json_body(self) -> bytes:
        """Take in the declared JSON body once; empty when the request has none.

        A stalled client may take _BODY_READ_TIMEOUT_SEC, so call this before a lock other requests need.
        """
        if self._json_body is not None:
            return self._json_body
        # http.server does not decode chunked bodies; reading one as empty could turn a targeted revoke into
        # revoke-all, so refuse it before any handler acts on the request.
        if "Transfer-Encoding" in self.headers and "Content-Length" not in self.headers:
            raise _BodyReadError(411, "Send the JSON body with a Content-Length header", code="LENGTH_REQUIRED")
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError as exc:
            raise _BadRequest("Invalid Content-Length") from exc
        if length < 0:
            raise _BadRequest("Invalid Content-Length")
        if length > _MAX_JSON_BODY_BYTES:
            raise _BodyReadError(413, f"JSON request exceeds {_MAX_JSON_BODY_BYTES} bytes")
        if length == 0:
            self._json_body = b""
            return self._json_body
        # Requiring application/json forces a CORS preflight for any browser-originated request.
        if self.headers.get_content_type() != "application/json":
            raise _UnsupportedMediaType("Content-Type must be application/json")

        body = bytearray()
        previous_timeout = self.connection.gettimeout()
        deadline = time.monotonic() + _BODY_READ_TIMEOUT_SEC
        try:
            while len(body) < length:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError()
                self.connection.settimeout(min(remaining, previous_timeout) if previous_timeout else remaining)
                chunk = self.rfile.read1(min(length - len(body), 64 * 1024))
                if not chunk:
                    raise _BadRequest("Incomplete JSON request body")
                body.extend(chunk)
        except TimeoutError as exc:
            raise _BodyReadError(408, "Timed out reading JSON request body") from exc
        finally:
            self.connection.settimeout(previous_timeout)
        self._json_body = bytes(body)
        return self._json_body

    def _read_json_body(
        self,
        *,
        optional: bool = False,
        parse_float: Callable[[str], float | Decimal] = _parse_finite_float,
    ) -> dict[str, Any]:
        body = self._receive_json_body()
        if not body:
            if optional:
                if self.headers.get("Content-Type") is not None and self.headers.get_content_type() != "application/json":
                    raise _UnsupportedMediaType("Content-Type must be application/json")
                return {}
            raise _BadRequest("A JSON request body is required")
        try:
            payload = _load_json(body, parse_float=parse_float)
        except InvalidOperation as exc:
            raise _BadRequest("JSON number is outside the supported range") from exc
        except (ValueError, RecursionError) as exc:
            raise _BadRequest(f"Invalid JSON request body: {exc}") from exc
        if not isinstance(payload, dict):
            raise _BadRequest("Request body must be a JSON object")
        return payload

    def do_OPTIONS(self) -> None:
        reason = self._forbidden_reason()
        if reason is not None:
            self._send_json(403, {"error": reason})
            return
        self.send_response(204)
        self._send_cors_headers()
        self.end_headers()

    def _dispatch(self) -> None:
        try:
            reason = self._forbidden_reason()
            if reason is not None:
                # With remote access off, the Host guard can reject desktop login before routing.
                refusal = {"error": reason}
                if (
                    self.command == "POST"
                    and unquote(self.path.partition("?")[0]) == _DESKTOP_LOGIN_PATH
                    and not self._is_loopback_direct()
                ):
                    self._discard_request_body()
                    refusal["code"] = "LOCAL_DESKTOP_ONLY"
                self._send_json(403, refusal)
                return
            try:
                target = urlsplit(self.path)
            except ValueError as exc:
                raise _BadRequest("Invalid request path") from exc
            path = unquote(target.path)
            for method, pattern, handler_name in ROUTES:
                if self.command != method:
                    continue
                match = pattern.fullmatch(path)
                if match is None:
                    continue
                if handler_name in _LOCAL_DESKTOP_ONLY_HANDLERS and not self._is_trusted_local_request():
                    self._discard_request_body()
                    self._send_json(
                        403,
                        {
                            "error": "This action is restricted to the local desktop Studio.",
                            "code": "LOCAL_DESKTOP_ONLY",
                        },
                    )
                    return
                # Exempt routes are decided before any session lookup.
                if (
                    handler_name
                    not in (
                        "_get_health",
                        "_get_remote_auth_session",
                        "_post_remote_auth_login",
                        "_post_remote_auth_desktop_login",
                        "_post_remote_auth_logout",
                    )
                    and self._remote_auth_required()
                ):
                    if not self._transport_allowed():
                        self._send_json(
                            403,
                            {
                                "error": "Plaintext LAN HTTP is disabled in Desktop Settings.",
                                "code": "PLAINTEXT_LAN_DISABLED",
                            },
                        )
                        return
                    if self._current_remote_session() is None:
                        self._send_json(401, {"error": "Authentication required", "code": "AUTH_REQUIRED"})
                        return
                # Run reads and writes and Sign-Off workspace actions can carry the source identity.
                run_route = path == "/api/runs" or path.startswith("/api/runs/")
                expected = (_expected_workspace_query(target.query)
                            if run_route or path in ("/api/workspace/open", "/api/workspace/stash/restore", "/api/briefing") else None)
                self._run_expected = expected
                handler = getattr(self, handler_name)
                if handler_name == "_get_run_stream":
                    self._get_run_stream(expected)
                elif handler_name == "_post_run_resolve":
                    with self._queued_run_action(match.group(1)) as observed:
                        handler(*match.groups(), observed_event_id=observed)
                elif handler_name in _SELF_GUARDED_WORKSPACE_HANDLERS:
                    handler(*match.groups())
                elif method == "GET" and run_route:
                    # Keep the verified data source while building and sending the response outside the lock.
                    with self.server.config_lock:
                        self._check_run_workspace(expected)
                        workspace = _RunReadWorkspace(self.server.store, self.server.repo_path, self.server.loader)
                    handler(workspace, *match.groups())
                elif expected is not None or handler_name in (
                    "_post_run_retry", "_post_run_handoff", "_post_run_finalize",
                    "_post_run_request_changes", "_put_run_node_models", "_preview_node_models",
                    "_post_run_rollback", "_post_run_stop_and_replan", "_post_run_confirm_criterion_binding",
                    "_post_run_archive", "_post_run_unarchive",
                    "_post_workspace_stash_restore",
                ):
                    if method != "GET":
                        self._receive_json_body()
                    with self.server._launch_lock:
                        self._check_run_workspace(expected)
                        handler(*match.groups())
                else:
                    handler(*match.groups())
                return
            if self.command == "GET" and path != "/api" and not path.startswith("/api/"):
                self._serve_static(target.path, path)
            else:
                self._send_json(404, {"error": "Route not found"})
        except _UnknownRun as exc:
            self._send_run_not_found(str(exc))
        except _BodyReadError as exc:
            self.close_connection = True
            self._send_json(exc.status, {"error": str(exc), **({"code": exc.code} if exc.code else {})})
        except _UnsupportedMediaType as exc:
            self._send_json(415, {"error": str(exc)})
        except (_BadRequest, diagnosis.DiagnosisError) as exc:
            self._send_json(400, {"error": str(exc)})
        except (
            _SessionIOError, _LineageError, DecisionConflictError, RunTerminalError, ActiveRunError, RunNotFailedError,
            GitError,
            handoff.HandoffConflictError,
        ) as exc:
            mapped = _error_body(exc, self.server.store)
            assert mapped is not None
            self._send_json(*mapped)
        except Exception:
            traceback.print_exc()
            self.close_connection = True
            if not self._headers_sent:
                self._send_json(500, {"error": "Internal server error"})

    do_GET = _dispatch
    do_POST = _dispatch
    do_PUT = _dispatch
    do_PATCH = _dispatch
    do_DELETE = _dispatch

    def _get_health(self) -> None:
        headers = ({studio_startup.LAUNCH_HEADER: self.server.startup_proof}
                   if self.server.startup_proof and self._is_loopback_direct() else None)
        if self._remote_auth_required():
            transport_ok = self._transport_allowed()
            session = self._current_remote_session() if transport_ok else None
            if session is None:
                self._send_json(
                    401,
                    {
                        "status": "auth_required",
                        "auth_required": True,
                        "authenticated": False,
                        "transport_allowed": transport_ok,
                    },
                    extra_headers=headers,
                )
                return
        with self.server.config_lock:
            repo = self.server.repo_path
            store = self.server.store
            loader = self.server.loader
            config = _config_roles_payload(loader.current, loader.path, self.server.credentials_path)
        payload: dict[str, Any] = {
            "status": "ok",
            "mode": "local",
            "version": __version__,
            "repo": str(repo),
            **config,
            "quotas": store.get_all_quotas(),
        }
        if self._is_loopback_direct():
            payload["system_animates"] = studio_startup.system_animates()
        if self._remote_auth_required():
            payload["remote_auth"] = {
                "enabled": self.server.remote_auth.is_enabled(),
                "is_remote": True,
                "allow_remote_finalize": self.server.remote_auth.allow_remote_finalize,
                "allow_remote_launch": self.server.remote_auth.allow_remote_launch,
            }
        self._send_json(200, payload, extra_headers=headers)

    def _get_remote_auth_session(self) -> None:
        if not self._remote_auth_required():
            self._send_json(
                200,
                {
                    "auth_required": False,
                    "authenticated": True,
                    "transport_allowed": True,
                    "is_remote": not self._is_trusted_local_request(),
                    "allow_remote_finalize": True,
                },
            )
            return
        transport_ok = self._transport_allowed()
        session = self._current_remote_session() if transport_ok else None
        self._send_json(
            200,
            {
                "auth_required": True,
                "authenticated": session is not None,
                "transport_allowed": transport_ok,
                "is_remote": True,
                "allow_remote_finalize": self.server.remote_auth.allow_remote_finalize if session is not None else False,
                "session": session,
            },
        )

    def _read_login_body(self) -> tuple[str, str]:
        payload = self._read_json_body()
        code = payload.get("code")
        if not isinstance(code, str) or not code.strip():
            raise _BadRequest("code must be a non-empty string")
        label = payload.get("device_label", "")
        if not isinstance(label, str):
            raise _BadRequest("device_label must be a string")
        return code, label

    def _send_login_rate_limit(self, exc: web_auth.AuthRateLimitedError) -> None:
        self._send_json(
            429,
            {"error": str(exc), "code": "AUTH_RATE_LIMITED", "retry_after_sec": exc.retry_after_sec,
             "code_rejected": exc.code_rejected},
            extra_headers={"Retry-After": str(exc.retry_after_sec)},
        )

    def _send_login_success(self, raw_token: str, meta: dict[str, Any]) -> None:
        cookie = self.server.remote_auth.format_session_cookie(raw_token, secure=self._is_https_request())
        self._send_json(200, {"authenticated": True, "session": meta}, extra_headers={"Set-Cookie": cookie})

    def _post_remote_auth_login(self) -> None:
        if not self._transport_allowed():
            self._send_json(
                403,
                {
                    "error": "Plaintext LAN HTTP is disabled in Desktop Settings.",
                    "code": "PLAINTEXT_LAN_DISABLED",
                },
            )
            return
        code, label = self._read_login_body()
        try:
            raw_token, meta = self.server.remote_auth.exchange_pairing_code(
                code,
                client_ip=self._effective_client_ip(),
                device_label=label,
            )
        except web_auth.AuthRateLimitedError as exc:
            self._send_login_rate_limit(exc)
            return
        except web_auth.InvalidPairingCodeError as exc:
            self._send_json(401, {"error": str(exc), "code": "INVALID_PAIRING_CODE"})
            return
        self._send_login_success(raw_token, meta)

    def _post_remote_auth_desktop_login(self) -> None:
        if not self._is_loopback_direct():
            self._discard_request_body()
            self._send_json(
                403,
                {"error": "Desktop login requires a direct loopback connection.", "code": "LOCAL_DESKTOP_ONLY"},
            )
            return
        code, label = self._read_login_body()
        try:
            raw_token, meta = self.server.remote_auth.exchange_desktop_code(
                code,
                client_ip=self._client_ip(),
                desktop_code_path=web_auth.resolve_desktop_code_path(self.server.credentials_path),
                device_label=label,
                replace_token=self._cookie_token(),
            )
        except web_auth.AuthRateLimitedError as exc:
            self._send_login_rate_limit(exc)
            return
        except web_auth.InvalidDesktopCodeError as exc:
            self._send_json(401, {"error": str(exc), "code": "INVALID_DESKTOP_CODE"})
            return
        self._send_login_success(raw_token, meta)

    def _post_remote_auth_logout(self) -> None:
        try:
            self.server.remote_auth.revoke_session_token(self._cookie_token())
        except web_auth.CannotRevokeCurrentSessionError as exc:
            self._send_json(409, {"error": str(exc), "code": "CANNOT_REVOKE_CURRENT_SESSION"})
            return
        cookie = self.server.remote_auth.format_session_cookie("", secure=self._is_https_request(), clear=True)
        self._send_json(200, {"authenticated": False}, extra_headers={"Set-Cookie": cookie})

    def _snapshot_with_current(
        self, snapshot: dict[str, Any], *, issued_session_id: str | None = None
    ) -> dict[str, Any]:
        # The manager verifies the cookie digest and exposes only the corresponding public ID.
        current_id = issued_session_id
        if current_id is None:
            current_id = self.server.remote_auth.session_id_for_snapshot(self._cookie_token())
        for session in snapshot["sessions"]:
            session["current"] = session["session_id"] == current_id
        return snapshot

    def _get_remote_auth_config(self) -> None:
        port = int(self.server.server_address[1])
        bound_host = str(getattr(self.server, "bound_host", "127.0.0.1"))
        snapshot = self.server.remote_auth.get_config_snapshot(port=port, bound_host=bound_host)
        self._send_json(200, self._snapshot_with_current(snapshot))

    def _put_remote_auth_config(self) -> None:
        payload = self._read_json_body()
        enabled = payload.get("enabled")
        allow_plaintext_lan = payload.get("allow_plaintext_lan")
        allow_remote_finalize = payload.get("allow_remote_finalize")
        allow_remote_launch = payload.get("allow_remote_launch")
        for name, val in (
            ("enabled", enabled),
            ("allow_plaintext_lan", allow_plaintext_lan),
            ("allow_remote_finalize", allow_remote_finalize),
            ("allow_remote_launch", allow_remote_launch),
        ):
            if val is not None and not isinstance(val, bool):
                raise _BadRequest(f"{name} must be a boolean")
        port = int(self.server.server_address[1])
        bound_host = str(getattr(self.server, "bound_host", "127.0.0.1"))
        was_desktop = self._is_trusted_local_request()
        snapshot, issued = self.server.remote_auth.update_config(
            enabled=enabled,
            allow_plaintext_lan=allow_plaintext_lan,
            allow_remote_finalize=allow_remote_finalize,
            allow_remote_launch=allow_remote_launch,
            port=port,
            bound_host=bound_host,
            issue_desktop_on_enable=was_desktop,
            replace_token=self._cookie_token(),
        )
        headers = {}
        issued_session_id = None
        if issued is not None:
            raw_token, meta = issued
            headers["Set-Cookie"] = self.server.remote_auth.format_session_cookie(
                raw_token, secure=self._is_https_request()
            )
            issued_session_id = meta["session_id"]
        snapshot = self._snapshot_with_current(snapshot, issued_session_id=issued_session_id)
        self._send_json(200, snapshot, extra_headers=headers)

    def _post_remote_auth_pair(self) -> None:
        if not self.server.remote_auth.is_enabled():
            self._send_json(
                409,
                {
                    "error": "Enable remote access authentication before generating a pairing code.",
                    "code": "REMOTE_AUTH_DISABLED",
                },
            )
            return
        payload = self._read_json_body(optional=True)
        base_url = payload.get("base_url")
        if base_url is not None and not isinstance(base_url, str):
            raise _BadRequest("base_url must be a string")
        if not base_url or not base_url.strip():
            port = int(self.server.server_address[1])
            bound_host = str(getattr(self.server, "bound_host", "127.0.0.1"))
            candidates = web_auth.detect_candidate_urls(port, bound_host)
            base_url = candidates[0]["url"] if candidates else f"http://127.0.0.1:{port}"
        try:
            pairing = self.server.remote_auth.create_pairing_code(base_url)
        except web_auth.RemoteAuthDisabledError as exc:
            self._send_json(409, {"error": str(exc), "code": "REMOTE_AUTH_DISABLED"})
            return
        except ValueError as exc:
            raise _BadRequest(str(exc)) from exc
        self._send_json(200, pairing)

    def _post_remote_auth_revoke(self) -> None:
        payload = self._read_json_body(optional=True)
        session_id = payload.get("session_id")
        if session_id is not None and not isinstance(session_id, str):
            raise _BadRequest("session_id must be a string")
        token = self._cookie_token()
        try:
            removed = self.server.remote_auth.revoke_sessions(
                session_id or None, keep_token_sha256=web_auth.hash_session_token(token) if token else None
            )
        except web_auth.CannotRevokeCurrentSessionError as exc:
            self._send_json(409, {"error": str(exc), "code": "CANNOT_REVOKE_CURRENT_SESSION"})
            return
        port = int(self.server.server_address[1])
        bound_host = str(getattr(self.server, "bound_host", "127.0.0.1"))
        snapshot = self.server.remote_auth.get_config_snapshot(port=port, bound_host=bound_host)
        self._send_json(200, {"revoked": removed, **self._snapshot_with_current(snapshot)})

    def _get_presets(self) -> None:
        models = self._catalog_models()
        entries = []
        for path in presets.list_preset_paths():
            graph = presets.load_preset(path, models=models)
            entries.append((presets.summarize_preset(graph, path), graph))
        required = {provider for summary, _ in entries for provider in summary.required_providers}
        with self.server.config_lock:
            config = self.server.loader.current
        checks = self.server.provider_checks(config, required)
        try:
            statuses = credentials.list_credential_status(self.server.credentials_path)
        except (OSError, ValueError):
            statuses = []
        configured_keys = {status["provider_key"] for status in statuses if status["configured"]}
        # Recheck API-key requirements in case the cached probe predates a local key change.
        ready = {
            provider for provider, check in checks.items()
            if check["ok"] and configured_keys.issuperset(credentials.PROVIDER_KEY_MAP.get(provider, ()))
        }

        rows = []
        for summary, graph in entries:
            validation = validate_graph(graph)
            missing = [provider for provider in summary.required_providers if provider not in ready]
            rows.append(
                {
                    **summary.to_dict(),
                    "host_ready": not missing,
                    "missing_providers": missing,
                    "valid": validation.valid,
                    "errors": validation.errors,
                    "warnings": validation.warnings,
                    "graph": graph.to_dict(),
                }
            )
        self._send_json(200, {"presets": rows})

    def _get_preset(self, preset_id: str) -> None:
        try:
            summary = _find_preset(preset_id)
            graph = presets.load_preset(summary.path, models=self._catalog_models())
        except FileNotFoundError as exc:
            self._send_json(404, {"error": str(exc)})
            return
        self._send_json(
            200,
            {
                "preset": summary.to_dict(),
                "graph": graph.to_dict(),
                "validation": asdict(validate_graph(graph)),
            },
        )

    def _post_graph_validate(self) -> None:
        payload, graph = {}, None
        try:
            payload = self._read_json_body()
            if "graph" in payload:
                graph_data = payload["graph"]
            elif isinstance(payload.get("graph_json"), str):
                graph_data = _load_json(payload["graph_json"])
            else:
                raise _BadRequest("Provide a graph object or a graph_json string")
            graph = WorkflowGraph.from_dict(graph_data)
            validation = validate_graph(graph)
        except _UnsupportedMediaType:
            raise
        except (ValueError, RecursionError) as exc:
            validation = GraphValidationResult(
                valid=False, errors=[str(exc)], warnings=[], entry_nodes=[], has_cycles=False
            )
        result = asdict(validation)
        if payload.get("include_review_separation") is True:
            cfg = self.server.loader.current
            result["review_separation"] = rs.build_graph_validate_payload(
                graph if validation.valid else None, cfg.policies.review_separation,
                self._effective_lineup({}, cfg)["model_overrides"], self._catalog_models())
        self._send_json(200, result)

    def _post_graph_simulate(self) -> None:
        payload = self._read_json_body()
        try:
            if "graph" in payload:
                graph = WorkflowGraph.from_dict(payload["graph"])
            elif isinstance(payload.get("preset_id"), str):
                graph = presets.load_preset(_find_preset(payload["preset_id"]).path)
            else:
                raise ValueError("Provide a graph object or a preset_id string")
        except (FileNotFoundError, ValueError, RecursionError) as exc:
            raise _BadRequest(str(exc)) from exc

        validation = validate_graph(graph)
        if not validation.valid:
            raise _BadRequest("\n".join(validation.errors))
        scenario = payload.get("scenario")
        if not isinstance(scenario, str) or scenario not in SCENARIOS:
            raise _BadRequest(f"Unknown simulation scenario. Choose from {', '.join(SCENARIOS)}.")

        result = simulate_graph(graph, scenario).to_dict()
        self._send_json(200, {key: result[key] for key in ("status", "visited_nodes", "trace")})

    def _get_config_roles(self) -> None:
        query = parse_qs(urlsplit(self.path).query, keep_blank_values=True)
        names_only = [v for v in query.get("providers", ()) if v] == ["1"]
        with self.server.config_lock:
            config = self.server.loader.current
            workspace = dict(path=str(self.server.repo_path), generation=self.server.workspace_generation)
            if not names_only:
                payload = _config_roles_payload(config, self.server.loader.path, self.server.credentials_path)
                try:
                    legacy = "review_separation" not in _load_raw_mapping(self.server.loader.path).get("policies", {})
                except (OSError, ValueError):
                    legacy = False  # Hot reload may still be serving the previous valid config.
        if names_only:
            self._send_json(200, {"workspace": workspace, "providers": _provider_names_payload(config)})
            return
        catalog = query.get("catalog") != ["0"]
        payload.update(_budget_config_payload(self.server, config, catalog=catalog),
                       workspace=workspace, limits=asdict(config.limits),
                       role_defaults=role_defaults(config),
                       role_providers={role: [name for name in config.providers if can_do_role(config, role, name)]
                                       for role in config.roles},
                       policies=dict(approval_policy=approval_policy_of(config.policies)))
        if hasattr(config.policies, "review_separation"):
            payload["policies"].update(review_separation=config.policies.review_separation,
                                       review_separation_defaulted=legacy)
        if config.policies.subscription_only:
            payload["policies"]["subscription_only"] = True
        if config.unattended != UnattendedSettings():
            payload["unattended"] = asdict(config.unattended)
        self._send_json(200, payload)

    def _check_config_workspace_locked(self, body: Mapping[str, Any]) -> None:
        self._check_run_workspace(_expected_workspace(body))

    def _blueprint_workspace(self, payload: Mapping[str, Any]) -> tuple[Path, BatonConfig]:
        with self.server.config_lock:
            self._check_config_workspace_locked(payload)
            return self.server.repo_path, self.server.loader.current

    def _config_request(self, handle: Callable[[_CanvasHTTPServer, dict[str, Any]], _JsonResponse]) -> None:
        body = self._read_json_body()
        with self.server.config_lock:
            self._check_config_workspace_locked(body)
            result = handle(self.server, body)
        self._send_json(*result)

    def _put_config_unattended(self) -> None:
        def save(server, body):
            if not body.pop("expected_workspace", None) or body.keys() != asdict(UnattendedSettings()).keys() or any(
                type(value) is not bool for value in body.values()
            ):
                raise _BadRequest("Send expected_workspace and all three unattended switches")
            return _save_defaults(server, "unattended", body)

        self._config_request(save)

    def _post_unattended_preview(self) -> None:
        self._config_request(lambda server, body: (200, web_unattended.preview(server, body)))

    def _patch_phase_limits(self, run_id: str) -> None:
        body = self._read_json_body()
        if not self._run_expected or body.keys() != {"limits"}:
            raise _BadRequest("Send limits and expected_workspace")
        store = self.server.store
        try:
            store.update_phase_limits(run_id, body["limits"])
        except (RunTerminalError, ActiveRunError):
            raise
        except ValueError as exc:
            raise _BadRequest(str(exc)) from exc
        self._send_json(200, web_unattended.run_budget(store, run_id))

    def _post_outlier(self, run_id: str) -> None:
        if not self._run_expected or self._read_json_body():
            raise _BadRequest("Send expected_workspace and an empty object")
        self._send_json(200, web_unattended.outlier(self.server, run_id))

    def _post_config_roles(self) -> None:
        self._config_request(lambda server, body: _post_config_roles_locked(server, body))

    def _put_config_role(self, role_name: str) -> None:
        self._config_request(lambda server, body: _put_config_role_locked(server, role_name, body))

    def _put_review_separation(self) -> None:
        def save(server, body):
            value = body.get("review_separation")
            if value not in rs.POLICY_VALUES:
                raise _BadRequest("Invalid review_separation")
            return _save_defaults(server, "policies", {"review_separation": value})
        self._config_request(save)

    def _put_config_budget(self) -> None:
        self._config_request(lambda server, body: _put_config_budget_locked(server, body))

    def _put_config_limits(self) -> None:
        self._config_request(
            lambda server, body: _put_config_limits_locked(server, {k: v for k, v in body.items() if k != "expected_workspace"})
        )

    def _patch_config_limits(self) -> None:
        payload = self._read_json_body()
        changes = {key: value for key, value in payload.items() if key != "expected_workspace"}
        if not changes:
            raise _BadRequest("At least one limit is required")
        with self.server.config_lock:
            self._check_config_workspace_locked(payload)
            limits = asdict(self.server.loader.current.limits)
            result = _put_config_limits_locked(self.server, {**limits, **changes})
        self._send_json(*result)

    def _get_config_diagnosis(self) -> None:
        self._send_json(*web_diagnosis.get_diagnosis_config(self.server))

    def _put_config_diagnosis(self) -> None:
        self._send_json(*web_diagnosis.put_diagnosis_config(self.server, self._read_json_body()))

    def _get_assistant_config(self) -> None:
        self._send_json(*web_assistant.get_config(self.server))

    def _put_assistant_config(self) -> None:
        self._send_json(*web_assistant.put_config(self.server, self._read_json_body()))

    def _post_assistant_probe(self) -> None:
        self._send_json(*web_assistant.post_probe(self.server, self._read_json_body(optional=True)))

    def _get_assistant_models(self) -> None:
        self._send_json(*web_assistant.get_models(self.server))

    def _get_assistant_usage(self) -> None:
        self._send_json(*web_assistant.get_usage(self.server, parse_qs(urlsplit(self.path).query)))

    def _get_assistant_quota(self) -> None:
        local_desktop = self._is_trusted_local_request()
        self._send_json(*web_assistant.get_quota(
            self.server, parse_qs(urlsplit(self.path).query), local_desktop=local_desktop,
        ))

    def _get_assistant_chat_telemetry(self, session_id: str) -> None:
        self._send_json(*web_assistant.get_chat_telemetry(self.server, session_id, self._assistant_expected_workspace()))

    def _post_assistant_chat_compact(self, session_id: str) -> None:
        self._send_json(*web_assistant.post_chat_compact(self.server, session_id, self._read_json_body(optional=True)))

    def _post_assistant_chat(self) -> None:
        web_assistant.post_chat(self, self._read_json_body())

    def _post_assistant_chat_stop(self, session_id: str) -> None:
        self._read_json_body(optional=True)
        self._send_json(*web_assistant.post_chat_stop(self.server, session_id))

    def _post_assistant_card_confirm(self, card_id: str) -> None:
        self._read_json_body(optional=True)
        self._send_json(*web_assistant.post_card_confirm(
            self.server, card_id, local_desktop=self._is_trusted_local_request(),
        ))

    def _post_assistant_card_refresh(self, card_id: str) -> None:
        self._read_json_body(optional=True)
        self._send_json(*web_assistant.post_card_refresh(
            self.server, card_id, local_desktop=self._is_trusted_local_request(),
        ))

    def _post_assistant_card_dismiss(self, card_id: str) -> None:
        self._read_json_body(optional=True)
        self._send_json(*web_assistant.post_card_dismiss(
            self.server, card_id, local_desktop=self._is_trusted_local_request(),
        ))

    def _assistant_expected_workspace(self) -> tuple[str, int] | None:
        return _expected_workspace_query(urlsplit(self.path).query)

    def _get_assistant_memory(self) -> None:
        self._send_json(*web_assistant_memory.get_memory(self.server, self._assistant_expected_workspace()))

    def _post_assistant_memory(self) -> None:
        body = self._read_json_body()
        with self.server.config_lock:
            expected = _expected_workspace(body)
            if expected is not None and expected != (str(self.server.repo_path), self.server.workspace_generation):
                raise _LineageError("WORKSPACE_CHANGED", "The workspace changed before the memory item could be saved")
            result = _save_memory_locked(self.server, body)
        self._send_json(*result)

    def _patch_assistant_memory(self, item_id: str) -> None:
        self._send_json(*web_assistant_memory.patch_memory(self.server, item_id, self._read_json_body(optional=True)))

    def _delete_assistant_memory(self, item_id: str) -> None:
        self._send_json(*web_assistant_memory.delete_memory(self.server, item_id, self._assistant_expected_workspace()))

    def _post_assistant_memory_delete(self) -> None:
        self._send_json(*web_assistant_memory.delete_memory_batch(self.server, self._read_json_body(optional=True)))

    def _post_assistant_memory_clear(self) -> None:
        self._send_json(*web_assistant_memory.clear_memory(self.server, self._read_json_body(optional=True)))

    def _get_assistant_logs(self) -> None:
        self._send_json(*web_assistant_memory.get_logs(self.server, self._assistant_expected_workspace()))

    def _get_assistant_log(self, session_id: str) -> None:
        self._send_json(*web_assistant_memory.get_log(self.server, session_id, self._assistant_expected_workspace()))

    def _delete_assistant_log(self, session_id: str) -> None:
        self._send_json(*web_assistant_memory.delete_log(self.server, session_id, self._assistant_expected_workspace()))

    def _delete_assistant_log_record(self, session_id: str, record_id: str) -> None:
        self._send_json(*web_assistant_memory.delete_log_record(
            self.server, session_id, record_id, self._assistant_expected_workspace(),
        ))

    def _post_assistant_export(self) -> None:
        self._send_json(*web_assistant_memory.post_export(self.server, self._read_json_body(optional=True)))

    def _get_assistant_profile(self) -> None:
        locale = parse_qs(urlsplit(self.path).query).get("lang", ["en"])[0]
        self._send_json(*web_assistant_profile.get_profile(self.server, locale))

    def _put_assistant_profile(self) -> None:
        self._send_json(*web_assistant_profile.put_profile(self.server, self._read_json_body(optional=True)))

    def _post_assistant_profile_preview(self) -> None:
        self._send_json(*web_assistant.post_profile_preview(self.server, self._read_json_body()))

    def _get_pricing(self) -> None:
        with self.server.config_lock:
            settings = _workspace_pricing_settings(self.server)
        self._send_json(200, pricing.build_pricing_catalog(settings))

    def _post_pricing_sync(self) -> None:
        force = self._read_json_body(optional=True).get("force", False)
        if not isinstance(force, bool):
            raise _BadRequest("force must be a boolean")

        with self.server.config_lock:
            settings = _workspace_pricing_settings(self.server)
        result = pricing.sync_official_pricing(
            settings,
            force=force,
            fetcher=self.server.pricing_fetcher,
        )
        self._send_json(200, {**asdict(result), "catalog": pricing.build_pricing_catalog(settings)})

    def _get_models_catalog(self) -> None:
        from . import dsh_profiles

        cache_path = _model_catalog_cache_path(self.server.credentials_path)
        # The daily loop started with the Studio server refreshes the cache; a stale reply tells the UI to re-poll.
        payload = model_catalog.get_model_catalog(cache_path=cache_path)
        self._send_json(200, {**payload, "provider_display_names": dsh_profiles.discovered_dsh_display_names()})

    def _post_models_upgrades(self) -> None:
        payload = self._read_json_body()
        expected = _expected_workspace(payload)
        with self.server.config_lock:
            if expected is not None and expected != (str(self.server.repo_path), self.server.workspace_generation):
                return self._send_json(409, {"code": "WORKSPACE_CHANGED", "error": "Workspace changed"})
            config = self.server.loader.current
            lineup = self._structured_lineup(payload.get("lineup"), config)
            settings = _workspace_pricing_settings(self.server)
            dismissed = set(studio_settings.load_dismissed_model_upgrades(self.server.credentials_path))
            workspace = {"path": str(self.server.repo_path), "generation": self.server.workspace_generation}
            uses = []

        for role, provider in lineup["roles"].items():
            effective = lineup["model_overrides"][role].removeprefix(f"{provider}:")
            spec = payload["lineup"]["model_overrides"].get(role)
            if spec is None:
                spec = effective if effective.startswith(f"{provider}:") else f"{provider}:{effective}"
            uses.append(model_catalog.UpgradeUse("role", role, spec, provider, effective_spec=effective))
        seats = payload.get("panelists", [])
        if not isinstance(seats, list):
            raise _BadRequest("panelists must be an array")
        seen = set()
        for seat in seats:
            if not isinstance(seat, dict):
                raise _BadRequest("Invalid panelist")
            member, provider, spec = (_text_field(seat, key) for key in ("id", "provider", "model"))
            owner, model, _ = model_catalog.split_spec(spec, provider)
            if member in seen or owner != provider or not model.strip():
                raise _BadRequest("Duplicate panelist or invalid provider/model")
            seen.add(member)
            uses.append(model_catalog.UpgradeUse("panelist", member, spec, provider))
        scenes = payload.get("scenes", {})
        try:
            scene_mode.validate_scene_table(scenes)
        except ValueError as exc:
            raise _BadRequest(str(exc)) from exc
        # Validation deduplicates cells. The editor addresses the original indexes.
        for scene, lanes in scenes.items():
            for lane, specs in lanes.items():
                for index, spec in enumerate(specs):
                    uses.append(model_catalog.UpgradeUse("scene", f"{scene}:{lane}:{index}", spec))

        cache = _model_catalog_cache_path(self.server.credentials_path)
        snapshot = model_catalog.get_model_catalog(cache_path=cache)
        with self.server.config_lock:
            if (workspace["path"], workspace["generation"]) != (str(self.server.repo_path), self.server.workspace_generation):
                return self._send_json(409, {"code": "WORKSPACE_CHANGED", "error": "Workspace changed"})
            original, _ = _project_model_source(self.server.loader.path)
            upgrades = model_upgrades.preview(self.server, workspace, original, uses, snapshot["models"], dismissed)

        def price(provider: str, model: str) -> model_catalog.UpgradePrice | None:
            owner = config.providers.get(provider)
            rate = pricing.resolve_model_pricing(
                model, provider_pricing=owner.model_pricing if owner else None, custom_pricing=settings.custom,
                custom_path=settings.custom_path, cache_path=settings.cache_path,
            )
            if rate is None:
                return None
            return {"input_per_1m": rate.input_per_1m, "output_per_1m": rate.output_per_1m,
                    "cached_input_per_1m": rate.cached_input_per_1m}

        for upgrade in upgrades:
            upgrade["price_from"] = price(upgrade["provider"], upgrade["from_model"])
            upgrade["price_to"] = price(upgrade["provider"], upgrade["to_model"])
        self._send_json(200, {"workspace": workspace, "workspace_generation": workspace["generation"],
                              "upgrades": upgrades, "refreshing": snapshot["cache"]["refreshing"]})

    def _post_models_upgrades_dismiss(self) -> None:
        selected = _upgrade_fingerprints(self._read_json_body())
        try:
            with self.server.config_lock:
                studio_settings.dismiss_model_upgrades(self.server.credentials_path, selected)
        except (OSError, ValueError):
            self._send_json(500, {"error": "Cannot update Studio settings"})
            return
        self._send_json(200, {"ok": True})

    def _post_config_role_models(self) -> None:
        payload = self._read_json_body()
        if "expected_workspace" not in payload and "selected_slot_ids" not in payload:
            raise _BadRequest("expected_workspace is required")
        self._send_json(*apply_role_model_upgrades(self.server, payload))

    def _post_models_catalog_sync(self) -> None:
        from . import dsh_profiles

        payload = self._read_json_body(optional=True)
        background = payload.get("background", False)
        if not isinstance(background, bool):
            raise _BadRequest("background must be a boolean")
        force = payload.get("force", False)
        if not isinstance(force, bool):
            raise _BadRequest("force must be a boolean")
        cache_path = _model_catalog_cache_path(self.server.credentials_path)
        fetcher = getattr(self.server, "pricing_fetcher", None)
        kwargs: dict[str, Any] = {
            "cache_path": cache_path,
            **_catalog_probe_kwargs(self.server, include_vendor=True),
        }
        if fetcher is not None:
            kwargs["fetcher"] = fetcher
        if background:
            minutes = studio_settings.load(self.server.credentials_path)["cli_scan_cache_minutes"]
            started = model_catalog.start_background_catalog_refresh(scan_cache_minutes=minutes, **kwargs)
            self._send_json(200, {"ok": True, "started": started})
            return
        result = model_catalog.sync_model_catalog(force=force, **kwargs)
        display_names = dsh_profiles.discovered_dsh_display_names()
        catalog = result.get("catalog")
        if isinstance(catalog, dict):
            result = {**result, "catalog": {**catalog, "provider_display_names": display_names}}
        self._send_json(200, {**result, "provider_display_names": display_names})

    def _put_pricing_custom(self) -> None:
        payload = self._read_json_body(parse_float=Decimal)
        updates = _validated_pricing_updates(payload.get("updates"))

        with self.server.config_lock:
            settings = _workspace_pricing_settings(self.server)
        try:
            pricing.save_custom_pricing(settings.custom_path, updates)
        except ValueError as exc:
            raise _BadRequest(str(exc)) from exc
        except OSError as exc:
            self._send_json(500, {"error": f"Cannot save custom pricing ({exc})"})
            return
        self._send_json(200, pricing.build_pricing_catalog(settings))

    def _post_doctor_role(self) -> None:
        body = self._read_json_body()
        with self.server.config_lock:
            _, prepared = _post_doctor_role_locked(self.server, body)
        self._send_json(*_run_doctor_role(prepared))

    def _get_studio_settings(self) -> None:
        self._send_json(200, studio_settings.load(self.server.credentials_path))

    def _get_studio_storage(self) -> None:
        self._send_json(200, studio_storage.describe(self.server.credentials_path))

    def _put_studio_storage(self) -> None:
        payload = self._read_json_body()
        if len(payload) != 1 or not set(payload) <= {"default_workspace", "data_dir"}:
            raise _BadRequest("Send either default_workspace or data_dir")
        credentials_path = self.server.credentials_path
        try:
            with self.server.config_lock:
                if "default_workspace" in payload:
                    studio_storage.save_default_workspace(credentials_path, payload["default_workspace"])
                else:
                    studio_storage.move_data_dir(credentials_path, payload["data_dir"], self.server.repo_path)
        except ValueError as exc:
            raise _BadRequest(str(exc)) from exc
        except OSError as exc:
            self._send_json(500, {"error": f"The folder could not be used: {exc}"})
            return
        self._send_json(200, studio_storage.describe(credentials_path))

    def _post_studio_storage(self, action: str) -> None:
        self._read_json_body(optional=True)
        folder = self.server.credentials_path.parent
        try:
            if action == "open":
                (getattr(self.server, "path_opener", None) or _open_local_path)(folder, reveal=False)
                self._send_json(200, {"path": str(folder)})
                return
            picker = getattr(self.server, "folder_picker", None)
            start = self.server.repo_path
            # Used for the default project and for the data folder, so the title names neither.
            picked = picker(start) if picker else _pick_workspace_directory(start, "Choose Folder — VibeBaton Studio")
        except Exception as exc:
            self._send_json(500, {"error": f"Folder dialog failed: {exc}"})
            return
        self._send_json(200, {"path": picked.strip() if picked and picked.strip() else None})

    def _get_regression_settings(self) -> None:
        self._send_regression_settings(studio_settings.regression_settings(self.server.credentials_path))

    def _send_regression_settings(self, settings: dict[str, Any]) -> None:
        if self.server.startup_runtime:
            settings = {**settings, "runtime": self.server.startup_runtime}
        self._send_json(200, settings)

    def _put_regression_settings(self) -> None:
        payload = self._read_json_body()
        if set(payload) != {"enabled"}:
            raise _BadRequest("Expected only enabled")
        try:
            with self.server.config_lock:
                settings = studio_settings.save_regression_settings(self.server.credentials_path, payload["enabled"])
        except ValueError as exc:
            raise _BadRequest(str(exc)) from exc
        except OSError:
            self._send_json(500, {"error": "Regression setting could not be saved"})
            return
        self._send_regression_settings(settings)

    def _put_studio_settings(self) -> None:
        payload = self._read_json_body()
        kwargs: dict[str, object] = {}
        save_args: list[object] = []
        if "cli_scan_cache_minutes" in payload:
            save_args.append(payload.get("cli_scan_cache_minutes"))
        if "show_console_on_launch" in payload:
            kwargs["show_console_on_launch"] = payload.get("show_console_on_launch")
        if "motion_preference" in payload:
            kwargs["motion_preference"] = payload.get("motion_preference")
        try:
            with self.server.config_lock:
                settings = studio_settings.save(self.server.credentials_path, *save_args, **kwargs)
        except ValueError as exc:
            raise _BadRequest(str(exc)) from exc
        except OSError:
            self._send_json(500, {"error": "Studio settings could not be saved"})
            return
        self._send_json(200, settings)

    def _get_pty_quota_settings(self) -> None:
        self._send_json(200, studio_settings.pty_quota_probe_settings(self.server.credentials_path))

    def _put_pty_quota_settings(self) -> None:
        payload = self._read_json_body()
        unknown = sorted(set(payload) - {"enabled", "auto_probe", "interval_minutes"})
        if unknown:
            raise _BadRequest(f"Unknown PTY quota setting(s): {', '.join(unknown)}")
        if not payload:
            raise _BadRequest("At least one PTY quota setting must be provided")
        kwargs: dict[str, object] = {}
        for key in ("enabled", "auto_probe", "interval_minutes"):
            if key in payload:
                kwargs[key] = payload[key]
        try:
            with self.server.config_lock:
                settings = studio_settings.save_pty_quota_probe_settings(
                    self.server.credentials_path, **kwargs,
                )
        except ValueError as exc:
            raise _BadRequest(str(exc)) from exc
        except OSError:
            self._send_json(500, {"error": "PTY quota settings could not be saved"})
            return
        self._send_json(200, settings)

    def _post_studio_restart(self) -> None:
        self._read_json_body(optional=True)
        if self.server._has_background_approvals():
            raise ActiveRunError("A final approval is running in the background")
        port = int(self.server.server_address[1])
        with self.server._client_lifecycle_lock:
            already_restarting = self.server._restart_requested
            self.server._restart_requested = True
        if already_restarting:
            self._send_json(202, {"ok": True, "restarting": True, "port": port})
            return
        repo_path = self.server.repo_path
        try:
            if self.server.restart_spawner is not None:
                self.server.restart_spawner(repo_path, port)
            else:
                from . import studio_launcher

                studio_launcher.spawn_restart_launcher(
                    repo_path=repo_path,
                    port=port,
                    wait_pid=os.getpid(),
                    credentials_path=self.server.credentials_path,
                    exit_on_disconnect=self.server.exit_on_disconnect_sec is not None,
                )
        except BaseException:
            with self.server._client_lifecycle_lock:
                self.server._restart_requested = False
            raise
        self._send_json(202, {"ok": True, "restarting": True, "port": port})

        def _trigger_shutdown() -> None:
            self.server.shutdown_event.set()
            with suppress(Exception):
                self.server.shutdown()

        timer = threading.Timer(0.15, _trigger_shutdown)
        timer.daemon = True
        timer.start()

    def _scene_mode_payload(self, snapshot: ReadinessSnapshot, saved: dict[str, Any]) -> dict[str, Any]:
        cache_path = _model_catalog_cache_path(self.server.credentials_path)
        ranking = panel_ranking.read_scene_ranking(cache_path)
        recommended = scene_mode.recommend_scene_table(snapshot, ranking)
        offer = scene_mode.scene_offer(snapshot)
        saved_table = saved["table"]
        if saved_table is not None:
            table, adjustments = scene_mode.normalize_scene_table(saved_table, snapshot)
        else:
            table, adjustments = recommended["table"], []
        return {
            "state": saved["state"],
            "customized": saved_table is not None,
            "saved_table": saved_table,
            "eligible": offer["eligible"],
            "usable_models": offer["usable_models"],
            "families": offer["families"],
            "min_models": scene_mode.SCENE_MIN_MODELS,
            "min_families": scene_mode.SCENE_MIN_FAMILIES,
            "recommended": recommended,
            "table": table,
            "adjustments": adjustments,
            "options": scene_mode.target_options(snapshot),
        }

    def _get_scene_mode(self) -> None:
        snapshot = self._readiness()
        saved = studio_settings.load_scene_mode(self.server.credentials_path)
        self._send_json(200, self._scene_mode_payload(snapshot, saved))

    def _put_scene_mode(self) -> None:
        payload = self._read_json_body()
        expected = _expected_workspace(payload)
        with self.server.config_lock:
            if expected is not None and expected != (str(self.server.repo_path), self.server.workspace_generation):
                return self._send_json(409, {"code": "WORKSPACE_CHANGED", "error": "Workspace changed"})
        snapshot = self._readiness()
        unknown = sorted(set(payload) - {"state", "table", "expected_workspace"})
        if unknown:
            raise _BadRequest(f"Unknown scene-mode field(s): {', '.join(unknown)}")
        try:
            with self.server.config_lock:
                if expected is not None and expected != (str(self.server.repo_path), self.server.workspace_generation):
                    return self._send_json(409, {"code": "WORKSPACE_CHANGED", "error": "Workspace changed"})
                if "table" in payload:
                    table_to_save = payload["table"]
                else:
                    table_to_save = studio_settings.load_scene_mode(self.server.credentials_path)["table"]
                saved = studio_settings.save_scene_mode(
                    self.server.credentials_path, payload.get("state"), table_to_save,
                )
        except ValueError as exc:
            raise _BadRequest(str(exc)) from exc
        except OSError:
            self._send_json(500, {"error": "Scene mode settings could not be saved"})
            return
        self._send_json(200, self._scene_mode_payload(snapshot, saved))

    def _get_anthropic_workspace(self) -> None:
        path = credentials.default_credentials_path(self.server.credentials_path)
        self._send_json(200, {"workspace_id": studio_settings.load_anthropic_workspace_id(path)})

    def _put_anthropic_workspace(self) -> None:
        """Store the workspace this device sends with an organization-scoped Anthropic key (not a secret)."""
        payload = self._read_json_body()
        path = credentials.default_credentials_path(self.server.credentials_write_path())
        try:
            with self.server.config_lock:
                value = studio_settings.save_anthropic_workspace_id(path, payload.get("workspace_id"))
        except ValueError as exc:
            raise _BadRequest(str(exc)) from exc
        except OSError:
            self._send_json(500, {"error": "Studio settings could not be saved"})
            return
        self._send_json(200, {"workspace_id": value})

    def _get_credentials(self) -> None:
        try:
            statuses = credentials.list_credential_status(self.server.credentials_path)
        except (OSError, ValueError):
            self._send_json(500, {"error": "Local credentials could not be read"})
            return
        self._send_json(200, statuses)

    def _post_credentials(self) -> None:
        payload = self._read_json_body()
        updates = payload.get("updates", payload)
        if not isinstance(updates, dict):
            raise _BadRequest("updates must map credential keys to strings")
        try:
            with self.server.config_lock:
                statuses = credentials.save_credentials(updates, credentials_path=self.server.credentials_write_path())
        except ValueError as exc:
            raise _BadRequest(str(exc)) from exc
        except (OSError, RuntimeError):
            self._send_json(500, {"error": "Local credentials could not be saved"})
            return

        self.server.provider_probe_cache.invalidate(self.server.credentials_path)
        self._send_json(200, statuses)

    def _post_credentials_verify(self) -> None:
        """Ask one service whether it accepts the stored key; the reply carries the status, never the key."""
        from . import credential_verify

        key = _text_field(self._read_json_body(), "provider_key")
        result = credential_verify.verify_credential(
            key, cfg=self.server.loader.current, credentials_path=self.server.credentials_path,
            assistant_path=self.server.assistant_config_path,
        )
        self._send_json(200, result)

    def _get_opencode_status(self) -> None:
        self._send_json(*web_opencode.get_status(self.server))

    def _put_opencode_settings(self) -> None:
        self._send_json(*web_opencode.put_settings(self.server, self._read_json_body()))

    def _get_opencode_models(self) -> None:
        query = parse_qs(urlsplit(self.path).query)
        self._send_json(*web_opencode.get_models(self.server, query))

    def _get_opencode_usage(self) -> None:
        query = parse_qs(urlsplit(self.path).query)
        self._send_json(*web_opencode.get_usage(self.server, query))

    def _get_attention_dismissed(self) -> None:
        path = _dismissed_alerts_path(self.server.credentials_path)
        with _DISMISSED_ALERTS_LOCK:
            fingerprints = _read_dismissed_alerts(path)
        self._send_json(200, {"fingerprints": fingerprints})

    def _post_attention_dismiss(self) -> None:
        fingerprint = _text_field(self._read_json_body(), "fingerprint")
        path = _dismissed_alerts_path(self.server.credentials_path)
        try:
            fingerprints = _record_dismissed_alert(path, fingerprint)
        except OSError:
            self._send_json(500, {"error": "Dismissed notifications could not be saved"})
            return
        self._send_json(200, {"fingerprints": fingerprints})

    def _get_notification_settings(self) -> None:
        with self.server.config_lock:
            payload = web_notifications.settings(self.server)
        self._send_json(200, payload)

    def _put_notification_settings(self) -> None:
        self._config_request(web_notifications.save)

    def _post_notifications_test(self) -> None:
        self._read_json_body()
        with self.server.config_lock:
            settings = self.server.loader.current.notifications

        event = AttentionEvent(
            run_id="test",
            category="test",
            severity="info",
            title="VibeBaton Notification Test",
            message="Test notification from VibeBaton Studio.",
            action_hint="No action required.",
        )
        try:
            result = self.server.notifier.notify(event, settings)
        except Exception:
            self._send_json(200, {"configured": False, "reason": "failed", "channels": []})
            return

        if not result.dispatched and (not settings.enabled or not result.channels):
            reason = result.skipped_reason
            if reason not in ("disabled", "category_disabled", "no_channels"):
                reason = "no_channels"
            self._send_json(200, {"configured": False, "reason": reason, "channels": []})
            return

        # Notifier details can contain webhook addresses. Expose only fixed codes.
        skipped_reasons = (
            ("URL not configured", "not_configured"),
            ("not windows", "not_windows"),
            ("not a TTY", "not_a_tty"),
        )
        failure_reasons = (
            ("invalid HTTP(S)", "invalid_url"),
            ("delivery failed", "delivery_failed"),
            ("could not resolve", "unresolved"),
            ("could not start toast", "toast_failed"),
            ("could not write terminal bell", "bell_failed"),
        )
        channels = []
        for entry in result.channels:
            channel = entry["channel"]
            if channel not in ("webhook", "desktop_toast", "terminal_bell"):
                continue
            detail = entry["detail"]
            if detail.startswith("skipped:"):
                status = "skipped"
                reason = next((code for text, code in skipped_reasons if text in detail), "skipped")
            elif entry["ok"]:
                status = "sent"
                reason = None
            else:
                status = "failed"
                reason = next((code for text, code in failure_reasons if text in detail), "failed")
            channels.append({"channel": channel, "status": status, "reason": reason})

        self._send_json(
            200,
            {
                "configured": result.dispatched,
                "reason": None if result.dispatched else "no_channels",
                "channels": channels,
            },
        )

    def _catalog_models(self) -> list[Any]:
        return _catalog_models(self.server)

    def _get_lineup_profiles(self) -> None:
        path = _lineup_profiles_path(self.server.credentials_path)
        result = _correct_lineup_store(path, self._catalog_models(), persist=False)
        corrections = result["corrections"]
        if corrections:
            try:
                st = path.stat()
                file_key = (st.st_mtime_ns, st.st_size)
            except OSError:
                file_key = (0, 0)
            sig = (
                file_key[0],
                file_key[1],
                tuple((c["where"], c["role"], c["before"], c["after"], c["reason"]) for c in corrections),
            )
            with _LINEUP_PROFILES_LOCK:
                shown_map = getattr(self.server, "_shown_lineup_corrections", None)
                if isinstance(shown_map, dict):
                    seen = shown_map.setdefault(path.resolve(), set())
                    if sig in seen:
                        result = {**result, "corrections": []}
                    elif (self.headers.get("Sec-Fetch-Site") or "").strip().lower() != "cross-site" or _allowed_origin(
                        self.headers.get("Origin"), self.headers.get("Host")
                    ):
                        seen.add(sig)
        self._send_json(200, result)

    def _post_lineup_profile(self) -> None:
        payload = self._read_json_body()
        name = _text_field(payload, "name")
        roles = _sanitize_str_map(payload.get("roles"))
        model_overrides = _sanitize_str_map(payload.get("model_overrides"))
        profile_id = _text_field(payload, "id").strip() if "id" in payload else None
        raw_panelists = payload.get("panelists")
        panelists = _sanitize_panelists(raw_panelists) if raw_panelists is not None else None
        path = _lineup_profiles_path(self.server.credentials_path)
        try:
            catalog = self._catalog_models()
            model_overrides = normalize_lineup(
                {"roles": roles, "model_overrides": model_overrides}, catalog)[0]["model_overrides"]
            if panelists is not None:
                panelists, _ = _normalize_panelists(panelists, catalog)
            result = _save_lineup_profile(path, name, roles, model_overrides, profile_id, panelists=panelists,
                                          create_only=_request_flag(payload, "create_only"),
                                          expected_updated_at=_expected_lineup_time(payload))
        except OSError:
            self._send_json(500, {"error": "Lineup profiles could not be saved"})
            return
        with _LINEUP_PROFILES_LOCK:
            shown_map = getattr(self.server, "_shown_lineup_corrections", None)
            if isinstance(shown_map, dict):
                shown_map.pop(path.resolve(), None)
        self._send_json(200, result)

    def _post_lineup_last_used(self) -> None:
        payload = self._read_json_body()
        roles = _sanitize_str_map(payload.get("roles"))
        model_overrides = _sanitize_str_map(payload.get("model_overrides"))
        profile_id = _text_field(payload, "profile_id").strip() if payload.get("profile_id") is not None else None
        profile_name = payload.get("profile_name")
        expected_updated_at = _expected_lineup_time(payload)
        panelists = _sanitize_panelists(payload.get("panelists")) if "panelists" in payload else None
        panel_auto_team = payload.get("panel_auto_team") if isinstance(payload.get("panel_auto_team"), bool) else None
        path = _lineup_profiles_path(self.server.credentials_path)
        try:
            catalog = self._catalog_models()
            model_overrides = normalize_lineup(
                {"roles": roles, "model_overrides": model_overrides}, catalog)[0]["model_overrides"]
            if panelists is not None:
                panelists, _ = _normalize_panelists(panelists, catalog)
            with self._guided_session_write(payload, operation="saved") as repo:
                # What this project's settings chose stays here: the remembered team serves every project.
                laid = {} if profile_id else _load_guided_session(repo)["workflow"].get("guided_settings_roles")
                for role, specs in _json_object(laid).items():
                    plain = {split_speed(spec)[0]: own for spec, own in _json_object(specs).items()}
                    if own := plain.get(split_speed(model_overrides.get(role, ""))[0]):  # with or without Fast
                        roles[role], model_overrides[role] = own.partition(":")[0], own
                result = _save_last_used_lineup(
                    path, roles, model_overrides, profile_id, profile_name,
                    panelists=panelists, panel_auto_team=panel_auto_team, expected_updated_at=expected_updated_at,
                )
        except OSError:
            self._send_json(500, {"error": "Last-used lineup could not be saved"})
            return
        with _LINEUP_PROFILES_LOCK:
            shown_map = getattr(self.server, "_shown_lineup_corrections", None)
            if isinstance(shown_map, dict):
                shown_map.pop(path.resolve(), None)
        self._send_json(200, result)

    def _delete_lineup_profile(self, profile_id: str) -> None:
        path = _lineup_profiles_path(self.server.credentials_path)
        values = parse_qs(urlsplit(self.path).query, keep_blank_values=True).get("updated_at")
        try:
            if values:
                value, = values
                expected = _parse_finite_float(value)
            else:
                expected = None
        except ValueError as exc:
            raise _BadRequest("updated_at must be a single timestamp") from exc
        try:
            result = _delete_lineup_profile(path, profile_id, expected)
        except OSError:
            self._send_json(500, {"error": "Lineup profile could not be deleted"})
            return
        if result is None:
            self._send_json(404, {"error": f"Unknown lineup profile: {profile_id}"})
            return
        with _LINEUP_PROFILES_LOCK:
            shown_map = getattr(self.server, "_shown_lineup_corrections", None)
            if isinstance(shown_map, dict):
                shown_map.pop(path.resolve(), None)
        self._send_json(200, result)

    def _post_rfc_check(self) -> None:
        markdown = _text_field(self._read_json_body(), "rfc_markdown")
        self._send_json(200, check_rfc_readiness(markdown))

    def _get_rfc_check_hints(self) -> None:
        self._send_json(200, {"commands": brainstorm.detect_repo_check_commands(self.server.repo_path)})

    def _post_rfc_format(self) -> None:
        payload = self._read_json_body()
        repo, config = self._blueprint_workspace(payload)
        try:
            result = rfc_format.format_rfc(
                config, repo, payload.get("markdown"), payload.get("model_spec"), payload.get("locale"),
                partial(rfc_format.dispatch_read_only, config, credentials_path=self.server.credentials_path),
                readiness=partial(self._readiness, repo, config),
            )
        except rfc_format.RfcFormatValidationError as exc:
            self._send_json(400, {"error": str(exc), "code": exc.code})
        except rfc_format.RfcFormatDispatchError as exc:
            self._send_json(502, {"error": str(exc), "code": "rfc_format_failed"})
        else:
            self._send_json(200, result)

    def _post_rfc_brainstorm(self) -> None:
        payload = self._read_json_body()
        result = generate_structured_rfc(
            goal=_text_field(payload, "goal"),
            constraints=_text_field(payload, "constraints", default=""),
            acceptance_cmd=_text_field(payload, "acceptance_cmd", default=""),
            non_goals=_text_field(payload, "non_goals", default=""),
        )
        self._send_json(200, result)

    def _get_cli_registry(self) -> None:
        try:
            registry = cli_registry.load_cli_registry()
        except (OSError, ValueError) as exc:
            self._send_json(500, {"error": f"CLI registry could not be loaded: {exc}"})
            return
        self._send_json(200, registry)

    def _post_cli_registry_scan(self) -> None:
        body = self._read_json_body(optional=True)
        repo_path = None
        if "repo_path" in body:
            if not self._is_trusted_local_request():
                self._send_json(403, {"error": "This action is restricted to the local desktop Studio.", "code": "LOCAL_DESKTOP_ONLY"})
                return
            repo_path = Path(_text_field(body, "repo_path")).expanduser().resolve()
            if not repo_path.is_dir():
                raise _BadRequest("repo_path must be an existing directory")
        force = body.get("force") is True
        with self.server.config_lock:
            _, prepared = _post_cli_registry_scan_locked(self.server, repo_path or self.server.repo_path, force)
        status_code, payload = _run_cli_registry_scan(prepared)
        if force and status_code == 200 and os.environ.get("VIBEBATON_DISABLE_MODEL_SYNC") != "1":
            model_catalog.refresh_local_catalog(
                cache_path=_model_catalog_cache_path(self.server.credentials_path),
                **_catalog_probe_kwargs(self.server, include_vendor=False),
            )
        self._send_json(status_code, payload)

    @staticmethod
    def _cli_id(payload: Mapping[str, Any]) -> str:
        # "id" is the contract field; "cli_id" is accepted as an alias.
        return _text_field(payload, "cli_id" if "id" not in payload and "cli_id" in payload else "id")

    def _post_cli_registry_install(self) -> None:
        payload = self._read_json_body()
        ignored = [key for key in _IGNORED_INSTALL_FIELDS if key in payload]
        if ignored:
            self.log_message("Ignoring client-supplied install fields %s; only registry recipes run", ignored)
        if payload.get("confirmed") is not True:
            raise _BadRequest("Installing a CLI requires confirmed: true")
        if "prereq" in payload:
            if "id" in payload or "cli_id" in payload:
                raise _BadRequest("Give either id or prereq, not both")
            prereq_id = _text_field(payload, "prereq")
            try:
                result = cli_registry.run_prereq_install(prereq_id, confirmed=True)
            except KeyError:
                self._send_json(404, {"error": f"Unknown prerequisite {prereq_id!r}"})
                return
            except cli_registry.PrereqInstallUnavailable as exc:
                self._send_json(409, {"error": str(exc)})
                return
            except ValueError as exc:
                self._send_json(500, {"error": str(exc)})
                return
            self._send_json(200, result)
            return
        cli_id = self._cli_id(payload)
        try:
            result = cli_registry.run_cli_install(cli_id, confirmed=True)
        except KeyError:
            self._send_json(404, {"error": f"Unknown CLI driver {cli_id!r}"})
            return
        except ValueError as exc:
            self._send_json(500, {"error": str(exc)})
            return
        self._send_json(200, result)

    def _post_cli_registry_login(self) -> None:
        cli_id = self._cli_id(self._read_json_body())
        try:
            result = cli_registry.launch_cli_login(cli_id)
        except KeyError:
            self._send_json(404, {"error": f"Unknown CLI driver {cli_id!r}"})
            return
        except FileNotFoundError as exc:
            self._send_json(409, {"error": str(exc)})
            return
        except OSError as exc:
            self._send_json(500, {"error": f"Login could not be launched: {exc}"})
            return
        self._send_json(200, result)

    def _get_workspace_info(self) -> None:
        if parse_qs(urlsplit(self.path).query).get("identity") == ["1"]:
            # The assistant only checks which workspace is open; the git facts below cost three processes.
            with self.server.config_lock:
                repo, generation = self.server.repo_path, self.server.workspace_generation
            self._send_json(200, {"path": str(repo), "generation": generation})
            return
        self._send_json(200, _current_workspace_info(self.server))

    def _get_workspace_launch_base(self) -> None:
        with self.server.config_lock:
            repo, branch = self.server.repo_path, self.server.loader.current.daemon.base_branch
        self._send_json(200, launch_base(repo, branch))

    def _get_guided_session(self) -> None:
        with self.server.config_lock:
            repo, generation = self.server.repo_path, self.server.workspace_generation
        with _session_lock(repo):
            session = _load_guided_session(repo)
        self._send_json(200, {"session": session, "workspace": {"path": str(repo), "generation": generation}})

    @contextmanager
    def _guided_session_write(self, payload: Mapping[str, Any], *, operation: str) -> Iterator[Path]:
        expected = _expected_workspace(payload)
        # Workspace switches take the config lock. Hold it through the session write so a round trip
        # cannot rebind the same path between the generation check and the commit.
        with self.server.config_lock:
            repo = self.server.repo_path
            if expected is not None and expected != (str(repo), self.server.workspace_generation):
                raise _LineageError("WORKSPACE_CHANGED", f"The workspace changed before the session could be {operation}")
            with _session_lock(repo):
                yield repo

    def _put_guided_session(self) -> None:
        payload = self._read_json_body()
        update = payload.get("session")
        if not isinstance(update, dict):
            raise _BadRequest("session must be an object")
        try:
            expected_revision = guided_session.parse_expected_revision(payload)
        except ValueError as exc:
            raise _BadRequest(str(exc)) from exc
        # The desktop page would send a prepared launch as it was saved, without showing its text.
        if _json_object(update.get("workflow")).get("guided_pending_launch") and self._refuse_remote_launch():
            return
        with self._guided_session_write(payload, operation="saved") as repo:
            previous = _load_guided_session(repo)
            conflict = guided_session.session_conflict(previous, update, expected_revision)
            if not conflict:
                session = _merge_session_update(previous, update)
                if previous["brainstorm"]["has_online_draft"] and (
                    not isinstance(session.get("brainstorm"), dict)
                    or session["brainstorm"].get("has_online_draft") is not True
                    or not isinstance(session["brainstorm"].get("latest_rfc_draft"), str)
                    or not session["brainstorm"]["latest_rfc_draft"].strip()
                ):
                    raise _BadRequest("Reset the session to discard a protected online draft")
                team = session["workflow"].get("lineup") if isinstance(session.get("workflow"), dict) else None
                if (isinstance(team, dict) and "lineup" not in _json_object(update.get("workflow")) and not team.get("customized")
                        and team.get("remembered") is None and _setup_lineup(session) != _setup_lineup(previous)):
                    team["remembered"] = True  # the setup sheet found other tools, so the next check works the team out again
                _save_guided_session(repo, session)
                session = _load_guided_session(repo)
        self._send_json(409 if conflict else 200, conflict or {"session": session})

    def _post_guided_session_reset(self, scope: str | None = None) -> None:
        payload = self._read_json_body(optional=True)
        with self._guided_session_write(payload, operation="reset") as repo:
            if scope == "brainstorm":
                if "expected_workspace" not in payload or "active_run_id" not in payload or not isinstance(payload.get("brainstorm"), dict):
                    raise _BadRequest("Restarting requires the workspace, active_run_id and visible conversation")
                session = _load_guided_session(repo)
                parent = session["active_run_id"]
                if (session["active_stage"] not in ("setup", "blueprint") or parent != payload["active_run_id"]
                        or session["brainstorm"] != payload["brainstorm"]
                        or session.get("displaced_draft") or session["workflow"].get("guided_pending_launch")
                        or (parent and (self.server.store.get_run(parent, recover_stale=False) or {}).get("status") != "SUPERSEDED")):
                    raise _LineageError("BRAINSTORM_SESSION_CHANGED", "The blueprint changed. Reload before restarting.")
                # Keep the selected model, team, replan context and any separate draft saved for later.
                session["brainstorm"].update(
                    messages=[], checklist=[], latest_rfc_draft="", has_online_draft=False, guided_input="",
                    guided_entry="chat", guided_pasted_rfc="", guided_turn_snapshot=None, guided_responding_models=[],
                    guided_retry_error=None, guided_scenario=None, guided_draft_parent_run_id=parent,
                )
                session["brainstorm"].pop("guided_carried_draft_token", None)
                session["workflow"]["launch_request_id"] = None
            else:
                old, session = guided_session.load_session(repo), guided_session.default_session()
                # A plan the page could not show while a run revised from the phone took its place.
                hidden = old["active_stage"] in ("build", "signoff") and (
                    old.get("displaced_draft") or self._never_started(old["brainstorm"]))
                session["brainstorm"] = old["brainstorm"] if hidden else old.get("kept_draft", session["brainstorm"])
            _save_guided_session(repo, session)
            key = repo.resolve()
            _SESSION_RESET_EPOCHS[key] = _SESSION_RESET_EPOCHS.get(key, 0) + 1
        self._send_json(200, {"session": session})

    def _readiness(self, repo: Path | None = None, config: BatonConfig | None = None, *,
                   scan_result: cli_registry.CliScanResult | None = None,
                   force_refresh: bool = False) -> ReadinessSnapshot:
        if config is None:
            with self.server.config_lock:
                config = self.server.loader.current
                repo = repo or self.server.repo_path
        try:
            # The setup step recommends from this catalog; the workflow recommendation must match it.
            cache = _model_catalog_cache_path(self.server.credentials_path)
            models = model_catalog.get_model_catalog(cache_path=cache)["models"]
            ranking = panel_ranking.read_panel_ranking(panel_ranking.resolve_ranking_cache_path(cache))
            max_age = (0.0 if force_refresh or scan_result is not None
                       else studio_settings.cli_scan_max_age_sec(self.server.credentials_path))
            return build_readiness_snapshot(
                repo or self.server.repo_path, config, self.server.credentials_path, models=models,
                panel_ranking=ranking, scan_result=scan_result, scan_max_age_sec=max_age,
            )
        except (OSError, ValueError) as exc:
            raise _SessionIOError(f"Provider readiness could not be checked: {exc}",
                                  code="READINESS_UNAVAILABLE") from exc

    def _get_guided_l0_models(self) -> None:
        with self.server.config_lock:
            repo, config = self.server.repo_path, self.server.loader.current
        snapshot = self._readiness(repo, config)
        cache = _model_catalog_cache_path(self.server.credentials_path)
        catalog = model_catalog.get_model_catalog(cache_path=cache)["models"]
        selected = snapshot.chosen_roles.get("brainstorm_and_final_gate") or auto_select_l0_model(snapshot, models=catalog)
        ready = {p.provider_id for p in snapshot.providers if p.provider_ready and p.credential_ready}
        models = []
        for model in catalog:
            for provider in model["providers"]:
                if provider not in ready:
                    continue
                # The legal default for this provider ("" when the tool takes no effort).
                effort = model.get("provider_defaults", {}).get(provider, model["default_effort"])
                if selected and selected.startswith(f"{provider}:{model['id']}@"):
                    effort = selected.rsplit("@", 1)[1]
                spec = f"{provider}:{model['id']}@{effort}" if effort else f"{provider}:{model['id']}"
                models.append({"provider": provider, "model": model["id"], "effort": effort,
                               "spec": spec, "label": model["label"]})
        self._send_json(200, {"models": models, "auto_selected": selected})

    def _switch_workspace(self, raw: str) -> _JsonResponse:
        target = _validate_workspace_path(raw)
        with self.server._launch_lock, self.server.config_lock:
            return _switch_workspace_locked(self.server, target, include_config_default=True)

    def _post_workspace_select(self) -> None:
        raw = _text_field(self._read_json_body(), "path")
        self._send_json(*self._switch_workspace(raw))

    def _post_workspace_create(self) -> None:
        self._send_json(*web_workspace_create.post_workspace_create(self, self._read_json_body()))

    def _post_workspace_browse(self) -> None:
        self._read_json_body(optional=True)
        picker = getattr(self.server, "folder_picker", None) or _pick_workspace_directory
        try:
            with self.server.config_lock:
                initial_dir = self.server.repo_path
            picked = picker(initial_dir)
        except Exception as exc:
            self._send_json(500, {"error": f"Folder dialog failed: {exc}"})
            return
        if not picked or not picked.strip():
            self._send_json(200, {"cancelled": True, "path": None, "workspace": _current_workspace_info(self.server)})
            return
        status, workspace = self._switch_workspace(picked.strip())
        self._send_json(status, {"cancelled": False, "path": workspace["path"], "workspace": workspace})

    def _post_workspace_open(self) -> None:
        payload = self._read_json_body(optional=True)
        raw_path = payload.get("path")
        reveal = bool(payload.get("reveal", False))
        with self.server.config_lock:
            self._check_run_workspace(self._run_expected)
            repo_root = self.server.repo_path.resolve()
            if raw_path is None or (isinstance(raw_path, str) and not raw_path.strip()):
                target = repo_root
            elif isinstance(raw_path, str):
                target = (repo_root / raw_path.strip()).resolve()
            else:
                raise _BadRequest("path must be a string")
        if not target.is_relative_to(repo_root):
            self._send_json(400, {"error": "Path must stay inside the active workspace."})
            return
        if not target.exists():
            label = raw_path.strip() if isinstance(raw_path, str) and raw_path.strip() else str(repo_root)
            self._send_json(404, {"error": f"Path not found: {label}"})
            return
        opener = getattr(self.server, "path_opener", None) or _open_local_path
        try:
            opener(target, reveal=reveal)
        except OSError as exc:
            self._send_json(500, {"error": f"Could not open path: {exc}"})
            return
        self._send_json(200, {"ok": True, "path": str(target), "reveal": reveal})

    def _post_workspace_init_git(self) -> None:
        expected = _expected_workspace(self._read_json_body(optional=True))
        with self.server.config_lock:
            self._check_run_workspace(expected)
            result = _post_workspace_init_git_locked(self.server)
        self._send_json(*result)

    def _get_workspace_worktree_presets(self) -> None:
        with self.server.config_lock:
            payload = _worktree_presets_payload(
                self.server.repo_path,
                self.server.loader.path,
                self.server.loader.current.worktree,
                self.server.workspace_generation,
            )
        self._send_json(200, payload)

    def _put_workspace_worktree_presets(self) -> None:
        payload = self._read_json_body()
        self._send_json(*_put_worktree_presets(self.server, payload))

    def _lineup_overrides(self, payload: dict[str, Any], config: BatonConfig | None = None) -> dict[str, str]:
        """``model_overrides`` plus the Guided lineup's ``role_providers`` turned into overrides."""
        overrides = payload.get("model_overrides", {})
        if not isinstance(overrides, dict) or any(
            not isinstance(value, str) for value in overrides.values()
        ):
            raise _BadRequest("model_overrides must map roles to model strings")
        role_providers = payload.get("role_providers", {})
        if not isinstance(role_providers, dict) or any(
            not isinstance(value, str) for value in role_providers.values()
        ):
            raise _BadRequest("role_providers must map roles to provider ids")
        # Explicit model_overrides win over the lineup for the same role, so those roles need no lookup.
        role_providers = {role: provider for role, provider in role_providers.items() if role not in overrides}
        if role_providers:
            if config is None:
                with self.server.config_lock:
                    config = self.server.loader.current
            try:
                overrides = {**cli_registry.lineup_model_overrides(role_providers, config), **overrides}
            except ValueError as exc:
                raise _BadRequest(str(exc)) from exc
        return overrides

    def _post_brainstorm_chat(self) -> None:
        payload = self._read_json_body()
        scenario = payload.get("scenario")
        if scenario is not None and not isinstance(scenario, str):
            raise _BadRequest("scenario must be a string or null")
        offline = payload.get("offline", False)
        if not isinstance(offline, bool):
            raise _BadRequest("offline must be a boolean")
        locale = payload.get("locale")
        if locale is not None and not isinstance(locale, str):
            raise _BadRequest("locale must be a string or null")
        previous = payload.get("previous_lineup")
        if previous is not None and not isinstance(previous, dict):
            raise _BadRequest("previous_lineup must be an object or null")
        revision = payload.get("revision_context", payload.get("revision"))
        if revision is not None and not isinstance(revision, dict):
            raise _BadRequest("revision_context must be an object or null")
        if "failure_context" in payload:
            failure = payload["failure_context"]
            if not isinstance(failure, str) or revision is None:
                raise _BadRequest("failure_context requires a revision_context and must be a string")
            revision = {**revision, "failure_context": failure}
        requested = payload.get("requested_l0_model")
        if requested is not None and (not isinstance(requested, str) or not requested.strip()):
            raise _BadRequest("requested_l0_model must be a non-empty provider:model string or null")
        repo, config, started = self._recommendation_start(payload)
        _, reset_epoch, original_session = started
        overrides = self._lineup_overrides(payload, config)
        draft = original_session["brainstorm"]
        latest = payload.get("latest_rfc_draft", draft["latest_rfc_draft"])
        if "latest_rfc_draft" in payload and (
                not isinstance(latest, str) or (draft["has_online_draft"] and not latest.strip())):
            raise _BadRequest("latest_rfc_draft must preserve the existing online draft")
        l0_role = "brainstorm_and_final_gate"
        selected = (requested if "requested_l0_model" in payload else
                    None if l0_role in overrides else draft["selected_l0_model"])
        if selected:
            provider, separator, model = selected.partition(":")
            if not separator or provider not in config.providers or not model.strip():
                raise _BadRequest("requested_l0_model must name a configured provider and model")
            overrides[l0_role] = selected
        try:
            result = brainstorm_turn(
                repo, payload.get("messages"), scenario, None if offline else config, locale=locale,
                model_overrides=overrides or None,
                latest_rfc_draft=latest if not offline or draft["has_online_draft"] or revision else "",
                has_online_draft=draft["has_online_draft"], revision=revision,
            )
        except ValueError as exc:
            raise _BadRequest(str(exc)) from exc
        with _session_lock(repo):
            session = _load_guided_session(repo)
            current_draft = session["brainstorm"]
            _check_brainstorm_unchanged(repo, reset_epoch, current_draft, draft)
            if current_draft["has_online_draft"] and (
                not isinstance(result.get("rfc_markdown"), str)
                or not result["rfc_markdown"].strip() or result.get("offline")
            ):
                raise _LineageError("BRAINSTORM_SESSION_CHANGED", "The online draft could not be preserved")
            if isinstance(result.get("rfc_markdown"), str):
                current_draft["latest_rfc_draft"] = result["rfc_markdown"]
                current_draft["has_online_draft"] = bool(current_draft["has_online_draft"] or (
                    not result.get("offline") and result.get("provider_used") and not result.get("error")
                ))
                if current_draft["selected_l0_model"] == draft["selected_l0_model"]:
                    if "requested_l0_model" in payload:
                        current_draft["selected_l0_model"] = requested
                    elif l0_role in overrides and l0_role in config.roles:
                        role, _ = config.resolve_role(l0_role, overrides)
                        current_draft["selected_l0_model"] = f"{role.provider}:{role.model}"
                current_draft["messages"] = [*payload["messages"], {"role": "assistant", "content": result["reply"]}]
                current_draft["checklist"] = result["guide"]["checklist"]
                if session["workspace_path"] == original_session["workspace_path"]:
                    session["workspace_path"] = str(repo)
                if (session["active_stage"] == original_session["active_stage"] and
                        session["active_run_id"] == original_session["active_run_id"]):
                    session["active_stage"] = "blueprint"
                _save_guided_session(repo, session)
                result["session_revision"] = session["revision"]
            completed_draft = deepcopy(current_draft)
        if result.get("blueprint", {}).get("ready_to_launch"):
            readiness = self._readiness(repo, config)
            with _session_lock(repo):
                session = _load_guided_session(repo)
                _check_brainstorm_unchanged(repo, reset_epoch, session["brainstorm"], completed_draft)
                if previous is None:
                    previous = _recommendation_base_lineup(session)
            result["recommendation"] = self._blueprint_recommendation(
                repo, readiness, result.get("rfc_markdown", ""), result.get("guide", {}).get("size"),
                previous, session, started,
            )
        self._send_json(200, result)

    def _recommendation_start(self, payload: Mapping[str, Any]) -> tuple[Path, BatonConfig, tuple[int, int, dict[str, Any]]]:
        """The workspace, with its generation, reset epoch and session as they are before any slow work."""
        with self.server.config_lock:
            self._check_config_workspace_locked(payload)
            repo = self.server.repo_path
            with _session_lock(repo):
                return repo, self.server.loader.current, (
                    self.server.workspace_generation, _SESSION_RESET_EPOCHS.get(repo.resolve(), 0), _load_guided_session(repo))

    def _blueprint_recommendation(self, repo: Path, readiness: ReadinessSnapshot, rfc_markdown: str, size: object,
                                  previous: dict[str, Any] | None, session: dict[str, Any],
                                  started: tuple[int, int, dict[str, Any]]) -> dict[str, Any]:
        """The recommendation for a ready blueprint; the chat and the pasted-RFC lane share it."""
        if session["active_run_id"] in _json_object(session["brainstorm"].get("replan_contexts")):
            readiness = replace(readiness, chosen_roles={})  # A revision keeps its parent's team.
        basis = "model" if size in ("small", "medium", "large") else "estimated"
        if basis == "estimated":
            size = estimate_project_size(rfc_markdown, repo_is_empty=_repo_is_empty(repo))
        recommendation = _with_l0_choice(asdict(recommend_workflow(
            size, readiness, previous_lineup=previous, size_basis=basis,
        )), session["brainstorm"].get("selected_l0_model"), readiness)
        if readiness.chosen_roles and (lineup := recommendation["lineup"]):
            # Keep what the settings replaced. The page may launch this team after they have changed again.
            own = recommend_workflow(size, replace(readiness, chosen_roles={}), previous_lineup=previous).lineup["model_overrides"]
            laid = {role: {spec: own[role]} for role, spec in lineup["model_overrides"].items()
                    if role in (*readiness.chosen_roles, "milestone_reviewer") and spec != own.get(role, spec)}
            self._record_settings_roles(repo, laid, session, *started)
        # The flow the engine picks for this RFC when launched as recommended with the lean switch on.
        recommendation["flow"], recommendation["flow_reason"] = plan_flow(
            recommendation["size"], recommendation["mode"], rfc_markdown,
        )
        return recommendation

    def _record_settings_roles(self, repo: Path, laid: dict[str, dict[str, str]], computed: dict[str, Any],
                               generation: int, epoch: int, before: dict[str, Any]) -> None:
        """Merge what the settings replaced in a team that never changed, except where a newer source was recorded since."""
        with self.server.config_lock, _session_lock(repo):
            self._check_run_workspace((str(repo), generation))
            session = _load_guided_session(repo)
            bases = [_recommendation_base_lineup(item) for item in (before, computed, session) if laid]
            # Only what shapes the recommendation: the page also saves the project size with a team.
            _check_brainstorm_unchanged(repo, epoch, teams=[base and (
                base["roles"], base["model_overrides"], base.get("budget", "balanced"),
                base.get("customized") is True, bool(base.get("remembered")),
            ) for base in bases])
            held, known = (_json_object(item["workflow"].get("guided_settings_roles")) for item in (session, before))
            fresh = {role: {spec: own} for role, specs in laid.items() for spec, own in specs.items()
                     if own != _json_object(held.get(role)).get(spec) == _json_object(known.get(role)).get(spec)}
            if fresh:
                _save_guided_session(repo, _merge_session_update(
                    session, {"workflow": {"guided_settings_roles": fresh}}), derived=True)

    def _post_guided_recommend(self) -> None:
        payload = self._read_json_body()
        markdown = _text_field(payload, "rfc_markdown")
        size = payload.get("size")
        if size is not None and size not in ("small", "medium", "large"):
            raise _BadRequest("size must be small, medium, large, or null")
        repo, config, started = self._recommendation_start(payload)
        readiness = self._readiness(repo, config)
        with _session_lock(repo):
            session = _load_guided_session(repo)
        base, keep = _recommendation_base_lineup(session), payload.get("keep_team") is True
        standing = _standing_lineup(session, readiness) if keep else None
        recommendation = self._blueprint_recommendation(
            repo, readiness, markdown, size, standing or base, session, started,
        )
        if standing:  # A new size alone does not change it.
            recommendation["lineup"] = {**standing, "size": recommendation["size"]}
        elif keep and recommendation["lineup"] and not _lineup_valid(base, readiness):
            recommendation["lineup"]["remembered"] = True  # It stands in while a tool is out; the next check starts over.
        self._send_json(200, {"recommendation": recommendation, "readiness": check_rfc_readiness(markdown)})

    def _post_guided_propose_bindings(self) -> None:
        payload = self._read_json_body()
        markdown = _text_field(payload, "rfc_markdown")
        repo, config = self._blueprint_workspace(payload)
        self._send_json(200, brainstorm.propose_criterion_bindings(config, markdown, dispatch=self._l0_dispatch(repo, config)))

    def _post_run_translations(self, run_id: str) -> None:
        payload = self._read_json_body()
        locale = payload.get("locale")
        texts = payload.get("texts")
        mode = payload.get("mode", "translate")
        if locale not in ("zh", "en"):
            raise _BadRequest("locale must be zh or en")
        if mode not in translation.MODES:
            raise _BadRequest("mode must be translate or plain")
        if not isinstance(texts, list) or not all(isinstance(text, str) for text in texts):
            raise _BadRequest("texts must be a list of strings")
        # Verify the workspace, find the run and take its config and cache path together; the model call
        # itself runs after the locks are released.
        with self.server._launch_lock:
            self._check_run_workspace(getattr(self, "_run_expected", None))
            if self.server.store.get_run(run_id) is None:
                self._send_run_not_found(run_id)
                return
            with self.server.config_lock:
                repo, config = self.server.repo_path, self.server.loader.current
        dispatch = None if brainstorm._offline_requested() else self._l0_dispatch(repo, config)
        cache_file = translation.PLAIN_CACHE_FILE if mode == "plain" else translation.CACHE_FILE
        cache_path = repo / ".baton" / "runs" / run_id / cache_file
        self._send_json(200, translation.translate_texts(texts, locale, cache_path=cache_path, dispatch=dispatch,
                                                         mode=mode))

    def _l0_dispatch(self, repo: Path, config: Any) -> Callable[[str], tuple[str, str] | tuple[str, str, str] | None]:
        """Run a prompt on the Blueprint's selected architect model, or the first ready role."""

        def dispatch(prompt: str) -> tuple[str, str] | tuple[str, str, str] | None:
            with _session_lock(repo):
                selected = _load_guided_session(repo)["brainstorm"].get("selected_l0_model")
            overrides = None
            if isinstance(selected, str) and selected:
                normalized = model_catalog.normalize_spec_string(selected, self._catalog_models())
                if normalized["provider"] in config.providers and normalized["reason"] != "unverifiable":
                    overrides = {"brainstorm_and_final_gate": normalized["spec"]}
            runner = brainstorm._provider_dispatch(
                config, overrides, credentials_path=self.server.credentials_path,
                provider_ready=lambda name: self.server.provider_checks(config, (name,))[name]["ok"],
            )
            return runner(prompt) if runner is not None else None

        return dispatch

    def _post_brainstorm_confirm(self) -> None:
        payload = self._read_json_body()
        markdown = _text_field(payload, "rfc_markdown")
        if self._refuse_remote_launch():
            return
        repo, _ = self._blueprint_workspace(payload)
        try:
            result = confirm_blueprint(repo, markdown)
        except ValueError as exc:
            raise _BadRequest(str(exc)) from exc
        except OSError as exc:
            self._send_json(500, {"error": f"RFC could not be written: {exc}"})
            return
        self._send_json(200, result)

    def _get_inbox(self) -> None:
        self._send_json(200, derive_inbox(self.server.store))

    def _get_inbox_briefing(self) -> None:
        with self.server.config_lock:
            repo_path = self.server.repo_path
            generation = self.server.workspace_generation
            store = self.server.store
        workspace = str(repo_path.resolve())
        with _BRIEFING_CURSORS_LOCK:
            cursors = _read_briefing_cursors(_briefing_cursors_path(self.server.credentials_path))
        inbox_events: dict[str, list[dict[str, Any]]] = {}
        inbox = derive_inbox(store, events_out=inbox_events)
        self._send_json(200, {
            "workspace": {"path": str(repo_path), "generation": generation},
            "workspace_key": workspace_key(repo_path),
            "inbox": inbox,
            "briefing": derive_briefing(store, cursors.get(workspace), inbox=inbox, events_by_run=inbox_events),
        })

    def _get_briefing(self) -> None:
        with self.server.config_lock:
            self._check_run_workspace(getattr(self, "_run_expected", None))
            repo_path = self.server.repo_path
            store = self.server.store
        run_ids = parse_qs(urlsplit(self.path).query, keep_blank_values=True).get("run_id")
        if run_ids is not None:
            run_id = run_ids[0]
            if len(run_ids) != 1 or not 1 <= len(run_id) <= 256 or run_id != run_id.strip():
                raise _BadRequest("run_id must be a single non-empty string")
            try:
                deferrals = list_scope_deferrals(store, run_id)
            except KeyError:
                self._send_run_not_found(run_id)
                return
            self._send_json(200, {"run_id": run_id, "scope_deferrals": deferrals})
            return
        workspace = str(repo_path.resolve())
        with _BRIEFING_CURSORS_LOCK:
            cursors = _read_briefing_cursors(_briefing_cursors_path(self.server.credentials_path))
        self._send_json(200, derive_briefing(store, cursors.get(workspace)))

    def _post_briefing_seen(self) -> None:
        payload = self._read_json_body(optional=True)
        if set(payload) - {"run_id", "expected_workspace"}:
            raise _BadRequest("Only run_id and expected_workspace are accepted")
        expected = _expected_workspace(payload)

        run_id: str | None = None
        if "run_id" in payload:
            raw_run_id = payload["run_id"]
            if (
                not isinstance(raw_run_id, str)
                or not 1 <= len(raw_run_id.strip()) <= 256
                or raw_run_id != raw_run_id.strip()
            ):
                raise _BadRequest("run_id must be a non-empty string")
            run_id = raw_run_id

        with self.server.config_lock:
            self._check_run_workspace(expected)
            repo_path = self.server.repo_path
            store = self.server.store
        if run_id is not None and store.get_run(run_id) is None:
            self._send_run_not_found(run_id)
            return

        cursor_path = _briefing_cursors_path(self.server.credentials_path)
        workspace = str(repo_path.resolve())
        try:
            with _BRIEFING_CURSORS_LOCK:
                prev_ws = _read_briefing_cursors(cursor_path).get(workspace)
                after_id = prev_ws["event_id"] if prev_ws else 0
                tail_events = store.get_events_after(after_id)
                newest_id = int(tail_events[-1]["id"]) if tail_events else after_id
                entry = _record_briefing_seen(
                    cursor_path,
                    workspace,
                    newest_id,
                    time.time(),
                    run_id=run_id,
                )
        except OSError:
            self._send_json(500, {"error": "The reading position could not be saved"})
            return
        if entry is None:
            self._send_json(409, {"error": "No earlier visit is recorded", "code": "NO_CURSOR"})
            return
        self._send_json(
            200,
            {"cursor": {"event_id": entry["event_id"], "at": entry["at"]}, "run_id": run_id},
        )

    def _get_runs(self, workspace: _RunReadWorkspace) -> None:
        store = workspace.store
        data = store.get_runs_list_data(limit=20)
        raw_runs = data["runs"]
        progress = data["progress"]
        decision_states = data["decision_states"]
        last_activities = data["last_activities"]
        waiting_payloads = data["waiting_payloads"]
        items: list[dict[str, Any]] = []
        for run in raw_runs:
            rid = str(run["id"])
            counts = progress[rid]
            items.append(
                {
                    "id": rid,
                    "status": run["status"],
                    "mode": run["mode"],
                    "created_at": run["created_at"],
                    "updated_at": run["updated_at"],
                    "finished_at": run.get("finished_at"),
                    "archived_at": run.get("archived_at"),
                    "archive_reason": run.get("archive_reason"),
                    "parent_run_id": run.get("parent_run_id"),
                    "base_ref": run.get("base_ref"),
                    "start_sha": run.get("start_sha"),
                    "result_sha": run.get("result_sha"),
                    "elapsed_sec": run_elapsed_sec(store, run, last_activity_ts=last_activities.get(rid)),
                    "passed_tasks": counts["tasks_passed"],
                    "total_tasks": counts["tasks_total"],
                    "passed_milestones": counts["milestones_passed"],
                    "total_milestones": counts["milestones_total"],
                    **_run_approval_state(
                        store, decision_states.get(rid), waiting_payloads=waiting_payloads.get(rid),
                    ),
                }
            )
        self._send_json(200, {"runs": items})

    def _run_events_view(self) -> str | None:
        """The one ``events`` view a run read names; a missing or repeated parameter reads everything."""
        views = parse_qs(urlsplit(self.path).query, keep_blank_values=True).get("events", [])
        return views[0] if len(views) == 1 else None

    def _send_run_snapshot(self, snapshot: _RunSnapshot) -> None:
        self._send_json(200, _recent_events(snapshot) if self._run_events_view() == "recent" else snapshot)

    def _get_latest_run(self, workspace: _RunReadWorkspace) -> None:
        self._send_run_snapshot(_latest_run_snapshot(workspace.store))

    def _check_run_workspace(self, expected: tuple[str, int] | None) -> None:
        """Check the selected workspace while holding the launch or configuration lock."""
        if expected is not None and expected != (str(self.server.repo_path), self.server.workspace_generation):
            raise _LineageError("WORKSPACE_CHANGED", "The workspace changed before the request could be applied")

    def _send_run_not_found(self, run_id: str) -> None:
        self._send_json(*_run_not_found(run_id))

    def _get_run(self, workspace: _RunReadWorkspace, run_id: str) -> None:
        store = workspace.store
        if self._run_events_view() == "overview":
            _require_run(_HandoffReadStore(store), run_id)  # Reads without reaping executor locks.
            self._send_json(200, {"events": store.get_events_by_kinds(run_id, _OVERVIEW_EVENT_KINDS)})
            return
        snapshot = _run_snapshot(store, run_id)
        if snapshot["run"] is None:
            raise _UnknownRun(run_id)
        self._send_run_snapshot(snapshot)

    def _get_run_report(self, workspace: _RunReadWorkspace, run_id: str) -> None:
        store = workspace.store
        lang = parse_qs(urlsplit(self.path).query).get("lang", ["en"])[0]
        try:
            markdown = generate_battle_report(store, run_id, lang=lang)
        except ValueError as exc:
            if str(exc) == f"Run '{run_id}' not found":
                raise _UnknownRun(run_id) from exc
            raise
        self._send_json(200, {"run_id": run_id, "battle_report_markdown": markdown})

    def _get_run_handoffs(self, workspace: _RunReadWorkspace, run_id: str) -> None:
        store = workspace.store
        _require_run(store, run_id)
        events = store.get_events_by_kinds(run_id, evidence.HANDOFF_EVENT_KINDS)
        receipts = evidence.gate_receipts(events)
        handoffs = evidence.derive_handoffs(events, store.get_milestones(run_id), store.get_tasks(run_id), receipts=receipts)
        self._send_json(200, {"run_id": run_id, "handoffs": handoffs, "receipts": receipts})

    def _get_run_relay_timeline(self, workspace: _RunReadWorkspace, run_id: str) -> None:
        store = workspace.store
        _require_run(store, run_id)
        events = store.get_events_by_kinds(run_id, ("role_invoked", "role_completed"))
        self._send_json(200, evidence.derive_relay_timeline(events, run_id=run_id))

    def _get_run_artifact(self, workspace: _RunReadWorkspace, run_id: str, artifact_key: str) -> None:
        store = workspace.store
        run = _require_run(store, run_id)
        run_dir = Path(run["repo_path"]) / ".baton" / "runs" / run_id
        artifact = evidence.read_artifact(run_dir, store.get_events_by_kinds(run_id, ("role_invoked",)), artifact_key)
        if artifact is None:
            self._send_json(404, {"error": f"Run {run_id!r} recorded no artifact {artifact_key!r}"})
            return
        self._send_json(200, {"run_id": run_id, **artifact})

    def _get_run_gate_log(self, workspace: _RunReadWorkspace, run_id: str, log_key: str) -> None:
        """Tail of the live log of one gate command, named by a recorded ``gate_started`` event."""
        store = workspace.store
        run = _require_run(store, run_id)
        recorded = re.fullmatch(r"[A-Za-z0-9._-]+", log_key) is not None and any(
            _json_object(event.get("payload_json")).get("log_key") == log_key
            for event in store.get_events_by_kinds(run_id, ("gate_started",))
        )
        if not recorded:
            self._send_json(404, {"error": f"Run {run_id!r} recorded no gate log {log_key!r}"})
            return
        try:
            log_path = run_directory(Path(run["repo_path"]), run_id) / "gates" / f"{log_key}.log"
            log = read_gate_live_log(log_path, studio_progress=True)
        except (OSError, ValueError, RuntimeError):
            self._send_json(404, {"error": f"Run {run_id!r} cannot read gate log {log_key!r}"})
            return
        self._send_json(200, {"run_id": run_id, "log_key": log_key, **log})

    def _get_run_live_output(self, workspace: _RunReadWorkspace, run_id: str) -> None:
        """Readable output of one model call from a byte offset, read from the file the runner appends to."""
        # StateStore.get_run may reap stale execution locks; this route only reads.
        run = _require_run(_HandoffReadStore(workspace.store), run_id)
        query = parse_qs(urlsplit(self.path).query, keep_blank_values=True)
        targets, call_ids, offsets = query.get("target", []), query.get("call", []), query.get("offset", ["0"])
        if len(targets) + len(call_ids) != 1 or targets == [""]:
            raise _BadRequest("Provide exactly one of target or call")
        if call_ids and re.fullmatch(r"-?[0-9]{1,18}", call_ids[0], re.ASCII) is None:
            raise _BadRequest("call must be an integer event ID")
        if len(offsets) != 1 or re.fullmatch(r"[0-9]{1,18}", offsets[0], re.ASCII) is None:
            raise _BadRequest("offset must be a non-negative integer")
        offset = int(offsets[0])

        calls = evidence._invocations(workspace.store.get_events_by_kinds(run_id, ("role_invoked", "role_completed")))
        if call_ids:
            call = next((item for item in calls if item["event_id"] == int(call_ids[0])), None)
            if call is None:
                self._send_json(404, {"error": f"Run {run_id!r} recorded no model call {call_ids[0]}"})
                return
        else:
            # A milestone ID matches only milestone-level calls, never the calls of its tasks.
            call = next((item for item in reversed(calls) if item["task_id"] == targets[0]
                         or (not item["task_id"] and item["milestone_id"] == targets[0])), None)
        body: dict[str, Any] = {"call": None, "running": False, "available": False, "offset": 0, "text": "",
                                "eof": True, "reset": False, "capped": False}
        if call is None:
            self._send_json(200, body)
            return

        later = calls[calls.index(call) + 1:]
        target = (call["role"], call["model"], call["task_id"] or "", call["milestone_id"] or "")
        # A cancelled or crashed call never completes; a newer call of the same actor and target ends it.
        running = (
            run["status"] in (RunStatus.PLANNING.value, RunStatus.RUNNING.value, RunStatus.WAITING_HUMAN.value)
            and call["completed_at"] is None
            and not any(target == (other["role"], other["model"], other["task_id"] or "", other["milestone_id"] or "")
                        for other in later)
        )
        key = call["artifact_key"]
        body.update(
            call={"id": call["event_id"], "artifact_key": key, "role": call["role"], "model": call["model"],
                  "task_id": call["task_id"], "milestone_id": call["milestone_id"], "started_at": call["created_at"]},
            running=running, offset=offset,
        )
        # The file belongs to the newest call recorded under its key; an older call has no live output left.
        if key is not None and is_worktree_id(key) and not any(other["artifact_key"] == key for other in later):
            try:
                path = run_directory(Path(run["repo_path"]), run_id) / "live" / f"{key}.log"
                body.update(live_output.read_chunk(path, offset, finished=not running, raw=query.get("raw") == ["1"]))
            except (OSError, ValueError, RuntimeError):
                pass
        self._send_json(200, body)

    def _get_run_approval(self, workspace: _RunReadWorkspace, run_id: str) -> None:
        store = workspace.store
        # Reading the lock in the same snapshot prevents a completed worker from
        # looking interrupted if it releases its lock while this request is reading.
        with store._connect() as conn:
            conn.execute("BEGIN")
            run = store._find_run_row(conn, run_id)
            start = conn.execute(
                "SELECT * FROM events WHERE run_id = ? AND kind = 'final_gate_started' ORDER BY id DESC LIMIT 1",
                (run_id,),
            ).fetchone() if run else None
            if start is not None:
                started = _json_object(start["payload_json"])
                approval_id = started.get("approval_id")
                with self.server._background_approvals_lock:
                    locally_running = (workspace.repo, run_id, approval_id) in self.server._background_approvals
                rows = conn.execute(
                    "SELECT * FROM events WHERE run_id = ? AND id > ? AND kind IN "
                    "('gate_started', 'gate_receipt', 'final_gate_approved', 'final_gate_failed', "
                    "'final_gate_rolled_back', 'lineage_rolled_back') ORDER BY id",
                    (run_id, start["id"]),
                )
                terminal = gate = None
                gates = []
                superseded = False
                for event in rows:
                    kind = event["kind"]
                    if kind in ("final_gate_rolled_back", "lineage_rolled_back"):
                        superseded = True
                        continue
                    payload = _json_object(event["payload_json"])
                    if kind in ("final_gate_approved", "final_gate_failed"):
                        if terminal is None and payload.get("approval_id") == approval_id:
                            terminal = kind, payload
                        elif kind == "final_gate_approved":
                            superseded = True
                    elif terminal is None and payload.get("scope") == "final" and payload.get("target_id") == run_id:
                        if kind == "gate_receipt":
                            gates.append(_background_gate(payload))
                        elif payload.get("approval_id") == approval_id:
                            gate = {key: payload[key] for key in ("index", "total", "command", "log_key", "timeout_sec")}
                            gate.update(started_at=event["created_at"], event_id=event["id"])
                peer_running = not locally_running and terminal is None and any(
                    row["id"] == start["id"] for row in store._live_background_approvals(conn, run_id)
                )

        if run is None:
            self._send_run_not_found(run_id)
            return
        response: dict[str, Any] = {"run_id": run_id, "approval": None}
        if start is None:
            self._send_json(200, response)
            return

        approval = {"approval_id": approval_id, "started_at": start["created_at"], "result_sha": started.get("result_sha")}
        if locally_running or peer_running:
            approval.update(state="running", phase="gating" if gate else "integrating")
            if gate is not None:
                approval["gate"] = gate
        elif terminal is not None and terminal[0] == "final_gate_approved":
            if run["status"] == RunStatus.COMPLETED.value and not superseded:
                approved = terminal[1]
                result = _lineage_approval_result(run_id, approved, approved["changed_files"], gates)
                result["stashed"] = _pending_approval_stash(workspace.repo, approved)
                approval.update(state="succeeded", result=result)
        elif (run["status"] == RunStatus.READY_FOR_FINAL_GATE.value
              and run["result_sha"] == started.get("result_sha") and not superseded):
            if terminal is not None:
                approval.update(state="failed", **{key: terminal[1][key] for key in ("code", "error", "details")})
            else:
                approval.update(state="interrupted", stashed=_pending_approval_stash(workspace.repo, started))

        if "state" in approval:
            response["approval"] = approval
        self._send_json(200, response)

    def _get_run_panel_trace(self, workspace: _RunReadWorkspace, run_id: str) -> None:
        store = workspace.store
        run = _require_run(store, run_id)
        run_dir = Path(run["repo_path"]) / ".baton" / "runs" / run_id
        events = store.get_events_by_kinds(run_id, tuple(evidence._PANEL_EVENT_KINDS))
        self._send_json(200, {"run_id": run_id, **evidence.read_panel_trace(run_dir, events)})

    def _get_run_rfc(self, workspace: _RunReadWorkspace, run_id: str) -> None:
        run = _require_run(workspace.store, run_id)
        run_dir = Path(run["repo_path"]) / ".baton" / "runs" / run_id
        self._send_json(200, {"run_id": run_id, "rfc": evidence.read_rfc_snapshot(run, run_dir)})

    def _get_run_diagnosis(self, workspace: _RunReadWorkspace, run_id: str) -> None:
        self._send_json(*web_diagnosis.get_run_diagnosis(workspace.store, run_id, self.path))

    def _get_run_recovery(self, run_id: str) -> None:
        from .web_recovery import recovery

        self._send_json(200, recovery(self, run_id))

    def _post_run_recovery(self, run_id: str) -> None:
        body = self._read_json_body()
        expected = _expected_workspace(body)
        if (body.keys() != {"expected_workspace", "plan_id"} or not isinstance(body["plan_id"], str)
                or set(body["expected_workspace"]) != {"path", "generation"} or urlsplit(self.path).query):
            raise _BadRequest("Send only plan_id and expected_workspace")
        locale = "en" if self.headers.get("X-Baton-Locale") == "en" else "zh"
        with self.server._launch_lock, self.server.config_lock:
            self._check_run_workspace(expected)
            status, payload = _execute_recovery_locked(self.server, run_id, body["plan_id"], locale=locale)
        self._send_json(status, payload)

    def _get_run_handoff(self, workspace: _RunReadWorkspace, run_id: str) -> None:
        store = _HandoffReadStore(workspace.store)
        run = _require_run(store, run_id)

        cfg = workspace.loader.current
        info = handoff.inspect_handoff(store, workspace.repo, cfg, run_id)
        facts = diagnosis.failure_facts(store, run_id)
        failed_models = diagnosis.failed_models(facts)
        failed_milestone = next(
            (m["milestone_id"] for m in facts["milestones"] if m["status"] == TaskStatus.FAILED.value), None,
        )
        if not facts["failed_tasks"] and run["status"] == RunStatus.FAILED.value:
            events = store.get_events(run_id, limit=-1)
            # A milestone's history starts at its own retry; a planner failure at the latest one.
            epoch_start = (diagnosis.node_retry(events, "milestone", failed_milestone)[0]
                           if failed_milestone is not None else diagnosis._epoch_start_id(events))
            role = "critical_executor" if failed_milestone is not None else "tactical_planner"
            for event in events:
                if event["kind"] != "role_completed" or event["id"] <= epoch_start:
                    continue
                if failed_milestone is not None and event["milestone_id"] != failed_milestone:
                    continue
                payload = evidence._payload(event)
                provider, model = payload.get("provider"), payload.get("model")
                if payload.get("role") == role and isinstance(provider, str) and isinstance(model, str):
                    failed_models.add(f"{provider}:{model}")

        options = scene_mode.target_options(self._readiness(workspace.repo, cfg))
        if facts["failed_tasks"] or failed_milestone is not None:
            options = [option for option in options if cfg.providers[option["provider"]].type != "http"]
        self._send_json(200, {
            "run_id": run_id, "handoff": info, "failed_models": sorted(failed_models), "retry_models": options,
        })

    def _capture_diagnosis_workspace(self) -> tuple[StateStore, BatonConfig, Path]:
        # Check and capture together before any provider probe or model call.
        with self.server.config_lock:
            self._check_run_workspace(self._run_expected)
            return self.server.store, self.server.loader.current, self.server.credentials_path

    def _post_run_diagnosis(self, run_id: str) -> None:
        payload = self._read_json_body()
        store, config, credentials_path = self._capture_diagnosis_workspace()
        self._send_json(*web_diagnosis.post_run_diagnosis(
            store, config, run_id, payload, credentials_path=credentials_path,
            provider_ready=lambda name: self.server.provider_checks(config, (name,))[name]["ok"],
        ))

    def _post_run_diagnosis_chat(self, run_id: str) -> None:
        payload = self._read_json_body()
        store, config, credentials_path = self._capture_diagnosis_workspace()
        self._send_json(*web_diagnosis.post_diagnosis_chat(
            store, config, run_id, payload, credentials_path=credentials_path,
        ))

    def _get_run_evidence(self, workspace: _RunReadWorkspace, run_id: str) -> None:
        store = workspace.store
        run = _require_run(store, run_id)
        run_dir = Path(run["repo_path"]) / ".baton" / "runs" / run_id
        rfc_text = _read_run_rfc_snapshot(run, run_dir)
        events = store.get_events(run_id, limit=-1)
        plan = _read_run_plan(run, workspace.repo)
        plan_bindings: list[CriterionBinding] = []
        if plan and plan.criterion_bindings:
            allowed = (
                set(extract_verification_commands(rfc_text or ""))
                | {command for milestone in plan.milestones for command in milestone.gate_commands}
                | {task.verify_cmd for milestone in plan.milestones for task in milestone.tasks if task.verify_cmd}
            )
            for binding in plan.criterion_bindings:
                commands = [command for command in binding.gate_commands if command in allowed]
                if commands:
                    plan_bindings.append(replace(binding, gate_commands=commands))
        table = evidence.derive_evidence(rfc_text, events, run_dir=run_dir, plan_bindings=plan_bindings)
        if not plan_bindings and not any(
            event["kind"] == "criterion_binding_confirmed" or (
                event["kind"] == "guided_launch_selection"
                and {"lineup", "panel", "criterion_bindings"}.intersection(_json_object(event["payload_json"]))
            )
            for event in events
        ):
            # Keep the existing summary shape for runs outside the binding workflow.
            del table["summary"]["bound_not_run"]
            del table["summary"]["proposals"]
        self._send_json(200, {"run_id": run_id, **table})

    def _get_run_diff(self, workspace: _RunReadWorkspace, run_id: str) -> None:
        # StateStore.get_run may reap stale execution locks; this route only reads.
        run = _require_run(_HandoffReadStore(workspace.store), run_id)
        files = parse_qs(urlsplit(self.path).query, keep_blank_values=True).get("file")
        if files is not None and len(files) != 1:
            raise _BadRequest("Provide at most one file")
        try:
            body = signoff_diff.run_diff(workspace.store, run, file=files[0] if files else None)
        except signoff_diff.DiffUnavailable as exc:
            raise _LineageError("DIFF_UNAVAILABLE", str(exc), reason=exc.reason) from exc
        except signoff_diff.UnknownDiffFile as exc:
            raise _BadRequest(str(exc)) from exc
        self._send_json(200, body)

    def _get_run_node_models(self, workspace: _RunReadWorkspace, run_id: str) -> None:
        # StateStore.get_run may reap stale execution locks; this route only reads.
        run = _require_run(_HandoffReadStore(workspace.store), run_id)
        cfg = workspace.loader.current
        self._send_json(200, _node_models_body(workspace.store, run, cfg, self._readiness(workspace.repo, cfg)))

    def _post_run_confirm_criterion_binding(self, run_id: str) -> None:
        store = self.server.store
        run = _require_run(store, run_id)
        if run["status"] == RunStatus.SUPERSEDED.value:
            raise RunTerminalError(run_id, run["status"])
        index, text, commands = _criterion_binding_fields(self._read_json_body(), "binding")
        run_dir = self.server.repo_path / ".baton" / "runs" / run_id
        rfc_text = _read_run_rfc_snapshot(run, run_dir) or ""
        if not any((criterion["index"], criterion["text"]) == (index, text)
                   for criterion in evidence.acceptance_criteria(rfc_text)):
            raise _BadRequest("The criterion index and text must match the run's RFC snapshot")

        allowed = set(extract_verification_commands(rfc_text))
        plan = _read_run_plan(run, self.server.repo_path)
        proposal = None
        if plan is not None:
            for milestone in plan.milestones:
                allowed.update(milestone.gate_commands)
                allowed.update(task.verify_cmd for task in milestone.tasks if task.verify_cmd)
            proposal = next((binding for binding in reversed(plan.criterion_bindings)
                             if (binding.criterion_index, binding.criterion_text) == (index, text)), None)
        for command in commands:
            if command not in allowed:
                raise _BadRequest(f"Binding names a command that is not a verification command of the RFC or plan: {command}")

        commands = list(dict.fromkeys(commands))
        source = "human_confirmed" if proposal and (set(proposal.gate_commands) & allowed) == set(commands) else "human_edited"
        saved = CriterionBinding(f"AC-{index}", index, text, commands, source, confirmed=True).to_dict()
        # Another process can archive or supersede the run while we read its RFC and plan.
        with store._write_transaction() as conn:
            current = store._require_decision_run(conn, run_id)
            if current["status"] == RunStatus.SUPERSEDED.value:
                raise RunTerminalError(run_id, current["status"])
            store._log_event_in_conn(conn, run_id, "criterion_binding_confirmed", actor="human",
                                     message=f"Criterion {index} bound to {len(commands)} gate command(s)", payload=saved)
        self._send_json(200, {"ok": True, "run_id": run_id, "binding": saved})

    def _get_run_case_export(self, run_id: str) -> None:
        query = parse_qs(urlsplit(self.path).query, keep_blank_values=True)
        include_reviews = query.get("include_reviews", ["1"])[0]
        anonymize = query.get("anonymize", ["0"])[0]
        for name, value in (("include_reviews", include_reviews), ("anonymize", anonymize)):
            if value not in {"0", "1"}:
                raise _BadRequest(f"{name} must be 0 or 1")
        try:
            with self.server.config_lock:
                self._check_run_workspace(self._run_expected)
                store, config = self.server.store, self.server.loader.current
                credentials_path = self.server.credentials_path
            bundle = case_export.export_sanitized_case(
                store,
                run_id,
                title=query.get("title", [None])[0],
                include_review_summaries=include_reviews == "1",
                anonymize_run_id=anonymize == "1",
                credentials_path=credentials_path,
                config=config,
            )
        except LookupError:
            self._send_json(404, {"error": "Run not found"})
            return
        except ValueError as exc:
            raise _BadRequest(str(exc)) from exc
        report = bundle["redaction_report"]
        if report["clean"] is not True:
            self._send_json(422, {"error": "Case export blocked by the redaction audit",
                                  "code": "REDACTION_FAILED", "redaction_report": report})
            return
        self._send_json(200, bundle)

    def _write_sse(self, event: str, payload: Mapping[str, Any]) -> None:
        frame = f"event: {event}\ndata: {json.dumps(dict(payload))}\n\n"
        self.wfile.write(frame.encode("utf-8"))
        self.wfile.flush()

    @staticmethod
    def _sse_snapshot_signature(snapshot: _RunSnapshot) -> tuple[Any, ...]:
        run = snapshot["run"] or {}
        tasks_sig = tuple(
            (
                task.get("id"),
                task.get("status"),
                task.get("attempts"),
                task.get("current_role"),
                task.get("assigned_model"),
            )
            for task in snapshot["tasks"]
        )
        milestones_sig = tuple(
            (milestone.get("id"), milestone.get("status"))
            for milestone in snapshot["milestones"]
        )
        quotas_sig = tuple(
            sorted(
                (
                    quota.get("provider"),
                    quota.get("cooldown_until"),
                    quota.get("cooldown_hits"),
                    quota.get("reset_at", 0.0),
                    quota.get("quota_kind", ""),
                    round(float(quota.get("remaining_sec") or 0.0)) > 0,
                )
                for quota in snapshot["quotas"]
            )
        )
        return (
            run.get("id"),
            run.get("status"),
            run.get("updated_at"),
            len(snapshot["events"]),
            tasks_sig,
            milestones_sig,
            quotas_sig,
        )

    @classmethod
    def _stream_changed(cls, store: StateStore, previous: _RunSnapshot, signature: tuple[Any, ...]) -> bool:
        """Poll the append-only event tail and live state in one SQLite connection."""
        prev_run_id = (previous["run"] or {}).get("id")
        events = previous["events"]
        prev_last_id = events[-1]["id"] if events else None
        probe = store.get_stream_probe(prev_run_id, prev_last_id)
        run = probe["run"]
        if run is None:
            return previous["run"] is not None
        if run["id"] != prev_run_id or probe["last_event_id"] != prev_last_id:
            return True
        # A task may advance without a new event. Quotas can expire without any database write.
        return cls._sse_snapshot_signature({
            **previous, "run": run, "milestones": probe["milestones"],
            "tasks": probe["tasks"], "quotas": probe["quotas"],
        }) != signature

    def _get_run_stream(self, expected: tuple[str, int] | None) -> None:
        once = "1" in parse_qs(urlsplit(self.path).query).get("once", [])
        with self.server.config_lock:
            self._check_run_workspace(expected)
            store = self.server.store
        previous = _latest_run_snapshot(store)
        previous_sig = self._sse_snapshot_signature(previous)
        if not once:
            self.server._note_stream_connected()
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "keep-alive")
            self._send_cors_headers()
            self.end_headers()
            self._write_sse("snapshot", _recent_events(previous))
            if once:
                return

            last_write = time.monotonic()
            grace = self.server.exit_on_disconnect_sec
            wait_step = min(1.0, max(0.05, grace / 3.0)) if grace is not None else 1.0
            while not self.server.shutdown_event.wait(wait_step):
                if self._stream_access_revoked() or (grace is not None and _is_socket_closed(self.connection)):
                    break
                if expected is not None:
                    with self.server.config_lock:
                        self._check_run_workspace(expected)
                current_store = store if expected is not None else self.server.store
                if current_store is store and not self._stream_changed(store, previous, previous_sig):
                    if time.monotonic() - last_write >= 15:
                        self.wfile.write(b": keep-alive\n\n")
                        self.wfile.flush()
                        last_write = time.monotonic()
                    continue
                store = current_store
                current = _latest_run_snapshot(store)
                current_sig = self._sse_snapshot_signature(current)
                before, after = previous["run"] or {}, current["run"] or {}
                same_run = before.get("id") == after.get("id")
                previous_count = len(previous["events"])
                if current_sig != previous_sig:
                    self._write_sse("snapshot", _recent_events(current))
                    first_new_event = previous_count if same_run else 0
                    for event in current["events"][first_new_event:][-STREAM_EVENT_LIMIT:]:
                        self._write_sse("event", event)
                    previous = current
                    previous_sig = current_sig
                    last_write = time.monotonic()
        except (ConnectionError, _LineageError):
            pass
        finally:
            if not once:
                self.server._note_stream_disconnected()
            self.close_connection = True

    def _spawn_run_daemon(self, run_id: str, failure_status: RunStatus, *, resume_event_id: int | None = None) -> int | None:
        status, body = _spawn_run_daemon(self.server, run_id, failure_status, resume_event_id=resume_event_id)
        if status != 200:
            self._send_json(status, body)
            return None
        return body["daemon_pid"]

    def _refuse_remote_launch(self, replanned: str = "") -> bool:
        """The checks a spec names run on this computer, so a device that may send one can run commands here."""
        if not self._remote_auth_required() or self.server.remote_auth.allow_remote_launch:
            return False
        if replanned:  # a page of v1.4.0 noted this in the session first, and every page would go on waiting for it
            with _session_lock(repo := self.server.repo_path):
                session = _load_guided_session(repo)
                if isinstance(notes := session.get("replan_pending"), dict) and notes.pop(replanned, None):
                    _save_guided_session(repo, session)
        self._send_json(403, {
            "error": "Starting runs from a paired device is disabled in Desktop Settings.",
            "code": "REMOTE_LAUNCH_DISABLED",
        })
        return True

    def _post_run_start(self) -> None:
        payload = self._read_json_body()
        if self._refuse_remote_launch():
            return
        with self.server._launch_lock:
            self._check_run_workspace(self._run_expected)
            self._start_run(payload)

    def _preview_launch_review(self) -> None:
        from . import review_separation as rs

        body = self._read_json_body()
        policy = body.get("review_separation")
        if policy not in rs.POLICY_VALUES or not body.get("expected_workspace"):
            raise _BadRequest("Expected review_separation and expected_workspace")
        with self.server._launch_lock:
            self._check_run_workspace(self._run_expected)
            self._check_config_workspace_locked(body)
            cfg = self.server.loader.current
            specs = self._structured_lineup(body.get("lineup"), cfg)["model_overrides"]
            readiness = self._readiness(self.server.repo_path, cfg)
            models = readiness.catalog or self._catalog_models()
            snapshot = rs.launch_activation(cfg, specs, _ready_providers(readiness), models,
                                            _request_flag(body, "subscription_only"))
        # Before planning, any executor can be the last integrated writer.
        conflicts, alternatives = [], {}
        reviewers = {"milestone_reviewer"}
        if policy == "strict":
            reviewers.update(("micro_orchestrator", "review", "reviewer"))
        if snapshot.active and policy != "relaxed":
            candidates, covered = {}, set()
            for name in sorted(specs.keys() & reviewers):
                role, _ = cfg.resolve_role(name, specs)
                own = rs.identity_key(role.provider, role.model, models=models)
                for item in (role, *role.fallback):
                    key = rs.identity_key(item.provider, item.model, models=models)
                    spec = f"{item.provider}:{item.model}"
                    if spec in snapshot.excluded or rs._review_refusal(spec, cfg.providers[item.provider], False):
                        continue
                    if key != own and (policy == "default" or key not in snapshot.exec_models):
                        covered.add(name)  # This backup reviews whenever the first model wrote last.
                    if key not in snapshot.exec_models:
                        _, _, effort = model_catalog.split_spec(item.model, item.provider)
                        candidates.setdefault(key, f"{item.provider}:{key}" + (f"@{effort}" if effort else ""))
            for name, spec in specs.items():
                if (name not in reviewers or name in covered
                        or rs.identity_key(*spec.split(":", 1), models=models) not in snapshot.exec_models):
                    continue
                choices = sorted(candidates.values())
                alternatives[name] = choices
                conflicts.append(dict(node_id=name, kind="cross_node" if choices else "unsatisfiable",
                                      detail=name, suggestions=choices))
        self._send_json(200, dict(policy=policy, active=snapshot.active, conflicts=conflicts,
                                  alternatives=alternatives, disabled_reasons={}))

    def _post_run_repair_preview(self) -> None:
        """Read-only repair authorization for the launch confirmation: no run, no model call, no secret."""
        payload = self._read_json_body()
        unknown = sorted(payload.keys() - {"lineup", "scenes", "allow_repair_effort_step_up"})
        if unknown:
            raise _BadRequest(f"Unknown repair preview field(s): {', '.join(unknown)}")
        if "lineup" not in payload:
            raise _BadRequest("lineup is required")
        allow = _request_flag(payload, "allow_repair_effort_step_up")
        with self.server._launch_lock:
            # The same workspace guard, lineup and scene normalization and readiness check as a launch.
            self._check_run_workspace(self._run_expected)
            with self.server.config_lock:
                repo, loader, store = self.server.repo_path, self.server.loader, self.server.store
                workspace = {"path": str(repo), "generation": self.server.workspace_generation}
            lineup = self._structured_lineup(payload["lineup"], loader.current)
            validated_scenes = _launch_scenes(payload, lineup)
            self._preflight("overnight", lineup, model_overrides=lineup["model_overrides"])
            snapshot = self._repair_snapshot(lineup, validated_scenes, allow, repo, loader, store, workspace)
        self._send_json(200, {"repair_snapshot": snapshot})

    def _repair_snapshot(
        self, lineup: dict[str, Any], validated_scenes: scene_mode.SceneTable | None, allow: bool,
        repo: Path, loader: HotReloadConfig, store: StateStore, workspace: dict[str, Any],
    ) -> dict[str, Any]:
        """What a launch with this lineup authorizes for repair, in the JSON form the client echoes.

        The caller holds the launch lock and ran the launch preflight. Reads the workspace catalog only.
        """
        overrides = lineup["model_overrides"]
        scenes = None
        if validated_scenes is not None:
            normalized, _ = scene_mode.normalize_scene_table(validated_scenes, self._readiness())
            # A launch saves a table only when some slot has a target; the engine then reads None.
            if any(specs for slots in normalized.values() for specs in slots.values()):
                scenes = scene_mode.validate_scene_table(normalized)
        engine = OrchestrationEngine(repo, loader, store, credentials_path=self.server.credentials_path)
        # Before planning there are no tasks, so show each execution role's ceiling. Nodes may narrow it later.
        # A role's scene seats and ranking depend on the task's domain, so each domain gets its own plan
        # (`task:<role>:<domain>`, `milestone:<domain>`); the engine freezes a node against its own domain.
        # `task:<role>` and `milestone:` keep the domain-less form older snapshots used.
        roles = [role for role in loader.current.roles if role not in _NON_EXECUTION_ROLES]
        plans = {}
        for role in roles:
            tier = TaskTier.CRITICAL if role == "critical_executor" else TaskTier.ROUTINE
            for domain in (None, *scene_mode.DOMAINS):
                plans[f"task:{role}" + (f":{domain}" if domain else "")] = asdict(engine.preview_repair(
                    task=TaskSpec(id=f"preview-{role}", title=role, tier=tier, assignee_role=role, domain=domain),
                    overrides=overrides, scenes=scenes, allow_repair_effort_step_up=allow,
                ))
        for domain in ("", *scene_mode.DOMAINS):
            plans["milestone:" + domain] = asdict(engine.preview_repair(
                task=None, overrides=overrides, scenes=scenes, domain=domain, allow_repair_effort_step_up=allow,
            ))
        authorization = plans["milestone:"]["authorization"]
        return json.loads(json.dumps({
            "version": plans["milestone:"]["version"], "workspace": workspace,
            "allow_repair_effort_step_up": allow, "lineup_digest": authorization["lineup_digest"],
            "scenes_digest": authorization["scenes_digest"], "plans": plans,
        }))

    def _effective_lineup(self, overrides: dict[str, str], config: BatonConfig | None = None) -> dict[str, Any]:
        if config is None:
            with self.server.config_lock:
                config = self.server.loader.current
        roles, models = {}, {}
        for name in config.roles:
            role, _ = config.resolve_role(name, overrides)
            roles[name] = role.provider
            models[name] = f"{role.provider}:{role.model}"
        return {"roles": roles, "model_overrides": models}

    def _structured_lineup(self, value: object, config: BatonConfig | None = None) -> dict[str, Any]:
        if not isinstance(value, dict) or not isinstance(value.get("roles"), dict) or not isinstance(
            value.get("model_overrides"), dict
        ):
            raise _BadRequest("lineup must contain roles and model_overrides objects")
        roles, models = value["roles"], value["model_overrides"]
        if any(not isinstance(k, str) or not isinstance(v, str) for k, v in roles.items()) or any(
            not isinstance(k, str) or not isinstance(v, str) for k, v in models.items()
        ):
            raise _BadRequest("lineup roles and model_overrides must map strings to strings")
        if any(role not in roles or not spec.startswith(f"{roles[role]}:")
               or not spec.partition(":")[2].strip() for role, spec in models.items()):
            raise _BadRequest("lineup model overrides must match their role providers")
        overrides = self._lineup_overrides({"role_providers": roles, "model_overrides": models}, config)
        effective = self._effective_lineup(overrides, config)
        # The caller supplies a complete lineup. Do not fill missing roles silently.
        if set(roles) != set(effective["roles"]):
            raise _BadRequest("lineup must include every configured role")
        if any(effective["roles"].get(role) != provider for role, provider in roles.items()):
            raise _BadRequest("lineup model overrides must match their role providers")
        return {**deepcopy(value), **effective}

    def _preflight(
        self, mode: str, lineup: dict[str, Any] | None = None, panelists: Any = None, *,
        cross_review: bool = False, model_overrides: dict[str, str] | None = None,
    ) -> tuple[dict[str, Any] | None, list[RoleFallbackWarning]]:
        """Refuse a launch that cannot run, or return its panel plan and role warnings.

        ``panelists`` are the specialists the user chose for this run in place of the planned ones.
        """
        with self.server.config_lock:
            repo, config = self.server.repo_path, self.server.loader.current
        try:
            scan = _scan_launch_host(repo, config, self.server.credentials_path)
            snapshot = self._readiness(repo, config, scan_result=scan)
            self._launch_readiness = snapshot
            hints = provider_hints(snapshot, scan, config)
            readiness = (
                evaluate_role_readiness(config, snapshot, hints, model_overrides=model_overrides)
                if lineup is None else RoleReadiness()
            )
        except (OSError, ValueError) as exc:
            raise _SessionIOError(f"Provider readiness could not be checked: {exc}",
                                  code="READINESS_UNAVAILABLE") from exc
        try:
            validate_launch_selection(mode, snapshot, lineup=lineup)  # type: ignore[arg-type]
        except LaunchSelectionError as exc:
            if (cross_review and mode == "panel" and not readiness.not_ready
                    and not {"lineup_unavailable", "effort_not_allowed"}.intersection(exc.codes)):
                return None, readiness.warnings
            fallback = recommend_workflow("large" if mode == "panel" else "medium", snapshot)
            if mode == "panel" and fallback.mode == "panel":
                fallback = recommend_workflow("medium", snapshot)
            details: dict[str, Any] = {"codes": list(exc.codes), "fallback": asdict(fallback)}
            if readiness.not_ready:
                details["codes"].append("role_provider_not_ready")
                details["not_ready"] = readiness.not_ready
            elif "lineup_unavailable" in exc.codes and lineup is not None:
                roles = lineup.get("roles")
                ready = set(_ready_providers(snapshot))
                details["not_ready"] = [
                    {"role": role, **describe_unready_provider(provider, snapshot, hints)}
                    for role, provider in roles.items()
                    if isinstance(role, str) and isinstance(provider, str) and provider not in ready
                ] if isinstance(roles, dict) else []
            if exc.effort_changes:
                # The team asks for an effort its tool does not offer: refuse, and say what would work.
                details["effort_changes"] = list(exc.effort_changes)
                details["suggested_lineup"] = exc.suggested_lineup
            raise _LineageError("LAUNCH_PREFLIGHT", str(exc), **details) from exc
        if readiness.not_ready:
            raise _LineageError("LAUNCH_PREFLIGHT", "One or more roles have no ready provider.",
                                codes=["role_provider_not_ready"], not_ready=readiness.not_ready)
        if mode != "panel":
            return None, readiness.warnings
        plan = snapshot.panel_plan
        if plan is None or (panelists is None and not cross_review):
            return plan, readiness.warnings
        ready = [p.provider_id for p in snapshot.providers if p.provider_ready and p.credential_ready]
        if panelists is not None:
            models = snapshot.catalog if cross_review else None
            if models is None:
                cache = _model_catalog_cache_path(self.server.credentials_path)
                models = tuple(model_catalog.ensure_resolved(model_catalog.get_model_catalog(cache_path=cache)["models"]))
            try:
                plan, code = customize_panel_plan(plan, panelists, ready, models)
            except ValueError as exc:
                raise _BadRequest(str(exc)) from exc
            if code:
                if cross_review:
                    return None, readiness.warnings
                # No fallback: the panel itself can still run, only these choices cannot.
                raise _LineageError("LAUNCH_PREFLIGHT", f"The chosen specialists cannot run: {code}", codes=[code])
        if cross_review and plan is not None and any(member["provider"] not in ready for member in plan["members"]):
            return None, readiness.warnings
        return plan, readiness.warnings

    def _launch_choices(self, run: dict[str, Any]) -> dict[str, Any]:
        with self.server.store._connect() as conn:
            return web_unattended.latest_payload(conn, run["id"], "guided_launch_selection")

    def _run_selection(self, run: dict[str, Any], choices=None) -> tuple[dict[str, Any], bool, str | None, bool | None]:
        """A persisted lineup is managed. Model overrides alone do not imply a lineup."""
        if choices is None:
            choices = self._launch_choices(run)
        if isinstance(choices.get("lineup"), dict):
            lean = choices.get("lean_flow")
            return choices["lineup"], True, choices.get("preset"), lean if isinstance(lean, bool) else None
        try:
            overrides = json.loads(run["model_overrides_json"] or "{}")
            if not isinstance(overrides, dict) or any(
                not isinstance(key, str) or not isinstance(value, str) for key, value in overrides.items()
            ):
                raise ValueError("Run model overrides are not a string mapping")
        except (TypeError, ValueError) as exc:
            raise _LineageError("RUN_STALE", f"Run model overrides are invalid: {exc}") from exc
        # Model overrides are also used by launches without a managed lineup.
        return self._effective_lineup(overrides), False, None, None

    def _record_session_run(self, run: dict[str, Any], lineup: dict[str, Any], preset: str | None,
                            *, only_if_current: bool = False, stage: str = "build") -> None:
        repo = self.server.repo_path
        with _session_lock(repo):
            session = _load_guided_session(repo)
            key = session["workflow"]["launch_request_id"]
            fields = ("messages", "latest_rfc_draft", "guided_pasted_rfc", "guided_input")
            has_draft = any(session["brainstorm"].get(k) for k in fields)
            if only_if_current:
                if session["active_run_id"] is not None or (key != run["launch_request_id"] and (key or has_draft)):
                    return
                if run["status"] in ("READY_FOR_FINAL_GATE", "COMPLETED", "PAUSED"):
                    stage = "signoff"
                elif run["status"] == "SUPERSEDED":
                    stage = "blueprint"
            # A revision from another device can hide a new plan even if the two RFCs are identical.
            if (run.get("parent_run_id") and session["active_run_id"] != run["parent_run_id"]
                    and session["active_stage"] in ("setup", "blueprint") and has_draft):
                session["displaced_draft"] = True
            session["workspace_path"] = str(repo)
            session["active_stage"] = stage
            session["active_run_id"] = run["id"]
            session["workflow"].update(mode=run["mode"], lineup=deepcopy(lineup),
                                       panel_enabled=run["mode"] == "panel",
                                       launch_request_id=run["launch_request_id"])
            if preset is not None:
                session["workflow"]["preset"] = preset
            session["open_human_gate"] = None
            session["open_drawer"] = None
            return _save_guided_session(repo, session)

    def _run_rfc_text(self, run_id: str | None) -> str:
        run = self.server.store.get_run(run_id) if run_id else None
        if not run:
            return ""
        repo_root = self.server.repo_path.resolve()
        try:
            run_dir = run_directory(repo_root, run_id)
        except ValueError:
            run_dir = None
        text = _read_run_rfc_snapshot(run, run_dir) if run_dir is not None else None
        if not text:
            raw_rfc = run.get("rfc_path")
            if isinstance(raw_rfc, str) and raw_rfc.strip():
                candidate = Path(raw_rfc) if Path(raw_rfc).is_absolute() else (repo_root / raw_rfc)
                try:
                    if not candidate.is_symlink():
                        resolved = candidate.resolve()
                        if resolved.is_relative_to(repo_root) and resolved.is_file():
                            with resolved.open("rb") as handle:
                                data = handle.read(evidence.ARTIFACT_MAX_BYTES + 1)
                            if len(data) <= evidence.ARTIFACT_MAX_BYTES:
                                text = data.decode("utf-8")
                except (OSError, RuntimeError, UnicodeError, ValueError):
                    text = None
        return (text or "").replace("\r\n", "\n")

    def _never_started(self, draft: Mapping[str, Any]) -> bool:
        """No run was started with what the user wrote here, so it is kept nowhere else."""
        lane = ["guided_pasted_rfc"] if draft.get("guided_entry") == "paste" else []
        texts = (str(draft.get(key) or "") for key in (*lane, "latest_rfc_draft", "guided_pasted_rfc", "guided_input"))
        text = next((text.strip() for text in texts if text.strip()), "").replace("\r\n", "\n")
        return bool(text) and not any(text in self._run_rfc_text(run["id"]) for run in self.server.store.list_runs(-1))

    def _recover_run_rfc_text(self, run_id: str, pasted: bool) -> str:
        """All a run was held to, as the draft of its next blueprint: the text it ran with.

        v1.4.0 put the spec before it, what was asked for and a revised blueprint into that text. What was asked for in
        words then stays below the spec. A revised blueprint replaced everything before it, and its model wrote the
        request into it, but not the notes on single lines. Nobody did so for a ``pasted`` one.
        """
        held = self._run_rfc_text(run_id)
        if held and "\n\n## Requested changes\n\n" not in held:
            return held
        store = self.server.store
        parent = (store.get_run(run_id) or {}).get("parent_run_id")
        note = next((event["message"] for event in (store.get_events(parent, limit=-1) if parent else ())
                     if event["kind"] == "revision_requested"
                     and _json_object(event["payload_json"]).get("revision_run_id") == run_id), None)
        if note is None:
            return held
        words, blueprint = split_note(note)
        if blueprint and not pasted:
            words = line_notes(words)
        spec = blueprint or self._recover_run_rfc_text(parent, pasted)
        return with_request(spec, words) if spec.strip() else held

    def _set_session_stage(self, run_id: str, stage: str) -> None:
        repo = self.server.repo_path
        recovered_rfc = self._recover_run_rfc_text(
            run_id, _load_guided_session(repo)["brainstorm"].get("guided_entry") == "paste") if stage == "blueprint" else ""
        _set_session_stage_in(repo, run_id, stage, recovered_rfc=recovered_rfc, never_started=self._never_started)

    def _existing_launch(self, request_id: str, deterministic_id: str) -> dict[str, Any] | None:
        store = self.server.store
        run = store.get_run_by_launch_request_id(request_id) or store.get_run(deterministic_id)
        if run is None:
            return None
        if (Path(run["repo_path"]).resolve() != self.server.repo_path
                or run["launch_request_id"] not in (None, request_id)):
            raise _LineageError("LAUNCH_KEY_CONFLICT", "Launch request ID belongs to another run")
        if run["launch_request_id"] is None:
            # The deterministic run ID is durable in the creation transaction.
            # Recover the indexed key if a process stopped immediately after insert.
            with store._connect() as conn:
                conn.execute("UPDATE runs SET launch_request_id = ? WHERE id = ? AND launch_request_id IS NULL",
                             (request_id, run["id"]))
            run = store.get_run(run["id"])
        return run

    def _send_existing_launch(self, run: dict[str, Any]) -> None:
        lineup, _, preset, _ = self._run_selection(run)
        rev = self._record_session_run(run, lineup, preset, only_if_current=True)
        body: dict[str, Any] = {"run_id": run["id"], "daemon_pid": None, "status": run["status"], "reused": True}
        if rev is not None:
            body["session_revision"] = rev
        self._send_json(200, body)

    def _launch_approval_policy(self, mode: str, payload: dict[str, Any]) -> ApprovalPolicy:
        explicit_policy = payload.get("approval_policy")
        if "approval_policy" in payload and not isinstance(explicit_policy, (str, list)):
            raise _BadRequest("approval_policy must be a preset name or an array of gates")
        try:
            with self.server.config_lock:
                project_gates = self.server.loader.current.policies.require_human_approval_at
            return resolve_launch_policy(mode, explicit_policy, project_gates)
        except ValueError as exc:
            raise _BadRequest(f"Invalid approval_policy ({exc})") from exc

    def _reject_metered_launch(self, lineup: dict[str, Any], panel: dict[str, Any] | None = None) -> bool:
        with self.server.config_lock:
            blocked = _blocked_subscription_providers(lineup, self.server.loader.current, panel)
        if not blocked:
            return False
        self._send_json(400, {
            "error": "subscription_only blocks non-subscription providers: " + ", ".join(blocked),
            "blocked_providers": blocked,
        })
        return True

    def _start_run(self, payload: dict[str, Any]) -> None:
        cfg = self.server.loader.current
        if "review_separation" in payload:
            policy = payload["review_separation"]
            if policy not in rs.POLICY_VALUES:
                raise _BadRequest("Invalid review_separation")
        else:
            raw_policy = getattr(getattr(cfg, "policies", None), "review_separation", None)
            policy = raw_policy if raw_policy in rs.POLICY_VALUES else "relaxed"
        request_id = payload.get("launch_request_id")
        deterministic_id = None
        if request_id is not None:
            if (not isinstance(request_id, str) or not request_id.strip() or len(request_id) > 256
                    or "\0" in request_id):
                raise _BadRequest("launch_request_id must be a non-empty string of at most 256 characters")
            try:
                request_bytes = request_id.encode("utf-8")
            except UnicodeEncodeError as exc:
                raise _BadRequest("launch_request_id must be valid UTF-8 text") from exc
            deterministic_id = "run-request-" + hashlib.sha256(request_bytes).hexdigest()
            if (existing := self._existing_launch(request_id, deterministic_id)) is not None:
                return self._send_existing_launch(existing)
        mode = payload.get("mode", "overnight")
        if mode not in ("overnight", "interactive", "panel"):
            raise _BadRequest("mode must be overnight, interactive or panel")
        approval_policy = self._launch_approval_policy(mode, payload)
        cross_review = _request_flag(payload, "cross_review")
        if "subscription_only" in payload:
            subscription_only = _request_flag(payload, "subscription_only")
        else:
            with self.server.config_lock:
                subscription_only = self.server.loader.current.policies.subscription_only
        selected_lineup = self._structured_lineup(payload["lineup"]) if "lineup" in payload else None
        if selected_lineup is not None and ("role_providers" in payload or "model_overrides" in payload):
            raise _BadRequest("lineup cannot be combined with role_providers or model_overrides")
        if subscription_only and selected_lineup is not None and self._reject_metered_launch(selected_lineup):
            return
        preset = payload.get("preset")
        if preset is not None and not isinstance(preset, str):
            raise _BadRequest("preset must be a string or null")
        lean_flow = _request_flag(payload, "lean_flow") if "lean_flow" in payload else None
        if lean_flow is not None and selected_lineup is None:
            raise _BadRequest("lean_flow requires a lineup")
        pause_after_plan = _request_flag(payload, "pause_after_plan")
        launch_locale = payload.get("locale")
        if launch_locale is not None and launch_locale not in ("zh", "en"):
            raise _BadRequest("locale must be zh or en")
        validated_scenes = _launch_scenes(payload, selected_lineup)
        if "criterion_bindings" in payload and selected_lineup is None:
            raise _BadRequest("criterion_bindings requires a lineup")
        repair_allow = _request_flag(payload, "allow_repair_effort_step_up")
        if selected_lineup is None and {"allow_repair_effort_step_up", "repair_snapshot"} & payload.keys():
            raise _BadRequest("allow_repair_effort_step_up and repair_snapshot require a lineup")
        confirmed_repair = _confirmed_repair_snapshot(payload["repair_snapshot"]) if "repair_snapshot" in payload else None
        if repair_allow and confirmed_repair is None:
            raise _BadRequest("allow_repair_effort_step_up requires the repair_snapshot that was shown")
        overrides = selected_lineup["model_overrides"] if selected_lineup is not None else self._lineup_overrides(payload)
        if "panelists" in payload and mode != "panel":
            raise _BadRequest("panelists requires panel mode")
        markdown = payload.get("rfc_markdown", "")
        if not isinstance(markdown, str):
            raise _BadRequest("rfc_markdown must be a string")

        repo = self.server.repo_path
        rfc_path = None
        if not markdown.strip():
            supplied_path = payload.get("rfc_path")
            if not isinstance(supplied_path, str) or not supplied_path.strip():
                raise _BadRequest("Provide rfc_markdown or rfc_path")
            rfc_path = _resolve_rfc_path(repo, supplied_path)
        bindings = None
        if "criterion_bindings" in payload:
            raw_bindings = payload["criterion_bindings"]
            if raw_bindings and rfc_path is not None:
                try:
                    markdown = rfc_path.read_bytes().decode("utf-8")
                except (OSError, UnicodeError) as exc:
                    raise _BadRequest("Cannot read rfc_path as UTF-8 text") from exc
            bindings = _launch_criterion_bindings(raw_bindings, markdown)

        panel, warnings = self._preflight(mode, selected_lineup, payload.get("panelists"),
                                          cross_review=cross_review, model_overrides=overrides)
        if cross_review:
            settings = panel_settings_from_plan(self.server.loader.current.panel, panel) if panel is not None else None
            if settings is None:
                self._send_json(409, {"code": "ineligible", "snapshot": None})
                return
            resolved = build_confirmation_snapshot(settings, {
                "provider": settings.synthesizer_provider, "model": settings.synthesizer_model,
            }, models=_catalog_models(self.server))
            valid, code, confirmed = validate_snapshot(payload.get("cross_review_snapshot"), resolved)
            if not valid:
                self._send_json(409, {"code": code, "snapshot": confirmed})
                return
            assert confirmed is not None and panel is not None
            # Use the canonically confirmed seat specs for transport, including their exact effort.
            panel = {
                **panel, "cross_review": True, "cross_review_snapshot": confirmed,
                "members": [
                    {**member, "provider": seat["provider"],
                     "model": f"{seat['model']}@{seat['effort']}" if seat["effort"] else seat["model"]}
                    for member, seat in zip(panel["members"], confirmed["seats"], strict=True)
                ],
            }
        if subscription_only and panel is not None and self._reject_metered_launch({}, panel):
            return
        effective_lineup = selected_lineup or self._effective_lineup(overrides)
        selection: dict[str, Any] = {"lineup": effective_lineup, "preset": preset} if selected_lineup is not None else {}
        selection["subscription_only"] = subscription_only
        readiness = getattr(self, "_launch_readiness", None) or self._readiness(repo, cfg)
        activation = rs.launch_activation(cfg, effective_lineup["model_overrides"], _ready_providers(readiness),
                                          readiness.catalog or self._catalog_models(), subscription_only)
        selection["_review_separation_snapshot"] = (policy, activation)
        guided = self._run_expected is not None or selected_lineup is not None
        if "unattended" in payload or (guided and self.server.loader.current.unattended.enabled):
            if not self._run_expected:
                raise _BadRequest("expected_workspace is required")
            selection.update(unattended=payload.get("unattended", {}), workspace=self._run_expected)
        if lean_flow is not None:
            selection["lean_flow"] = lean_flow
        if pause_after_plan:
            selection["pause_after_plan"] = True
        if launch_locale is not None:
            selection["locale"] = launch_locale
        if validated_scenes is not None:
            normalized_scenes, _ = scene_mode.normalize_scene_table(validated_scenes, self._readiness())
            if any(specs for slots in normalized_scenes.values() for specs in slots.values()):
                selection["scenes"] = {"version": 1, "table": normalized_scenes}
        if bindings is not None:
            selection["criterion_bindings"] = bindings
        if panel is not None:
            selection["panel"] = panel  # the specialists shown on the card are the ones the engine runs
        if selected_lineup is not None:
            # Rebuild the authorization from the same inputs and never trust the echoed copy. Without a
            # confirmation the run keeps today's fixed-effort baseline, which the server saves itself.
            with self.server.config_lock:
                loader, workspace = self.server.loader, {"path": str(repo), "generation": self.server.workspace_generation}
            repair = self._repair_snapshot(selected_lineup, validated_scenes, repair_allow, repo, loader,
                                           self.server.store, workspace)
            if confirmed_repair is not None and not _same_repair_snapshot(confirmed_repair, repair):
                raise _LineageError("REPAIR_PLAN_CHANGED", "The repair path changed after it was shown. Confirm it again.",
                                    repair_snapshot=repair)
            selection["allow_repair_effort_step_up"] = repair_allow
            selection["repair_snapshot"] = repair
        info = _workspace_info(repo)
        if info["is_git_repo"] and not info["has_commits"]:
            # The engine branches off the base branch's head; without a commit it would fail right away.
            raise _BadRequest(
                "This repository has no commits yet. Create the first commit "
                "(Guided Workspace: Turn On Version History) before starting a run."
            )
        created_rfc = False
        # For a launch with bindings, freeze the same RFC text that validated its commands.
        if rfc_path is None or bindings:
            try:
                rfc_path = _save_ui_rfc(repo, markdown)
                created_rfc = True
            except OSError as exc:
                self._send_json(500, {"error": f"Cannot save RFC markdown ({exc})"})
                return
        store = self.server.store
        creation_store = (_KeyedLaunchStore(store, deterministic_id, request_id)
                          if request_id is not None and deterministic_id is not None else store)
        try:
            if info["is_git_repo"]:
                engine = OrchestrationEngine(repo, self.server.loader, creation_store,
                                             credentials_path=self.server.credentials_path)
                run_id = engine.create_run(rfc_path, mode=mode, model_overrides=overrides,
                                           run_id=deterministic_id, approval_policy=approval_policy,
                                           guided_launch_selection=selection)
            else:
                # Preserve the historical non-Git canvas behavior.
                run_id = creation_store.create_run(
                    repo_path=repo, rfc_path=rfc_path, mode=mode, plan_path=None, model_overrides=overrides,
                    run_id=deterministic_id, approval_policy=approval_policy, guided_launch_selection=selection,
                    cfg=self.server.loader.current,
                )
                record_model_upgrades(
                    creation_store, run_id, self.server.loader.current, mode, overrides,
                    credentials_path=self.server.credentials_path, panel_plan=selection.get("panel"),
                    scenes=selection.get("scenes"),
                )
        except (ActiveRunError, ValueError, sqlite3.IntegrityError, GitError) as exc:
            existing = self._existing_launch(request_id, deterministic_id) if request_id is not None else None
            if created_rfc:
                rfc_path.unlink(missing_ok=True)
            if existing is not None:
                return self._send_existing_launch(existing)
            if isinstance(exc, (ActiveRunError, GitError)):
                raise
            if isinstance(exc, PreviewChanged):
                raise _LineageError("UNATTENDED_PREVIEW_CHANGED", str(exc)) from exc
            if "unattended" in selection and isinstance(exc, ValueError):
                raise _BadRequest(str(exc)) from exc
            raise _LineageError("LAUNCH_FAILED", f"Could not create run: {exc}") from exc
        run = self._existing_launch(request_id, deterministic_id) if request_id is not None else store.get_run(run_id)
        # Only a newly committed launch may change future defaults. Replays return above.
        saved = True
        if selection.get("unattended", {}).get("use_recommended_limits") and store.unattended_snapshot(run_id):
            with self.server.config_lock:
                self._check_run_workspace(self._run_expected)
                saved = self.server.loader.current.unattended.use_recommended_limits
                if not saved:
                    with suppress(_BadRequest):
                        saved = _save_defaults(self.server, "unattended", {"use_recommended_limits": True})[0] == 200
        pid = self._spawn_run_daemon(run_id, RunStatus.FAILED)
        if pid is not None:
            store.log_event(run_id, "daemon_spawned", message=f"Detached daemon started (pid={pid})")
            try:
                rev = self._record_session_run(run, effective_lineup, preset)
            except _SessionIOError as exc:
                raise _SessionIOError(str(exc), run_id=run_id) from exc
            response: dict[str, Any] = {"run_id": run_id, "daemon_pid": pid, "status": "STARTED", "session_revision": rev}
            if not saved:
                response["recommendation_not_saved"] = True
            if warnings:
                response["warnings"] = warnings
            self._send_json(201, response)

    @contextmanager
    def _queued_run_action(self, run_id: str):
        """Bind a completed request to the run before it queues behind another client."""
        source = (str(self.server.repo_path), self.server.workspace_generation)
        self._receive_json_body()
        observed = self.server.store.latest_event_id(run_id)
        with self.server._launch_lock:
            self._check_run_workspace(self._run_expected)
            self._check_run_workspace(source)
            yield observed

    def _post_run_control(self, run_id: str) -> None:
        with self._queued_run_action(run_id) as observed:
            if self.server.store.get_run(run_id) is None:
                result = _run_not_found(run_id)
            else:
                result = _post_run_control_locked(self.server, run_id, self._read_json_body(),
                                                  observed_event_id=observed)
        self._send_json(*result)

    def _post_run_handoff(self, run_id: str) -> None:
        payload = self._read_json_body()
        unknown = sorted(payload.keys() - {"action", "note", "idempotency_key", "rerun_failed_tasks"})
        if unknown:
            raise _BadRequest(f"Unknown handoff field(s): {', '.join(unknown)}")
        action = payload.get("action")
        if action not in ("prepare", "return"):
            raise _BadRequest("action must be prepare or return")
        key = None
        if "idempotency_key" in payload:
            try:
                key = validate_idempotency_key(payload["idempotency_key"])
            except ValueError as exc:
                raise _BadRequest(str(exc)) from exc
        note = payload.get("note")
        if "note" in payload and (not isinstance(note, str) or len(note) > diagnosis.MAX_NOTE_CHARS):
            raise _BadRequest(f"note must be text of at most {diagnosis.MAX_NOTE_CHARS} characters.")
        rerun_failed_tasks: bool | None = None
        if "rerun_failed_tasks" in payload:
            raw_rerun = payload["rerun_failed_tasks"]
            if not isinstance(raw_rerun, bool):
                raise _BadRequest("rerun_failed_tasks must be a boolean")
            rerun_failed_tasks = raw_rerun

        store, repo, loader = self.server.store, self.server.repo_path, self.server.loader
        if action == "prepare":
            existing_run = _require_run(store, run_id)
            if existing_run.get("archived_at") is not None:
                raise RunTerminalError(run_id, "ARCHIVED")
            info = handoff.prepare_takeover_worktree(store, repo, loader.current, run_id, actor="human")
            self._send_json(200, {"run_id": run_id, "handoff": info})
            return

        replay = web_diagnosis.retry_replay(store, run_id, payload, handoff_mode=True)
        if replay is not None:
            self._send_json(200, replay)
            return
        info, retried = self._return_handoff(store, run_id, key, note, rerun_failed_tasks)
        if retried.replayed:
            self._send_json(200, web_diagnosis.retry_replay(store, run_id, payload, handoff_mode=True) or {})
            return
        self._send_retried(run_id, retried, milestone_id=info["milestone_id"],
                           handoff_sha=info["head_sha"], applied=retried.applied)

    def _return_handoff(self, store: StateStore, run_id: str, key: str | None,
                        note: str | None = None, rerun_failed_tasks: bool | None = None):
        return _return_handoff_for_server(self.server, store, run_id, key, note=note, rerun_failed_tasks=rerun_failed_tasks)

    def _post_run_retry(self, run_id: str) -> None:
        """Retry a FAILED run from its failed tasks and milestones, in a fresh detached daemon."""
        store = self.server.store
        run = _require_run(store, run_id)
        # An empty body is not even parsed, so it behaves exactly as before Phase 11.
        options = web_diagnosis.retry_options(
            self._read_json_body() if self.headers.get("Content-Length", "0") != "0" else {},
        )
        replay = web_diagnosis.retry_replay(store, run_id, options)
        if replay is not None:
            self._send_json(200, replay)
            return
        task_ids = self._retry_failed(store, run, options)
        if task_ids.replayed:
            self._send_json(200, web_diagnosis.retry_replay(store, run_id, options) or {})
            return
        self._send_retried(run_id, task_ids, **({"applied": task_ids.applied} if task_ids.applied is not None else {}))

    def _retry_failed(self, store: StateStore, run: dict[str, Any], options: dict[str, Any],
                      *, workspace: _RunReadWorkspace | None = None):
        return _retry_failed_for_server(
            self.server, store, run, options, workspace=workspace,
            readiness_fn=lambda repo, cfg: self._readiness(repo, cfg, force_refresh=True),
        )

    def _send_retried(self, run_id: str, task_ids: RetriedTasks, **extra: Any) -> None:
        if task_ids.resume_event_id is None:
            raise ActiveRunError(f"Run {run_id} has no retry to dispatch")
        pid = self._spawn_run_daemon(run_id, RunStatus.PAUSED, resume_event_id=task_ids.resume_event_id)
        if pid is None:
            return
        self._send_json(200, dict(run_id=run_id, status=RunStatus.RUNNING.value,
                                  retried_tasks=task_ids, daemon_pid=pid, **extra))

    def _post_run_resolve(self, run_id: str, *, observed_event_id: int | None = None) -> None:
        store = self.server.store
        run = _require_run(store, run_id)
        if run["status"] == RunStatus.SUPERSEDED.value:
            raise RunTerminalError(run_id, run["status"])
        if run["start_sha"]:
            _validate_run_branch(self.server.repo_path, run)
        payload = self._read_json_body()
        # Guided sends {task_id, choice, note}; the canvas sends {decision, note}.
        guided = "choice" in payload or "task_id" in payload
        decision_field = "choice" if "choice" in payload else "decision"
        decision = payload.get(decision_field)
        if decision not in ("approve", "reject", *rs.OPTIONS):
            raise _BadRequest(f"{decision_field} must be approve, reject or a review separation action")
        note = payload.get("note", "")
        if not isinstance(note, str):
            raise _BadRequest("note must be a string")
        task_id = payload.get("task_id")
        if guided:
            if not isinstance(task_id, str) or not task_id.strip():
                raise _BadRequest("task_id must be a non-empty string")
            if store.get_task(run_id, task_id) is None:
                self._send_json(404, {"error": f"Unknown task {task_id!r} in run {run_id!r}"})
                return
        decision_id = payload.get("decision_id")
        if decision_id is not None and (not isinstance(decision_id, str) or not decision_id.strip()):
            raise _BadRequest("decision_id must be a non-empty string")
        if decision_id is not None:
            observed_event_id = None
        elif observed_event_id is None:
            observed_event_id = store.latest_event_id(run_id)
        version, idempotency_key = _approval_request_guards(payload)
        auto_approve = _request_flag(payload, "auto_approve_same_kind")
        source = payload.get("source", "human")
        if source not in ("human", "policy_apply"):
            raise _BadRequest("source must be human or policy_apply")
        paths_digest = payload.get("repair_paths_digest")
        if paths_digest is not None and (not isinstance(paths_digest, str) or not paths_digest):
            raise _BadRequest("repair_paths_digest must be a non-empty string")
        review_model = payload.get("review_model") if decision == "reassign_reviewer" else None
        if review_model is not None:
            repo, cfg = self.server.repo_path, self.server.loader.current
            try:
                review_model = rs.check_new_reviewer(store, run_id, review_model, cfg, self._readiness(repo, cfg))
            except ValueError as exc:
                raise _BadRequest(str(exc)) from exc

        separation_action = decision in rs.OPTIONS
        if separation_action and source == "human" and not auto_approve and run["status"] == RunStatus.WAITING_HUMAN.value:
            _await_executor_exit(store, run_id)
        legacy = (not separation_action and decision_id is None and version is None and idempotency_key is None and not auto_approve
                  and source == "human" and paths_digest is None)
        if legacy:
            if store.is_stop_requested(run_id):
                raise ActiveRunError(f"Run {run_id} is stopping for replan")
            if decision == "approve" and run["status"] == RunStatus.WAITING_HUMAN.value:
                _await_executor_exit(store, run_id)
        auth_target = None
        if decision == "approve":
            auth_target = _auth_approval_target(
                store, run_id, decision_id=decision_id, task_id=task_id, version=version, idempotency_key=idempotency_key,
            )
        if auth_target is not None:
            # Bind implicit approvals to the same decision that was checked.
            decision_id, event = auth_target
            if not legacy and run["status"] == RunStatus.WAITING_HUMAN.value:
                _await_executor_exit(store, run_id)
            issue = rescan_auth_decision(
                event, self.server.repo_path, self.server.loader.current, self.server.credentials_path,
            )
            if issue is not None:
                self._send_json(409, {"code": "PROVIDER_STILL_NOT_READY", **issue})
                return

        if (
            not separation_action and not legacy and not auto_approve and source == "human" and paths_digest is None
            and decision_id is not None and version is not None and idempotency_key is not None
        ):
            status, body = _resolve_decision_locked(
                self.server, run_id, decision, note=note, decision_id=decision_id,
                expected_policy_version=version, idempotency_key=idempotency_key, task_id=task_id,
                reraise_conflicts=True, observed_event_id=observed_event_id,
            )
            if status != 200:
                self._send_json(status, body)
                return
            if guided:
                self._send_json(200, {"ok": True, "run_id": run_id, "task_id": task_id, "status": body["status"]})
                return
            self._send_json(200, {"run_id": run_id, "decision": decision, "daemon_pid": body["daemon_pid"]})
            return

        if not legacy or decision_id is not None:
            try:
                result = store.resolve_decision(
                    run_id, decision, note, decision_id=decision_id, expected_policy_version=version,
                    idempotency_key=idempotency_key, auto_approve_same_kind=auto_approve, source=source, task_id=task_id,
                    require_idle_executor=separation_action or auth_target is not None, repair_paths_digest=paths_digest,
                    review_model=review_model, observed_event_id=observed_event_id,
                )
            except (DecisionConflictError, ActiveRunError, RunTerminalError):
                raise
            except ValueError as exc:
                raise _BadRequest(str(exc)) from exc
        else:
            try:
                result = store.record_human_decision(run_id, decision, note, task_id=task_id, preserve_pause=True,
                                                     require_single=True, observed_event_id=observed_event_id)
            except (DecisionConflictError, ActiveRunError, RunTerminalError):
                raise
            except ValueError as exc:
                raise _LineageError("RUN_STATE_CONFLICT", str(exc)) from exc
        pid, run_status = None, result["run_status"]
        if result["should_start_daemon"]:
            pid, run_status, error = _launch_resolved(
                self.server, run_id, idempotency_key, decision_id=decision_id, event_id=result.get("launch_event_id"))
            if error is not None:
                self._send_json(500, {"run_id": run_id, "error": error})
                return
        if guided:
            self._send_json(200, {"ok": True, "run_id": run_id, "task_id": task_id, "status": run_status})
            return
        self._send_json(200, {"run_id": run_id, "decision": decision, "daemon_pid": pid})

    def _node_preview(self, run: dict[str, Any], changes: dict[str, Any], *,
                      for_write: bool = False) -> dict[str, Any]:
        store = _HandoffReadStore(self.server.store)
        policy, snapshot = store.load_review_separation_snapshot(run["id"])
        if for_write and (policy == "relaxed" or not snapshot.active):
            return {"conflicts": []}
        lineup = self._run_selection(run)[0]
        return rs.build_preview_payload(
            policy, snapshot, changes, lineup["model_overrides"], store.get_tasks(run["id"]),
            store.get_milestones(run["id"]), store.get_events(run["id"], limit=-1),
            self._catalog_models())

    def _preview_node_models(self, run_id: str) -> None:
        body = self._read_json_body()
        expected = _expected_workspace(body)
        if expected is None:
            raise _BadRequest("expected_workspace must be an object with path and generation")
        self._check_run_workspace(expected)
        run = _require_run(_HandoffReadStore(self.server.store), run_id)
        changes = body.get("changes")
        if not isinstance(changes, dict):
            raise _BadRequest("changes must be an object")
        try:
            result = self._node_preview(run, changes)
        except LookupError as exc:
            self._send_json(404, {"error": str(exc)})
            return
        except ValueError as exc:
            raise _BadRequest(str(exc)) from exc
        self._send_json(200, result)

    def _put_run_node_models(self, run_id: str) -> None:
        """Record one node's complete model choice. A rejected request writes no event."""
        try:
            payload = self._read_json_body()
            node_kind, target_id = payload.get("node_kind"), payload.get("target_id")
            fields = diagnosis.NODE_MODEL_FIELDS.get(node_kind) if isinstance(node_kind, str) else None
            if (
                fields is None or not isinstance(target_id, str) or not target_id
                or set(payload) - {"expected_workspace"} != {"node_kind", "target_id", *fields}
                or any(payload[key] is not None and not isinstance(payload[key], str) for key in fields)
            ):
                raise _BadRequest(
                    "Send node_kind (task or milestone), target_id, and that node's two model keys as strings or null",
                )
            expected = _expected_workspace(payload)
        except _BadRequest as exc:
            self._send_json(400, {"error": str(exc), "code": "invalid_request"})
            return
        self._check_run_workspace(expected)
        store = self.server.store
        run = _require_run(_HandoffReadStore(store), run_id)
        cfg = self.server.loader.current
        current = diagnosis.node_models(store.get_events(run_id, limit=-1), node_kind, target_id)
        models = {key: payload[key] for key in fields}
        # An unchanged choice is kept as it is, so one that went stale cannot block the other key.
        changed = [key for key in fields if models[key] is not None and models[key] != getattr(current, key)]
        snapshot = self._readiness(self.server.repo_path, cfg)
        options = _node_model_options(store, run_id, cfg, snapshot)
        try:
            for key in changed:
                models[key] = diagnosis.validate_node_model(models[key], cfg, needs_worktree_edits=key != "review_model")
            ready = set(_ready_providers(snapshot))
            for key in changed:
                provider = models[key].partition(":")[0]
                if provider not in ready:
                    raise _LineageError("PROVIDER_NOT_READY", f"Provider {provider!r} is not ready")
            for key in changed:
                provider = models[key].partition(":")[0]
                offered = options["review" if key == "review_model" else "execute"]
                diagnosis.validate_offered_model(models[key], offered, cfg.providers[provider])
        except diagnosis.DiagnosisError as exc:
            self._send_json(400, {"error": str(exc), "code": exc.code})
            return
        if changed:
            changes = {"node_kind": node_kind, "target_id": target_id, **models}
            try:
                preview = self._node_preview(run, changes, for_write=True)
            except LookupError as exc:
                self._send_json(404, {"error": str(exc)})
                return
            conflicts = [c for c in preview["conflicts"] if c["kind"] == "self_review" and c["node_id"] == target_id]
            if conflicts:
                self._send_json(409, {"code": rs.HTTP_CONFLICT_CODE, "error": conflicts[0]["detail"],
                                      "conflicts": conflicts})
                return
        chosen = [f"{key.replace('_model', ' model')} set to {value}" for key, value in models.items() if value is not None]
        message = f"{target_id} {', '.join(chosen)}" if chosen else f"{target_id} models reset to defaults"
        outcome = store.record_node_models(
            run_id, node_kind, target_id, models, message=message, review_only=(changed == ["review_model"]),
        )
        if outcome == "not_found":
            self._send_json(404, {"error": f"Unknown {node_kind} {target_id!r} in run {run_id!r}"})
            return
        if outcome == "not_editable":
            raise _LineageError("NODE_NOT_EDITABLE", f"{target_id} has started or settled; its models can no longer change")
        run = _HandoffReadStore(store).get_run(run_id)
        self._send_json(200, _node_models_body(store, run, cfg, snapshot))

    def _post_run_approval_policy(self, run_id: str) -> None:
        self._receive_json_body()
        with self.server._launch_lock:
            self._check_run_workspace(getattr(self, "_run_expected", None))
            if self.server.store.get_decision_state(run_id) is None:
                result = _run_not_found(run_id)
            else:
                result = _post_run_approval_policy_locked(self.server, run_id, self._read_json_body())
        self._send_json(*result)

    def _get_run_task(self, workspace: _RunReadWorkspace, run_id: str, task_id: str) -> None:
        store = workspace.store
        _require_run(store, run_id)
        task = store.get_task(run_id, task_id)
        if task is None:
            self._send_json(404, {"error": f"Unknown task {task_id!r} in run {run_id!r}"})
            return
        review = _json_object(task.get("last_review_json"))
        spec = _json_object(task.get("spec_json"))
        provider = model = None
        cost = 0.0
        changed: list[str] = []
        verify_cmd = spec.get("verify_cmd")
        test_status = "not_run" if verify_cmd else "not_configured"
        for event in store.get_events(run_id, task_id=task_id, limit=-1):
            payload = _json_object(event.get("payload_json"))
            if verify_cmd and event["kind"] == "mechanical_gate_caught" and payload.get("command", verify_cmd) == verify_cmd:
                test_status = "failed"
            elif (event["kind"] == "gate_receipt" and payload.get("scope") == "task"
                  and payload.get("target_id") == task_id and verify_cmd and payload.get("command") == verify_cmd
                  and type(payload.get("exit_code")) is int):
                test_status = "passed" if payload["exit_code"] == 0 else "failed"
            if isinstance(payload.get("provider"), str):
                provider = payload["provider"]
            if isinstance(payload.get("model"), str):
                model = payload["model"]
            if isinstance(payload.get("cost_usd"), (int, float)) and not isinstance(payload["cost_usd"], bool):
                cost += float(payload["cost_usd"])
            files = payload.get("changed_files")
            if isinstance(files, list):
                changed = [str(item) for item in files]
        lang = parse_qs(urlsplit(self.path).query).get("lang", ["en"])[0]
        verdict = review.get("verdict")
        verdict = verdict if isinstance(verdict, str) else None
        errors = str(task.get("last_error") or "").strip().splitlines()
        if lang == "zh":
            phrase = _TASK_STATUS_PHRASES_ZH.get(task["status"], f"当前状态：{task['status']}")
            summary = f"「{task['title']}」{phrase}。"
            if verdict:
                verdict_label = _TASK_VERDICT_PHRASES_ZH.get(verdict, verdict)
                summary += f" 评审结论：{verdict_label}。"
            if task["status"] == "FAILED" and errors:
                summary += f" 最近错误：{errors[0]}"
        else:
            summary = f"“{task['title']}” {_TASK_STATUS_PHRASES.get(task['status'], 'is ' + task['status'].lower())}."
            if verdict:
                summary += f" Reviewer verdict: {verdict}."
            if task["status"] == "FAILED" and errors:
                summary += f" Last error: {errors[0]}"
        self._send_json(
            200,
            {
                "run_id": run_id,
                "task_id": task_id,
                "milestone_id": task["milestone_id"],
                "title": task["title"],
                "tier": task["tier"],
                "status": task["status"],
                "summary": summary,
                "attempts": int(task.get("attempts") or 0),
                "test_status": test_status,
                "provider": provider,
                "model": model,
                "elapsed_sec": float(task.get("duration_sec") or 0.0),
                "cost_usd": round(cost, 6),
                "changed_files": changed,
                "review_verdict": verdict,
            },
        )

    def _lineage_chain(self, run: dict[str, Any]) -> tuple[list[dict[str, Any]], str | None]:
        try:
            chain = self.server.store.get_run_lineage_chain(run["id"])
        except ValueError as exc:
            raise _LineageError("RUN_STALE", str(exc)) from exc
        if not chain or not chain[0]["start_sha"] or not run["base_ref"]:
            raise _LineageError("RUN_STALE", "Run lineage has no recorded base")
        for parent, child in zip(chain, chain[1:]):
            if (not parent["result_sha"] or child["start_sha"] != parent["result_sha"]
                    or child["base_ref"] != chain[0]["base_ref"]):
                raise _LineageError("RUN_STALE", "Run lineage does not match its parent results")
        return chain, _validate_run_branch(self.server.repo_path, run)

    def _request_changes(self, run: dict[str, Any], note: str, *, allow_stopped: bool = False,
                         raw_bindings: object = _OMITTED_CRITERION_BINDINGS,
                         approval_policy: ApprovalPolicy | None = None, unattended: object = None,
                         team: dict[str, Any] | None = None) -> None:
        words, blueprint = split_note(note)
        if (blueprint or team) and self._refuse_remote_launch():
            return
        store, repo = self.server.store, self.server.repo_path
        run_id = run["id"]
        self.server._ensure_no_local_background_approval(run_id)
        with store._connect() as conn:
            store._ensure_no_background_approval(conn, run_id)
        if run["status"] == RunStatus.SUPERSEDED.value and not (allow_stopped and store.is_stop_requested(run_id)):
            raise RunTerminalError(run_id, run["status"])
        self._lineage_chain(run)
        if not run["result_sha"]:
            raise _LineageError("RUN_STALE", "A revision requires a recorded result commit")
        repo_root = repo.resolve()
        try:
            run_dir = run_directory(repo_root, run_id)
        except ValueError as exc:
            raise _BadRequest(str(exc)) from exc
        if run.get("rfc_snapshot_path"):
            source = evidence.run_snapshot_path(run_dir, run["rfc_snapshot_path"])
            if source is None or source.is_symlink() or not source.is_file():
                raise _BadRequest("Run RFC snapshot path must be a regular file inside the run directory")
        else:
            raw_rfc = run.get("rfc_path")
            if not isinstance(raw_rfc, str) or not raw_rfc.strip():
                raise _BadRequest("Run has no valid RFC path")
            candidate_rfc = Path(raw_rfc) if Path(raw_rfc).is_absolute() else (repo_root / raw_rfc)
            if candidate_rfc.is_symlink():
                raise _BadRequest("Run RFC path cannot be a symlink")
            source = candidate_rfc.resolve()
            if (
                os.path.normcase(str(source)) != os.path.normcase(str(candidate_rfc.absolute()))
                or not source.is_relative_to(repo_root)
                or not source.is_file()
            ):
                raise _BadRequest("Run RFC path must be a regular file inside the repository")
        try:
            original = source.read_text(encoding="utf-8")
        except (OSError, UnicodeError) as exc:
            raise _LineageError("REVISION_FAILED", f"Could not create revision: {exc}") from exc
        # A revised blueprint replaces the parent's RFC: with both, every acceptance number appears twice. It also
        # replaces the words it was written from, which it may have moved on from. Only v1.4.0 left them out of the editor.
        draft = _load_guided_session(repo)["brainstorm"]
        waiting = _json_object(draft.get("guided_revision"))
        revision_text = note
        if blueprint and not (blueprint.strip() == original.strip() and not waiting.get("in_editor")):
            sent = None
            if waiting.get("run_id") == run_id:
                if draft.get("guided_entry") != "paste" and draft["messages"]:
                    sent = [turn["content"] for turn in draft["messages"] if turn["role"] == "user"]
                if restored := original_line_notes(words, waiting.get("line_annotations")):
                    prefix, words = restored
                    revision_text = f"{prefix}{words}\n\n{REVISED_BLUEPRINT}{blueprint}"
                    # A sign-off request can end in an unclosed fence. The notes are a separate field.
                    request = waiting.get("requested_changes")
                    if sent and isinstance(request, str):
                        sent = [turn.removeprefix(request.strip() + "\n\n") for turn in sent]
            words = line_notes(words, sent).strip()
        combined_rfc = with_request(blueprint or original, words)
        child_bindings = None
        if raw_bindings is not _OMITTED_CRITERION_BINDINGS:
            child_bindings = _launch_criterion_bindings(raw_bindings, combined_rfc)
        choices = self._launch_choices(run)
        if team:
            metered = _blocked_subscription_providers(team, self.server.loader.current)
            if metered and choices.get("subscription_only"):
                raise _LineageError("LAUNCH_PREFLIGHT", f"This run uses confirmed subscriptions only, not {', '.join(metered)}")
            # The team only: the size decides about planning, and that stays the parent's.
            choices = {**choices, "lineup": {**team, "size": _json_object(choices.get("lineup")).get("size")}}
        lineup, managed, preset, lean_flow = self._run_selection(run, choices)
        unmanaged_overrides = json.loads(run["model_overrides_json"] or "{}") if not managed else None
        panel = choices.get("panel")
        custom = panel.get("members") if isinstance(panel, dict) and panel.get("source") == "custom" else None
        if not isinstance(custom, list):
            custom = None
        try:
            # The revision keeps the specialists the user chose, while they can still run.
            panel, warnings = self._preflight(run["mode"], lineup if managed else None, custom,
                                              model_overrides=unmanaged_overrides)
        except (_BadRequest, _LineageError) as exc:
            if custom is None or (isinstance(exc, _LineageError) and {"fallback", "not_ready"}.intersection(exc.details)):
                raise  # not about the chosen specialists
            panel, warnings = self._preflight(run["mode"], lineup if managed else None,
                                              model_overrides=unmanaged_overrides)
        selection: dict[str, Any] = {"lineup": lineup, "preset": preset} if managed else {}
        if team:  # the parent's rule was checked against the parent's team
            readiness = self._launch_readiness
            selection["_review_separation_snapshot"] = (
                store.load_review_separation_snapshot(run_id)[0],
                rs.launch_activation(self.server.loader.current, team["model_overrides"], _ready_providers(readiness),
                                     readiness.catalog or (), bool(choices.get("subscription_only"))))
        if "review_separation" in choices:
            selection["review_separation"] = choices["review_separation"]
        if store.unattended_snapshot(run_id):
            if unattended is not None and (not isinstance(unattended, dict) or unattended.keys() - {"confirmation"}):
                raise _BadRequest("Only the inherited budget can be confirmed on a revision")
            selection.update(unattended=unattended or {}, workspace=self._run_expected)
        if "subscription_only" in choices:
            selection["subscription_only"] = choices["subscription_only"]
        if lean_flow is not None:
            selection["lean_flow"] = lean_flow  # the revision keeps the parent's choice
        if choices.get("pause_after_plan") is True:
            selection["pause_after_plan"] = True
        if choices.get("locale") in ("zh", "en"):
            selection["locale"] = choices["locale"]
        if isinstance(choices.get("scenes"), dict):
            selection["scenes"] = choices["scenes"]
        if child_bindings is not None:
            selection["criterion_bindings"] = child_bindings
        if panel is not None:
            selection["panel"] = panel
        try:
            overrides = lineup["model_overrides"] if managed else unmanaged_overrides
            directory = repo / ".baton" / "ui_rfcs"
            directory.mkdir(parents=True, exist_ok=True)
            child = f"run-{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex}"
            revisions = repo / ".baton" / "runs" / child / "revisions.md"
            made_directory = False
            temporary: Path | None = None
            try:
                with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", suffix=".md", dir=directory,
                                                 delete=False) as temp:
                    temporary = Path(temp.name)
                    temp.write(combined_rfc)
                revisions.parent.mkdir(parents=True, exist_ok=False)
                made_directory = True
                revisions.write_text(f"## Revision request\n\n{revision_text.strip()}\n", encoding="utf-8")
                engine = OrchestrationEngine(repo, self.server.loader, store,
                                             credentials_path=self.server.credentials_path)
                child = engine.create_run(temporary, parent_run_id=run_id, mode=run["mode"],
                                          model_overrides=overrides, run_id=child, approval_policy=approval_policy,
                                          guided_launch_selection=selection,
                                          ready_providers=_ready_providers(self._launch_readiness))
            except BaseException:
                if made_directory:
                    revisions.unlink(missing_ok=True)
                    with suppress(OSError):
                        revisions.parent.rmdir()
                raise
            finally:
                if temporary is not None:
                    with suppress(OSError):
                        temporary.unlink(missing_ok=True)
            store.log_event(run_id, "revision_requested", actor="human", message=note,
                            payload={"revision_run_id": child})
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise _LineageError("REVISION_FAILED", f"Could not create revision: {exc}") from exc
        except PreviewChanged as exc:
            raise _LineageError("UNATTENDED_PREVIEW_CHANGED", str(exc)) from exc
        except ValueError as exc:
            if isinstance(exc, (RunTerminalError, ActiveRunError)):
                raise
            raise _LineageError("RUN_STALE", str(exc)) from exc
        child_policy = engine.effective_approval_policy(child)
        pid = self._spawn_run_daemon(child, RunStatus.FAILED)
        if pid is None:
            return
        store.log_event(child, "daemon_spawned", message=f"Detached daemon started (pid={pid})")
        try:
            self._record_session_run(store.get_run(child), lineup, preset)
        except _SessionIOError as exc:
            raise _SessionIOError(str(exc), run_id=child) from exc
        response: dict[str, Any] = {
            "ok": True, "run_id": run_id, "action": "revise", "status": "SUPERSEDED",
            "backup_tag": None, "base_branch": run["base_ref"],
            "base_head": resolve_ref_sha(repo, f"refs/heads/{run['base_ref']}"), "revisions_path": str(revisions),
            "revision_run_id": child, "revision_status": store.get_run(child)["status"], "daemon_pid": pid,
            "approval_policy": child_policy.to_dict(),
        }
        if store.unattended_snapshot(child):
            response["unattended"] = web_unattended.run_budget(store, child)
        if warnings:
            response["warnings"] = warnings
        self._send_json(200, response)

    def _post_run_request_changes(self, run_id: str) -> None:
        run = _require_run(self.server.store, run_id)
        if run.get("archived_at") is not None:
            raise RunTerminalError(run_id, "ARCHIVED")
        payload = self._read_json_body()
        if not self._run_expected and self.server.store.unattended_snapshot(run_id):
            raise _BadRequest("expected_workspace is required")
        note = payload.get("note")
        if not isinstance(note, str) or not note.strip():
            raise _BadRequest("note must be a non-empty string")
        if not run["start_sha"]:
            raise _LineageError("RUN_STALE", "Request Changes requires a lineage run")
        approval_policy = self._launch_approval_policy(run["mode"], payload) if "approval_policy" in payload else None
        self._request_changes(run, note, allow_stopped=True, unattended=payload.get("unattended"),
                              raw_bindings=payload.get("criterion_bindings", _OMITTED_CRITERION_BINDINGS),
                              approval_policy=approval_policy,
                              team=self._structured_lineup(payload["lineup"]) if "lineup" in payload else None)

    def _post_workspace_stash_restore(self) -> None:
        payload = self._read_json_body()
        raw_sha = payload.get("stash_sha")
        if not isinstance(raw_sha, str) or not re.fullmatch(r"[0-9a-f]{7,40}", raw_sha.strip(), re.IGNORECASE):
            raise _BadRequest("stash_sha must be a valid git commit SHA")
        sha = raw_sha.strip().lower()
        server = self.server
        with server._background_approvals_lock:
            if any(repo == server.repo_path and entry.stash_sha and entry.stash_sha.lower().startswith(sha)
                   for (repo, _, _), entry in server._background_approvals.items()):
                raise ActiveRunError(f"Stash {sha} belongs to a running background approval")
        store = server.store
        with store._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            for event in store._live_background_approvals(conn):
                stashed = _json_object(event["payload_json"]).get("stashed")
                if stashed and stashed["stash_sha"].lower().startswith(sha):
                    raise ActiveRunError(f"Stash {sha} belongs to a running background approval")
            # Recheck the checkout on the write path, even if the page still shows an older result.
            records = conn.execute(
                "SELECT payload_json FROM events WHERE kind IN ('final_gate_approved', 'final_gate_started') "
                "AND instr(payload_json, ?) > 0 ORDER BY id DESC", (sha,),
            )
            for record in records:
                approval = _json_object(record["payload_json"])
                stashed = approval.get("stashed")
                if stashed and stashed["stash_sha"].lower().startswith(sha):
                    guidance = _approval_stash_guidance(self.server.repo_path, stashed, approval)
                    if guidance:
                        raise _LineageError("STASH_CHECKOUT_CHANGED", guidance, guidance=guidance)
                    sha = stashed["stash_sha"]
                    break
            try:
                result = restore_stashed_changes(self.server.repo_path, sha)
            except GitError as exc:
                if "STASH_NOT_FOUND" in str(exc):
                    raise _LineageError("STASH_NOT_FOUND",
                                        "Saved stash entry was not found; it may have already been restored.") from exc
                raise
        if not result.get("ok"):
            raise _LineageError(
                "STASH_CONFLICT",
                str(result.get("error") or "Restoring stashed changes produced conflicts."),
                conflicts=result.get("conflicts") or [],
            )
        self._send_json(200, {"ok": True, "restored": True, "stash_sha": sha})

    def _approve_lineage(
        self, run: dict[str, Any], note: str, *, stash_dirty: bool = False, background: bool = False,
        reviewed_merge_sha: str | None = None,
    ) -> None:
        server = self.server
        store, repo, run_id = server.store, server.repo_path, run["id"]
        server._ensure_no_local_background_approval(run_id)
        if run["status"] != RunStatus.READY_FOR_FINAL_GATE.value:
            with store._connect() as conn:
                store._ensure_no_background_approval(conn, run_id)
            raise _LineageError("RUN_STALE", f"Run is {run['status']}, not READY_FOR_FINAL_GATE")
        token = store.claim_run_execution(run_id)
        approval_id: str | None = None
        handed_off = False
        try:
            chain, result_sha = self._lineage_chain(run)
            if result_sha is None:
                raise _LineageError("RUN_STALE", "Run has no recorded result")
            if reviewed_merge_sha not in (None, result_sha) and not store.unattended_snapshot(run_id):
                raise _LineageError("BASE_MOVED", "The reviewed commit is no longer this run's result; review it again")
            base, root = run["base_ref"], chain[0]["start_sha"]
            base_head = resolve_ref_sha(repo, f"refs/heads/{base}")
            ancestor = _git(repo, "merge-base", "--is-ancestor", root, result_sha)
            if ancestor is None or ancestor.returncode != 0:
                raise _LineageError("RUN_STALE", "Run result does not descend from its recorded base")
            dirty = uncommitted_paths(repo)
            stashed: dict[str, Any] | None = None
            if dirty:
                if not stash_dirty:
                    raise _LineageError("DIRTY_WORKTREE", f"Commit or stash uncommitted changes first: {', '.join(dirty)}",
                                        dirty_files=dirty, dirty_entries=uncommitted_entries(repo))
                with store._connect() as conn:
                    conn.execute("BEGIN IMMEDIATE")
                    source = _approval_checkout(repo) if background else None
                    stashed = stash_uncommitted_changes(repo, f"vibebaton-approve-{run_id}")
                    if stashed is not None and source is not None:
                        stashed.update(source_ref=source[0], source_head=source[1])
                remaining = uncommitted_paths(repo)
                if remaining:
                    raise _LineageError("DIRTY_WORKTREE",
                                        f"Commit or stash uncommitted changes first: {', '.join(remaining)}",
                                        dirty_files=remaining, dirty_entries=uncommitted_entries(repo))
            try:
                with server.config_lock:
                    config = server.loader.current
                worktree_root = repo / config.daemon.worktree_root
                gate_timeout_sec = config.policies.gate_timeout_sec
                commands: list[str] | _LineageError = []
                drifted = base_head != resolve_ref_sha(repo, root)
                confirmed_target = None
                if store.unattended_snapshot(run_id):
                    confirmed_target = web_unattended.confirm_target(
                        store, run_id, reviewed_merge_sha, base_head, result_sha,
                        partial(_integrated_target, repo, base_head, result_sha, worktree_root) if drifted else None,
                    )
                if drifted:
                    try:
                        commands = _lineage_gate_commands(store, chain)
                    except _LineageError as exc:
                        if background:
                            raise
                        # Synchronous approval reports integration conflicts before gate configuration errors.
                        commands = exc
                continue_approval = partial(
                    _continue_lineage_approval, repo, store, chain, run, commands,
                    worktree_root, gate_timeout_sec, stashed, token,
                    note=note, base_head=base_head, result_sha=result_sha,
                    confirmed_target=confirmed_target,
                    worktree_settings=config.worktree, credentials_path=server.credentials_path,
                )
                if background:
                    with store._connect() as conn:
                        conn.execute("BEGIN IMMEDIATE")
                        _check_lineage_approval_in_conn(conn, run, token)
                        count = conn.execute(
                            "SELECT count(*) FROM events WHERE run_id = ? AND kind = 'final_gate_started'", (run_id,),
                        ).fetchone()[0]
                        approval_id = f"a{count + 1}"

                        def on_command_start(index: int, total: int, command: str) -> Path:
                            log_key = f"final-{approval_id}-{index}"
                            store.log_event(
                                run_id, "gate_started", actor="engine",
                                message=f"Gate {index}/{total} started: `{command[:200]}`",
                                payload={"scope": "final", "target_id": run_id, "index": index, "total": total,
                                         "command": command, "timeout_sec": gate_timeout_sec, "log_key": log_key,
                                         "approval_id": approval_id},
                            )
                            return run_directory(repo, run_id) / "gates" / f"{log_key}.log"

                        thread = threading.Thread(
                            target=server._run_background_approval,
                            args=(repo, store, run_id, token, approval_id, stashed,
                                  partial(continue_approval, commit_guard=server._launch_lock,
                                          approval_id=approval_id, on_command_start=on_command_start)),
                            name=f"final-gate-{run_id}", daemon=True,
                        )
                        with server._background_approvals_lock:
                            server._background_approvals[(repo, run_id, approval_id)] = _BackgroundApproval(
                                thread=thread, stash_sha=stashed["stash_sha"] if stashed is not None else None,
                            )
                        event_id = store._log_event_in_conn(
                            conn, run_id, "final_gate_started", actor="human", message=note,
                            payload={"approval_id": approval_id, "stashed": stashed,
                                     "result_sha": run["result_sha"], "base_head": base_head},
                        )
                        conn.execute(
                            "INSERT INTO run_background_approvals (run_id, started_event_id) VALUES (?, ?)",
                            (run_id, event_id),
                        )
                        started_at = conn.execute("SELECT created_at FROM events WHERE id = ?", (event_id,)).fetchone()[0]
                else:
                    result = continue_approval(commit_guard=nullcontext())
            except BaseException:
                if stashed is not None:
                    _restore_approval_stash(repo, store, stashed)
                raise

            if approval_id is not None:
                try:
                    with server._background_approvals_lock:
                        thread.start()
                except BaseException as exc:
                    _record_background_approval_failure(repo, store, run_id, approval_id, stashed, exc,
                                                        thread_start_failed=True)
                    raise RuntimeError("Could not start background approval") from exc
                handed_off = True
                self._send_json(202, {
                    "ok": True, "run_id": run_id, "action": "approve", "status": RunStatus.READY_FOR_FINAL_GATE.value,
                    "approval": {"approval_id": approval_id, "state": "running", "phase": "integrating",
                                 "started_at": started_at, "result_sha": run["result_sha"]},
                })
                return
            self._set_session_stage(run_id, "signoff")
        finally:
            if not handed_off:
                server._release_approval(repo, store, run_id, token, approval_id)
        # Report synchronous completion only after releasing the execution lock.
        self._send_json(200, result)

    def _refuse_remote_finalize(self, operation: str) -> bool:
        if self._is_trusted_local_request() or self.server.remote_auth.allow_remote_finalize:
            return False
        self._send_json(403, {
            "error": f"Remote {operation} is disabled in Desktop Settings.",
            "code": "REMOTE_FINALIZE_DISABLED",
        })
        return True

    def _post_run_finalize(self, run_id: str) -> None:
        store = self.server.store
        run = _require_run(store, run_id)
        payload = self._read_json_body()
        action = payload.get("action")
        if action not in ("approve", "revise", "rollback"):
            raise _BadRequest("action must be approve, revise or rollback")
        note = payload.get("note", "")
        if not isinstance(note, str):
            raise _BadRequest("note must be a string")
        stash_dirty = _request_flag(payload, "stash_dirty")
        background = _request_flag(payload, "background")
        if action == "revise" and not note.strip():
            raise _BadRequest("revise requires a non-empty note")
        if action in ("approve", "rollback") and self._refuse_remote_finalize("final-gate approval"):
            return
        if run["status"] == RunStatus.SUPERSEDED.value:
            raise RunTerminalError(run_id, run["status"])
        if run.get("archived_at") is not None:
            raise RunTerminalError(run_id, "ARCHIVED")
        if store.is_stop_requested(run_id):
            raise ActiveRunError(f"Run {run_id} is stopping for replan")
        if not self._run_expected and store.unattended_snapshot(run_id):
            raise _BadRequest("expected_workspace is required")
        if run["start_sha"]:
            if action == "revise":
                self._request_changes(run, note, unattended=payload.get("unattended"))
            elif action == "approve":
                self._approve_lineage(run, note, stash_dirty=stash_dirty, background=background,
                                      reviewed_merge_sha=payload.get("reviewed_merge_sha"))
            else:
                self._rollback_lineage(run, "undo", note, legacy_response=True)
            return
        repo = self.server.repo_path
        if action in ("approve", "revise") and run["status"] in (RunStatus.COMPLETED.value, RunStatus.FAILED.value):
            raise RunTerminalError(run_id, run["status"])
        with self.server.config_lock:
            daemon_cfg = self.server.loader.current.daemon
        base_branch, dev_branch = daemon_cfg.base_branch, daemon_cfg.dev_branch
        extra: dict[str, Any] = {}
        backup_tag: str | None = None
        try:
            if action == "revise":
                if run["status"] == RunStatus.COMPLETED.value:
                    self._send_json(409, {"error": "Completed runs cannot be sent back with revise; use rollback instead"})
                    return
                try:
                    run_dir = run_directory(repo, run_id)
                except ValueError as exc:
                    raise _BadRequest(str(exc)) from exc
                revisions = run_dir / "revisions.md"
                if revisions.is_symlink() or os.path.normcase(str(revisions.resolve())) != os.path.normcase(str(revisions)):
                    raise _BadRequest("Revisions file cannot be a symlink")
                run_dir.mkdir(parents=True, exist_ok=True)
                if revisions.is_symlink() or os.path.normcase(str(revisions.resolve())) != os.path.normcase(str(revisions)):
                    raise _BadRequest("Revisions file cannot be a symlink")
                stamp = time.strftime("%Y-%m-%d %H:%M:%S")
                with revisions.open("a", encoding="utf-8") as handle:
                    handle.write(f"## Revision request {stamp}\n\n{note.strip()}\n\n")
                store.record_human_decision(run_id, "revise", note)
                status = RunStatus.PAUSED
                extra["revisions_path"] = str(revisions)
            elif action == "approve":
                if run["status"] != RunStatus.READY_FOR_FINAL_GATE.value:
                    self._send_json(409, {"error": f"Run is {run['status']}, not READY_FOR_FINAL_GATE", "code": "RUN_STALE"})
                    return
                dirty = uncommitted_paths(repo)
                if dirty:
                    self._send_json(409, {"error": f"Commit or stash uncommitted changes first: {', '.join(dirty)}"})
                    return
                marked = store.unattended_snapshot(run_id)
                if not marked:
                    backup_tag = create_backup_tag(repo, run_id, base_branch)
                # The run-start tag may predate later base commits; rollback must return here instead.
                pre_merge_head = resolve_ref_sha(repo, f"refs/heads/{base_branch}")
                worktree_root = Path(daemon_cfg.worktree_root)
                if not worktree_root.is_absolute():
                    worktree_root = repo / worktree_root
                source_head = resolve_ref_sha(repo, f"refs/heads/{dev_branch}")
                squash = partial(
                    squash_in_isolated_worktree, repo, pre_merge_head, source_head, worktree_root,
                    f"VibeBaton run {run_id}: merge {dev_branch} into {base_branch}",
                )
                if marked:
                    merged_commit = web_unattended.confirm_target(
                        store, run_id, payload.get("reviewed_merge_sha"), pre_merge_head, source_head, squash)
                    backup_tag = create_backup_tag(repo, run_id, base_branch)
                elif payload.get("reviewed_merge_sha") not in (None, source_head):
                    raise _LineageError("BASE_MOVED", "The reviewed commit is no longer this run's result; review it again")
                else:
                    merged_commit = squash()
                approved = dict(backup_tag=backup_tag, base_branch=base_branch, dev_branch=dev_branch,
                                merged_commit=merged_commit, pre_merge_head=pre_merge_head)
                status = RunStatus.COMPLETED
                with store._write_transaction(reap=True) if marked else nullcontext() as conn:
                    if conn:
                        _check_lineage_approval_in_conn(conn, run, None)
                    _move_base_ref(repo, base_branch, pre_merge_head, merged_commit, verify_run=(dev_branch, source_head))
                    changed = _git_stdout(repo, "diff", "--name-only", pre_merge_head, merged_commit).splitlines()
                    extra.update(merged_commit=merged_commit, changed_files=changed)
                    if conn:
                        conn.execute("UPDATE runs SET status=?, finished_at=? WHERE id=?", (status, time.time(), run_id))
                        store._log_event_in_conn(conn, run_id, "final_gate_approved", actor="human", message=note, payload=approved)
                    else:
                        store.update_run_status(run_id, status)
                        store.log_event(run_id, "final_gate_approved", actor="human", message=note, payload=approved)
            else:
                # Only undo our own approved merge, and only while it is still the base head:
                # a hard reset must never drop later user commits or other runs' merges.
                if run["status"] != RunStatus.COMPLETED.value:
                    self._send_json(409, {"error": f"Run is {run['status']}; only an approved (COMPLETED) run can be rolled back"})
                    return
                gate_events = [
                    event for event in store.get_events(run_id, limit=-1)
                    if event["kind"] in ("final_gate_approved", "final_gate_rolled_back")
                ]
                if not gate_events or gate_events[-1]["kind"] != "final_gate_approved":
                    self._send_json(409, {"error": "Run has no approved final-gate merge to roll back"})
                    return
                approved = _json_object(gate_events[-1]["payload_json"])
                base_branch = approved.get("base_branch")
                if not isinstance(base_branch, str) or not base_branch:
                    self._send_json(409, {"error": "Approval did not record a base branch"})
                    return
                merged_commit = approved.get("merged_commit")
                pre_merge_head = approved.get("pre_merge_head")
                base_head = resolve_ref_sha(repo, f"refs/heads/{base_branch}")
                if not merged_commit or base_head != merged_commit:
                    self._send_json(
                        409,
                        {"error": f"{base_branch} has moved past this run's merge ({merged_commit}); refusing to roll back"},
                    )
                    return
                if not pre_merge_head:
                    self._send_json(409, {"error": "Approval did not record the pre-merge base head; refusing to roll back"})
                    return
                backup_tag = backup_tag_name(run_id)
                # Reset only past our own squash commit (to the base head at approve time), never to the
                # run-start tag, which would also drop commits that landed on the base during the run.
                # A no-op merge left merged_commit == pre_merge_head, so there is nothing to reset.
                if merged_commit != pre_merge_head:
                    _move_base_ref(repo, base_branch, merged_commit, pre_merge_head)
                extra["restored_to"] = pre_merge_head
                status = RunStatus.PAUSED
                store.update_run_status(run_id, status)
                store.log_event(run_id, "final_gate_rolled_back", actor="human", message=note,
                                payload={"backup_tag": backup_tag, "base_branch": base_branch,
                                         "restored_to": extra["restored_to"]})
        except GitError as exc:
            self._send_json(409, {"error": str(exc)})
            return
        head = _git(repo, "rev-parse", "--verify", f"refs/heads/{base_branch}")
        self._set_session_stage(run_id, "signoff" if action != "revise" else "blueprint")
        self._send_json(
            200,
            {
                "ok": True,
                "run_id": run_id,
                "action": action,
                "status": status.value,
                "backup_tag": backup_tag,
                "base_branch": base_branch,
                "base_head": head.stdout.strip() if head is not None and head.returncode == 0 else None,
                **extra,
            },
        )

    def _post_run_rollback(self, run_id: str) -> None:
        run = _require_run(self.server.store, run_id)
        if self._refuse_remote_finalize("rollback"):
            return
        payload = self._read_json_body()
        mode = payload.get("mode")
        if mode not in ("revert_revision", "abandon_all", "undo"):
            raise _BadRequest("mode must be revert_revision, abandon_all or undo")
        note = payload.get("note", "")
        if not isinstance(note, str):
            raise _BadRequest("note must be a string")
        if run["status"] == RunStatus.SUPERSEDED.value:
            raise RunTerminalError(run_id, run["status"])
        if run.get("archived_at") is not None:
            raise RunTerminalError(run_id, "ARCHIVED")
        if not run["start_sha"]:
            raise _LineageError("RUN_STALE", "Explicit rollback modes require a lineage run")
        self._rollback_lineage(run, mode, note)

    def _rollback_lineage(self, run: dict[str, Any], mode: str, note: str,
                          *, legacy_response: bool = False) -> None:
        store, repo, run_id = self.server.store, self.server.repo_path, run["id"]
        self.server._ensure_no_local_background_approval(run_id)
        base = run["base_ref"]
        if mode == "undo":
            with store._connect() as conn:
                conn.execute("BEGIN IMMEDIATE")
                store._ensure_no_background_approval(conn, run_id)
                if run["status"] != RunStatus.COMPLETED.value:
                    raise _LineageError("RUN_STALE", "Only an approved run can be undone")
                current = conn.execute("SELECT status, archived_at FROM runs WHERE id = ?", (run_id,)).fetchone()
                if current and current["archived_at"] is not None:
                    raise RunTerminalError(run_id, "ARCHIVED")
                event = conn.execute("SELECT kind, payload_json FROM events WHERE run_id = ? "
                                     "AND kind IN ('final_gate_approved', 'final_gate_rolled_back') "
                                     "ORDER BY id DESC LIMIT 1", (run_id,)).fetchone()
                if not current or current["status"] != RunStatus.COMPLETED.value or not event or event["kind"] != "final_gate_approved":
                    raise _LineageError("RUN_STALE", "Run has no approved final-gate merge to undo")
                approved = _json_object(event["payload_json"])
                merged, target = approved.get("merged_commit"), approved.get("pre_merge_head")
                if not isinstance(merged, str) or not isinstance(target, str) or approved.get("base_branch") != base:
                    raise _LineageError("RUN_STALE", "Approval did not record a valid pre-merge base")
                head = resolve_ref_sha(repo, f"refs/heads/{base}")
                if head != merged:
                    raise _LineageError(
                        "MERGE_NOT_HEAD", f"{base} has advanced beyond this run's merge",
                        merged_commit=merged, base_head=head,
                        guidance=f"Review git log {target}..{merged}; use git revert for the run's commits. "
                                 "For a merge commit, use git revert -m 1 <merge-commit>; preserve later commits.",
                    )
                conflict = store._conflicting_run(conn, conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone())
                if conflict:
                    raise _LineageError("RUN_BUSY", f"Repository already has active run {conflict}")
                if merged != target:
                    _move_base_ref(repo, base, merged, target)
                now = time.time()
                conn.execute("UPDATE runs SET status = ?, updated_at = ? WHERE id = ?",
                             (RunStatus.PAUSED.value, now, run_id))
                conn.execute("INSERT INTO events (run_id, kind, actor, message, payload_json, created_at) "
                             "VALUES (?, ?, ?, ?, ?, ?)",
                             (run_id, "final_gate_rolled_back", "human", note,
                              json.dumps({"base_branch": base, "restored_to": target}), now))
            backup_tag = approved.get("backup_tag")
        else:
            if run["status"] not in (RunStatus.READY_FOR_FINAL_GATE.value, RunStatus.PAUSED.value):
                with store._connect() as conn:
                    store._ensure_no_background_approval(conn, run_id)
                raise _LineageError("RUN_STALE", "Unmerged rollback requires a settled run")
            token = store.claim_run_execution(run_id)
            try:
                chain, _ = self._lineage_chain(run)
                if not run["result_sha"]:
                    raise _LineageError("RUN_STALE", "Run has no recorded result to roll back")
                if mode == "revert_revision" and len(chain) < 2:
                    raise _LineageError("RUN_STALE", "Root runs have no revision to revert")
                target = run["start_sha"] if mode == "revert_revision" else chain[0]["start_sha"]
                branch = OrchestrationEngine.run_branch(run_id)
                if _checked_out_locations(repo, branch):
                    raise _LineageError("RUN_BUSY", "Run branch is checked out in a worktree")
                with store._connect() as conn:
                    conn.execute("BEGIN IMMEDIATE")
                    current = conn.execute("SELECT status, result_sha, archived_at FROM runs WHERE id = ?", (run_id,)).fetchone()
                    if current and current["archived_at"] is not None:
                        raise RunTerminalError(run_id, "ARCHIVED")
                    stop = conn.execute("SELECT 1 FROM run_stop_requests WHERE run_id = ?", (run_id,)).fetchone()
                    owner = conn.execute("SELECT token FROM run_execution_locks WHERE run_id = ?", (run_id,)).fetchone()
                    if (not current or current["status"] not in ("READY_FOR_FINAL_GATE", "PAUSED")
                            or current["result_sha"] != run["result_sha"] or stop or not owner or owner["token"] != token):
                        raise _LineageError("RUN_STALE", "Run changed during rollback")
                    head = resolve_ref_sha(repo, f"refs/heads/{base}")
                    is_merged = _git(repo, "merge-base", "--is-ancestor", run["result_sha"], head)
                    if is_merged is None or is_merged.returncode not in (0, 1):
                        raise _LineageError("GIT_ERROR", "Could not verify whether the run result is already merged")
                    if run["result_sha"] != run["start_sha"] and is_merged.returncode == 0:
                        raise _LineageError("RUN_STALE", "Run result is already contained in the base branch")
                    target = revert_range(repo, branch, run["result_sha"], target)
                    now = time.time()
                    conn.execute("UPDATE runs SET result_sha = ?, status = ?, updated_at = ? WHERE id = ?",
                                 (target, RunStatus.PAUSED.value, now, run_id))
                    conn.execute("INSERT INTO events (run_id, kind, actor, message, payload_json, created_at) "
                                 "VALUES (?, ?, ?, ?, ?, ?)",
                                 (run_id, "lineage_rolled_back", "human", note,
                                  json.dumps({"mode": mode, "from_sha": run["result_sha"], "restored_to": target}), now))
                backup_tag = None
            finally:
                store.release_run_execution(run_id, token)
        response: dict[str, Any] = {"ok": True, "run_id": run_id, "mode": mode, "status": "PAUSED",
                                    "restored_to": target, "base_branch": base,
                                    "base_head": resolve_ref_sha(repo, f"refs/heads/{base}")}
        if legacy_response:
            response.update(action="rollback", backup_tag=backup_tag)
        self._set_session_stage(run_id, "signoff")
        self._send_json(200, response)

    def _post_run_stop_and_replan(self, run_id: str) -> None:
        run = _require_run(self.server.store, run_id)
        if run.get("archived_at") is not None:
            raise RunTerminalError(run_id, "ARCHIVED")
        payload = self._read_json_body()
        timeout = payload.get("timeout_sec", 30.0)
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not math.isfinite(timeout) or not 0 <= timeout <= 30:
            raise _BadRequest("timeout_sec must be a number between 0 and 30")
        if self._refuse_remote_launch(run_id):  # it would give the run up and could not start the next one
            return
        self.server._ensure_no_local_background_approval(run_id)
        engine = OrchestrationEngine(self.server.repo_path, self.server.loader, self.server.store,
                                     credentials_path=self.server.credentials_path)
        try:
            context = asyncio.run(engine.stop_run_for_replan(run_id, timeout_sec=float(timeout)))
        except StopRunTimeoutError as exc:
            raise _LineageError("STOP_PENDING", str(exc)) from exc
        except ValueError as exc:
            if isinstance(exc, (RunTerminalError, ActiveRunError)):
                raise
            raise _LineageError("RUN_STALE", str(exc)) from exc
        with suppress(Exception):
            handoff.cleanup_takeover_worktrees(
                self.server.store, self.server.repo_path, self.server.loader.current, run_id, refuse_dirty=False,
            )
        self._set_session_stage(run_id, "blueprint")
        policy = self.server.store.inherited_approval_policy(run_id) or self._launch_approval_policy(run["mode"], {})
        self._send_json(200, {"ok": True, "status": "SUPERSEDED", **context, "approval_policy": policy.to_dict()})

    def _post_run_archive(self, run_id: str) -> None:
        _require_run(self.server.store, run_id)
        payload = self._read_json_body(optional=True)
        reason = payload.get("reason")
        if reason is not None and (not isinstance(reason, str) or len(reason) > 500):
            raise _BadRequest("reason must be a string of at most 500 characters")
        self.server._ensure_no_local_background_approval(run_id)
        run = self.server.store.archive_run(run_id, reason=reason, actor="human")
        self._send_json(
            200,
            {
                "ok": True,
                "run_id": run_id,
                "status": run["status"],
                "archived_at": run.get("archived_at"),
                "archive_reason": run.get("archive_reason"),
            },
        )

    def _post_run_unarchive(self, run_id: str) -> None:
        _require_run(self.server.store, run_id)
        run = self.server.store.unarchive_run(run_id, actor="human")
        self._send_json(
            200,
            {
                "ok": True,
                "run_id": run_id,
                "status": run["status"],
                "archived_at": None,
                "archive_reason": None,
            },
        )

    def _serve_static(self, raw_path: str, path: str) -> None:
        relative = Path(path.lstrip("/") or "index.html")
        forbidden = {"error": "Forbidden static path"}
        if relative.anchor or "\\" in path or ".." in path.split("/") or "%2e" in raw_path.lower():
            self._send_json(403, forbidden)
            return

        root = self.server.static_dir
        try:
            resolved = (root / relative).resolve()
            if not resolved.is_relative_to(root):
                self._send_json(403, forbidden)
                return
            body = resolved.read_bytes() if resolved.is_file() else None
        except (FileNotFoundError, NotADirectoryError, IsADirectoryError):
            body = None
        except (OSError, RuntimeError, ValueError):
            self._send_json(403, forbidden)
            return

        if body is not None:
            mime = _STATIC_MIME_TYPES.get(relative.suffix.lower()) or mimetypes.guess_type(relative.name)[0]
            if relative.name == "index.html":
                headers = {"Cache-Control": "no-cache"}
            elif resolved.is_relative_to(root / "assets"):
                # Vite names these by content hash, so a changed file always arrives under a new URL.
                headers = {"Cache-Control": "public, max-age=31536000, immutable"}
            else:
                headers = {}
            if relative.suffix.lower() in _COMPRESSED_SUFFIXES and len(body) >= _COMPRESS_MIN_BYTES:
                headers["Vary"] = "Accept-Encoding"
                if _accepts_gzip(self.headers.get("Accept-Encoding")):
                    headers["Content-Encoding"] = "gzip"
                    body = _gzip_static(body)
            self._send_bytes(200, mime or "application/octet-stream", body, extra_headers=headers)
        elif path == "/":
            self._send_bytes(200, "text/html; charset=utf-8", _BUILD_NOTICE)
        elif path == "/favicon.ico":
            self.send_response(204)
            self.send_header("Content-Length", "0")
            self.end_headers()
        else:
            self._send_json(404, {"error": "Static file not found"})


_BatonRequestHandler = _CanvasRequestHandler


def create_server(
    repo_path: Path,
    host: str = "127.0.0.1",
    port: int = 7860,
    static_dir: Path | None = None,
    config_path: Path | None = None,
    daemon_spawner: Callable[[Path, Path, str], int] | None = None,
    *,
    credentials_path: Path | None = None,
    assistant_config_path: Path | None = None,
    assistant_profile_path: Path | None = None,
    provider_probe: _ProviderProbe | None = None,
    pricing_fetcher: pricing.PricingFetcher | None = None,
    folder_picker: Callable[[Path], str | None] | None = None,
    notifier: AttentionNotifier | None = None,
    exit_on_disconnect_sec: float | None = None,
    restart_spawner: Callable[[Path, int], None] | None = None,
) -> _CanvasHTTPServer:
    """Bind a server for the repository and initialize its shared context."""
    repo_path = repo_path.resolve()
    loader = HotReloadConfig(find_config_path(repo_path, config_path))
    store = StateStore(repo_path / loader.current.daemon.db_path, workspace=repo_path)
    if static_dir is None:
        static_dir = Path(__file__).resolve().parents[2] / "web" / "dist"
    static_dir = static_dir.resolve()
    local_credentials_path = credentials.default_credentials_path(credentials_path).resolve()
    local_assistant_config_path = assistant_config._config_path(assistant_config_path).resolve()
    if local_assistant_config_path == local_credentials_path:
        raise ValueError("Assistant settings and credentials require separate files")
    local_assistant_profile_path = (
        Path(assistant_profile_path).expanduser().absolute()
        if assistant_profile_path is not None else default_profile_path(local_assistant_config_path)
    )
    # Read remote access state before binding, so a refusal leaves no listening socket behind.
    remote_auth = web_auth.RemoteAuthManager(web_auth.resolve_remote_auth_path(local_credentials_path))

    startup = studio_startup.server_startup(repo_path, local_credentials_path, static_dir)
    server = _CanvasHTTPServer((host, port))
    server.startup_runtime, server.startup_proof = startup
    server.bound_host = host
    server.repo_path = repo_path
    server.explicit_config_path = config_path.resolve() if config_path is not None else None
    server.loader = loader
    server.store = store
    server.static_dir = static_dir
    server.daemon_spawner = daemon_spawner
    server.credentials_path = local_credentials_path
    server.assistant_config_path = local_assistant_config_path
    server.assistant_profile_path = local_assistant_profile_path
    server.notifier = notifier if notifier is not None else AttentionNotifier(credentials_path=server.credentials_path)
    server.provider_probe = credentials.probe_role_or_provider if provider_probe is None else provider_probe
    server.provider_probe_cache = _PROCESS_PROVIDER_PROBES if provider_probe is None else _ProviderProbeCache()
    server.pricing_fetcher = pricing_fetcher
    server.folder_picker = folder_picker
    server.remote_auth = remote_auth
    if exit_on_disconnect_sec is not None and exit_on_disconnect_sec < 0:
        raise ValueError("exit_on_disconnect_sec must be non-negative")
    server.exit_on_disconnect_sec = exit_on_disconnect_sec
    server.restart_spawner = restart_spawner
    return server


class VibeBatonWebServer:
    """Own the listening socket and expose the bound URL for CLI callers."""

    def __init__(
        self,
        repo_path: Path,
        host: str = "127.0.0.1",
        port: int = 7860,
        static_dir: Path | None = None,
        config_path: Path | None = None,
        daemon_spawner: Callable[[Path, Path, str], int] | None = None,
        *,
        credentials_path: Path | None = None,
        assistant_config_path: Path | None = None,
        assistant_profile_path: Path | None = None,
        provider_probe: _ProviderProbe | None = None,
        exit_on_disconnect_sec: float | None = None,
        restart_spawner: Callable[[Path, int], None] | None = None,
    ) -> None:
        bind_host = host.strip()
        bind_host = bind_host[1:-1] if bind_host.startswith("[") and bind_host.endswith("]") else bind_host
        resolved_cred_path = credentials.default_credentials_path(credentials_path).resolve()
        try:
            remote_auth_enabled = web_auth.RemoteAuthManager(
                web_auth.resolve_remote_auth_path(resolved_cred_path)
            ).is_enabled()
        except web_auth.UnreadableRemoteAuthError as exc:
            # baton ui ends with the message instead of a traceback.
            raise SystemExit(f"Error: {exc}") from exc
        if not _is_loopback_hostname(bind_host):
            if remote_auth_enabled:
                print(
                    f"Studio remote access authentication is active on {host!r}. "
                    "Non-loopback clients must pair before accessing APIs.",
                    file=sys.stderr, flush=True,
                )
            elif os.environ.get("VIBEBATON_ALLOW_REMOTE") != "1":
                raise ValueError(
                    f"Refusing to listen on non-loopback host {host!r}: anyone who can reach it could use the "
                    "whole Studio API. Set VIBEBATON_ALLOW_REMOTE=1 to allow it anyway."
                )
            else:
                print(
                    f"WARNING: Studio is listening on {host!r} without authentication. Anyone who can reach this "
                    "address can read and change your projects, credentials and runs.",
                    file=sys.stderr, flush=True,
                )
        self.server = create_server(
            repo_path, host, port, static_dir, config_path, daemon_spawner,
            credentials_path=credentials_path, assistant_config_path=assistant_config_path,
            assistant_profile_path=assistant_profile_path, provider_probe=provider_probe,
            exit_on_disconnect_sec=exit_on_disconnect_sec, restart_spawner=restart_spawner,
        )
        if is_git_repository(self.server.repo_path):
            ensure_runtime_excluded(self.server.repo_path, self.server.loader.current)
        raw_host = host.strip()
        unbracketed = raw_host[1:-1] if raw_host.startswith("[") and raw_host.endswith("]") else raw_host
        if unbracketed in ("0.0.0.0", ""):
            url_host = "127.0.0.1"
        elif unbracketed == "::":
            url_host = "[::1]"
        elif ":" in unbracketed:
            url_host = f"[{unbracketed}]"
        else:
            url_host = unbracketed
        self.url = f"http://{url_host}:{self.server.server_address[1]}"

    def serve_forever(self, poll_interval: float | None = None) -> None:
        cache = _model_catalog_cache_path(self.server.credentials_path)
        model_catalog.start_daily_sync(
            cache_path=cache,
            stop_event=self.server.shutdown_event,
            vendor_probe=lambda: model_catalog.probe_vendor_api_models(credentials_path=self.server.credentials_path),
        )
        panel_ranking.start_daily_sync(
            cache_path=panel_ranking.resolve_ranking_cache_path(cache), stop_event=self.server.shutdown_event,
        )
        grace = self.server.exit_on_disconnect_sec
        if grace is not None:
            interval = min(0.25, max(0.05, grace / 4.0))

            def _watch_disconnect() -> None:
                while not self.server.shutdown_event.wait(interval):
                    if self.server._should_auto_exit_on_disconnect():
                        self.server.shutdown_event.set()
                        with suppress(Exception):
                            self.server.shutdown()
                        return

            watcher = threading.Thread(target=_watch_disconnect, name="studio-disconnect-watcher", daemon=True)
            watcher.start()
        self.server.serve_forever() if poll_interval is None else self.server.serve_forever(poll_interval=poll_interval)

    def shutdown(self) -> None:
        try:
            self.server.shutdown()
        finally:
            try:
                self.server.join_background_approvals(timeout=30.0)
            finally:
                self.server.server_close()
