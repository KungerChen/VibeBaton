"""Contracts and dispatch for the Studio assistant's tools.

Register a handler with a ToolDef and validate its arguments in the handler.
Use call_tool for model calls and prefetch so both receive finalized results.
"""

from __future__ import annotations

import os
import re
import stat
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path, PureWindowsPath
from typing import TYPE_CHECKING, TypedDict

from . import case_export, cli_registry, credentials, model_catalog, pricing, studio_settings
from .assistant_boundaries import (
    BOUNDARY_CREDENTIALS,
    BOUNDARY_ENGINE_STATE,
    BOUNDARY_OUTSIDE_WORKSPACE,
)
from .assistant_transport import ToolSpec
from .config import BatonConfig, approval_policy_of

if TYPE_CHECKING:
    from .assistant import TurnState
    from .db import StateStore
    from .rfc_format import Locale
    from .workflow_recommend import ReadinessSnapshot


class AssistantView(TypedDict, total=False):
    """The current Studio view, with run and task IDs validated by the caller."""

    route: str
    run_id: str | None
    task_id: str | None
    locale: Locale


@dataclass(frozen=True)
class ToolContext:
    store: StateStore
    repo_root: Path
    config: BatonConfig
    view: AssistantView
    # Supply the Studio readiness snapshot for this workspace when available.
    readiness: ReadinessSnapshot | None = None
    turn: TurnState | None = field(default=None, kw_only=True)
    # Redact this server's stored credentials, not only the default file.
    credentials_path: Path | None = field(default=None, kw_only=True)


@dataclass(frozen=True)
class ToolResult:
    """A JSON-compatible payload with an optional pagination or truncation note.

    ``redacted`` counts secret replacements. Home path shortening is for display.
    ``code`` is a fixed boundary code on refusals and ``None`` otherwise.
    """

    ok: bool
    data: dict[str, object]
    truncated: str | None = None
    redacted: int = 0
    code: str | None = None


ToolHandler = Callable[[ToolContext, Mapping[str, object]], ToolResult]


@dataclass(frozen=True)
class ToolDef(ToolSpec):
    """A transport schema paired with a read or a turn event handler."""

    handler: ToolHandler = field(kw_only=True)


def reject(name: str, reason: str, code: str | None = None) -> ToolResult:
    """Return a refusal with the same result envelope as a successful read."""
    return ToolResult(ok=False, data={"tool": name, "reason": reason}, code=code)


class RepoPathError(ValueError):
    """A repository read refusal with a reason safe to send to the caller."""

    def __init__(self, reason: str, code: str | None = None) -> None:
        super().__init__(reason)
        self.code = code


# Default OpenSSH private-key names are credentials wherever they appear.
_SSH_KEY_PREFIXES = ("id_rsa", "id_dsa", "id_ecdsa", "id_ed25519", "id_xmss")


def _check_repo_parts(parts: tuple[str, ...]) -> None:
    depth = 0
    for part in parts:
        if part == "..":
            depth -= 1
            if depth < 0:
                raise RepoPathError(
                    "Path escapes the repository.", BOUNDARY_OUTSIDE_WORKSPACE,
                )
            continue

        # Windows can ignore trailing dots and spaces in path components.
        name = part.rstrip(" .").casefold()
        if not name:
            raise RepoPathError("Invalid repository path.")
        if name == ".baton":
            raise RepoPathError(
                "Path is excluded from repository reads.", BOUNDARY_ENGINE_STATE,
            )
        if name in {".git", "node_modules"}:
            raise RepoPathError("Path is excluded from repository reads.")
        if (name.startswith((".env", *_SSH_KEY_PREFIXES))
                or name == "credentials.json"
                or name.endswith((".pem", ".key"))):
            raise RepoPathError(
                "Path is excluded from repository reads.", BOUNDARY_CREDENTIALS,
            )
        depth += 1


def resolve_repo_path(repo_root: Path, path: str | Path) -> Path:
    """Return the canonical path to an allowed directory or text file.

    Both slash styles are accepted. Use ``.`` to list the root. Denied paths
    are checked before opening any file. Regular files receive one 8 KiB sniff.
    Use the returned path for subsequent reads.
    """
    raw = os.fspath(path)
    if not raw or "\x00" in raw:
        raise RepoPathError("Invalid repository path.")
    requested = PureWindowsPath(raw)
    if requested.anchor:
        raise RepoPathError(
            "Use a relative repository path without a drive or stream name.",
            BOUNDARY_OUTSIDE_WORKSPACE,
        )
    if ":" in raw:
        # The stream is refused, but the code belongs to the path owning it.
        try:
            _check_repo_parts(PureWindowsPath(raw.split(":", 1)[0]).parts)
        except RepoPathError as exc:
            code = exc.code
        else:
            code = None
        raise RepoPathError(
            "Use a relative repository path without a drive or stream name.",
            code,
        )
    _check_repo_parts(requested.parts)

    try:
        root = repo_root.resolve(strict=True)
        resolved = root.joinpath(*requested.parts).resolve(strict=True)
    except (OSError, ValueError, RuntimeError) as exc:
        raise RepoPathError("Repository path is missing or unreadable.") from exc
    try:
        relative = resolved.relative_to(root)
    except ValueError as exc:
        raise RepoPathError(
            "Path escapes the repository.", BOUNDARY_OUTSIDE_WORKSPACE,
        ) from exc
    _check_repo_parts(relative.parts)

    try:
        mode = resolved.stat().st_mode
        if stat.S_ISDIR(mode):
            return resolved
        if not stat.S_ISREG(mode):
            raise RepoPathError("Only regular files and directories can be read.")
        with resolved.open("rb", buffering=0) as source:
            header = source.read(8 * 1024)
    except OSError as exc:
        raise RepoPathError("Repository path is missing or unreadable.") from exc
    if b"\x00" in header:
        raise RepoPathError("Binary files are excluded from repository reads.")
    return resolved


