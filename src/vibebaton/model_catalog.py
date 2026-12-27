"""Full model catalog, tiered market-rank recommendations, and daily 24h sync cache."""

from __future__ import annotations

import functools
import hashlib
import http.client
import json
import math
from datetime import date, datetime, timezone
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import OrderedDict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, NotRequired, TypedDict

from ._atomic_fs import atomic_replace, suppress_unlink
from .model_speed import SPEED_SEPARATOR, with_speed
from .studio_settings import (
    DEFAULT_CLI_SCAN_CACHE_MINUTES,
    load_opencode_use_go as _DEFAULT_LOAD_OPENCODE_USE_GO,
    settings_path as _DEFAULT_STUDIO_SETTINGS_PATH,
)

# A Studio, daemon or MCP process without a console would flash a terminal window for each child.
_NO_WINDOW: dict[str, int] = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)} if os.name == "nt" else {}

ModelStatus = Literal["latest", "legacy", "synced"]
ModelCostTier = Literal["flagship", "standard", "eco"]
RoleTier = Literal["L0", "L1", "L2", "L3"]
CatalogFetcher = Callable[[str, float], bytes | str | Mapping[str, Any]]

DEFAULT_CATALOG_SOURCE_URL = (
    "https://raw.githubusercontent.com/BerriAI/litellm/main/model_prices_and_context_window.json"
)
DEFAULT_CATALOG_CACHE_PATH = "~/.vibebaton/model_catalog_cache.json"
DAILY_SYNC_INTERVAL_SEC = 86_400.0
DEFAULT_SYNC_TIMEOUT_SEC = 20.0
HOURLY_CHECK_INTERVAL_SEC = 3_600.0
# A cache stamped this far in the future means the clock moved backwards or the file is corrupt.
FUTURE_TIMESTAMP_TOLERANCE_SEC = 60.0
_CACHE_LOCK = threading.Lock()
_REFRESH_LOCK = threading.Lock()
_OPENCODE_MERGE_CACHE_MAXSIZE = 8
_OPENCODE_MERGE_CACHE: OrderedDict[tuple[Any, ...], tuple[dict[str, Any], list[ModelCatalogEntry]]] = OrderedDict()
_MAX_FEED_BYTES = 32 * 1024 * 1024
_STDLIB_URLOPEN = urllib.request.urlopen


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[override]
        parts = urllib.parse.urlsplit(newurl)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            if fp is not None and hasattr(fp, "close"):
                fp.close()
            raise ValueError("Model catalog redirected to an unsupported URL scheme.")
        return super().redirect_request(req, fp, code, msg, headers, newurl)

# Every effort level any source reports, weakest first (the order "closest lower level" relies on).
EFFORT_LEVELS: tuple[dict[str, str], ...] = (
    {"id": "minimal", "label": "Minimal"},
    {"id": "low", "label": "Low"},
    {"id": "medium", "label": "Medium"},
    {"id": "high", "label": "High"},
    {"id": "xhigh", "label": "XHigh"},
    {"id": "max", "label": "Max"},
    {"id": "ultra", "label": "Ultra"},
)
_EFFORT_IDS = tuple(item["id"] for item in EFFORT_LEVELS)
_EFFORT_RANK = {effort: index for index, effort in enumerate(_EFFORT_IDS)}
# Used only when no tool list, tool declaration or feed flag says anything about a model.
DEFAULT_EFFORTS: tuple[str, ...] = ("low", "medium", "high")
EffortSource = Literal["cli_models", "cli_declared", "feed", "default"]

ROLE_TIERS: dict[str, RoleTier] = {
    "brainstorm_and_final_gate": "L0",
    "tactical_planner": "L1",
    "milestone_reviewer": "L1",
    "critical_executor": "L2",
    "micro_orchestrator": "L2",
    "bulk_worker": "L3",
}


class ModelCatalogEntry(TypedDict):
    id: str
    label: str
    family: str
    providers: list[str]
    # Confirmed by this provider, as distinct from a public feed.
    provider_listed: list[str]
    status: ModelStatus
    cost_tier: ModelCostTier
    rank: int
    efforts: list[str]
    default_effort: str
    # Allowed efforts per provider (an empty list: the tool takes no effort, send none).
    provider_efforts: dict[str, list[str]]
    # Where each provider's list came from, and that provider's legal default effort ("" when none).
    effort_sources: NotRequired[dict[str, EffortSource]]
    provider_defaults: NotRequired[dict[str, str]]
    # Speed tiers a provider's tool advertises for the model (Codex: ["fast"]); a provider left out is unknown.
    provider_speeds: NotRequired[dict[str, list[str]]]
    context_window: NotRequired[int]
    provider_context_windows: NotRequired[dict[str, int]]


_BUNDLED_CONTEXT_WINDOWS: dict[str, int] = {
    "gemini-4-carbon": 1_048_576,
    "gemini-4-neon": 1_048_576,
    "gemini-4-hydrogen": 1_048_576,
    "gemini-2.5-pro": 1_048_576,
    "gemini-2.5-flash": 1_048_576,
    "gemini-2.0-flash": 1_048_576,
    "claude-fable-5-2": 1_000_000,
    "claude-opus-5-5": 1_000_000,
    "claude-sonnet-5-5": 1_000_000,
    "claude-haiku-5-5": 1_000_000,
    "claude-opus-4-6": 200_000,
    "claude-sonnet-4-6": 200_000,
    "claude-opus-4-5": 200_000,
    "claude-haiku-4-5": 200_000,
    "gpt-6.2-astra": 400_000,
    "gpt-6.2-sol": 400_000,
    "gpt-6.1-terra": 400_000,
    "gpt-6-luna": 400_000,
    "gpt-5-codex": 400_000,
    "gpt-5": 400_000,
    "gpt-5-mini": 400_000,
    "gpt-4.1": 1_047_576,
    "gpt-4o": 128_000,
    "o3": 200_000,
    "o4-mini": 200_000,
    "deepseek-v4.1-flash": 1_000_000,
    "deepseek-v4.1-flash-fast": 1_000_000,
    "deepseek-v4-pro": 1_000_000,
    "deepseek-flash": 1_000_000,
}


class TierRecommendation(TypedDict):
    providers: list[str]
    model: str
    effort: str
    note_en: str
    note_zh: str
    # Filled by ``get_model_catalog``: the legal effort per provider in the current catalog ("" = none).
    efforts_by_provider: NotRequired[dict[str, str]]


def _model(
    model_id: str,
    family: str,
    providers: Sequence[str],
    status: ModelStatus,
    cost_tier: ModelCostTier,
    rank: int,
    default_effort: str,
    *,
    efforts: Sequence[str] | None = None,
    provider_efforts: Mapping[str, Sequence[str]] | None = None,
    context_window: int | None = None,
) -> ModelCatalogEntry:
    entry: ModelCatalogEntry = {
        "id": model_id,
        "label": _model_label(model_id),
        "family": family,
        "providers": list(providers),
        "provider_listed": list(providers) if status == "latest" else [],
        "status": status,
        "cost_tier": cost_tier,
        "rank": rank,
        "efforts": list(efforts) if efforts is not None else list(DEFAULT_EFFORTS),
        "default_effort": default_effort,
        "provider_efforts": {k: list(v) for k, v in provider_efforts.items()} if provider_efforts else {},
    }
    resolved_cw = context_window if context_window is not None else _BUNDLED_CONTEXT_WINDOWS.get(model_id)
    if isinstance(resolved_cw, int) and resolved_cw > 0:
        entry["context_window"] = resolved_cw
    return entry


_VERSION_TOKEN = re.compile(r"^v?(\d{1,3}(?:\.\d{1,3})*)$")
_LABEL_WORDS = {"gpt": "GPT", "claude": "Claude", "gemini": "Gemini", "deepseek": "DeepSeek"}


def _model_label(model_id: str) -> str:
    """Readable label, e.g. claude-opus-4-7 -> Claude Opus 4.7, gpt-5.4-mini -> GPT-5.4 Mini, gpt-4o -> GPT-4o."""
    if re.match(r"^o\d", model_id):
        return model_id
    tokens = model_id.split("-")
    words: list[str] = []
    index = 0
    while index < len(tokens):
        token = tokens[index]
        version = _VERSION_TOKEN.match(token)
        if version and not token.lower().startswith("v"):
            numbers = [version.group(1)]
            while index + 1 < len(tokens) and tokens[index + 1].isdigit() and len(tokens[index + 1]) <= 3:
                index += 1
                numbers.append(tokens[index])
            text = ".".join(numbers)
            if words == ["GPT"]:
                words[0] = f"GPT-{text}"
            else:
                words.append(text)
        elif words == ["GPT"] and token[:1].isdigit():
            words[0] = f"GPT-{token}"
        elif token.isdigit():
            words.append("-".join(tokens[index:]))
            break
        else:
            words.append(_LABEL_WORDS.get(token.lower(), token.upper() if version else token.capitalize()))
        index += 1
    return " ".join(words)


# Complete active model roster across supported providers. Ordered by tier capability within each family,
# keeping both latest models and older non-retired models selectable; labels come from ``_model_label``.
BUNDLED_MODELS: tuple[ModelCatalogEntry, ...] = (
    # Gemini family
    # Gemini CLI (gemini_sub) does not offer the Gemini 4 line; Antigravity and the API do.
    _model("gemini-4-carbon", "gemini", ("agy_sub", "gemini_http"), "latest", "flagship", 1, "medium"),
    _model("gemini-4-neon", "gemini", ("agy_sub", "gemini_http"), "latest", "standard", 2, "medium"),
    _model("gemini-4-hydrogen", "gemini", ("agy_sub", "gemini_http"), "latest", "eco", 3, "high"),
    _model("gemini-2.5-pro", "gemini", ("agy_sub", "gemini_sub", "gemini_http"), "legacy", "flagship", 4, "medium"),
    _model("gemini-2.5-flash", "gemini", ("agy_sub", "gemini_sub", "gemini_http"), "legacy", "eco", 5, "high"),
    _model("gemini-2.0-flash", "gemini", ("gemini_sub", "gemini_http"), "legacy", "eco", 6, "high"),
    # Claude family
    _model("claude-fable-5-2", "claude", ("claude_sub",), "latest", "flagship", 1, "medium"),
    _model("claude-opus-5-5", "claude", ("claude_sub", "agy_sub"), "latest", "flagship", 2, "medium"),
    _model("claude-sonnet-5-5", "claude", ("claude_sub", "agy_sub"), "latest", "standard", 3, "high"),
    _model("claude-haiku-5-5", "claude", ("claude_sub", "agy_sub"), "latest", "eco", 4, "max"),
    _model("claude-opus-4-6", "claude", ("claude_sub",), "legacy", "flagship", 5, "high"),
    _model("claude-sonnet-4-6", "claude", ("claude_sub",), "legacy", "standard", 6, "high"),
    _model("claude-opus-4-5", "claude", ("claude_sub",), "legacy", "flagship", 7, "high"),
    _model("claude-haiku-4-5", "claude", ("claude_sub",), "legacy", "eco", 8, "max"),
    # OpenAI / Codex family
    _model("gpt-6.2-astra", "openai", ("codex_sub", "openai_http"), "latest", "flagship", 1, "xhigh"),
    _model("gpt-6.2-sol", "openai", ("codex_sub", "openai_http"), "latest", "standard", 2, "max"),
    _model("gpt-6.1-terra", "openai", ("codex_sub", "openai_http"), "latest", "eco", 3, "max"),
    _model("gpt-6-luna", "openai", ("codex_sub", "openai_http"), "latest", "eco", 4, "max"),
    _model("gpt-5-codex", "openai", ("openai_http",), "legacy", "standard", 5, "high"),
    _model("gpt-5", "openai", ("openai_http",), "legacy", "standard", 6, "high"),
    _model("gpt-5-mini", "openai", ("openai_http",), "legacy", "eco", 7, "high"),
    _model("gpt-4.1", "openai", ("openai_http",), "legacy", "standard", 8, "high"),
    _model("gpt-4o", "openai", ("openai_http",), "legacy", "standard", 9, "high"),
    _model("o3", "openai", ("openai_http",), "legacy", "standard", 10, "high"),
    _model("o4-mini", "openai", ("openai_http",), "legacy", "eco", 11, "high"),
    # DeepSeek family: OpenCode CLI is the default runner while DSH channels remain available.
    _model("deepseek-v4.1-flash", "deepseek", ("opencode_cli", "dsh_opencode"), "latest", "eco", 1, "max"),
    _model("deepseek-v4.1-flash-fast", "deepseek", ("opencode_cli",), "latest", "eco", 2, "max"),
    _model("deepseek-v4-pro", "deepseek", ("opencode_cli", "dsh_opencode", "dsh_deepseek"), "latest", "standard", 3, "high"),
    _model("deepseek-flash", "deepseek", ("dsh_deepseek",), "latest", "eco", 4, "max"),
)
# Channel-only IDs that the first-party feed never lists; never hide them for being absent from it.
_FEED_ABSENCE_EXEMPT_IDS = frozenset({"deepseek-v4.1-flash", "deepseek-v4.1-flash-fast"})

