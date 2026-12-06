"""Speed tier suffix on a model spec: ``model@effort+speed`` (e.g. Codex's ``fast`` tier).

A speed only follows an effort, so a model name that itself contains ``+`` is never misread.
"""
from __future__ import annotations

SPEED_SEPARATOR = "+"


def split_speed(spec: str) -> tuple[str, str]:
    """``codex_sub:gpt-6.2-sol@max+fast`` -> (``codex_sub:gpt-6.2-sol@max``, ``fast``); no speed -> (spec, "")."""
    head, at, effort = spec.rpartition("@")
    if not at:
        return spec, ""
    effort, plus, speed = effort.partition(SPEED_SEPARATOR)
    if not plus:
        return spec, ""
    return f"{head}@{effort}", speed


def with_speed(spec: str, speed: str) -> str:
    """Append ``+speed`` to a spec that carries an effort; a spec without an effort cannot carry a speed."""
    return f"{spec}{SPEED_SEPARATOR}{speed}" if speed and "@" in spec else spec
