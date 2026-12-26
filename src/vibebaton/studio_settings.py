"""Host-level Studio settings kept next to the local credentials file."""

from __future__ import annotations

import json
import os
import re
import sys
import tempfile
import threading
from collections.abc import Callable, Sequence
from pathlib import Path
from urllib.parse import urlsplit

DEFAULT_CLI_SCAN_CACHE_MINUTES = 10
MAX_CLI_SCAN_CACHE_MINUTES = 1440
DEFAULT_SHOW_CONSOLE_ON_LAUNCH = False
MAX_DISMISSED_MODEL_UPGRADES = 200
DEFAULT_MOTION_PREFERENCE = "system"
VALID_MOTION_PREFERENCES = ("system", "full", "reduced")
DEFAULT_OPENCODE_USE_GO = True
MIN_PTY_QUOTA_PROBE_INTERVAL_MIN = 1
MAX_PTY_QUOTA_PROBE_INTERVAL_MIN = 1440
DEFAULT_PTY_QUOTA_PROBE_INTERVAL_MIN = 15
_UNSET = object()
_SETTINGS_LOCK = threading.RLock()
# An organization-scoped Anthropic key must name a workspace on every Claude API request.
ANTHROPIC_API_HOST = "api.anthropic.com"
ANTHROPIC_WORKSPACE_HEADER = "anthropic-workspace-id"
_WORKSPACE_ID = re.compile(r"wrkspc_[A-Za-z0-9]{8,64}")


def settings_path(credentials_path: Path) -> Path:
    return credentials_path.parent / "studio_settings.json"


def _minutes(value: object) -> int:
    if isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= MAX_CLI_SCAN_CACHE_MINUTES:
        return value
    return DEFAULT_CLI_SCAN_CACHE_MINUTES


def _show_console(value: object) -> bool:
    return value if isinstance(value, bool) else DEFAULT_SHOW_CONSOLE_ON_LAUNCH


def _motion_preference(value: object) -> str:
    return value if isinstance(value, str) and value in VALID_MOTION_PREFERENCES else DEFAULT_MOTION_PREFERENCE