# Ranked market recommendations per tier. Each entry's effort is legal for every provider it lists
# (tests/test_effort_invariants.py checks this against a fixed tool/feed fixture); at run time
# ``recommend_role_assignment`` still normalizes it against the live catalog.
TIER_RECOMMENDATIONS: dict[RoleTier, list[TierRecommendation]] = {
    "L0": [
        {
            "providers": ["agy_sub", "gemini_http"],
            "model": "gemini-4-carbon",
            "effort": "medium",
            "note_en": "Flagship top-ranked architect model at balanced medium effort.",
            "note_zh": "榜单最强档架构模型（中等思考强度，兼顾深度与响应速度）。",
        },
        {
            "providers": ["claude_sub"],
            "model": "claude-fable-5-2",
            "effort": "medium",
            "note_en": "Secondary flagship architect choice at medium effort.",
            "note_zh": "次选旗舰模型 Fable（中等思考强度）。",
        },
        {
            "providers": ["codex_sub"],
            "model": "gpt-6.2-astra",
            "effort": "xhigh",
            "note_en": "High-reasoning flagship fallback.",
            "note_zh": "第三顺位：GPT Astra（XHigh 思考强度）。",
        },
        {
            "providers": ["openai_http"],
            "model": "gpt-6.2-astra",
            "effort": "high",
            "note_en": "High-reasoning flagship fallback over the API.",
            "note_zh": "第三顺位（API）：GPT Astra（High 思考强度）。",
        },
    ],
    "L1": [
        {
            "providers": ["claude_sub"],
            "model": "claude-opus-5-5",
            "effort": "medium",
            "note_en": "Top L1 planning & milestone-gate model at medium effort.",
            "note_zh": "L1 首选：Opus（中等思考强度，稳健规划与把关）。",
        },
        {
            "providers": ["agy_sub", "gemini_http"],
            "model": "gemini-4-neon",
            "effort": "medium",
            "note_en": "Secondary L1 planning model at medium effort.",
            "note_zh": "次选：Gemini Neon（中等思考强度）。",
        },
        {
            "providers": ["codex_sub"],
            "model": "gpt-6.2-sol",
            "effort": "max",
            "note_en": "Third L1 ranked alternative.",
            "note_zh": "第三顺位：GPT Sol（Max 思考强度）。",
        },
        {
            "providers": ["openai_http"],
            "model": "gpt-6.2-sol",
            "effort": "high",
            "note_en": "Third L1 ranked alternative over the API.",
            "note_zh": "第三顺位（API）：GPT Sol（High 思考强度）。",
        },
    ],
    "L2": [
        {
            "providers": ["codex_sub"],
            "model": "gpt-6.2-sol",
            "effort": "max",
            "note_en": "Top L2 code execution & micro-review model at Max effort.",
            "note_zh": "L2 首选：GPT Sol（Max 思考强度，专注核心代码攻坚）。",
        },
        {
            "providers": ["openai_http"],
            "model": "gpt-6.2-sol",
            "effort": "high",
            "note_en": "Top L2 code execution model over the API.",
            "note_zh": "L2 首选（API）：GPT Sol（High 思考强度）。",
        },
        {
            "providers": ["claude_sub"],
            "model": "claude-sonnet-5-5",
            "effort": "max",
            "note_en": "Secondary L2 specialist at Max effort.",
            "note_zh": "次选：Sonnet（Max 思考强度）。",
        },
        {
            "providers": ["agy_sub"],
            "model": "gemini-4-hydrogen",
            "effort": "xhigh",
            "note_en": "Third L2 specialist at XHigh effort, the highest Antigravity offers.",
            "note_zh": "第三顺位：Gemini Hydrogen（XHigh 思考强度，Antigravity 的最高档）。",
        },
        {
            "providers": ["gemini_http"],
            "model": "gemini-4-hydrogen",
            "effort": "high",
            "note_en": "Third L2 specialist over the API.",
            "note_zh": "第三顺位（API）：Gemini Hydrogen（High 思考强度）。",
        },
    ],
    "L3": [
        {
            "providers": ["opencode_cli", "dsh_opencode"],
            "model": "deepseek-v4.1-flash",
            "effort": "max",
            "note_en": "Best value high-concurrency worker at Max effort.",
            "note_zh": "L3 首选高性价比主力：DeepSeek Flash（Max 思考强度）。",
        },
        {
            "providers": ["dsh_deepseek"],
            "model": "deepseek-flash",
            "effort": "max",
            "note_en": "Best value worker on the DeepSeek API.",
            "note_zh": "L3 首选（DeepSeek 官方 API）：DeepSeek Flash（Max 思考强度）。",
        },
        {
            "providers": ["claude_sub"],
            "model": "claude-haiku-5-5",
            "effort": "max",
            "note_en": "Secondary value worker at Max effort.",
            "note_zh": "次选高性价比：Haiku（Max 思考强度）。",
        },
        {
            "providers": ["codex_sub"],
            "model": "gpt-6.1-terra",
            "effort": "max",
            "note_en": "Third value worker option at Max effort.",
            "note_zh": "第三顺位：GPT Terra（Max 思考强度）。",
        },
        {
            "providers": ["openai_http"],
            "model": "gpt-6.1-terra",
            "effort": "high",
            "note_en": "Third value worker option over the API.",
            "note_zh": "第三顺位（API）：GPT Terra（High 思考强度）。",
        },
        {
            "providers": ["codex_sub"],
            "model": "gpt-6-luna",
            "effort": "max",
            "note_en": "Fourth value worker option at Max effort.",
            "note_zh": "第四顺位：GPT Luna（Max 思考强度）。",
        },
    ],
}


def resolve_catalog_cache_path(cache_path: str | Path | None = None) -> Path:
    text = str(cache_path).strip() if cache_path is not None else ""
    if text:
        return Path(text).expanduser()
    from .studio_storage import expand

    return expand(DEFAULT_CATALOG_CACHE_PATH)


def _default_fetcher(url: str, timeout_sec: float) -> bytes:
    parts = urllib.parse.urlsplit(url.strip())
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError("Model catalog source_url must be an HTTP(S) URL.")
    request = urllib.request.Request(
        url,
        headers={"Accept": "application/json", "User-Agent": "VibeBaton/1.2"},
    )
    if urllib.request.urlopen is _STDLIB_URLOPEN:
        opener = urllib.request.build_opener(_SafeRedirectHandler()).open
    else:
        opener = urllib.request.urlopen
    try:
        with opener(request, timeout=timeout_sec) as response:
            final_url = getattr(response, "geturl", lambda: None)()
            if isinstance(final_url, str) and final_url:
                final_parts = urllib.parse.urlsplit(final_url)
                if final_parts.scheme not in ("http", "https") or not final_parts.hostname:
                    raise ValueError("Model catalog redirected to an unsupported URL scheme.")
            try:
                raw = response.read(_MAX_FEED_BYTES + 1)
            except TypeError:
                raw = response.read()
            if isinstance(raw, (bytes, bytearray)) and len(raw) > _MAX_FEED_BYTES:
                raise ValueError(f"Model catalog feed exceeded {_MAX_FEED_BYTES} bytes.")
            return raw
    except urllib.error.HTTPError as exc:
        exc.close()
        raise


# Only first-party rows describe what VibeBaton's providers can actually call.
_FIRST_PARTY_PROVIDERS: dict[str, tuple[str, list[str]]] = {
    "anthropic": ("claude", ["claude_sub"]),
    "openai": ("openai", ["codex_sub", "openai_http"]),
    "gemini": ("gemini", ["agy_sub", "gemini_sub", "gemini_http"]),
    # Only DeepSeek's own API; the OpenCode channel (dsh_opencode) is defined by the DSH patch file.
    "deepseek": ("deepseek", ["dsh_deepseek"]),
}
# Feed keys such as ``gemini/gemini-2.5-pro`` carry the Gemini API row; the bare key is often Vertex.
# ``deepseek/...`` rows (deepseek-r1, deepseek-coder, ...) are not the official API's IDs, so they are skipped.
_FIRST_PARTY_PREFIXES = ("gemini",)


def _first_party_rows(payload: Mapping[str, Any]) -> dict[str, Mapping[str, Any]]:
    rows: dict[str, Mapping[str, Any]] = {}
    for key, row in payload.items():
        if not isinstance(key, str) or not isinstance(row, Mapping):
            continue
        if str(row.get("litellm_provider") or "").lower() not in _FIRST_PARTY_PROVIDERS:
            continue
        prefix, slash, bare = key.partition("/")
        if not slash:
            rows.setdefault(key, row)
        elif prefix in _FIRST_PARTY_PREFIXES and bare and "/" not in bare:
            rows[bare] = row
    return rows


def _is_retired(row: Mapping[str, Any], today: date) -> bool:
    try:
        retired_on = date.fromisoformat(str(row.get("deprecation_date") or "").strip()[:10])
    except ValueError:
        return False
    return retired_on <= today


_VARIANT_PATTERN = re.compile(
    r"(?:^|-)(?:healthcare|law|cyber|robotics|computer-use|search|customtools|exp|vision-exp)(?:-|$)"
)
_SNAPSHOT_PATTERN = re.compile(r"^(?P<base>.+?)-(?:\d{8}|\d{4}-\d{2}-\d{2}|\d{2}-\d{4}|\d{4})$")
_FAMILY_ID_PATTERNS = {
    "claude": r"claude-",
    "openai": r"(?:gpt-|o\d)",
    "gemini": r"gemini-(?!gemma)",
    "deepseek": r"deepseek-",
}
_COST_ORDER = {"flagship": 0, "standard": 1, "eco": 2}


def _is_noise(model_id: str, known_ids: set[str]) -> bool:
    """Drop moving aliases, dated snapshots of an undated model, and vertical/experimental variants."""
    lower = model_id.lower()
    if lower.endswith("-latest") or _VARIANT_PATTERN.search(lower):
        return True
    snapshot = _SNAPSHOT_PATTERN.match(model_id)
    return snapshot is not None and snapshot.group("base") in known_ids


@functools.lru_cache(maxsize=1024)
def _line_and_version(model_id: str) -> tuple[tuple[str, str] | None, tuple[int, ...]]:
    lower = model_id.lower()
    family = next((key for key, pattern in _FAMILY_ID_PATTERNS.items() if re.match(pattern, lower)), None)
    snapshot = _SNAPSHOT_PATTERN.match(lower)
    tokens = (snapshot["base"] if snapshot else lower).split("-")
    line: list[str] = []
    parts: list[int] = []
    for index, token in enumerate(tokens):
        match = _VERSION_TOKEN.match(token) or re.match(r"^o(\d{1,2})$", token)
        if match:
            if token.startswith("o"):
                line.append("o")
            parts.extend(int(piece) for piece in match.group(1).split("."))
        elif parts:
            line.extend(tokens[index:])
            break
        else:
            line.append(token)
    return ((family, "-".join(line)) if family else None), tuple(parts)


def _model_version(model_id: str) -> tuple[int, ...]:
    return _line_and_version(model_id)[1]


def model_line(model_id: str) -> tuple[str, str] | None:
    """Family and product line with the snapshot and first contiguous version removed."""
    return _line_and_version(model_id)[0]


_FAMILY_LATEST_FLOOR: dict[str, tuple[int, ...]] = {}
for _bundled_entry in BUNDLED_MODELS:
    if _bundled_entry["status"] != "latest":
        continue
    _ver = _model_version(_bundled_entry["id"])
    if not _ver:
        continue
    _fam = _bundled_entry["family"]
    if _fam not in _FAMILY_LATEST_FLOOR or _ver < _FAMILY_LATEST_FLOOR[_fam]:
        _FAMILY_LATEST_FLOOR[_fam] = _ver


def _is_usable_entry(entry: ModelCatalogEntry) -> bool:
    if entry["status"] == "latest":
        return True
    if entry["status"] != "synced":
        return False
    version = _model_version(entry["id"])
    if not version:
        return False
    floor = _FAMILY_LATEST_FLOOR.get(entry["family"])
    return floor is None or version >= floor


def is_auto_adoptable(provider: str, entry: ModelCatalogEntry) -> bool:
    """Whether ``provider`` may automatically adopt ``entry`` as a default or fallback choice."""
    if provider not in entry["providers"]:
        return False
    if entry.get("status") == "synced":
        return provider in entry.get("provider_listed", [])
    return True


def _best_successor(
    provider: str, model_id: str, models: Sequence[ModelCatalogEntry], *, listed_only: bool,
) -> ModelCatalogEntry | None:
    line, best_version = _line_and_version(model_id)
    if line is None or not best_version:
        return None
    best = None
    for entry in models:
        if provider not in entry["providers"] or (listed_only and provider not in entry.get("provider_listed", [])):
            continue
        candidate_line, version = _line_and_version(entry["id"])
        if candidate_line == line and version > best_version and _is_usable_entry(entry):
            best, best_version = entry, version
    return best


def successor_of(
    provider: str, model_id: str, models: Sequence[ModelCatalogEntry],
) -> ModelCatalogEntry | None:
    """Newest upgrade for a configured model, including feed-only suggestions."""
    if provider == "claude_sub" and model_id in CLAUDE_MODEL_ALIASES:
        return None
    if find_catalog_model(provider, model_id, models) is None:
        return None
    return _best_successor(provider, model_id, models, listed_only=False)


def latest_in_line(provider: str, model_id: str, models: Sequence[ModelCatalogEntry]) -> str:
    """Resolve a shipped representative, even after it leaves the catalog."""
    best = _best_successor(provider, model_id, models, listed_only=True)
    return best["id"] if best else model_id


