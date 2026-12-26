"""Workspace-level assistant actions.

A role doctor and a CLI scan recheck the answer's workspace generation under the
server locks, prepare there, and make their slow call after releasing them. Git
initialization and workspace switching reuse the bodies of their REST routes and
execute under the caller's server locks; switching revalidates its target first.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING

from . import assistant_config, studio_storage
from .assistant_actions import (
    ActionContext, ActionDef, ActionError, Preview, display_workspace_path, register_action,
)

if TYPE_CHECKING:
    from .web_server import _CanvasHTTPServer


_UNFINISHED_RUN_STATUSES = frozenset({"RUNNING", "PAUSED", "WAITING_HUMAN"})


def _ordinary_windows_path(path: Path) -> Path:
    """Return the ordinary spelling of an extended-length Windows path."""
    if sys.platform != "win32":
        return path
    text = str(path)
    if text[:8].upper() == "\\\\?\\UNC\\":
        return Path("\\\\" + text[8:])
    if text.startswith("\\\\?\\"):
        rest = text[len("\\\\?\\"):]
        if len(rest) >= 3 and rest[0].isalpha() and rest[1] == ":" and rest[2] == "\\":
            return Path(rest)
    return path


def _comparable_path(path: Path) -> Path:
    """Normalize Windows spellings for equality and containment comparisons."""
    if sys.platform != "win32":
        return path
    return Path(os.path.normcase(str(_ordinary_windows_path(path))))


def _generation_fingerprint(params: dict[str, object], ctx: ActionContext) -> int:
    return ctx.server.workspace_generation


def _validate_role_doctor(params: Mapping[str, object], ctx: ActionContext) -> dict[str, object]:
    role = params.get("role")
    if params.keys() != {"role"} or not isinstance(role, str) or not role.strip():
        raise ActionError("invalid_role")
    role = role.strip()
    if role not in ctx.server.loader.current.roles:
        raise ActionError("invalid_role")
    return {"role": role}


def _preview_role_doctor(params: dict[str, object], ctx: ActionContext) -> Preview:
    role = str(params["role"])
    if ctx.language == "zh":
        notes = [f"这次体检会发起一次模型调用（角色 {role}）。"]
    else:
        notes = [f"This will make one model call to role {role}."]
    return Preview(
        rows=[], notes=notes, fingerprint=_generation_fingerprint(params, ctx), relaxing=False,
    )


def _execute_role_doctor(params: dict[str, object], ctx: ActionContext) -> tuple[int, dict[str, object]]:
    from .web_server import _post_doctor_role_locked, _run_doctor_role

    server = ctx.server
    with server._launch_lock, server.config_lock:
        if server.workspace_generation != ctx.turn_generation:
            raise ActionError("workspace_changed")
        _, prepared = _post_doctor_role_locked(server, {"role": params["role"]})
    return _run_doctor_role(prepared)


def _validate_scan_cli_registry(params: Mapping[str, object], ctx: ActionContext) -> dict[str, object]:
    if params:
        raise ActionError("invalid_params")
    return {}


def _preview_scan_cli_registry(params: dict[str, object], ctx: ActionContext) -> Preview:
    note = (
        "扫描目录固定为当前工作区。" if ctx.language == "zh"
        else "The scan directory is fixed to the current workspace."
    )
    return Preview(
        rows=[], notes=[note], fingerprint=_generation_fingerprint(params, ctx), relaxing=False,
    )


def _execute_scan_cli_registry(params: dict[str, object], ctx: ActionContext) -> tuple[int, dict[str, object]]:
    from .web_server import _post_cli_registry_scan_locked, _run_cli_registry_scan

    server = ctx.server
    with server._launch_lock, server.config_lock:
        if server.workspace_generation != ctx.turn_generation:
            raise ActionError("workspace_changed")
        _, prepared = _post_cli_registry_scan_locked(server, server.repo_path)
    return _run_cli_registry_scan(prepared)


def _validate_init_git(params: Mapping[str, object], ctx: ActionContext) -> dict[str, object]:
    if params:
        raise ActionError("invalid_params")
    return {}


def _init_git_fingerprint(params: dict[str, object], ctx: ActionContext) -> tuple[bool, bool]:
    from .web_server import _workspace_info

    info = _workspace_info(ctx.server.repo_path)
    return bool(info["is_git_repo"]), bool(info["has_commits"])


def _git_state(is_git: bool, has_commits: bool, language: str) -> str:
    if not is_git:
        return "未初始化" if language == "zh" else "Not initialized"
    if not has_commits:
        return "已初始化但无提交" if language == "zh" else "Initialized without commits"
    return "已初始化" if language == "zh" else "Initialized"


def _preview_init_git(params: dict[str, object], ctx: ActionContext) -> Preview:
    from .web_server import _workspace_info

    info = _workspace_info(ctx.server.repo_path)
    is_git, has_commits = bool(info["is_git_repo"]), bool(info["has_commits"])
    if ctx.language == "zh":
        label = "Git 仓库"
        note = "只在仓库没有提交时创建首个提交；已有提交保持不变。"
    else:
        label = "Git repository"
        note = "Creates a first commit only when the repository has none. Existing commits are left untouched."
    return Preview(
        rows=[{
            "label": label,
            "before": _git_state(is_git, has_commits, ctx.language),
            "after": _git_state(True, True, ctx.language),
        }],
        notes=[note], fingerprint=(is_git, has_commits), relaxing=False,
    )


def _execute_init_git(params: dict[str, object], ctx: ActionContext) -> tuple[int, dict[str, object]]:
    from .web_server import _post_workspace_init_git_locked

    return _post_workspace_init_git_locked(ctx.server)


def _validate_switch_workspace(params: Mapping[str, object], ctx: ActionContext) -> dict[str, object]:
    path = params.get("path")
    if params.keys() != {"path"} or not isinstance(path, str) or not path.strip():
        raise ActionError("invalid_path")
    from .web_server import _validate_workspace_path

    try:
        target = _validate_workspace_path(path)
    except (OSError, RuntimeError, ValueError) as exc:
        raise ActionError("invalid_path") from exc
    target = _ordinary_windows_path(target)
    reason = _switch_rejection(target, ctx.server)
    if reason is not None:
        raise ActionError(reason)
    return {"path": str(target)}


def _switch_rejection(target: Path, server: _CanvasHTTPServer) -> str | None:
    """Return why switching to an existing directory is refused, or None."""
    # resolve() keeps a caller-supplied \\?\ prefix, so normalize both sides
    # before comparing equality and containment.
    target = _comparable_path(target)
    if target.parent == target:
        return "disk_root"
    home = _comparable_path(Path.home().resolve())
    if target == home:
        return "home_directory"
    current = server.repo_path.resolve()
    current_cmp = _comparable_path(current)
    if target != current_cmp and current_cmp.is_relative_to(target):
        return "workspace_ancestor"
    for name in (".baton", ".git"):
        engine_dir = _comparable_path((current / name).resolve())
        if target.is_relative_to(engine_dir):
            return "engine_directory"
    sensitive = (
        server.credentials_path,
        server.assistant_config_path,
        server.assistant_config_path.parent,
        assistant_config._config_path(None).parent,
        studio_storage.home_dir(),
    )
    if any(_comparable_path(path.resolve()).is_relative_to(target) for path in sensitive):
        return "sensitive_directory"
    sensitive_dirs = (
        studio_storage.home_dir(),
        assistant_config._config_path(None).parent,
        server.assistant_config_path.parent,
        server.credentials_path.parent,
    )
    for raw_dir in sensitive_dirs:
        sens_dir = _comparable_path(raw_dir.resolve())
        if (
            sens_dir != home
            and sens_dir.parent != sens_dir
            and not current_cmp.is_relative_to(sens_dir)
            and target.is_relative_to(sens_dir)
        ):
            return "sensitive_directory"
    return None


def _unfinished_run_ids(server: _CanvasHTTPServer) -> list[str]:
    # list_runs reaps stale executor locks; a preview must not write the store.
    statuses = tuple(_UNFINISHED_RUN_STATUSES)
    placeholders = ", ".join("?" for _ in statuses)
    with server.store._connect() as conn:
        rows = conn.execute(
            f"SELECT id FROM runs WHERE status IN ({placeholders}) "
            "AND (? IS NULL OR repo_path = ?) ORDER BY created_at DESC, rowid DESC",
            (*statuses, server.store.workspace, server.store.workspace),
        ).fetchall()
    return [str(row["id"]) for row in rows]


def _switch_notes(server: _CanvasHTTPServer, language: str) -> list[str]:
    run_ids = _unfinished_run_ids(server)
    if language == "zh":
        listed = "、".join(run_ids) if run_ids else "无"
        return [
            f"当前项目有 {len(run_ids)} 个未结束的运行：{listed}。"
            "切换会影响这个 Studio 服务的所有标签页。",
        ]
    listed = ", ".join(run_ids) if run_ids else "none"
    return [
        f"Unfinished runs in this project: {len(run_ids)} ({listed}). "
        "Switching affects all tabs of this Studio service.",
    ]


def _preview_switch_workspace(params: dict[str, object], ctx: ActionContext) -> Preview:
    target = Path(str(params["path"]))
    current = ctx.server.repo_path
    label = "工作区" if ctx.language == "zh" else "Workspace"
    return Preview(
        rows=[{
            "label": label,
            "before": display_workspace_path(current),
            "after": display_workspace_path(target),
        }],
        notes=_switch_notes(ctx.server, ctx.language),
        fingerprint=str(current),
        relaxing=False,
    )


def _switch_workspace_fingerprint(params: dict[str, object], ctx: ActionContext) -> str:
    return str(ctx.server.repo_path)


def _execute_switch_workspace(params: dict[str, object], ctx: ActionContext) -> tuple[int, dict[str, object]]:
    from .web_server import _switch_workspace_locked

    validated = _validate_switch_workspace(params, ctx)
    return _switch_workspace_locked(ctx.server, Path(str(validated["path"])))


register_action(ActionDef(
    name="run_role_doctor",
    params_schema={
        "type": "object",
        "properties": {"role": {"type": "string"}},
        "required": ["role"],
        "additionalProperties": False,
    },
    scope="project",
    validate=_validate_role_doctor,
    preview=_preview_role_doctor,
    fingerprint=_generation_fingerprint,
    execute=_execute_role_doctor,
    lock_mode="none_after_check",
))

register_action(ActionDef(
    name="scan_cli_registry",
    params_schema={
        "type": "object",
        "properties": {},
        "additionalProperties": False,
    },
    scope="device",
    validate=_validate_scan_cli_registry,
    preview=_preview_scan_cli_registry,
    fingerprint=_generation_fingerprint,
    execute=_execute_scan_cli_registry,
    lock_mode="none_after_check",
))

register_action(ActionDef(
    name="init_git",
    params_schema={
        "type": "object",
        "properties": {},
        "additionalProperties": False,
    },
    scope="project",
    validate=_validate_init_git,
    preview=_preview_init_git,
    fingerprint=_init_git_fingerprint,
    execute=_execute_init_git,
    lock_mode="all",
    local_desktop_only=True,
))

register_action(ActionDef(
    name="switch_workspace",
    params_schema={
        "type": "object",
        "properties": {"path": {"type": "string"}},
        "required": ["path"],
        "additionalProperties": False,
    },
    scope="device",
    validate=_validate_switch_workspace,
    preview=_preview_switch_workspace,
    fingerprint=_switch_workspace_fingerprint,
    execute=_execute_switch_workspace,
    lock_mode="all",
    local_desktop_only=True,
))
