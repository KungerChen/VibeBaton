"""Host-level Studio settings kept next to the local credentials file."""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

DEFAULT_CLI_SCAN_CACHE_MINUTES = 10
MAX_CLI_SCAN_CACHE_MINUTES = 1440


def settings_path(credentials_path: Path) -> Path:
    return credentials_path.parent / "studio_settings.json"


def _minutes(value: object) -> int:
    if isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= MAX_CLI_SCAN_CACHE_MINUTES:
        return value
    return DEFAULT_CLI_SCAN_CACHE_MINUTES


def load(credentials_path: Path) -> dict[str, int]:
    """Return the settings, falling back to defaults for a missing or malformed file."""
    try:
        document = json.loads(settings_path(credentials_path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        document = {}
    if not isinstance(document, dict):
        document = {}
    return {"cli_scan_cache_minutes": _minutes(document.get("cli_scan_cache_minutes"))}


def save(credentials_path: Path, cli_scan_cache_minutes: object) -> dict[str, int]:
    """Validate and atomically write the settings; raise ValueError for an out-of-range value."""
    value = cli_scan_cache_minutes
    if not isinstance(value, int) or isinstance(value, bool) or not 0 <= value <= MAX_CLI_SCAN_CACHE_MINUTES:
        raise ValueError(f"cli_scan_cache_minutes must be an integer from 0 to {MAX_CLI_SCAN_CACHE_MINUTES}")
    settings = {"cli_scan_cache_minutes": value}
    path = settings_path(credentials_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False, suffix=".tmp") as handle:
        json.dump(settings, handle)
        temporary = Path(handle.name)
    os.replace(temporary, path)
    return settings


def cli_scan_max_age_sec(credentials_path: Path | None) -> float:
    """How long a CLI scan result may be reused; 0 rescans every time."""
    if credentials_path is None:
        return 0.0
    return load(credentials_path)["cli_scan_cache_minutes"] * 60.0