def _rank_catalog(entries: list[ModelCatalogEntry]) -> list[ModelCatalogEntry]:
    """Rank each family as one list: bundled models keep their curated order and every other model
    is slotted in by version, so a newer synced model ranks ahead of older bundled ones."""
    curated_order = {entry["id"]: index for index, entry in enumerate(BUNDLED_MODELS)}
    ranked: list[ModelCatalogEntry] = []
    for family in dict.fromkeys(entry["family"] for entry in entries):
        members = [entry for entry in entries if entry["family"] == family]
        curated = sorted((e for e in members if e["id"] in curated_order), key=lambda e: curated_order[e["id"]])
        others = sorted(
            (e for e in members if e["id"] not in curated_order),
            key=lambda e: (
                tuple(-part for part in (_model_version(e["id"]) + (0, 0, 0, 0))[:4]),
                _COST_ORDER[e["cost_tier"]],
                e["id"],
            ),
        )
        merged: list[ModelCatalogEntry] = []
        while curated or others:
            if others and (not curated or _model_version(others[0]["id"]) > _model_version(curated[0]["id"])):
                merged.append(others.pop(0))
            else:
                merged.append(curated.pop(0))
        ranked.extend({**entry, "rank": offset + 1} for offset, entry in enumerate(merged))
    return ranked


def _classify_remote_model(model_id: str, row: Mapping[str, Any]) -> ModelCatalogEntry | None:
    lower = model_id.lower()
    if any(skip in lower for skip in ("embed", "tts", "whisper", "dall-e", "realtime", "audio", "moderation", "image", "sora", "transcribe", "instruct")):
        return None
    # Mythos is only open to approved organisations, so a Claude subscription cannot call it.
    if lower.startswith("claude-mythos"):
        return None

    mode = str(row.get("mode") or "").lower()
    if mode and mode not in ("chat", "responses"):
        return None

    family_providers = _FIRST_PARTY_PROVIDERS.get(str(row.get("litellm_provider") or "").lower())
    if family_providers is None:
        return None
    family, providers = family_providers[0], list(family_providers[1])
    # Provider feeds also list fine-tunes and sibling products (gemma, lyria, ...); keep the family's own models.
    if not re.match(_FAMILY_ID_PATTERNS[family], lower):
        return None

    tokens = set(lower.split("-"))
    # luna / terra are the eco lines, as for the bundled gpt-6-luna and gpt-6.1-terra.
    cost_tier: ModelCostTier = "eco" if tokens & {"flash", "mini", "nano", "haiku", "hydrogen", "lite", "luna", "terra"} else (
        "flagship" if tokens & {"opus", "astra", "fable", "carbon", "pro"} else "standard"
    )
    return {
        "id": model_id,
        "label": _model_label(model_id),
        "family": family,
        "providers": providers,
        "status": "synced",
        "provider_listed": [],
        "cost_tier": cost_tier,
        "rank": 50,
        "efforts": list(DEFAULT_EFFORTS),
        "default_effort": "medium" if cost_tier == "flagship" else "high",
        "provider_efforts": {},
    }


# Subscription CLIs that report their own model list; for these, the CLI's list replaces the feed mapping.
CliModels = dict[str, dict[str, list[str]]]
_CLI_FEED_PROVIDER = {"gemini_sub": "gemini", "codex_sub": "openai"}
_GEMINI_MODEL_LINE = re.compile(r"^(gemini-[\w.\-]+) \(")
_ANSI_ESCAPE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
_AGY_MODEL_ID_RE = re.compile(r"^(?:gemini|claude|gpt)-[\w.\-]+$", re.IGNORECASE)
_AGY_EFFORT_SUFFIX_RE = re.compile(r"^(.+?)-(low|medium|high|xhigh|max|ultra)$", re.IGNORECASE)
_AGY_EFFORT_ORDER = {"low": 0, "medium": 1, "high": 2, "xhigh": 3, "max": 4, "ultra": 5}
CLI_PROBE_TIMEOUT_SEC = 30.0


def parse_gemini_model_list(text: str) -> list[str]:
    """Model IDs from ``gemini --list-models``; the ``auto`` router entry is not a model and is skipped."""
    # With FORCE_COLOR set (as some launchers do) the CLI wraps model IDs in ANSI bold codes.
    plain = _ANSI_ESCAPE.sub("", text)
    found = (match.group(1) for line in plain.splitlines() if (match := _GEMINI_MODEL_LINE.match(line)))
    return list(dict.fromkeys(found))


def _record_agy_slug(grouped: dict[str, list[str]], slug: str) -> None:
    normalized = slug.strip().lower()
    if not _AGY_MODEL_ID_RE.fullmatch(normalized):
        return
    suffix = _AGY_EFFORT_SUFFIX_RE.match(normalized)
    if suffix:
        base_id, effort = suffix.group(1), suffix.group(2)
        efforts = grouped.setdefault(base_id, [])
        if effort not in efforts:
            efforts.append(effort)
    else:
        grouped.setdefault(normalized, [])


def parse_agy_models(text: str) -> dict[str, list[str]]:
    """``{base_model_id: efforts}`` from ``agy models`` (tab-separated text, ANSI table, or JSON)."""
    clean = _ANSI_ESCAPE.sub("", text).strip()
    if not clean:
        return {}
    grouped: dict[str, list[str]] = {}
    if clean.startswith(("[", "{")):
        try:
            payload = json.loads(clean)
        except (ValueError, RecursionError):
            payload = None
        items = payload.get("models") if isinstance(payload, Mapping) else payload
        if isinstance(items, list):
            for item in items:
                raw_id = item if isinstance(item, str) else (
                    next(
                        (item.get(k) for k in ("id", "slug", "modelId", "name") if isinstance(item.get(k), str)),
                        None,
                    )
                    if isinstance(item, Mapping) else None
                )
                if raw_id:
                    _record_agy_slug(grouped, raw_id)
            if grouped:
                return {
                    model_id: sorted(efforts, key=lambda e: _AGY_EFFORT_ORDER.get(e, 99))
                    for model_id, efforts in grouped.items()
                }
    for line in clean.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        _record_agy_slug(grouped, stripped.split()[0])
    return {
        model_id: sorted(efforts, key=lambda e: _AGY_EFFORT_ORDER.get(e, 99))
        for model_id, efforts in grouped.items()
    }


def parse_agy_model_list(text: str) -> list[str]:
    """Base model IDs from ``agy models`` (stripping effort suffixes such as ``-medium``)."""
    return list(parse_agy_models(text))


def _infer_cli_feed_provider(provider: str, model_id: str) -> str:
    lower = model_id.lower()
    if provider == "agy_sub":
        if lower.startswith("gemini-"):
            return "gemini"
        if lower.startswith("claude-"):
            return "anthropic"
        if lower.startswith("gpt-") or re.match(r"^o\d", lower):
            return "openai"
    return _CLI_FEED_PROVIDER.get(provider, "")


def parse_codex_models_cache(payload: Any) -> dict[str, list[str]]:
    """``{slug: efforts}`` for models Codex lists in its own picker (``visibility: list``)."""
    models = payload.get("models") if isinstance(payload, Mapping) else None
    found: dict[str, list[str]] = {}
    for item in models if isinstance(models, list) else []:
        if not isinstance(item, Mapping) or item.get("visibility", "list") != "list":
            continue
        slug = item.get("slug")
        if not isinstance(slug, str) or not slug:
            continue
        levels = item.get("supported_reasoning_levels")
        found[slug] = [
            level["effort"] for level in (levels if isinstance(levels, list) else [])
            if isinstance(level, Mapping) and isinstance(level.get("effort"), str)
        ]
    return found


def parse_codex_speed_tiers(payload: Any) -> dict[str, list[str]]:
    """``{slug: speed tiers}`` (``additional_speed_tiers``) for models Codex lists in its own picker."""
    models = payload.get("models") if isinstance(payload, Mapping) else None
    found: dict[str, list[str]] = {}
    for item in models if isinstance(models, list) else []:
        if not isinstance(item, Mapping) or item.get("visibility", "list") != "list":
            continue
        slug, tiers = item.get("slug"), item.get("additional_speed_tiers")
        if isinstance(slug, str) and slug:
            found[slug] = [t for t in (tiers if isinstance(tiers, list) else [])
                           if isinstance(t, str) and _SPEED_TOKEN.fullmatch(t)]
    return found


_SPEED_TOKEN = re.compile(r"[a-z][a-z0-9_-]*")


def probe_cli_speed_tiers(*, codex_cache_path: Path | None = None) -> CliModels:
    """``{provider: {model: speed tiers}}`` the subscription CLIs advertise; only Codex declares any today."""
    try:
        path = codex_cache_path or _default_codex_cache_path()
        speeds = parse_codex_speed_tiers(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError, RecursionError):
        return {}
    return {"codex_sub": speeds} if speeds else {}


def _default_codex_cache_path() -> Path:
    return Path(os.environ.get("CODEX_HOME") or "~/.codex").expanduser() / "models_cache.json"


def _default_which(which: Callable[[str], str | None]) -> Callable[[str], str | None]:
    if which is shutil.which and os.name == "nt":
        from .cli_runner import _which_without_curdir
        return _which_without_curdir
    return which


def _resolve_agy_for_probe(which: Callable[[str], str | None]) -> str | None:
    found = _default_which(which)("agy")
    if found or which is not shutil.which:
        return found
    from .cli_runner import resolve_cli_binary
    return resolve_cli_binary("agy")


def probe_cli_models(
    *,
    run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
    which: Callable[[str], str | None] = shutil.which,
    codex_cache_path: Path | None = None,
    timeout_sec: float = CLI_PROBE_TIMEOUT_SEC,
) -> CliModels:
    """Ask each subscription CLI what it offers; a missing, slow, or unreadable CLI is simply left out."""
    found: CliModels = {}
    which_fn = _default_which(which)
    agy = _resolve_agy_for_probe(which)
    if agy:
        try:
            proc = run(
                [agy, "models"], capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=timeout_sec, **_NO_WINDOW,
            )
            agy_models = parse_agy_models(proc.stdout or "") if proc.returncode == 0 else {}
            if agy_models:
                found["agy_sub"] = agy_models
        except (OSError, subprocess.SubprocessError, ValueError):
            pass
    gemini = which_fn("gemini")
    if gemini:
        try:
            proc = run(
                [gemini, "--list-models"], capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=timeout_sec, **_NO_WINDOW,
            )
            gemini_models = parse_gemini_model_list(proc.stdout or "") if proc.returncode == 0 else []
            if gemini_models:
                found["gemini_sub"] = {model_id: [] for model_id in gemini_models}
        except (OSError, subprocess.SubprocessError, ValueError):
            pass
    try:
        path = codex_cache_path or _default_codex_cache_path()
        codex_models = parse_codex_models_cache(json.loads(path.read_text(encoding="utf-8")))
        if codex_models:
            found["codex_sub"] = codex_models
    except (OSError, ValueError, RecursionError):
        pass
    return found


DEFAULT_VENDOR_PROBE_TIMEOUT_SEC = 10.0
_VENDOR_API_SOURCES: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("openai", "https://api.openai.com/v1/models", ("OPENAI_API_KEY",)),
    ("anthropic", "https://api.anthropic.com/v1/models", ("ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN")),
    ("gemini", "https://generativelanguage.googleapis.com/v1beta/models", ("GEMINI_API_KEY",)),
    ("deepseek", "https://api.deepseek.com/models", ("DEEPSEEK_API_KEY",)),
)


def _vendor_raw_model_ids(vendor: str, payload: Any) -> list[str]:
    if not isinstance(payload, Mapping):
        return []
    if vendor == "gemini":
        items = payload.get("models")
        if not isinstance(items, list):
            return []
        ids: list[str] = []
        for item in items:
            if not isinstance(item, Mapping):
                continue
            methods = item.get("supportedGenerationMethods")
            if isinstance(methods, list) and "generateContent" not in methods:
                continue
            name = item.get("name")
            if not isinstance(name, str) or not name.strip():
                continue
            model_id = name.strip().removeprefix("models/")
            if model_id:
                ids.append(model_id)
        return list(dict.fromkeys(ids))
    items = payload.get("data")
    if not isinstance(items, list):
        return []
    ids = [
        item["id"].strip()
        for item in items
        if isinstance(item, Mapping) and isinstance(item.get("id"), str) and item["id"].strip()
    ]
    return list(dict.fromkeys(ids))


def parse_vendor_models_payload(vendor: str, payload: Any) -> list[ModelCatalogEntry]:
    """Classify first-party models from a vendor ``/models`` JSON payload."""
    raw_ids = _vendor_raw_model_ids(vendor, payload)
    known = set(raw_ids)
    bundled_ids = {entry["id"] for entry in BUNDLED_MODELS}
    discovered: list[ModelCatalogEntry] = []
    for model_id in raw_ids:
        if model_id in bundled_ids or _is_noise(model_id, known):
            continue
        entry = _classify_remote_model(model_id, {"litellm_provider": vendor, "mode": "chat"})
        if entry is not None:
            discovered.append(entry)
    return discovered


def _vendor_probe_env(
    env: Mapping[str, str] | None,
    credentials_path: Path | None,
) -> dict[str, str]:
    if env is not None:
        return dict(env)
    merged: dict[str, str] = {}
    try:
        from .credentials import _read_local_credentials, default_credentials_path

        path = credentials_path or default_credentials_path()
        creds = _read_local_credentials(path)
        for key, value in creds.items():
            if value.strip():
                merged[key] = value.strip()
    except Exception:
        pass
    for key, value in os.environ.items():
        if value.strip():
            merged[key] = value.strip()
    return merged


