"""Atomic file replace and unlink helpers with Windows sharing-violation retry."""

from __future__ import annotations

import os
import time
from contextlib import suppress
from pathlib import Path

_WIN_SHARING_ERRORS = (5, 32)


def atomic_replace(
    src: str | os.PathLike[str],
    dst: str | os.PathLike[str],
    *,
    timeout: float = 0.25,
    step: float = 0.01,
) -> None:
    """Replace ``dst`` with ``src``, retrying brief Windows sharing violations."""
    deadline = time.monotonic() + timeout
    while True:
        try:
            os.replace(src, dst)
            return
        except PermissionError as exc:
            if getattr(exc, "winerror", None) not in _WIN_SHARING_ERRORS or time.monotonic() >= deadline:
                raise
            time.sleep(step)


def atomic_unlink(
    path: str | os.PathLike[str],
    *,
    missing_ok: bool = False,
    timeout: float = 0.25,
    step: float = 0.01,
) -> None:
    """Unlink ``path``, retrying brief Windows sharing violations."""
    target = Path(path)
    deadline = time.monotonic() + timeout
    while True:
        try:
            target.unlink(missing_ok=missing_ok)
            return
        except PermissionError as exc:
            if getattr(exc, "winerror", None) not in _WIN_SHARING_ERRORS or time.monotonic() >= deadline:
                raise
            time.sleep(step)


def suppress_unlink(path: str | os.PathLike[str] | None) -> None:
    """Best-effort temp-file cleanup that never masks an outer exception."""
    if path is None:
        return
    with suppress(OSError):
        Path(path).unlink(missing_ok=True)
