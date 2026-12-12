"""VibeBaton: Node-based multi-agent coding workflow orchestrator."""

from pathlib import Path

# Wheels carry runtime resources alongside the code. Source and seed runners use the checkout.
RESOURCE_ROOT = Path(__file__).resolve().parent / "_assets"
if not (RESOURCE_ROOT / "baton.example.toml").is_file():
    RESOURCE_ROOT = Path(__file__).resolve().parents[2]

__version__ = "1.2.0"