def _build_vendor_models_request(vendor: str, url: str, token: str) -> urllib.request.Request:
    headers: dict[str, str] = {"Accept": "application/json", "User-Agent": "VibeBaton/1.0"}
    if vendor == "anthropic":
        from .anthropic_messages import apply_anthropic_headers

        headers = apply_anthropic_headers(headers, api_key=token, url=url)
    elif vendor == "gemini":
        headers["x-goog-api-key"] = token
    else:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(url, method="GET")
    for name, value in headers.items():
        request.add_unredirected_header(name, value)
    return request


def _fetch_json_request(
    request: urllib.request.Request,
    timeout_sec: float,
    opener: Callable[..., Any] | None,
) -> Any:
    try:
        if opener is not None:
            with opener(request, timeout=timeout_sec) as response:
                raw = response.read(_MAX_FEED_BYTES + 1)
        else:
            custom = urllib.request.build_opener(_SafeRedirectHandler()) if _STDLIB_URLOPEN is urllib.request.urlopen else None
            open_fn = custom.open if custom is not None else urllib.request.urlopen
            with open_fn(request, timeout=timeout_sec) as response:
                raw = response.read(_MAX_FEED_BYTES + 1)
    except urllib.error.HTTPError as exc:
        exc.close()
        raise
    if isinstance(raw, (bytes, bytearray)):
        if len(raw) > _MAX_FEED_BYTES:
            raise ValueError(f"Vendor models response exceeded {_MAX_FEED_BYTES} bytes.")
        text = raw.decode("utf-8", errors="replace")
    else:
        text = str(raw)
    return json.loads(text)


def probe_vendor_api_models(
    *,
    env: Mapping[str, str] | None = None,
    credentials_path: Path | None = None,
    timeout_sec: float = DEFAULT_VENDOR_PROBE_TIMEOUT_SEC,
    opener: Callable[..., Any] | None = None,
) -> list[ModelCatalogEntry]:
    """Query configured first-party ``/models`` endpoints; failures on one vendor leave others intact."""
    resolved_env = _vendor_probe_env(env, credentials_path)
    discovered: list[ModelCatalogEntry] = []
    seen_ids: set[str] = set()
    for vendor, url, env_keys in _VENDOR_API_SOURCES:
        token = next((resolved_env.get(k, "").strip() for k in env_keys if resolved_env.get(k, "").strip()), "")
        if not token:
            continue
        try:
            req = _build_vendor_models_request(vendor, url, token)
            payload = _fetch_json_request(req, timeout_sec, opener)
            for entry in parse_vendor_models_payload(vendor, payload):
                if entry["id"] not in seen_ids:
                    seen_ids.add(entry["id"])
                    discovered.append(entry)
        except (OSError, ValueError, RecursionError, http.client.HTTPException):
            continue
    return discovered


def _apply_cli_models(models: list[ModelCatalogEntry], cli_models: CliModels) -> list[ModelCatalogEntry]:
    """Make each CLI-reported provider list exactly the CLI's models; other providers are untouched."""
    by_id = {entry["id"]: entry for entry in models}
    bundled = {entry["id"]: entry for entry in BUNDLED_MODELS}
    for provider, listed in cli_models.items():
        for entry in models:
            if provider in entry["providers"] and entry["id"] not in listed:
                entry["providers"] = [p for p in entry["providers"] if p != provider]
        for model_id, efforts in listed.items():
            entry = by_id.get(model_id)
            if entry is None:
                base = bundled.get(model_id) or _classify_remote_model(
                    model_id, {"litellm_provider": _infer_cli_feed_provider(provider, model_id)},
                )
                if base is None:
                    continue
                entry = {
                    **base,
                    "providers": [],
                    "efforts": list(base["efforts"]),
                    "provider_efforts": {k: list(v) for k, v in base["provider_efforts"].items()},
                }
                models.append(entry)
                by_id[model_id] = entry
            if provider not in entry["providers"]:
                entry["providers"] = [*entry["providers"], provider]
    return [entry for entry in models if entry["providers"]]


class _CatalogCache(TypedDict):
    fetched_at: float | None
    local_refreshed_at: NotRequired[float | None]
    models: list[ModelCatalogEntry]
    retired_ids: list[str]
    cli_models: CliModels
    last_error: str | None
    # {provider: efforts} a tool declares for all its models (Claude Code's ``--effort`` help line).
    cli_declared: NotRequired[dict[str, list[str]]]
    # {model_id: efforts} derived from the feed's reasoning flags (HTTP channels).
    feed_efforts: NotRequired[dict[str, list[str]]]
    # {provider: {model_id: speed tiers}} the subscription CLIs advertise (Codex's ``additional_speed_tiers``).
    cli_speeds: NotRequired[CliModels]
    # Models discovered from configured first-party vendor ``/models`` endpoints.
    vendor_models: NotRequired[list[ModelCatalogEntry]]


def _read_cli_models(raw: Any) -> CliModels:
    result: CliModels = {}
    for provider, listed in (raw.items() if isinstance(raw, dict) else []):
        if isinstance(provider, str) and isinstance(listed, dict):
            result[provider] = {
                str(model_id): [str(e) for e in efforts if isinstance(e, str)]
                for model_id, efforts in listed.items() if isinstance(efforts, list)
            }
    return result


# Keys a current sync writes; a cache missing any of them predates that data and is refreshed right away.
_CACHE_REQUIRED_KEYS = ("cli_models", "cli_declared", "feed_efforts", "cli_speeds")


def _coerce_catalog_rank(raw: Any, default: int = 50) -> int:
    if isinstance(raw, bool) or raw is None:
        return default
    if isinstance(raw, int):
        return raw
    if isinstance(raw, float):
        return int(raw) if math.isfinite(raw) and raw.is_integer() else default
    if isinstance(raw, str):
        try:
            return int(raw.strip())
        except ValueError:
            return default
    return default


def _read_catalog_entries(raw: Any) -> list[ModelCatalogEntry]:
    entries: list[ModelCatalogEntry] = []
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        model_id = item.get("id")
        if not isinstance(model_id, str) or not model_id.strip():
            continue
        raw_label = item.get("label")
        raw_family = item.get("family")
        raw_providers = item.get("providers")
        providers = (
            [p for p in raw_providers if isinstance(p, str) and p]
            if isinstance(raw_providers, (list, tuple))
            else []
        )
        raw_cost_tier = item.get("cost_tier")
        cost_tier: ModelCostTier = (
            raw_cost_tier
            if isinstance(raw_cost_tier, str) and raw_cost_tier in ("flagship", "standard", "eco")
            else "standard"
        )
        raw_default_effort = item.get("default_effort")
        entries.append({
            "id": model_id,
            "label": raw_label if isinstance(raw_label, str) and raw_label else model_id,
            "family": raw_family if isinstance(raw_family, str) and raw_family else "other",
            "providers": providers,
            "status": "synced",
            "provider_listed": [],
            "cost_tier": cost_tier,
            "rank": _coerce_catalog_rank(item.get("rank", 50)),
            "efforts": list(DEFAULT_EFFORTS),
            "default_effort": raw_default_effort if isinstance(raw_default_effort, str) and raw_default_effort else "high",
            "provider_efforts": {},
        })
    return entries


def _read_catalog_cache(path: Path) -> _CatalogCache:
    empty: _CatalogCache = {"fetched_at": None, "models": [], "retired_ids": [], "cli_models": {}, "last_error": None,
                            "cli_declared": {}, "feed_efforts": {}, "cli_speeds": {}, "vendor_models": []}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, OSError, ValueError, RecursionError):
        return empty
    if not isinstance(payload, dict):
        return empty
    try:
        fetched_at = payload.get("fetched_at")
        fetched = (
            float(fetched_at)
            if type(fetched_at) in (int, float) and math.isfinite(fetched_at)
            else None
        )
        local = payload.get("local_refreshed_at")
        raw_retired = payload.get("retired_ids")
        if not isinstance(raw_retired, list) or any(key not in payload for key in _CACHE_REQUIRED_KEYS):
            # Written by an older sync (unfiltered, without CLI lists, or without effort sources): keep its
            # models readable but treat it as due, so the next start-up or background sync re-fetches at once.
            fetched = None
        if not isinstance(raw_retired, list):
            raw_retired = []
        retired = [item for item in raw_retired if isinstance(item, str)]
        last_error = payload.get("last_error")
        return {
            "fetched_at": fetched,
            "local_refreshed_at": float(local) if type(local) in (int, float) and math.isfinite(local) else None,
            "models": _read_catalog_entries(payload.get("models")),
            "retired_ids": retired,
            "cli_models": _read_cli_models(payload.get("cli_models")),
            "last_error": last_error if isinstance(last_error, str) else None,
            "cli_declared": _read_effort_map(payload.get("cli_declared")),
            "feed_efforts": _read_effort_map(payload.get("feed_efforts")),
            "cli_speeds": _read_cli_models(payload.get("cli_speeds")),
            "vendor_models": _read_catalog_entries(payload.get("vendor_models")),
        }
    except Exception:
        return empty


def _read_effort_map(raw: Any) -> dict[str, list[str]]:
    return {
        str(key): [str(e) for e in value if isinstance(e, str)]
        for key, value in (raw.items() if isinstance(raw, dict) else []) if isinstance(value, list)
    }


def _write_catalog_cache(path: Path, cache: _CatalogCache) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with open(fd, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(cache, indent=2) + "\n")
        atomic_replace(tmp_name, path)
    except BaseException:
        suppress_unlink(tmp_name)
        raise


def _merge_catalog(synced: list[ModelCatalogEntry], retired_ids: Sequence[str] = ()) -> list[ModelCatalogEntry]:
    retired = set(retired_ids)
    merged: list[ModelCatalogEntry] = [
        {
            **entry,
            "providers": list(entry["providers"]),
            "efforts": list(entry["efforts"]),
            "provider_efforts": {k: list(v) for k, v in entry["provider_efforts"].items()},
        }
        for entry in BUNDLED_MODELS
        if entry["id"] not in retired
    ]
    seen = {entry["id"] for entry in BUNDLED_MODELS}
    for item in sorted(synced, key=lambda entry: (entry["family"], entry["id"])):
        if item["id"] in seen or item["id"] in retired:
            continue
        seen.add(item["id"])
        merged.append(item)
    return merged


_UNSET_CODEX_PATH: Any = object()
_UNSET_DECLARED_PROBE: Any = object()


def _collect_local_and_vendor_probes(
    previous: _CatalogCache,
    *,
    cli_probe: Callable[[], CliModels] | None = None,
    declared_probe: Callable[[], dict[str, list[str]]] | None = None,
    speed_probe: Callable[[], CliModels] | None = None,
    vendor_probe: Callable[[], list[ModelCatalogEntry]] | None = None,
) -> tuple[CliModels, dict[str, list[str]], CliModels, list[ModelCatalogEntry]]:
    cli_models = previous["cli_models"]
    cli_declared = previous.get("cli_declared", {})
    cli_speeds = previous.get("cli_speeds", {})
    vendor_models = list(previous.get("vendor_models", []))
    if speed_probe is not None:
        try:
            cli_speeds = speed_probe()
        except Exception:
            pass
    if cli_probe is not None:
        try:
            cli_models = cli_probe()
        except Exception:
            pass
    if declared_probe is not None:
        try:
            cli_declared = declared_probe()
        except Exception:
            pass
    if vendor_probe is not None:
        try:
            vendor_models = list(vendor_probe())
        except Exception:
            pass
    return cli_models, cli_declared, cli_speeds, vendor_models


def is_catalog_refreshing() -> bool:
    return _REFRESH_LOCK.locked()


def _refresh_due(timestamp: float | None, now: float, interval: float) -> bool:
    return (timestamp is None or timestamp > now + FUTURE_TIMESTAMP_TOLERANCE_SEC
            or max(0.0, now - timestamp) >= interval)


def refresh_local_catalog(
    *,
    cache_path: str | Path | None = None,
    now_fn: Callable[[], float] = time.time,
    cli_probe: Callable[[], CliModels] | None = probe_cli_models,
    declared_probe: Any = _UNSET_DECLARED_PROBE,
    speed_probe: Callable[[], CliModels] | None = probe_cli_speed_tiers,
    vendor_probe: Callable[[], list[ModelCatalogEntry]] | None = None,
    codex_cache_path: Any = _UNSET_CODEX_PATH,
) -> dict[str, Any]:
    """Attach a best-effort local refresh to a tool scan, skipping it if another refresh owns the lock."""
    resolved_cache = resolve_catalog_cache_path(cache_path)
    if _REFRESH_LOCK.acquire(blocking=False):
        try:
            _refresh_local_catalog(
                resolved_cache, now_fn, cli_probe=cli_probe, declared_probe=declared_probe,
                speed_probe=speed_probe, vendor_probe=vendor_probe,
            )
        finally:
            _REFRESH_LOCK.release()
    return get_model_catalog(cache_path=resolved_cache, now_fn=now_fn, codex_cache_path=codex_cache_path)


def _refresh_local_catalog(
    resolved_cache: Path,
    now_fn: Callable[[], float],
    *,
    cli_probe: Callable[[], CliModels] | None,
    declared_probe: Any,
    speed_probe: Callable[[], CliModels] | None,
    vendor_probe: Callable[[], list[ModelCatalogEntry]] | None,
) -> None:
    """The caller owns _REFRESH_LOCK. Only the final read-modify-write needs _CACHE_LOCK."""
    previous = _read_catalog_cache(resolved_cache)
    effective_declared = probe_cli_declared_efforts if declared_probe is _UNSET_DECLARED_PROBE else declared_probe
    cli_models, cli_declared, cli_speeds, vendor_models = _collect_local_and_vendor_probes(
        previous, cli_probe=cli_probe, declared_probe=effective_declared, speed_probe=speed_probe, vendor_probe=vendor_probe,
    )
    completed = now_fn()
    try:
        with _CACHE_LOCK:
            updated = _read_catalog_cache(resolved_cache)
            updated.update(cli_models=cli_models, cli_declared=cli_declared, cli_speeds=cli_speeds,
                           vendor_models=vendor_models, local_refreshed_at=completed)
            _write_catalog_cache(resolved_cache, updated)
    except OSError:
        pass


