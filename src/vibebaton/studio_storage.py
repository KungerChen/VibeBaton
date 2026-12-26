"""Where Studio keeps its local files, which project it opens first, and how both change."""

from __future__ import annotations

import json
import shutil
import time
from pathlib import Path

from . import studio_settings

_POINTER = "data_location.json"
_HOME_PREFIX = "~/.vibebaton/"


def home_dir() -> Path:
    """The folder that always exists: the default data folder and the pointer to another one."""
    return Path.home() / ".vibebaton"


def data_dir() -> Path:
    """The chosen data folder, or the default one when none is set or the chosen one is gone."""
    try:
        chosen = Path(json.loads((home_dir() / _POINTER).read_text(encoding="utf-8"))["data_dir"])
        if chosen.is_absolute() and chosen.is_dir():
            return chosen
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return home_dir()


def expand(path: str | Path) -> Path:
    """Expand ``~``; paths written for the default data folder follow it when it moves."""
    text = Path(path).as_posix()
    if text.startswith(_HOME_PREFIX) and data_dir() != home_dir():
        return data_dir() / text[len(_HOME_PREFIX):]
    return Path(path).expanduser()


def load_default_workspace(credentials_path: Path) -> Path | None:
    """The project Studio opens first, or None when it is unset or no longer a folder."""
    raw = studio_settings._document(credentials_path).get("default_workspace")
    path = Path(raw) if isinstance(raw, str) and raw else None
    return path if path is not None and path.is_absolute() and path.is_dir() else None


def save_default_workspace(credentials_path: Path, value: object) -> None:
    document = studio_settings._document(credentials_path)
    if value is None:
        document.pop("default_workspace", None)
    else:
        if not isinstance(value, str) or not Path(value).is_absolute() or not Path(value).is_dir():
            raise ValueError("The default project must be an existing folder")
        document["default_workspace"] = str(Path(value).resolve())
    studio_settings._write(credentials_path, document)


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
    backup = target / f"backup-{time.strftime('%Y%m%d-%H%M%S')}"
    for entry in source.iterdir():
        if entry.name == _POINTER or entry.name.startswith("backup-"):
            continue
        existing = target / entry.name
        if existing.exists():
            backup.mkdir(exist_ok=True)
            shutil.move(str(existing), str(backup / entry.name))
        if entry.is_dir():
            shutil.copytree(entry, existing)
        else:
            shutil.copy2(entry, existing)
    pointer = home_dir() / _POINTER
    if value is None or target == home_dir().resolve():
        pointer.unlink(missing_ok=True)
        return
    pointer.parent.mkdir(parents=True, exist_ok=True)
    temporary = pointer.with_suffix(".tmp")
    temporary.write_text(json.dumps({"data_dir": str(target)}, ensure_ascii=False), encoding="utf-8")
    temporary.replace(pointer)
