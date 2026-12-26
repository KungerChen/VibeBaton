"""Notification settings read and written under the Studio configuration lock."""
from datetime import datetime

from . import web_server as web
from .config import NotificationSettings
from .notifier import mask_webhook_url, resolve_timezone, resolve_webhook_url

FIELDS = (
    "enabled", "desktop_toast", "terminal_bell", "on_waiting_human", "on_ready_for_final_gate",
    "on_failed", "on_paused", "on_long_cooldown_sec", "quiet_hours_enabled", "quiet_hours_start",
    "quiet_hours_end", "quiet_hours_timezone",
)


def settings(server: "web._CanvasHTTPServer") -> dict:
    current = server.loader.current.notifications
    try:
        url = resolve_webhook_url(current, server.credentials_path)
    except ValueError:
        url = ""
    return {
        **{key: getattr(current, key) for key in FIELDS},
        "webhook_url_masked": mask_webhook_url(url) if url else "",
        "server_timezone": datetime.now().astimezone().tzname(),
        "workspace": dict(path=str(server.repo_path), generation=server.workspace_generation),
    }


def save(server: "web._CanvasHTTPServer", body: dict) -> "web._JsonResponse":
    if not body.pop("expected_workspace", None) or not body:
        raise web._BadRequest("Send expected_workspace and notification settings")
    for key, value in body.items():
        if key not in FIELDS or type(value) is not type(getattr(NotificationSettings, key)):
            raise web._BadRequest("Invalid notification setting or type")
    if body.get("on_long_cooldown_sec", 0) < 0:
        raise web._BadRequest("Cooldown must be non-negative")
    if body.get("quiet_hours_timezone"):
        try:
            resolve_timezone(body["quiet_hours_timezone"])
        except ValueError as exc:
            raise web._BadRequest(str(exc)) from exc
    try:
        NotificationSettings(**body)
    except ValueError as exc:
        raise web._BadRequest(str(exc)) from exc
    status, result = web._save_defaults(server, "notifications", body)
    return (200, settings(server)) if status == 200 else (status, result)