def sync_model_catalog(
    *,
    force: bool = False,
    cache_path: str | Path | None = None,
    source_url: str = DEFAULT_CATALOG_SOURCE_URL,
    timeout_sec: float = DEFAULT_SYNC_TIMEOUT_SEC,
    fetcher: Callable[[str, float], bytes | str | Mapping[str, Any]] | None = None,
    now_fn: Callable[[], float] = time.time,
    cli_probe: Callable[[], CliModels] | None = None,
    declared_probe: Callable[[], dict[str, list[str]]] | None = None,
    speed_probe: Callable[[], CliModels] | None = None,
    vendor_probe: Callable[[], list[ModelCatalogEntry]] | None = None,
    codex_cache_path: Any = _UNSET_CODEX_PATH,
) -> dict[str, Any]:
    """Fetch the public model feed once per 24h; models the feed has retired are hidden, failures are kept in the cache.

    ``cli_probe`` (``probe_cli_models`` in the Studio server) refreshes the subscription CLIs' own model lists
    and ``vendor_probe`` queries configured first-party ``/models`` endpoints.
    """
    with _REFRESH_LOCK:
        result = _sync_model_catalog(
            force=force, cache_path=cache_path, source_url=source_url, timeout_sec=timeout_sec,
            fetcher=fetcher, now_fn=now_fn, cli_probe=cli_probe, declared_probe=declared_probe,
            speed_probe=speed_probe, vendor_probe=vendor_probe, codex_cache_path=codex_cache_path,
        )
    result["synced"] = result["fetched"]
    result["catalog"]["cache"]["refreshing"] = is_catalog_refreshing()
    return result


def _sync_model_catalog(
    *,
    force: bool,
    cache_path: str | Path | None,
    source_url: str,
    timeout_sec: float,
    fetcher: CatalogFetcher | None,
    now_fn: Callable[[], float],
    cli_probe: Callable[[], CliModels] | None,
    declared_probe: Callable[[], dict[str, list[str]]] | None,
    speed_probe: Callable[[], CliModels] | None,
    vendor_probe: Callable[[], list[ModelCatalogEntry]] | None,
    codex_cache_path: Any,
) -> dict[str, Any]:
    """Run under the foreground or background caller's refresh lock."""
    resolved_cache = resolve_catalog_cache_path(cache_path)
    now = now_fn()
    previous_cache = _read_catalog_cache(resolved_cache)
    stale = _refresh_due(previous_cache["fetched_at"], now, DAILY_SYNC_INTERVAL_SEC)
    has_probes = any(probe is not None for probe in (cli_probe, declared_probe, speed_probe, vendor_probe))

    if os.environ.get("VIBEBATON_DISABLE_MODEL_SYNC") == "1" and not force:
        return {
            "ok": True,
            "fetched": False,
            "skipped_fresh": True,
            "added_count": 0,
            "error": None,
            "catalog": get_model_catalog(cache_path=resolved_cache, now_fn=now_fn, codex_cache_path=codex_cache_path),
        }

    before_ids = {
        m["id"]
        for m in get_model_catalog(cache_path=resolved_cache, now_fn=now_fn, codex_cache_path=codex_cache_path)["models"]
    }

    if not force and not stale:
        if has_probes:
            _refresh_local_catalog(
                resolved_cache, now_fn, cli_probe=cli_probe, declared_probe=declared_probe,
                speed_probe=speed_probe, vendor_probe=vendor_probe,
            )
        catalog = get_model_catalog(cache_path=resolved_cache, now_fn=now_fn, codex_cache_path=codex_cache_path)
        after_ids = {m["id"] for m in catalog["models"]}
        return {
            "ok": True,
            "fetched": False,
            "skipped_fresh": True,
            "added_count": len(after_ids - before_ids),
            "error": None,
            "catalog": catalog,
        }

    fn = fetcher or _default_fetcher
    cli_models, cli_declared, cli_speeds, vendor_models = _collect_local_and_vendor_probes(
        previous_cache, cli_probe=cli_probe, declared_probe=declared_probe, speed_probe=speed_probe, vendor_probe=vendor_probe,
    )
    local_refreshed_at = now_fn() if has_probes else previous_cache.get("local_refreshed_at")
    try:
        raw = fn(source_url, timeout_sec)
        payload = json.loads(raw.decode("utf-8") if isinstance(raw, bytes) else raw) if not isinstance(raw, Mapping) else raw
        if not isinstance(payload, Mapping):
            raise ValueError("Model catalog payload must be a JSON object")
        today = datetime.fromtimestamp(now, timezone.utc).date()
        rows = _first_party_rows(payload)
        retired = {model_id for model_id, row in rows.items() if _is_retired(row, today)}
        # A bundled model whose family the feed covers but which the feed no longer lists at all is gone too.
        feed_families = {_FIRST_PARTY_PROVIDERS[str(row.get("litellm_provider")).lower()][0] for row in rows.values()}
        retired.update(
            entry["id"] for entry in BUNDLED_MODELS
            if entry["family"] in feed_families and entry["id"] not in rows
            and entry["id"] not in _FEED_ABSENCE_EXEMPT_IDS
        )
        retired_ids = sorted(retired)
        bundled_ids = {entry["id"] for entry in BUNDLED_MODELS}
        discovered: list[ModelCatalogEntry] = []
        for model_id, row in rows.items():
            if model_id in bundled_ids or _is_retired(row, today):
                continue
            classified = _classify_remote_model(model_id, row)
            if classified is not None and not _is_noise(model_id, set(rows)):
                discovered.append(classified)
        if not discovered:
            raise ValueError("Model feed contained no usable models; keeping the previous catalog")
        feed_efforts = {
            model_id: efforts for model_id, row in rows.items()
            if (efforts := feed_reasoning_efforts(row)) is not None
        }
        with _CACHE_LOCK:
            _write_catalog_cache(
                resolved_cache,
                {"fetched_at": now, "models": discovered, "retired_ids": retired_ids,
                 "local_refreshed_at": local_refreshed_at,
                 "cli_models": cli_models, "last_error": None,
                 "cli_declared": cli_declared, "feed_efforts": feed_efforts,
                 "cli_speeds": cli_speeds, "vendor_models": vendor_models},
            )
        catalog = get_model_catalog(cache_path=resolved_cache, now_fn=now_fn, codex_cache_path=codex_cache_path)
        after_ids = {m["id"] for m in catalog["models"]}
        return {
            "ok": True,
            "fetched": True,
            "skipped_fresh": False,
            "added_count": len(after_ids - before_ids),
            "error": None,
            "catalog": catalog,
        }
    except Exception as exc:
        # Keep the previous catalog and fetched_at (so the hourly check retries), but surface the failure.
        try:
            with _CACHE_LOCK:
                previous = _read_catalog_cache(resolved_cache)
                _write_catalog_cache(
                    resolved_cache,
                    {**previous, "cli_models": cli_models, "cli_declared": cli_declared,
                     "local_refreshed_at": local_refreshed_at,
                     "cli_speeds": cli_speeds, "vendor_models": vendor_models,
                     "last_error": str(exc) or type(exc).__name__},
                )
        except OSError:
            pass
        return {
            "ok": False,
            "fetched": False,
            "skipped_fresh": False,
            "added_count": 0,
            "error": str(exc),
            "catalog": get_model_catalog(cache_path=resolved_cache, now_fn=now_fn, codex_cache_path=codex_cache_path),
        }


def _effective_codex_cache_path(resolved_cache: Path, codex_cache_path: Any) -> Path | None:
    if codex_cache_path is not _UNSET_CODEX_PATH:
        return Path(codex_cache_path).resolve() if codex_cache_path is not None else None
    if os.environ.get("VIBEBATON_DISABLE_MODEL_SYNC") == "1":
        return None
    if resolved_cache != resolve_catalog_cache_path(None).resolve():
        return None
    return _default_codex_cache_path().resolve()


def _infer_dsh_model_family(model_id: str, dsh_provider_id: str) -> str:
    lower = model_id.lower()
    if "deepseek" in lower:
        return "deepseek"
    if "claude" in lower:
        return "claude"
    if "gemini" in lower:
        return "gemini"
    if "qwen" in lower:
        return "qwen"
    if "glm" in lower:
        return "glm"
    if "grok" in lower:
        return "grok"
    if "gpt" in lower or re.match(r"^o\d", lower):
        return "openai"
    return dsh_provider_id or "dsh"


def _infer_dsh_cost_tier(model_id: str) -> ModelCostTier:
    lower = model_id.lower()
    if any(token in lower for token in ("flash", "mini", "nano", "haiku", "lite")):
        return "eco"
    if any(token in lower for token in ("pro", "max", "opus", "fable", "ultra")):
        return "flagship"
    return "standard"


def _merge_dsh_local_models(
    models: list[ModelCatalogEntry],
    discovered: Sequence[Any],
) -> tuple[list[ModelCatalogEntry], dict[str, dict[str, list[str]]]]:
    if not discovered:
        return models, {}
    by_id = {entry["id"]: entry for entry in models}
    dsh_provider_efforts: dict[str, dict[str, list[str]]] = {}
    for prov in discovered:
        pid = prov.vibe_provider_id
        prov_efforts = dsh_provider_efforts.setdefault(pid, {})
        for model in prov.models:
            prov_efforts[model.id] = list(model.efforts)
            existing = by_id.get(model.id)
            model_cw = getattr(model, "context_window", None)
            if existing is not None:
                if pid not in existing["providers"]:
                    existing["providers"] = [*existing["providers"], pid]
                if type(model_cw) is int and model_cw > 0:
                    existing.setdefault("provider_context_windows", {})[pid] = model_cw
                continue
            efforts = list(model.efforts)
            default_effort = "high" if "high" in efforts else (efforts[-1] if efforts else "")
            entry: ModelCatalogEntry = {
                "id": model.id,
                "label": model.name or _model_label(model.id),
                "family": _infer_dsh_model_family(model.id, prov.dsh_provider_id),
                "providers": [pid],
                "status": "synced",
                "cost_tier": _infer_dsh_cost_tier(model.id),
                "rank": 99,
                "efforts": efforts,
                "default_effort": default_effort,
                "provider_efforts": {pid: list(efforts)},
            }
            if type(model_cw) is int and model_cw > 0:
                entry["provider_context_windows"] = {pid: model_cw}
            models.append(entry)
            by_id[model.id] = entry
    return models, dsh_provider_efforts


@functools.lru_cache(maxsize=8)
def _catalog_snapshot(
    path: Path,
    _revision: tuple[int, int] | None,
    codex_path: Path | None = None,
    _codex_revision: tuple[int, int] | None = None,
    _dsh_home: str = "",
    _dsh_revision: tuple[tuple[str, int, int], ...] = (),
) -> tuple[dict[str, Any], float | None, str | None]:
    """Combine the bundled catalog and the current on-disk revision once."""
    from . import dsh_profiles

    cached = _read_catalog_cache(path)
    cli_models = cached["cli_models"]
    cli_speeds = cached.get("cli_speeds", {})
    if codex_path is not None and _codex_revision is not None:
        try:
            codex_payload = json.loads(codex_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, RecursionError):
            codex_payload = None
        if codex_payload is not None:
            live_codex = parse_codex_models_cache(codex_payload)
            if live_codex:
                cli_models = {**cli_models, "codex_sub": live_codex}
            live_speeds = parse_codex_speed_tiers(codex_payload)
            if live_speeds:
                cli_speeds = {**cli_speeds, "codex_sub": live_speeds}
    synced_entries = [*cached["models"], *cached.get("vendor_models", [])]
    discovered_dsh = dsh_profiles.discover_dsh_providers()
    merged_models, dsh_provider_efforts = _merge_dsh_local_models(
        _apply_cli_models(_merge_catalog(synced_entries, cached["retired_ids"]), cli_models),
        discovered_dsh,
    )
    models = resolve_catalog_efforts(
        _rank_catalog(merged_models),
        cli_models=cli_models,
        cli_declared=cached.get("cli_declared", {}),
        feed_efforts=cached.get("feed_efforts", {}),
        cli_speeds=cli_speeds,
        dsh_provider_efforts=dsh_provider_efforts,
    )
    vendor_providers = {"openai": "openai_http", "gemini": "gemini_http", "deepseek": "dsh_deepseek"}
    vendor_listed = {
        (entry["id"], vendor_providers[entry["family"]])
        for entry in cached.get("vendor_models", []) if entry["family"] in vendor_providers
    }
    for entry in models:
        entry["provider_listed"] = [
            provider for provider in entry["providers"]
            if entry["status"] == "latest"
            or (provider in ("codex_sub", "agy_sub", "gemini_sub") and entry["id"] in cli_models.get(provider, {}))
            or (entry["id"], provider) in vendor_listed
        ]
    snapshot = {
        "cache": {"local_refreshed_at": cached.get("local_refreshed_at")},
        "models": models,
        "tier_recommendations": aligned_tier_recommendations(models),
        "role_tiers": dict(ROLE_TIERS),
        "efforts": list(EFFORT_LEVELS),
    }
    return snapshot, cached["fetched_at"], cached["last_error"]


