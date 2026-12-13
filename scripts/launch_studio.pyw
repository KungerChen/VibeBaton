"""Windowless desktop launcher entry point for VibeBaton Studio."""

from __future__ import annotations

from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
SRC = str(ROOT / "src")
if SRC not in sys.path:
    sys.path.insert(0, SRC)

from vibebaton.studio_launcher import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