def finalize_result(result: ToolResult, literals: tuple[re.Pattern[str], ...] | None = None) -> ToolResult:
    """Redact all outbound text while leaving the handler's result intact.

    ``literals`` are the configured secret patterns; the default covers only environment and default-file keys.
    """
    if literals is None:
        literals = case_export._literal_secret_patterns(None)
    home = Path.home()
    home_path = re.escape(home.as_posix())
    if home.drive:
        home_path = home_path.replace("/", r"[/\\]")
    # Match a full path component and allow a sentence-ending period.
    home_pattern = re.compile(home_path + r"(?![\w-]|\.(?!\s|$))", re.IGNORECASE if home.drive else 0)
    redacted = result.redacted

    def clean_text(text: str) -> str:
        nonlocal redacted
        text, count = case_export._replace_secrets(text, literals)
        redacted += count
        return home_pattern.sub("~", text)

    def clean_dict(data: dict[str, object]) -> dict[str, object]:
        cleaned: dict[str, object] = {}
        for key, value in data.items():
            label = clean_text(key)
            key = label
            number = 1
            while key in cleaned:
                number += 1
                key = f"{label} ({number})"
            cleaned[key] = clean_value(value)
        return cleaned

    def clean_value(value: object) -> object:
        if isinstance(value, str):
            return clean_text(value)
        if isinstance(value, dict):
            return clean_dict(value)
        if isinstance(value, (list, tuple)):
            return [clean_value(item) for item in value]
        return value

    data = clean_dict(result.data)
    truncated = clean_text(result.truncated) if result.truncated is not None else None
    return replace(result, data=data, truncated=truncated, redacted=redacted)


def _get_studio_context(context: ToolContext, arguments: Mapping[str, object]) -> ToolResult:
    """Project the workspace, existing readiness facts and public config fields."""
    if arguments:
        return reject("get_studio_context", "This tool takes no arguments.")

    config = context.config
    snapshot = context.readiness
    providers = None if snapshot is None else [asdict(provider) for provider in snapshot.providers]
    return ToolResult(ok=True, data={
        "workspace_path": str(context.repo_root.resolve()),
        "readiness": {"workspace_ready": context.repo_root.is_dir(), "providers": providers},
        "config": {
            "approval_preset": approval_policy_of(config.policies)["preset"],
            "budget_profile": config.policies.budget_profile,
            "limits": asdict(config.limits),
            "gate_timeout_sec": config.policies.gate_timeout_sec,
        },
    })


_CONFIG_SECTIONS = ("all", "roles", "models", "cli_registry", "pricing", "scene_mode", "settings")


def _safe_catalog_section(loader: Callable[[], object]) -> object:
    try:
        return loader()
    except (OSError, ValueError, RuntimeError) as exc:
        return {"available": False, "error": str(exc)}