def _stat_revision(path: Path) -> tuple[int, int, int] | None:
    try:
        st = path.stat()
    except OSError:
        return None
    return (st.st_mtime_ns, st.st_size, st.st_ino)


def _opencode_hooks_unpatched(opencode_api: Any, studio_settings: Any) -> bool:
    return (
        studio_settings.load_opencode_use_go is _DEFAULT_LOAD_OPENCODE_USE_GO
        and studio_settings.settings_path is _DEFAULT_STUDIO_SETTINGS_PATH
        and opencode_api.load_cached_models is opencode_api._DEFAULT_LOAD_CACHED_MODELS
        and opencode_api.load_cached_models_pair is opencode_api._DEFAULT_LOAD_CACHED_MODELS_PAIR
        and opencode_api.cache_path is opencode_api._DEFAULT_CACHE_PATH
    )


def _clone_catalog_models(models: Sequence[ModelCatalogEntry]) -> list[ModelCatalogEntry]:
    cloned: list[ModelCatalogEntry] = []
    for entry in models:
        copied: dict[str, Any] = {
            **entry,
            "providers": list(entry["providers"]),
            "provider_listed": list(entry.get("provider_listed", [])),
            "efforts": list(entry["efforts"]),
            "provider_efforts": {k: list(v) for k, v in entry.get("provider_efforts", {}).items()},
            "effort_sources": dict(entry.get("effort_sources", {})),
        }
        if "provider_defaults" in entry:
            copied["provider_defaults"] = dict(entry["provider_defaults"])
        if "provider_speeds" in entry:
            copied["provider_speeds"] = {k: list(v) for k, v in entry["provider_speeds"].items()}
        if "provider_context_windows" in entry:
            copied["provider_context_windows"] = dict(entry["provider_context_windows"])
        cloned.append(copied)  # type: ignore[arg-type]
    return cloned


def get_model_catalog(
    *,
    cache_path: str | Path | None = None,
    now_fn: Callable[[], float] = time.time,
    codex_cache_path: Any = _UNSET_CODEX_PATH,
) -> dict[str, Any]:
    """Return the ranked catalog with freshness metadata for the current request."""
    requested_path = resolve_catalog_cache_path(cache_path)
    resolved_cache = requested_path.resolve()
    resolved_codex = _effective_codex_cache_path(resolved_cache, codex_cache_path)
    # Local cache, Codex cache, and local DSH profiles can all update between syncs.
    from . import dsh_profiles, opencode_api, studio_settings

    dsh_home = dsh_profiles.resolve_dsh_home()
    dsh_cred = dsh_profiles._credentials_file_path()
    dsh_revision = dsh_profiles.dsh_profiles_revision()
    dsh_home_key = f"{dsh_home or ''}\0{dsh_cred or ''}"
    creds_path = resolved_cache.parent / "credentials.json"
    cache_opencode = _opencode_hooks_unpatched(opencode_api, studio_settings)

    with _CACHE_LOCK:
        revision = _stat_revision(resolved_cache)
        codex_revision = _stat_revision(resolved_codex) if resolved_codex is not None else None
        snapshot, fetched_at, last_error = _catalog_snapshot(
            resolved_cache, revision, resolved_codex, codex_revision, dsh_home_key, dsh_revision,
        )
        if cache_opencode:
            oc_cache_file = opencode_api.cache_path(creds_path)
            settings_file = studio_settings.settings_path(creds_path)
            merge_key = (
                resolved_cache, revision, resolved_codex, codex_revision, dsh_home_key, dsh_revision,
                oc_cache_file, _stat_revision(oc_cache_file),
                settings_file, _stat_revision(settings_file),
            )
            cached_entry = _OPENCODE_MERGE_CACHE.get(merge_key)
            if cached_entry is not None and cached_entry[0] is snapshot:
                _OPENCODE_MERGE_CACHE.move_to_end(merge_key)
                merged_models = cached_entry[1]
            else:
                merged_models = _merge_opencode_catalog_models(snapshot["models"], resolved_cache)
                if len(_OPENCODE_MERGE_CACHE) >= _OPENCODE_MERGE_CACHE_MAXSIZE:
                    _OPENCODE_MERGE_CACHE.popitem(last=False)
                _OPENCODE_MERGE_CACHE[merge_key] = (snapshot, merged_models)
        else:
            merged_models = _merge_opencode_catalog_models(snapshot["models"], resolved_cache)
        # Sample before a writer can replace this revision and finish. Otherwise
        # the UI could receive old models with refreshing=false and stop polling.
        refreshing = is_catalog_refreshing()

    now = now_fn()
    age_sec = None if fetched_at is None else round(max(0.0, now - fetched_at), 1)
    return {
        **snapshot,
        "models": _clone_catalog_models(merged_models) if cache_opencode else merged_models,
        "cache": {
            **snapshot["cache"],
            "path": str(requested_path),
            "fetched_at": fetched_at,
            "refreshing": refreshing,
            "age_sec": age_sec,
            "stale": _refresh_due(fetched_at, now, DAILY_SYNC_INTERVAL_SEC),
            "last_error": last_error,
            "refresh_interval_hours": 24,
        },
    }


def start_background_catalog_refresh(
    *,
    cache_path: str | Path | None = None,
    scan_cache_minutes: int = DEFAULT_CLI_SCAN_CACHE_MINUTES,
    source_url: str = DEFAULT_CATALOG_SOURCE_URL,
    timeout_sec: float = DEFAULT_SYNC_TIMEOUT_SEC,
    fetcher: CatalogFetcher | None = None,
    now_fn: Callable[[], float] = time.time,
    cli_probe: Callable[[], CliModels] | None = probe_cli_models,
    declared_probe: Callable[[], dict[str, list[str]]] | None = None,
    speed_probe: Callable[[], CliModels] | None = None,
    vendor_probe: Callable[[], list[ModelCatalogEntry]] | None = None,
    codex_cache_path: Any = _UNSET_CODEX_PATH,
) -> bool:
    """Reserve the refresh before returning. A stale feed takes priority over local scan expiry."""
    if os.environ.get("VIBEBATON_DISABLE_MODEL_SYNC") == "1" or not _REFRESH_LOCK.acquire(blocking=False):
        return False

    started = False
    try:
        path = resolve_catalog_cache_path(cache_path)
        cached = _read_catalog_cache(path)
        now = now_fn()
        full = _refresh_due(cached["fetched_at"], now, DAILY_SYNC_INTERVAL_SEC)
        if not full and not _refresh_due(cached.get("local_refreshed_at"), now, scan_cache_minutes * 60):
            return False

        def run() -> None:
            try:
                if not full:
                    _refresh_local_catalog(
                        path, now_fn, cli_probe=cli_probe, declared_probe=declared_probe,
                        speed_probe=speed_probe, vendor_probe=vendor_probe,
                    )
                    return
                _sync_model_catalog(
                    force=True, cache_path=path, source_url=source_url, timeout_sec=timeout_sec,
                    fetcher=fetcher, now_fn=now_fn, cli_probe=cli_probe, declared_probe=declared_probe,
                    speed_probe=speed_probe, vendor_probe=vendor_probe, codex_cache_path=codex_cache_path,
                )
            finally:
                _REFRESH_LOCK.release()

        threading.Thread(target=run, name="vibebaton-catalog-refresh", daemon=True).start()
        started = True
        return True
    finally:
        # Only a successfully launched worker takes responsibility for releasing the lock.
        if not started:
            _REFRESH_LOCK.release()


def _merge_opencode_catalog_models(
    base_models: Sequence[ModelCatalogEntry],
    resolved_cache_path: Path,
) -> list[ModelCatalogEntry]:
    """Merge cached OpenCode API models under ``opencode_http`` without mutating cached snapshots."""
    from . import opencode_api, studio_settings

    creds_path = resolved_cache_path.parent / "credentials.json"
    use_go = studio_settings.load_opencode_use_go(creds_path)
    if (
        opencode_api.load_cached_models is opencode_api._DEFAULT_LOAD_CACHED_MODELS
        and opencode_api.load_cached_models_pair is opencode_api._DEFAULT_LOAD_CACHED_MODELS_PAIR
    ):
        go_models, std_models = opencode_api.load_cached_models_pair(credentials_path=creds_path)
    else:
        go_models = opencode_api.load_cached_models(use_go=True, credentials_path=creds_path)
        std_models = opencode_api.load_cached_models(use_go=False, credentials_path=creds_path)
    oc_models = go_models if use_go else std_models

    merged = _clone_catalog_models(base_models)
    by_id: dict[str, int] = {entry["id"]: idx for idx, entry in enumerate(merged)}

    for oc in oc_models:
        idx = by_id.get(oc.id)
        if idx is not None:
            existing = merged[idx]
            if "opencode_http" not in existing["providers"]:
                existing["providers"].append("opencode_http")
            existing["provider_efforts"]["opencode_http"] = list(oc.efforts)
            existing["effort_sources"]["opencode_http"] = "opencode_api"
            if oc.efforts:
                existing["efforts"] = list(dict.fromkeys([*existing["efforts"], *oc.efforts]))
            if type(oc.context_window) is int and oc.context_window > 0:
                existing.setdefault("provider_context_windows", {})["opencode_http"] = oc.context_window
        else:
            efforts = list(oc.efforts)
            default_effort = "high" if "high" in efforts else (efforts[0] if efforts else "high")
            entry: ModelCatalogEntry = {
                "id": oc.id,
                "label": oc.name or oc.id,
                "family": _infer_dsh_model_family(oc.id, oc.provider_bucket or "opencode"),
                "providers": ["opencode_http"],
                "provider_listed": [],
                "status": "synced",
                "cost_tier": "eco" if oc.go_monthly_usage else "standard",
                "rank": 50,
                "efforts": efforts,
                "default_effort": default_effort,
                "provider_efforts": {"opencode_http": list(efforts)},
                "effort_sources": {"opencode_http": "opencode_api"},
            }
            if type(oc.context_window) is int and oc.context_window > 0:
                entry["provider_context_windows"] = {"opencode_http": oc.context_window}
            by_id[oc.id] = len(merged)
            merged.append(entry)

    cli_groups: tuple[tuple[str, str, str, list[opencode_api.OpenCodeModel]], ...] = (
        ("opencode-go", "OpenCode Go", "eco", go_models),
        ("opencode", "OpenCode API", "standard", [m for m in std_models if not opencode_api.is_free_model(m)]),
        ("opencode", "OpenCode Free", "eco", [m for m in std_models if opencode_api.is_free_model(m)]),
    )
    for prefix, channel_label, cost_tier, group_models in cli_groups:
        for oc in group_models:
            qualified_id = f"{prefix}/{oc.id}"
            if qualified_id in by_id:
                continue
            efforts = _known_efforts(oc.efforts)
            default_effort = "high" if "high" in efforts else (efforts[0] if efforts else "")
            cli_entry: ModelCatalogEntry = {
                "id": qualified_id,
                "label": f"{channel_label} · {oc.name or oc.id}",
                "family": _infer_dsh_model_family(oc.id, oc.provider_bucket or "opencode"),
                "providers": ["opencode_cli"],
                "provider_listed": [],
                "status": "synced",
                "cost_tier": cost_tier,
                "rank": 50,
                "efforts": efforts,
                "default_effort": default_effort,
                "provider_efforts": {"opencode_cli": efforts},
                "effort_sources": {"opencode_cli": "opencode_api"},
            }
            if type(oc.context_window) is int and oc.context_window > 0:
                cli_entry["provider_context_windows"] = {"opencode_cli": oc.context_window}
            by_id[qualified_id] = len(merged)
            merged.append(cli_entry)
    return merged


def start_daily_sync(
    *,
    cache_path: str | Path | None,
    stop_event: threading.Event,
    fetcher: CatalogFetcher | None = None,
    now_fn: Callable[[], float] = time.time,
    wait_fn: Callable[[threading.Event, float], bool] | None = None,
    cli_probe: Callable[[], CliModels] = probe_cli_models,
    declared_probe: Callable[[], dict[str, list[str]]] | None = None,
    speed_probe: Callable[[], CliModels] | None = None,
    vendor_probe: Callable[[], list[ModelCatalogEntry]] | None = None,
) -> threading.Thread | None:
    """Check right away and then hourly in a daemon thread; ``sync_model_catalog`` only fetches once 24h old."""
    if os.environ.get("VIBEBATON_DISABLE_MODEL_SYNC") == "1":
        return None
    wait = wait_fn or (lambda event, seconds: event.wait(seconds))
    real_cli = cli_probe is probe_cli_models
    effective_declared = declared_probe if declared_probe is not None else (probe_cli_declared_efforts if real_cli else None)
    effective_speed = speed_probe if speed_probe is not None else (probe_cli_speed_tiers if real_cli else None)
    effective_vendor_probe = (
        vendor_probe if vendor_probe is not None
        else (probe_vendor_api_models if real_cli and fetcher is None else None)
    )
    kwargs: dict[str, Any] = {"cache_path": cache_path, "now_fn": now_fn, "cli_probe": cli_probe,
                              "declared_probe": effective_declared,
                              "speed_probe": effective_speed,
                              "vendor_probe": effective_vendor_probe}
    if fetcher is not None:
        kwargs["fetcher"] = fetcher

    def loop() -> None:
        while not stop_event.is_set():
            sync_model_catalog(**kwargs)
            if wait(stop_event, HOURLY_CHECK_INTERVAL_SEC):
                return

    thread = threading.Thread(target=loop, name="vibebaton-model-catalog-sync", daemon=True)
    thread.start()
    return thread