def _document(credentials_path: Path) -> dict[str, object]:
    try:
        document = json.loads(settings_path(credentials_path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        document = {}
    return document if isinstance(document, dict) else {}


def _write(credentials_path: Path, document: dict[str, object]) -> None:
    path = settings_path(credentials_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            "w", encoding="utf-8", dir=path.parent, delete=False, suffix=".tmp"
        ) as handle:
            temporary = Path(handle.name)
            json.dump(document, handle)
        os.replace(temporary, path)
    except BaseException:
        if temporary is not None:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass
        raise


def update_settings_document(
    credentials_path: Path,
    mutator: Callable[[dict[str, object]], None],
    *,
    strict: bool = False,
) -> dict[str, object]:
    """Atomically read, mutate, and write studio_settings.json under _SETTINGS_LOCK."""
    with _SETTINGS_LOCK:
        if strict:
            try:
                raw = json.loads(settings_path(credentials_path).read_text(encoding="utf-8"))
            except FileNotFoundError:
                document: dict[str, object] = {}
            else:
                if not isinstance(raw, dict):
                    raise ValueError("Studio settings must be a JSON object")
                document = raw
        else:
            document = _document(credentials_path)
        mutator(document)
        _write(credentials_path, document)
        return document


def load_show_console_on_launch(credentials_path: Path) -> bool:
    """Return whether launching Studio opens a visible console window on Windows."""
    return _show_console(_document(credentials_path).get("show_console_on_launch"))


def regression_settings(credentials_path: Path) -> dict[str, str | bool]:
    """Use the execution host's platform, even when the browser runs elsewhere."""
    if sys.platform == "win32":
        enabled = _document(credentials_path).get("regression_acceleration") is not False
        return {"platform": "windows", "enabled": enabled, "can_disable": True}
    platform = "linux" if sys.platform.startswith("linux") else "other"
    return {"platform": platform, "enabled": True, "can_disable": False}


def save_regression_settings(credentials_path: Path, enabled: object) -> dict[str, str | bool]:
    if sys.platform != "win32":
        raise ValueError("Native parallel regression is always enabled on this platform")
    if not isinstance(enabled, bool):
        raise ValueError("enabled must be a boolean")

    def _apply(document: dict[str, object]) -> None:
        document["regression_acceleration"] = enabled

    update_settings_document(credentials_path, _apply)
    return {"platform": "windows", "enabled": enabled, "can_disable": True}


def load_motion_preference(credentials_path: Path) -> str:
    """Return the persisted launch motion preference ('system', 'full', or 'reduced')."""
    return _motion_preference(_document(credentials_path).get("motion_preference"))


def save_motion_preference(credentials_path: Path, value: object) -> str:
    """Validate and atomically store the motion preference while keeping other settings."""
    if not isinstance(value, str) or value not in VALID_MOTION_PREFERENCES:
        raise ValueError(f"motion_preference must be one of {VALID_MOTION_PREFERENCES}")

    def _apply(document: dict[str, object]) -> None:
        document["motion_preference"] = value

    update_settings_document(credentials_path, _apply)
    return value


def load(credentials_path: Path) -> dict[str, int | bool]:
    """Return the settings, falling back to defaults for a missing or malformed file."""
    doc = _document(credentials_path)
    return {
        "cli_scan_cache_minutes": _minutes(doc.get("cli_scan_cache_minutes")),
        "show_console_on_launch": _show_console(doc.get("show_console_on_launch")),
    }


def save(
    credentials_path: Path,
    cli_scan_cache_minutes: object = _UNSET,
    *,
    show_console_on_launch: object = _UNSET,
    motion_preference: object = _UNSET,
) -> dict[str, int | bool]:
    """Validate and atomically write the settings; raise ValueError for an invalid value."""
    if (
        cli_scan_cache_minutes is _UNSET
        and show_console_on_launch is _UNSET
        and motion_preference is _UNSET
    ):
        raise ValueError("At least one Studio setting must be provided")
    updates: dict[str, object] = {}
    if cli_scan_cache_minutes is not _UNSET:
        value = cli_scan_cache_minutes
        if not isinstance(value, int) or isinstance(value, bool) or not 0 <= value <= MAX_CLI_SCAN_CACHE_MINUTES:
            raise ValueError(f"cli_scan_cache_minutes must be an integer from 0 to {MAX_CLI_SCAN_CACHE_MINUTES}")
        updates["cli_scan_cache_minutes"] = value
    if show_console_on_launch is not _UNSET:
        if not isinstance(show_console_on_launch, bool):
            raise ValueError("show_console_on_launch must be a boolean")
        updates["show_console_on_launch"] = show_console_on_launch
    if motion_preference is not _UNSET:
        if not isinstance(motion_preference, str) or motion_preference not in VALID_MOTION_PREFERENCES:
            raise ValueError(f"motion_preference must be one of {VALID_MOTION_PREFERENCES}")
        updates["motion_preference"] = motion_preference
    # Keep the other settings stored in the same file.
    doc = update_settings_document(credentials_path, lambda document: document.update(updates))
    return {
        "cli_scan_cache_minutes": _minutes(doc.get("cli_scan_cache_minutes")),
        "show_console_on_launch": _show_console(doc.get("show_console_on_launch")),
    }


def load_anthropic_workspace_id(credentials_path: Path) -> str:
    """The workspace ID this device sends with an organization-scoped Anthropic key, or empty."""
    value = _document(credentials_path).get("anthropic_workspace_id")
    return value if isinstance(value, str) and _WORKSPACE_ID.fullmatch(value) else ""


def save_anthropic_workspace_id(credentials_path: Path, workspace_id: object) -> str:
    """Store or clear (empty string) the workspace ID; raise ValueError for anything else."""
    if not isinstance(workspace_id, str):
        raise ValueError("workspace_id must be a string")
    value = workspace_id.strip()
    if value and not _WORKSPACE_ID.fullmatch(value):
        raise ValueError("workspace_id must look like wrkspc_ followed by letters and digits")
    def _apply(document: dict[str, object]) -> None:
        if value:
            document["anthropic_workspace_id"] = value
        else:
            document.pop("anthropic_workspace_id", None)

    update_settings_document(credentials_path, _apply)
    return value


def anthropic_workspace_headers(
    url: str, credentials_path: Path | None, existing: object = (),
) -> dict[str, str]:
    """The workspace header for a request to the Claude API, unless the caller already sends one.

    Only requests to api.anthropic.com get it; ``existing`` is the caller's header names.
    """
    try:
        host = urlsplit(url).hostname or ""
    except ValueError:
        return {}
    if host.lower() != ANTHROPIC_API_HOST:
        return {}
    if any(str(name).lower() == ANTHROPIC_WORKSPACE_HEADER for name in existing):
        return {}
    from .credentials import default_credentials_path

    workspace_id = load_anthropic_workspace_id(default_credentials_path(credentials_path))
    return {ANTHROPIC_WORKSPACE_HEADER: workspace_id} if workspace_id else {}


def cli_scan_max_age_sec(credentials_path: Path | None) -> float:
    """How long a CLI scan result may be reused; 0 rescans every time."""
    if credentials_path is None:
        return 0.0
    return load(credentials_path)["cli_scan_cache_minutes"] * 60.0


def load_scene_mode(credentials_path: Path) -> dict[str, object]:
    """Return the saved per-device scene-mode state and validated table (or None)."""
    from .scene_mode import validate_scene_table

    raw = _document(credentials_path).get("scene_mode")
    if not isinstance(raw, dict) or raw.get("state") not in ("on", "off"):
        return {"state": "unset", "table": None}
    raw_table = raw.get("table")
    table: dict[str, dict[str, list[str]]] | None = None
    if raw_table is not None:
        try:
            table = validate_scene_table(raw_table)
        except ValueError:
            table = None
    return {"state": raw["state"], "table": table}


def save_scene_mode(credentials_path: Path, state: object, table: object = None) -> dict[str, object]:
    """Validate and atomically store scene-mode state ('on'|'off') and optional table."""
    from .scene_mode import validate_scene_table

    if state not in ("on", "off"):
        raise ValueError("state must be 'on' or 'off'")
    validated = validate_scene_table(table) if table is not None else None
    saved: dict[str, object] = {"state": state, "table": validated}

    def _apply(document: dict[str, object]) -> None:
        document["scene_mode"] = saved

    update_settings_document(credentials_path, _apply)
    return saved


def _dismissed_fingerprints(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    fingerprints: list[str] = []
    for item in value:
        if isinstance(item, str) and item and item not in fingerprints:
            fingerprints.append(item)
    return fingerprints[-MAX_DISMISSED_MODEL_UPGRADES:]


def load_dismissed_model_upgrades(credentials_path: Path) -> list[str]:
    """Return dismissed model-upgrade fingerprints, oldest first, at most the newest 200."""
    return _dismissed_fingerprints(_document(credentials_path).get("dismissed_model_upgrades"))


def dismiss_model_upgrade(credentials_path: Path, fingerprint: object) -> list[str]:
    """Store one dismissed fingerprint, dropping the oldest beyond 200, and return the list."""
    return dismiss_model_upgrades(credentials_path, [fingerprint])


def dismiss_model_upgrades(credentials_path: Path, selected: Sequence[object]) -> list[str]:
    """Merge a whole request before replacing the settings file once."""
    result: list[str] = []

    def _apply(document: dict[str, object]) -> None:
        fingerprints = _dismissed_fingerprints(document.get("dismissed_model_upgrades"))
        for fingerprint in selected:
            if not isinstance(fingerprint, str) or not fingerprint:
                raise ValueError("fingerprint must be a non-empty string")
            if fingerprint in fingerprints:
                fingerprints.remove(fingerprint)
            fingerprints.append(fingerprint)
        fingerprints = fingerprints[-MAX_DISMISSED_MODEL_UPGRADES:]
        document["dismissed_model_upgrades"] = fingerprints
        result[:] = fingerprints

    update_settings_document(credentials_path, _apply, strict=True)
    return result


def load_opencode_use_go(credentials_path: Path) -> bool:
    """Return whether OpenCode API requests route through OpenCode Go (default True)."""
    value = _document(credentials_path).get("opencode_use_go")
    return value if isinstance(value, bool) else DEFAULT_OPENCODE_USE_GO


def save_opencode_use_go(credentials_path: Path, value: object) -> bool:
    """Validate and atomically store whether OpenCode API uses the Go subscription endpoint."""
    if not isinstance(value, bool):
        raise ValueError("opencode_use_go must be a boolean")

    def _apply(document: dict[str, object]) -> None:
        document["opencode_use_go"] = value

    update_settings_document(credentials_path, _apply)
    return value


def _pty_quota_bool(value: object) -> bool:
    return value if isinstance(value, bool) else False


def _pty_quota_interval_minutes(value: object) -> int:
    if (
        isinstance(value, int)
        and not isinstance(value, bool)
        and MIN_PTY_QUOTA_PROBE_INTERVAL_MIN <= value <= MAX_PTY_QUOTA_PROBE_INTERVAL_MIN
    ):
        return value
    return DEFAULT_PTY_QUOTA_PROBE_INTERVAL_MIN


def pty_quota_probe_settings(credentials_path: Path) -> dict[str, int | bool]:
    """Return PTY quota probe settings, falling back to defaults for missing or invalid values."""
    document = _document(credentials_path)
    return {
        "enabled": _pty_quota_bool(document.get("experimental_pty_quota_probe")),
        "auto_probe": _pty_quota_bool(document.get("experimental_pty_quota_auto")),
        "interval_minutes": _pty_quota_interval_minutes(document.get("experimental_pty_quota_interval_min")),
    }


def save_pty_quota_probe_settings(
    credentials_path: Path,
    *,
    enabled: object = _UNSET,
    auto_probe: object = _UNSET,
    interval_minutes: object = _UNSET,
) -> dict[str, int | bool]:
    """Validate and atomically store PTY quota probe settings; raise ValueError for invalid values."""
    if enabled is _UNSET and auto_probe is _UNSET and interval_minutes is _UNSET:
        raise ValueError("At least one PTY quota probe setting must be provided")
    updates: dict[str, object] = {}
    if enabled is not _UNSET:
        if not isinstance(enabled, bool):
            raise ValueError("enabled must be a boolean")
        updates["experimental_pty_quota_probe"] = enabled
    if auto_probe is not _UNSET:
        if not isinstance(auto_probe, bool):
            raise ValueError("auto_probe must be a boolean")
        updates["experimental_pty_quota_auto"] = auto_probe
    if interval_minutes is not _UNSET:
        if (
            not isinstance(interval_minutes, int)
            or isinstance(interval_minutes, bool)
            or not MIN_PTY_QUOTA_PROBE_INTERVAL_MIN <= interval_minutes <= MAX_PTY_QUOTA_PROBE_INTERVAL_MIN
        ):
            raise ValueError(
                "interval_minutes must be an integer from "
                f"{MIN_PTY_QUOTA_PROBE_INTERVAL_MIN} to {MAX_PTY_QUOTA_PROBE_INTERVAL_MIN}"
            )
        updates["experimental_pty_quota_interval_min"] = interval_minutes
    document = update_settings_document(credentials_path, lambda doc: doc.update(updates))
    return {
        "enabled": _pty_quota_bool(document.get("experimental_pty_quota_probe")),
        "auto_probe": _pty_quota_bool(document.get("experimental_pty_quota_auto")),
        "interval_minutes": _pty_quota_interval_minutes(document.get("experimental_pty_quota_interval_min")),
    }