def _get_studio_config(context: ToolContext, arguments: Mapping[str, object]) -> ToolResult:
    """Read non-sensitive project and Studio configuration, catalogs, pricing, and scene mode."""
    name = "get_studio_config"
    unknown = sorted(set(arguments) - {"section"})
    if unknown:
        return reject(name, f"Unknown argument(s): {', '.join(unknown)}.")
    section = arguments.get("section", "all")
    if not isinstance(section, str) or section not in _CONFIG_SECTIONS:
        return reject(name, f"`section` must be one of: {', '.join(_CONFIG_SECTIONS)}.")

    config = context.config
    cred_path = credentials.default_credentials_path(context.credentials_path)
    want_all = section == "all"
    data: dict[str, object] = {"section": section}

    if want_all or section == "roles":
        data["roles"] = {
            "roles": {
                role_name: {
                    "provider": role.provider,
                    "model": role.model,
                    "fallback": [{"provider": fb.provider, "model": fb.model} for fb in role.fallback],
                }
                for role_name, role in config.roles.items()
            },
            "providers": {
                provider_name: {
                    "type": provider.type,
                    "base_url": provider.base_url if provider.type == "http" else None,
                    "max_concurrency": provider.max_concurrency,
                    "stall_timeout_sec": provider.stall_timeout_sec,
                    "hard_timeout_sec": provider.hard_timeout_sec,
                }
                for provider_name, provider in config.providers.items()
            },
            "policies": {
                "approval_policy": approval_policy_of(config.policies),
                "budget_profile": config.policies.budget_profile,
                "gate_timeout_sec": config.policies.gate_timeout_sec,
                "max_quota_sleep_sec": config.policies.max_quota_sleep_sec,
                "machine_gate_before_ai_review": config.policies.machine_gate_before_ai_review,
                "max_self_heal_attempts": config.policies.max_self_heal_attempts,
                "max_review_rejects": config.policies.max_review_rejects,
                "auto_resolve_merge_conflicts": config.policies.auto_resolve_merge_conflicts,
            },
            "limits": asdict(config.limits),
            "diagnosis": asdict(config.diagnosis),
            "worktree": asdict(config.worktree),
        }

    if want_all or section == "models":
        cache_path = cred_path.with_name("model_catalog_cache.json")
        data["models"] = _safe_catalog_section(lambda: model_catalog.get_model_catalog(cache_path=cache_path))

    if want_all or section == "cli_registry":
        data["cli_registry"] = _safe_catalog_section(cli_registry.load_cli_registry)

    if want_all or section == "pricing":
        data["pricing"] = _safe_catalog_section(lambda: pricing.build_pricing_catalog(config.pricing))

    if want_all or section == "scene_mode":
        data["scene_mode"] = _safe_catalog_section(lambda: studio_settings.load_scene_mode(cred_path))

    if want_all or section == "settings":
        data["settings"] = _safe_catalog_section(lambda: {
            **studio_settings.load(cred_path),
            "motion_preference": studio_settings.load_motion_preference(cred_path),
        })

    return ToolResult(ok=True, data=data)


REGISTRY: dict[str, ToolDef] = {
    "get_studio_context": ToolDef(
        name="get_studio_context",
        description="Read the workspace path, readiness, and project defaults.",
        parameters={"type": "object", "properties": {}, "additionalProperties": False},
        handler=_get_studio_context,
    ),
    "get_studio_config": ToolDef(
        name="get_studio_config",
        description=(
            "Read non-sensitive project and Studio settings: role routing, non-secret provider metadata, "
            "policies, limits, diagnosis, worktree config, model catalog, CLI registry, pricing, scene mode, "
            "and Studio preferences."
        ),
        parameters={
            "type": "object",
            "properties": {
                "section": {
                    "type": "string",
                    "enum": list(_CONFIG_SECTIONS),
                    "default": "all",
                    "description": "Which configuration section to read; defaults to 'all'.",
                },
            },
            "additionalProperties": False,
        },
        handler=_get_studio_config,
    ),
}


REPO_READ_TOOLS = frozenset({
    "read_repo_file",
    "search_repo_code",
    "list_repo_files",
    "get_git_diff",
    "get_gate_log",
    "get_live_output",
    "get_task_diff",
    "read_task_file",
    "get_run_events",
    "get_run_artifact",
    "get_run_diff",
    "get_run_facts",
    "get_inbox_and_briefing",
    "get_guided_blueprint",
    "get_takeover_brief",
    "get_project_conventions",
})
# These run tools carry raw gate output tails, which count as repository content when present.
GATE_OUTPUT_TOOLS = frozenset({"get_task_detail", "get_failure_diagnosis"})


def _has_gate_output(value: object) -> bool:
    """Find the raw gate output tails in task details and failure diagnosis."""
    if isinstance(value, dict):
        tail = value.get("output_tail")
        return (isinstance(tail, str) and bool(tail)) or any(_has_gate_output(item) for item in value.values())
    return isinstance(value, list) and any(_has_gate_output(item) for item in value)


def call_tool(name: str, context: ToolContext, arguments: object) -> ToolResult:
    """Dispatch a decoded JSON argument object and finalize the result."""
    if context.turn is not None and name in REPO_READ_TOOLS:
        context.turn.after_repo_read = True
    tool = REGISTRY.get(name)
    if tool is None:
        result = reject(name, "Unknown tool.")
    elif not isinstance(arguments, dict):
        result = reject(name, "Tool arguments must be a JSON object.")
    else:
        try:
            result = tool.handler(context, arguments)
        except RepoPathError as exc:
            result = reject(name, str(exc), exc.code)
    if context.turn is not None and name in GATE_OUTPUT_TOOLS and _has_gate_output(result.data):
        context.turn.after_repo_read = True
    literals = case_export._literal_secret_patterns(None, context.credentials_path, context.config)
    return finalize_result(result, literals)


# Register the location directory once the shared tool contracts are defined.
from . import assistant_tools_locations as _assistant_tools_locations