def recommend_role_assignment(
    role_name: str,
    ready_providers: Sequence[str],
    models: Sequence[ModelCatalogEntry] = BUNDLED_MODELS,
    *,
    tier: RoleTier | None = None,
) -> dict[str, str] | None:
    """Pick the top-ranked {provider, model, effort} for ``role_name`` filtered to ``ready_providers``.

    Each provider's representative model is resolved to the provider's latest listed model in the
    same product line. A model the provider does not offer (per ``models``) falls back to that
    provider's best model of the same cost tier; the frontend's ``recommendRoleSpec`` mirrors this.
    The effort is always legal for that provider and resolved model (``""`` when the tool takes none).
    """
    ready_list = list(dict.fromkeys(ready_providers))
    if not ready_list:
        return None
    ready_set = set(ready_list)
    tier = tier or ROLE_TIERS.get(role_name, "L2")
    models = ensure_resolved(models)

    for rec in TIER_RECOMMENDATIONS[tier]:
        for pid in rec["providers"]:
            if pid in ready_set:
                model = latest_in_line(pid, rec["model"], models)
                matched = find_catalog_model(pid, model, models)
                if matched is None or not is_auto_adoptable(pid, matched):
                    return _provider_tier_fallback(pid, tier, models)
                return _legal_pick(pid, model, rec["effort"], models)

    return _provider_tier_fallback(ready_list[0], tier, models)


def aligned_tier_recommendations(models: Sequence[ModelCatalogEntry]) -> dict[RoleTier, list[TierRecommendation]]:
    """TIER_RECOMMENDATIONS resolved per provider and split where the resolved models differ.

    Within one recommendation each provider's model is resolved with ``latest_in_line`` against
    ``models``; adjacent providers with the same resolved model are merged, in their original order.
    A provider whose resolved model is not in the catalog stays in ``providers`` (``recommend_role_assignment``
    still matches it and falls back), but is left out of ``efforts_by_provider``; the entries present are
    ``normalize_spec``'s value for that provider and resolved model, the same value
    ``recommend_role_assignment`` returns."""
    resolved = ensure_resolved(models)
    aligned: dict[RoleTier, list[TierRecommendation]] = {}
    for tier, recs in TIER_RECOMMENDATIONS.items():
        aligned[tier] = []
        for rec in recs:
            groups: list[tuple[list[str], str, dict[str, str]]] = []
            for provider in rec["providers"]:
                model = latest_in_line(provider, rec["model"], resolved)
                offered = find_catalog_model(provider, model, resolved) is not None
                effort = normalize_spec(provider, model, rec["effort"], resolved)["effort"] if offered else None
                if groups and groups[-1][1] == model:
                    providers, _, by_provider = groups[-1]
                    providers.append(provider)
                    if effort is not None:
                        by_provider[provider] = effort
                else:
                    by_provider = {provider: effort} if effort is not None else {}
                    groups.append(([provider], model, by_provider))
            for providers, model, by_provider in groups:
                aligned[tier].append({
                    **rec,
                    "providers": providers,
                    "model": model,
                    "efforts_by_provider": by_provider,
                })
    return aligned


def _legal_pick(provider: str, model: str, effort: str, models: Sequence[ModelCatalogEntry]) -> dict[str, str]:
    normalized = normalize_spec(provider, model, effort, models)
    return {"provider": provider, "model": model, "effort": normalized["effort"]}


# Fallback effort by provider and tier where the generic one would land badly: dsh_deepseek has no medium,
# and medium normalizes to low there (low and high are equally close and the lower one wins).
_PROVIDER_TIER_FALLBACK_EFFORT: dict[str, dict[RoleTier, str]] = {
    "dsh_deepseek": {"L0": "high", "L1": "high"},
}


def _provider_tier_fallback(provider: str, tier: RoleTier, models: Sequence[ModelCatalogEntry]) -> dict[str, str]:
    generic = "medium" if tier in ("L0", "L1") else "max"
    effort = _PROVIDER_TIER_FALLBACK_EFFORT.get(provider, {}).get(tier, generic)
    provider_models = sorted((m for m in models if is_auto_adoptable(provider, m)), key=lambda m: m["rank"])
    if not provider_models:
        return {"provider": provider, "model": "", "effort": effort}
    target_tier: ModelCostTier = "flagship" if tier == "L0" else "eco" if tier == "L3" else "standard"
    chosen = next((m for m in provider_models if m["cost_tier"] == target_tier), provider_models[0])
    return _legal_pick(provider, chosen["id"], effort, models)


# ---- Effort sources and the one normalization every spec goes through ---------------------------------

# Claude Code accepts these aliases for ``--model``; they map to catalog IDs for checking and display only.
CLAUDE_MODEL_ALIASES: dict[str, str] = {
    "opus": "claude-opus-5-5",
    "sonnet": "claude-sonnet-5-5",
    "haiku": "claude-haiku-5-5",
    "fable": "claude-fable-5-2",
}
# Providers whose models are checked against feed reasoning flags.
_FEED_EFFORT_PROVIDERS = frozenset({"openai_http", "gemini_http"})
# dsh_deepseek efforts measured with DSH against the official DeepSeek API (Phase 30): the levels that
# exited 0 for each model. medium and xhigh returned UNSUPPORTED_REASONING_EFFORT.
_DSH_DEEPSEEK_EFFORTS: dict[str, tuple[str, ...]] = {
    "deepseek-v4-pro": ("low", "high", "max"),
    "deepseek-flash": ("low", "high", "max"),
}
_OPENCODE_CLI_EFFORTS: dict[str, tuple[str, ...]] = {
    "deepseek-v4.1-flash": ("low", "high", "max"),
    "deepseek-v4.1-flash-fast": ("low", "high", "max"),
    "deepseek-v4-pro": ("high", "max"),
}
# Gemini CLI has no effort flag at all.
_NO_EFFORT_PROVIDERS = frozenset({"gemini_sub"})
DSH_PATCH_FILE = "dsh-headless-opencode-go.patch.yml"


def _known_efforts(values: Sequence[str]) -> list[str]:
    seen = dict.fromkeys(v.strip().lower() for v in values if isinstance(v, str))
    return sorted((v for v in seen if v in _EFFORT_RANK), key=_EFFORT_RANK.__getitem__)


def parse_dsh_patch_efforts(text: str) -> dict[str, list[str]]:
    """``{model_id: efforts}`` from the DSH patch file's ``models:`` list (``reasoningEfforts`` keys).

    Only this file's fixed shape is read: ``- id: <model>`` items inside a ``models:`` block, with an
    optional ``reasoningEfforts:`` mapping below them. Keys we do not recognise (such as ``off``) are
    dropped; a model without ``reasoningEfforts`` takes no effort.
    """
    found: dict[str, list[str]] = {}
    models_indent: int | None = None
    current: str | None = None
    item_indent = -1
    efforts_indent: int | None = None
    for raw in text.splitlines():
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        indent = len(raw) - len(raw.lstrip(" "))
        line = raw.strip()
        if efforts_indent is not None:
            if indent > efforts_indent and current is not None:
                key = line.split(":", 1)[0].strip().strip("'\"")
                if key.lower() in _EFFORT_RANK:
                    found[current] = _known_efforts([*found[current], key])
                continue
            efforts_indent = None
        if models_indent is not None and indent <= models_indent and not line.startswith("- "):
            models_indent, current = None, None
        if line == "models:":
            models_indent, current = indent, None
            continue
        match = re.match(r"^-\s+id:\s*['\"]?([^\s'\"#]+)['\"]?\s*(?:#.*)?$", line)
        if match and models_indent is not None and indent >= models_indent:
            current, item_indent = match.group(1), indent
            found.setdefault(current, [])
            continue
        if match:
            models_indent, current = None, None
            continue
        if current is not None and indent <= item_indent:
            current = None
        if current is not None and line == "reasoningEfforts:":
            efforts_indent = indent
    return found


@functools.lru_cache(maxsize=1)
def _dsh_patch_efforts_cached() -> tuple[tuple[str, tuple[str, ...]], ...]:
    from .presets import presets_dir

    try:
        parsed = parse_dsh_patch_efforts((presets_dir() / DSH_PATCH_FILE).read_text(encoding="utf-8"))
    except OSError:
        return ()
    return tuple((model, tuple(efforts)) for model, efforts in parsed.items())


def _dsh_patch_efforts() -> dict[str, list[str]]:
    """The shipped DSH patch file is repository data, read like the bundled catalog (no command runs)."""
    return {model: list(efforts) for model, efforts in _dsh_patch_efforts_cached()}


def _dsh_patch_arg_for_command(command: Sequence[str]) -> str | None:
    for idx, token in enumerate(command):
        if token == "--patch" and idx + 1 < len(command):
            return command[idx + 1]
        if token.startswith("--patch="):
            return token.split("=", 1)[1]
    return None


def dsh_patch_efforts_for_command(command: Sequence[str]) -> dict[str, list[str]] | None:
    """Return ``{model_id: efforts}`` from the DSH ``--patch`` file referenced by ``command``, or ``None``."""
    patch_arg = _dsh_patch_arg_for_command(command)
    if not patch_arg:
        return None
    if DSH_PATCH_FILE in patch_arg:
        return _dsh_patch_efforts()

    from .presets import presets_dir

    resolved = patch_arg.replace("{package_root}", str(presets_dir().parent))
    try:
        text = Path(resolved).read_text(encoding="utf-8")
    except OSError:
        return None
    return parse_dsh_patch_efforts(text)


def ensure_resolved(models: Sequence[ModelCatalogEntry]) -> list[ModelCatalogEntry]:
    """Catalog entries with per-provider effort data; raw entries (e.g. ``BUNDLED_MODELS``) are resolved
    from the shipped data only (no tool or feed lists)."""
    if all("effort_sources" in entry for entry in models):
        return list(models)
    return resolve_catalog_efforts(models)


_CLAUDE_EFFORT_HELP = re.compile(r"--effort\b[^\n]*(?:\n[^\n]*){0,2}?\(([^)]*)\)")


def parse_claude_effort_help(text: str) -> list[str] | None:
    """Effort levels from ``claude --help`` (``--effort <level> ... (low, medium, high, xhigh, max)``)."""
    match = _CLAUDE_EFFORT_HELP.search(_ANSI_ESCAPE.sub("", text))
    if not match:
        return None
    efforts = _known_efforts([part for part in re.split(r"[,\s|/]+", match.group(1)) if part])
    return efforts or None


def probe_cli_declared_efforts(
    *,
    run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
    which: Callable[[str], str | None] = shutil.which,
    timeout_sec: float = CLI_PROBE_TIMEOUT_SEC,
) -> dict[str, list[str]]:
    """Tool-wide effort lists a CLI declares; a missing or unparsable CLI is left out."""
    found: dict[str, list[str]] = {}
    claude = _default_which(which)("claude")
    if claude:
        try:
            proc = run([claude, "--help"], capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=timeout_sec, **_NO_WINDOW)
            efforts = parse_claude_effort_help(proc.stdout or "") if proc.returncode == 0 else None
            if efforts:
                found["claude_sub"] = efforts
        except (OSError, subprocess.SubprocessError, ValueError):
            pass
    return found


def feed_reasoning_efforts(row: Mapping[str, Any]) -> list[str] | None:
    """Efforts derived from a feed row's reasoning flags; None for anything that is not a feed row.

    The feed omits false flags, so a row without ``supports_reasoning`` (gpt-4o, gpt-4.1, deepseek-chat)
    is a model that takes no effort: [] (sending one would be rejected). ``reasoning_effort_levels`` ->
    exactly the levels we know. Otherwise low/medium/high, adding minimal/xhigh/max when their
    ``supports_*_reasoning_effort`` flag is true and dropping low when ``supports_low_reasoning_effort`` is false.
    """
    if not isinstance(row, Mapping) or not row:
        return None
    if not row.get("supports_reasoning") and not isinstance(row.get("reasoning_effort_levels"), list):
        return []
    levels = row.get("reasoning_effort_levels")
    if isinstance(levels, list):
        return _known_efforts([str(level) for level in levels])
    efforts = list(DEFAULT_EFFORTS)
    for level in ("minimal", "xhigh", "max"):
        if row.get(f"supports_{level}_reasoning_effort") is True:
            efforts.append(level)
    if row.get("supports_low_reasoning_effort") is False:
        efforts.remove("low")
    return _known_efforts(efforts)


def _provider_efforts(
    model_id: str,
    provider: str,
    *,
    cli_models: CliModels,
    cli_declared: Mapping[str, Sequence[str]],
    feed_efforts: Mapping[str, Sequence[str]],
    dsh_efforts: Mapping[str, Sequence[str]],
    dsh_provider_efforts: Mapping[str, Mapping[str, Sequence[str]]] | None = None,
) -> tuple[list[str], EffortSource]:
    """The most reliable effort list for a model on a provider, and where it came from."""
    if dsh_provider_efforts and provider in dsh_provider_efforts and model_id in dsh_provider_efforts[provider]:
        return _known_efforts(list(dsh_provider_efforts[provider][model_id])), "cli_models"
    if provider == "opencode_cli" and model_id in _OPENCODE_CLI_EFFORTS:
        return _known_efforts(list(_OPENCODE_CLI_EFFORTS[model_id])), "cli_models"
    if provider == "dsh_opencode" and model_id in dsh_efforts:
        return _known_efforts(list(dsh_efforts[model_id])), "cli_models"
    if provider == "dsh_deepseek" and model_id in _DSH_DEEPSEEK_EFFORTS:
        return _known_efforts(list(_DSH_DEEPSEEK_EFFORTS[model_id])), "cli_models"
    if provider in ("codex_sub", "agy_sub") and model_id in cli_models.get(provider, {}):
        # Tools report their own names (Codex's "ultra"); keep every level we can order.
        return _known_efforts(cli_models[provider][model_id]), "cli_models"
    if provider in _NO_EFFORT_PROVIDERS:
        return [], "cli_declared"
    if provider in cli_declared and cli_declared[provider]:
        return _known_efforts(list(cli_declared[provider])), "cli_declared"
    if provider in _FEED_EFFORT_PROVIDERS and model_id in feed_efforts:
        return _known_efforts(list(feed_efforts[model_id])), "feed"
    return list(DEFAULT_EFFORTS), "default"


