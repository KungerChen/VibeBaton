"""Studio's explicit new-project entry point."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from . import web_server as web


def post_workspace_create(handler: web._CanvasRequestHandler, body: dict[str, Any]) -> web._JsonResponse:
    server = handler.server
    with server._launch_lock, server.config_lock:
        handler._check_run_workspace(web._expected_workspace(body))
        raw = web._text_field(body, "path")
        if not Path(raw).is_absolute() or any(char in raw for char in "\0\r\n"):
            raise web._BadRequest("path must be absolute and contain no NUL or newline characters")
        try:
            target = Path(raw).resolve()
        except (OSError, RuntimeError, ValueError) as exc:
            raise web._BadRequest(f"path could not be resolved: {exc}") from exc
        try:
            return web._switch_workspace_locked(server, target, include_config_default=True, create=True)
        except FileExistsError as exc:
            return 409, {"error": f"Project contents changed during creation: {exc}"}
        except OSError as exc:
            return 500, {"error": f"Could not create project: {exc}"}


def _check_parent(target: Path) -> None:
    parent = next((path for path in target.parents if path.exists()), None)
    if parent is None or not parent.is_dir():
        raise web._BadRequest("The project needs an accessible parent directory")
    probe = web._git(parent, "rev-parse", "--git-dir")
    if probe is None:
        raise OSError("Could not check the parent directory with Git")
    if probe.returncode == 0 or any((path / ".git").exists() for path in target.parents):
        raise web._BadRequest("Choose a directory outside any existing Git repository")


def initialize(target: Path) -> Path:
    """Called under both workspace locks after the background approval check."""
    if target.exists():
        if not target.is_dir() or any(target.iterdir()):
            raise web._BadRequest("Choose an empty directory or a new path")
    else:
        # Reject nested paths before creating any intermediate directories.
        _check_parent(target)
        target.mkdir(parents=True)
    _check_parent(target)
    if target.resolve() != target or any(target.iterdir()):
        raise web._BadRequest("The project directory changed during creation")
    # Reserve .git exclusively so git init cannot reinitialize a concurrent checkout.
    (target / ".git").mkdir()
    init = web._git(target, "init", "-b", "main")
    if init is None or init.returncode:
        detail = "git is not available" if init is None else (init.stderr or init.stdout).strip()
        raise OSError(f"git init failed: {detail}")
    error = web._make_first_commit(target)
    if error:
        raise OSError(error)

    template = (web.RESOURCE_ROOT / "baton.example.toml").read_text(encoding="utf-8")
    contents = web._set_toml_table_literals(template, "unattended", {"enabled": "true"}, create=True)
    if any(path.name != ".git" for path in target.iterdir()):
        raise web._BadRequest("The project directory changed during creation")
    config = target / ".baton" / "baton.toml"
    config.parent.mkdir()
    with config.open("x", encoding="utf-8") as stream:
        stream.write(contents)
    return config
