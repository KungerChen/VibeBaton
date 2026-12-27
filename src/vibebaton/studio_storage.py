"""Where Studio keeps its local files, which project it opens first, and how both change."""

from __future__ import annotations

import json
import os
import shutil
import tempfile
import threading
import time
from pathlib import Path

from . import studio_settings
from ._atomic_fs import atomic_replace, atomic_unlink, suppress_unlink

_POINTER = "data_location.json"
_HOME_PREFIX = "~/.vibebaton/"
_DATA_DIR_LOCK = threading.Lock()
_DATA_DIR_CACHE: tuple[tuple[object, ...], Path | None] | None = None


def _invalidate_data_dir_cache() -> None:
    global _DATA_DIR_CACHE
    with _DATA_DIR_LOCK:
        _DATA_DIR_CACHE = None


def _read_pointer(pointer: Path) -> Path | None:
    try:
        raw = json.loads(pointer.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return None
        chosen = Path(raw["data_dir"])
        return chosen if chosen.is_absolute() else None
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        return None


def home_dir() -> Path:
    """The folder that always exists: the default data folder and the pointer to another one."""
    return Path.home() / ".vibebaton"


def data_dir() -> Path:
    """The chosen data folder, or the default one when none is set or the chosen one is gone."""
    global _DATA_DIR_CACHE
    home = home_dir()
    pointer = home / _POINTER
    try:
        st = pointer.stat()
    except OSError:
        with _DATA_DIR_LOCK:
            _DATA_DIR_CACHE = ((pointer, None), None)
        return home
    cache_key: tuple[object, ...] = (pointer, st.st_mtime_ns, st.st_size, st.st_ino)
    with _DATA_DIR_LOCK:
        if _DATA_DIR_CACHE is not None and _DATA_DIR_CACHE[0] == cache_key:
            chosen = _DATA_DIR_CACHE[1]
        else:
            chosen = _read_pointer(pointer)
            _DATA_DIR_CACHE = (cache_key, chosen)
    if chosen is not None and chosen.is_dir():
        return chosen
    return home


def expand(path: str | Path) -> Path:
    """Expand ``~``; paths written for the default data folder follow it when it moves."""
    text = Path(path).as_posix()
    if text.startswith(_HOME_PREFIX):
        target = data_dir()
        if target != home_dir():
            return target / text[len(_HOME_PREFIX):]
    return Path(path).expanduser()


def load_default_workspace(credentials_path: Path) -> Path | None:
    """The project Studio opens first, or None when it is unset or no longer a folder."""
    raw = studio_settings._document(credentials_path).get("default_workspace")
    path = Path(raw) if isinstance(raw, str) and raw else None
    return path if path is not None and path.is_absolute() and path.is_dir() else None


def save_default_workspace(credentials_path: Path, value: object) -> None:
    if value is None:
        def _apply(document: dict[str, object]) -> None:
            document.pop("default_workspace", None)
    else:
        if not isinstance(value, str) or not Path(value).is_absolute() or not Path(value).is_dir():
            raise ValueError("The default project must be an existing folder")
        resolved = str(Path(value).resolve())

        def _apply(document: dict[str, object]) -> None:
            document["default_workspace"] = resolved

    studio_settings.update_settings_document(credentials_path, _apply)


def describe(credentials_path: Path) -> dict[str, object]:
    current, chosen = credentials_path.parent.resolve(), data_dir().resolve()
    workspace = load_default_workspace(credentials_path)
    return {
        "default_workspace": str(workspace) if workspace else None,
        "data_dir": str(current),
        "is_default_data_dir": chosen == home_dir().resolve(),
        # The running server keeps the folder it started with; the new one applies after a restart.
        "pending_data_dir": str(chosen) if chosen != current else None,
    }


def move_data_dir(credentials_path: Path, value: object, workspace: Path) -> None:
    """Copy the data to another folder and use it from the next start. The old folder is left as it is.

    ``None`` goes back to the default folder. Files the copy would replace are kept in a backup folder.
    """
    source = credentials_path.parent.resolve()
    if value is None:
        target = home_dir().resolve()
    elif isinstance(value, str) and Path(value).is_absolute():
        target = Path(value).resolve()
    else:
        raise ValueError("Choose a full folder path")
    if target == source:
        raise ValueError("This folder is already in use")
    if target.is_relative_to(source) or source.is_relative_to(target):
        raise ValueError("Choose a folder outside the current data folder")
    if target.is_relative_to(workspace.resolve()) or any((parent / ".git").exists() for parent in (target, *target.parents)):
        raise ValueError("Keys are stored here, so the folder cannot be inside a project or Git repository")
    target.mkdir(parents=True, exist_ok=True)
    backup: Path | None = None
    with studio_settings._SETTINGS_LOCK:
        for entry in source.iterdir():
            if entry.name == _POINTER or entry.name.startswith("backup-") or entry.name.endswith((".tmp", ".lock")):
                continue
            existing = target / entry.name
            if os.path.lexists(existing):
                if backup is None:
                    backup = Path(tempfile.mkdtemp(prefix=f"backup-{time.strftime('%Y%m%d-%H%M%S')}-", dir=target))
                shutil.move(str(existing), str(backup / entry.name))
            if entry.is_dir():
                shutil.copytree(entry, existing)
            else:
                shutil.copy2(entry, existing)
    pointer = home_dir() / _POINTER
    if value is None or target == home_dir().resolve():
        atomic_unlink(pointer, missing_ok=True)
        _invalidate_data_dir_cache()
        return
    pointer.parent.mkdir(parents=True, exist_ok=True)
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            "w", encoding="utf-8", dir=pointer.parent, delete=False, suffix=".tmp"
        ) as handle:
            temporary = Path(handle.name)
            json.dump({"data_dir": str(target)}, handle, ensure_ascii=False)
        atomic_replace(temporary, pointer)
    except BaseException:
        suppress_unlink(temporary)
        raise
    _invalidate_data_dir_cache()