def legal_default_effort(preferred: str, allowed: Sequence[str]) -> str:
    """``preferred`` when allowed, else the closest lower allowed level, else the lowest allowed; "" if none."""
    if not allowed:
        return ""
    if preferred in allowed:
        return preferred
    rank = _EFFORT_RANK.get(preferred)
    ordered = sorted(allowed, key=lambda e: _EFFORT_RANK.get(e, 99))
    if rank is not None:
        lower = [e for e in ordered if _EFFORT_RANK.get(e, 99) < rank]
        if lower:
            return lower[-1]
    return ordered[0]


def closest_effort(effort: str, allowed: Sequence[str]) -> str | None:
    """The allowed level nearest to ``effort`` in EFFORT_LEVELS order; on a tie the lower (cheaper) one.

    None when ``effort`` is not a known level or nothing is allowed.
    """
    rank = _EFFORT_RANK.get(effort)
    known = [e for e in allowed if e in _EFFORT_RANK]
    if rank is None or not known:
        return None
    return min(known, key=lambda e: (abs(_EFFORT_RANK[e] - rank), _EFFORT_RANK[e]))


def resolve_catalog_efforts(
    models: Sequence[ModelCatalogEntry],
    *,
    cli_models: CliModels | None = None,
    cli_declared: Mapping[str, Sequence[str]] | None = None,
    feed_efforts: Mapping[str, Sequence[str]] | None = None,
    dsh_efforts: Mapping[str, Sequence[str]] | None = None,
    cli_speeds: CliModels | None = None,
    dsh_provider_efforts: Mapping[str, Mapping[str, Sequence[str]]] | None = None,
) -> list[ModelCatalogEntry]:
    """Fill ``provider_efforts``, ``effort_sources`` and ``provider_defaults`` for every provider of every model,
    and, when ``cli_speeds`` is given, ``provider_speeds`` (a tool that reported none offers none); without it
    the speed tiers stay unknown and a requested speed is left as is.

    Sources, most reliable first: the tool's per-model list (Codex cache, ``agy models``, the DSH patch
    file, the measured dsh_deepseek table), a tool-wide declaration (Claude Code ``--effort``; Gemini CLI
    has none), feed reasoning flags (HTTP channels), then low/medium/high marked ``default``. ``efforts`` becomes the
    union over providers.
    """
    dsh = _dsh_patch_efforts() if dsh_efforts is None else dsh_efforts
    resolved: list[ModelCatalogEntry] = []
    for entry in models:
        per_provider: dict[str, list[str]] = {}
        sources: dict[str, EffortSource] = {}
        defaults: dict[str, str] = {}
        for provider in entry["providers"]:
            efforts, source = _provider_efforts(
                entry["id"], provider, cli_models=cli_models or {}, cli_declared=cli_declared or {},
                feed_efforts=feed_efforts or {}, dsh_efforts=dsh,
                dsh_provider_efforts=dsh_provider_efforts,
            )
            per_provider[provider], sources[provider] = efforts, source
            defaults[provider] = legal_default_effort(entry["default_effort"], efforts)
        union = _known_efforts([e for efforts in per_provider.values() for e in efforts])
        speeds = {
            provider: list(cli_speeds.get(provider, {}).get(entry["id"], [])) for provider in entry["providers"]
        } if cli_speeds is not None else {}
        resolved.append({
            **entry,
            "efforts": union,
            "provider_efforts": per_provider,
            "effort_sources": sources,
            "provider_defaults": defaults,
            "provider_speeds": speeds,
        })
    return resolved


class NormalizedSpec(TypedDict):
    provider: str
    model: str
    effort: str
    speed: str
    spec: str
    changed: bool
    # ok | effort_adjusted | effort_removed | effort_defaulted | speed_removed | unverifiable
    reason: str


def split_spec(spec: str, default_provider: str = "") -> tuple[str, str, str]:
    """``provider:model@effort`` -> (provider, model, effort); a missing part is ""."""
    text = spec.strip()
    provider, colon, rest = text.partition(":")
    if not colon:
        provider, rest = default_provider, text
    model, at, effort = rest.rpartition("@")
    if not at:
        model, effort = rest, ""
    return provider, model, effort


def join_spec(provider: str, model: str, effort: str, speed: str = "") -> str:
    body = with_speed(f"{model}@{effort}", speed) if effort else model
    return f"{provider}:{body}" if provider else body


def find_catalog_model(provider: str, model: str, models: Sequence[ModelCatalogEntry]) -> ModelCatalogEntry | None:
    """The catalog entry for ``model`` on ``provider`` (Claude aliases resolve to their catalog ID)."""
    lookup = CLAUDE_MODEL_ALIASES.get(model, model) if provider == "claude_sub" else model
    return next((m for m in models if m["id"] == lookup and provider in m["providers"]), None)


_BUNDLED_IDS = frozenset(entry["id"] for entry in BUNDLED_MODELS)


def _split_identity(provider: str, model: str) -> tuple[str, str, str]:
    channel, model_id, effort = split_spec(model, provider)
    if channel == "claude_sub":
        # An alias keeps its identity even after the channel retires its target.
        model_id = CLAUDE_MODEL_ALIASES.get(model_id, model_id)
    return channel, model_id, effort


def _model_and_effort(
    provider: str, model: str,
    models: Sequence[ModelCatalogEntry] = BUNDLED_MODELS,
) -> tuple[str, str]:
    channel, model_id, effort = _split_identity(provider, model)
    entry = find_catalog_model(channel, model_id, models)
    if entry is not None:
        return entry["id"], effort

    # Older settings also use catalog slugs such as gemini-4-neon-high.
    base, _, suffix = model_id.rpartition("-")
    if model_id not in _BUNDLED_IDS and base in _BUNDLED_IDS and suffix in _EFFORT_IDS:
        return base, effort or suffix
    return model_id, effort


def canonical_model_key(
    provider: str, model: str,
    models: Sequence[ModelCatalogEntry] = BUNDLED_MODELS,
) -> str:
    """Return the catalog identity across channels, aliases and effort variants.

    A model outside the given catalog (the bundled one by default) keeps its
    base ID. Callers resolve model readiness against the active catalog before
    planning a dispatch.
    """
    provider, model = provider.strip().lower(), model.strip()
    key = _model_and_effort(provider, model.lower(), models)[0]
    if key in _BUNDLED_IDS or any(entry["id"] == key for entry in models):
        return key
    return _model_and_effort(provider, model, models)[0]


def allowed_speeds(entry: ModelCatalogEntry, provider: str) -> list[str] | None:
    """Speed tiers the provider's tool advertises for the model; None when the tool never said."""
    speeds = entry.get("provider_speeds", {}).get(provider)
    return list(speeds) if speeds is not None else None


def allowed_efforts(entry: ModelCatalogEntry, provider: str) -> list[str]:
    efforts = entry.get("provider_efforts", {}).get(provider)
    return list(efforts) if efforts is not None else list(entry["efforts"])


def normalize_spec(
    provider: str, model: str, effort: str, models: Sequence[ModelCatalogEntry],
) -> NormalizedSpec:
    """The one check every provider/model/effort choice goes through.

    An effort outside the allowed set becomes the closest allowed level (minimal < low < medium < high <
    xhigh < max < ultra; on a tie the lower one, so a correction never costs more); an unknown or missing
    effort becomes that provider's legal default; an empty allowed set drops the effort; a model the
    catalog does not list for the provider is kept as is and marked ``unverifiable`` (never swapped).
    ``effort`` may carry a speed (``max+fast``): it is kept unless the provider's tool reported its speed
    tiers for the model and that one is not among them, and it is dropped with the effort.
    """
    effort, _, speed = effort.partition(SPEED_SEPARATOR)
    entry = find_catalog_model(provider, model, ensure_resolved(models)) if model else None
    speeds = allowed_speeds(entry, provider) if entry is not None else None
    legal_speed = speed if speeds is None or speed in speeds else ""

    def result(new_effort: str, reason: str) -> NormalizedSpec:
        new_speed = legal_speed if new_effort else ""
        if reason == "ok" and new_speed != speed:
            reason = "speed_removed"
        return {"provider": provider, "model": model, "effort": new_effort, "speed": new_speed,
                "spec": join_spec(provider, model, new_effort, new_speed),
                "changed": new_effort != effort or new_speed != speed, "reason": reason}

    if entry is None:
        return result(effort, "unverifiable")
    allowed = allowed_efforts(entry, provider)
    if not allowed:
        return result("", "effort_removed" if effort else "ok")
    if effort in allowed:
        return result(effort, "ok")
    nearest = closest_effort(effort, allowed)
    if nearest is not None:
        return result(nearest, "effort_adjusted")
    preferred = entry.get("provider_defaults", {}).get(provider) or entry["default_effort"]
    fixed = legal_default_effort(preferred, allowed)
    return result(fixed, "effort_adjusted" if effort else "effort_defaulted")


def normalize_spec_string(spec: str, models: Sequence[ModelCatalogEntry], default_provider: str = "") -> NormalizedSpec:
    provider, model, effort = split_spec(spec, default_provider)
    normalized = normalize_spec(provider, model, effort, models)
    if not normalized["changed"]:
        normalized["spec"] = spec  # keep the original text exactly when nothing changes
    elif not spec.partition(":")[1]:
        normalized["spec"] = join_spec("", model, normalized["effort"], normalized["speed"])
    return normalized


UpgradeKind = Literal["role", "panelist", "scene", "fallback"]


@dataclass(frozen=True)
class UpgradeUse:
    """One original position. Keep indexes from the unfiltered scene or fallback list."""

    kind: UpgradeKind
    id: str  # role, seat id, scene:lane:index, or role:index
    spec: str
    provider: str = ""  # supplied separately for unqualified specs
    effective_spec: str | None = None  # resolved role model, preserving spec for editor slots


class UpgradeSlot(TypedDict):
    kind: UpgradeKind
    id: str
    from_spec: str
    to_spec: str


def upgrade_fingerprint(scope: str, transition: str, slot: UpgradeSlot) -> str:
    """Keep the legacy dismissal key separate from the exact position and both full specs."""
    fields = [scope, transition, slot["kind"], slot["id"], slot["from_spec"], slot["to_spec"]]
    return hashlib.sha256(json.dumps(fields).encode()).hexdigest()


class UpgradePrice(TypedDict):
    input_per_1m: float
    output_per_1m: float
    cached_input_per_1m: float


class ModelUpgrade(TypedDict):
    fingerprint: str
    provider: str
    from_model: str
    to_model: str
    from_label: str
    to_label: str
    availability: Literal["provider_list", "feed"]
    price_from: UpgradePrice | None
    price_to: UpgradePrice | None
    slots: list[UpgradeSlot]


def model_upgrades(
    uses: Sequence[UpgradeUse],
    models: Sequence[ModelCatalogEntry],
    *,
    prices: Mapping[tuple[str, str], UpgradePrice] | None = None,
) -> list[ModelUpgrade]:
    """Group configured uses by exact transition. Callers supply prices and filter dismissals."""
    # Keep normalization pure even for raw bundled entries (no local DSH patch lookup).
    raw = [entry for entry in models if "effort_sources" not in entry]
    resolved = iter(resolve_catalog_efforts(raw, dsh_efforts={}))
    catalog = [entry if "effort_sources" in entry else next(resolved) for entry in models]
    groups: dict[str, ModelUpgrade] = {}
    rates = prices or {}
    for use in uses:
        provider, model, effort = split_spec(use.effective_spec if use.effective_spec is not None else use.spec,
                                             use.provider)
        if use.provider and provider != use.provider:
            continue
        target = successor_of(provider, model, catalog)
        if target is None:
            continue
        new = target["id"]
        fingerprint = f"model-upgrade:{provider}:{model}->{new}"
        if fingerprint not in groups:
            source = find_catalog_model(provider, model, catalog)
            assert source is not None  # successor_of requires a catalogued source
            groups[fingerprint] = {
                "fingerprint": fingerprint, "provider": provider,
                "from_model": model, "to_model": new,
                "from_label": source["label"], "to_label": target["label"],
                "availability": "provider_list" if provider in target["provider_listed"] else "feed",
                "price_from": rates.get((provider, model)), "price_to": rates.get((provider, new)),
                "slots": [],
            }
        choice = normalize_spec(provider, new, effort, catalog)
        replacement = join_spec(provider if ":" in use.spec else "", new, choice["effort"], choice["speed"])
        groups[fingerprint]["slots"].append({
            "kind": use.kind, "id": use.id, "from_spec": use.spec, "to_spec": replacement,
        })
    for group in groups.values():
        group["slots"].sort(key=lambda slot: (slot["kind"], slot["id"], slot["from_spec"]))
    return [groups[key] for key in sorted(groups)]
