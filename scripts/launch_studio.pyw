"""Windowless desktop launcher entry point for VibeBaton Studio."""

from __future__ import annotations

import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
SRC = str(ROOT / "src")
sys.path.insert(0, SRC)
# A checkout can replace source without changing its size or second-resolution timestamp.
sys.dont_write_bytecode = True
sys.pycache_prefix = str(ROOT / ".baton" / os.urandom(16).hex())

try:
    from vibebaton.studio_launcher import main
except Exception as error:
    # pythonw has no terminal and the splash cannot start if a launcher dependency is missing.
    if sys.platform == "win32":
        from ctypes import windll

        windll.user32.MessageBoxW(None, f"Studio 启动文件加载失败，请检查本地版本。\n{error}", "VibeBaton Studio", 16)
    raise

if __name__ == "__main__":
    raise SystemExit(main())
