"""Studio destinations mirrored from web/src/lib/hashRoute.ts."""

from __future__ import annotations

import re
from urllib.parse import quote, unquote


_PAGE_LABELS = {
    "#/blueprint": ("蓝图", "Blueprint"),
    "#/lab": ("实验室", "Lab"),
}
_SETTINGS_LABELS = {
    "preferences": ("偏好设置", "Preferences"),
    "notifications": ("通知", "Notifications"),
    "providers": ("模型提供方", "Providers"),
    "assistant": ("助手", "Assistant"),
    "project": ("项目默认", "Project"),
    "data": ("数据", "Data"),
}
_RUN_LABELS = {"build": ("施工", "Build"), "signoff": ("验收", "Sign-off")}
_RECIPE_PREFIX = "#recipe="
_MALFORMED_ESCAPE = re.compile(r"%(?![0-9a-fA-F]{2})")


def validate_route(route: object) -> tuple[str, str, str]:
    """Return a canonical hash and its Chinese and English labels.

    Unknown destinations raise ValueError, including settings typos that the
    frontend would otherwise redirect to Preferences.
    """
    if not isinstance(route, str) or not route or any(c in route for c in "\r\n\t\0"):
        raise ValueError("Invalid Studio route.")
    raw = route if route.startswith("#") else "#" + route
    if raw.startswith(_RECIPE_PREFIX) and len(raw) > len(_RECIPE_PREFIX):
        return raw, *_PAGE_LABELS["#/lab"]

    path = raw.rstrip("/")
    if path == "#/settings":
        path = "#/settings/preferences"
    if path in _PAGE_LABELS:
        return path, *_PAGE_LABELS[path]
    if path.startswith("#/settings/"):
        section = path.removeprefix("#/settings/")
        if section in _SETTINGS_LABELS:
            return path, *_SETTINGS_LABELS[section]

    match = re.fullmatch(r"#/run/([^/]+)/([^/]+)", path)
    if match:
        encoded_id, stage = match.groups()
        if stage in _RUN_LABELS and not _MALFORMED_ESCAPE.search(encoded_id):
            try:
                run_id = unquote(encoded_id, errors="strict")
                if run_id.strip():
                    canonical_id = quote(run_id, safe="-_.!~*'()")
                    return f"#/run/{canonical_id}/{stage}", *_RUN_LABELS[stage]
            except UnicodeError:
                pass
    raise ValueError("Invalid Studio route.")
