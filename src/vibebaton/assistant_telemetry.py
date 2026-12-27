"""Metadata collected from the assistant's model and tool calls."""

from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import time
from collections import OrderedDict
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from threading import Lock
from typing import Literal, TypedDict

from .assistant_transport import ChatMessage, TokenUsage, ToolSpec

CostSource = Literal["billed", "api_estimate"]


class ContextParts(TypedDict):
    messages: int | None
    tools: int | None
    system: int | None
    memory: int | None


def estimate_context(
    messages: Sequence[ChatMessage], tools: Sequence[ToolSpec], memory_text: str,
) -> ContextParts:
    """Apply the local context estimator to the actual prompt components."""
    from .assistant import estimate_tokens
    from .assistant_context import estimate_messages_tokens

    system_tokens = estimate_messages_tokens([msg for msg in messages if msg.role == "system"])
    memory_tokens = min(system_tokens, estimate_tokens(memory_text))
    return ContextParts(
        messages=estimate_messages_tokens([msg for msg in messages if msg.role != "system"]),
        tools=sum(
            estimate_tokens(json.dumps({
                "name": tool.name, "description": tool.description, "parameters": tool.parameters,
            }, ensure_ascii=False))
            for tool in tools
        ),
        system=system_tokens - memory_tokens,
        memory=memory_tokens,
    )


def estimated_total(parts: ContextParts) -> int:
    return sum(value for value in parts.values() if value is not None)


@dataclass
class CostTotal:
    amount: float | None = None
    source: CostSource | None = None

    def add(self, amount: float | None, source: CostSource | None) -> None:
        if amount is None or not math.isfinite(amount):
            return
        candidate = (self.amount or 0.0) + amount
        if not math.isfinite(candidate):
            return
        self.amount = candidate
        if self.source is None or source == "api_estimate":
            self.source = source


@dataclass
class TurnTelemetry:
    window_tokens: int | None
    compact_ratio: float
    window_source: Literal["catalog", "configured"] | None = None
    context_parts: ContextParts | None = None
    context_prompt_tokens: int | None = None
    context_source: Literal["provider", "local_estimate"] | None = None
    usage_records: list[TokenUsage | None] = field(default_factory=list)
    cache_savings: list[float | None] = field(default_factory=list)
    cost: CostTotal = field(default_factory=CostTotal)
    model_time: float = 0.0
    tool_time: float | None = None
    ttft: float | None = None
    timed_tokens: int = 0
    generation_time: float = 0.0
    steps: int = 0

    def set_context(self, parts: ContextParts, provider_tokens: int | None) -> None:
        self.context_parts = parts
        self.context_prompt_tokens = provider_tokens if provider_tokens is not None else estimated_total(parts)
        self.context_source = "provider" if provider_tokens is not None else "local_estimate"

    def snapshot(self, session: CostTotal, overall: CostTotal) -> dict[str, object]:
        usage = self.usage_records

        def total(key: str) -> int | None:
            if not usage or any(entry is None or key not in entry for entry in usage):
                return None
            return sum(entry[key] for entry in usage if entry is not None)  # type: ignore[literal-required]

        return {
            "context_prompt_tokens": self.context_prompt_tokens,
            "context_source": self.context_source,
            "context_parts": self.context_parts or ContextParts(messages=None, tools=None, system=None, memory=None),
            "context_parts_estimated": self.context_parts is not None,
            "total_input_tokens": total("prompt_tokens"),
            "cached_tokens": total("cached_tokens"),
            "cache_creation_tokens": total("cache_creation_tokens"),
            "output_tokens": total("completion_tokens"),
            "window_tokens": self.window_tokens,
            "window_source": self.window_source,
            "compact_ratio": self.compact_ratio,
            "turn_cost_usd": self.cost.amount,
            "session_cost_usd": session.amount,
            "total_cost_usd": overall.amount,
            "cost_source": self.cost.source,
            "session_cost_source": session.source,
            "total_cost_source": overall.source,
            "cache_savings_usd": (
                sum(value for value in self.cache_savings if value is not None)
                if any(value is not None for value in self.cache_savings) else None
            ),
            "steps": self.steps,
            "model_ms": round(self.model_time * 1000) if self.steps else None,
            "tool_ms": round(self.tool_time * 1000) if self.tool_time is not None else None,
            "ttft_ms": round(self.ttft * 1000) if self.ttft is not None else None,
            "tps": round(self.timed_tokens / self.generation_time, 2) if self.generation_time else None,
        }


USAGE_ROTATE_BYTES = 5 * 1024 * 1024
_ROTATE_RETRY_TIMEOUT_SEC = 0.25
_ROTATE_RETRY_INTERVAL_SEC = 0.01
_WINDOWS_SHARING_WINERRORS = (5, 32)
_TOTAL_COST_CACHE_MAX = 64
_StatSig = tuple[int, int, int] | None
_TotalCostCacheKey = tuple[str, _StatSig, _StatSig]
_total_cost_cache: OrderedDict[_TotalCostCacheKey, CostTotal] = OrderedDict()
_usage_lock = Lock()
logger = logging.getLogger(__name__)


def _stat_signature(path: Path) -> _StatSig:
    try:
        st = path.stat()
    except OSError:
        return None
    return (st.st_mtime_ns, st.st_size, st.st_ino)


def _invalidate_total_cost_cache(ledger_key: str) -> None:
    for key in [entry for entry in _total_cost_cache if entry[0] == ledger_key]:
        del _total_cost_cache[key]


def _rotate_ledger_file(source: Path, backup: Path) -> bool:
    """Rotate ``source`` to ``backup``, retrying transient Windows sharing locks.

    Returns ``True`` when rotation completed (or ``source`` is already absent),
    and ``False`` when a Windows sharing error (winerror 5/32) persisted past
    the retry window so the caller can append in place without losing the row
    or aborting a completed assistant reply.
    """
    deadline = time.monotonic() + _ROTATE_RETRY_TIMEOUT_SEC
    while True:
        try:
            source.replace(backup)
            return True
        except FileNotFoundError:
            return True
        except PermissionError as exc:
            if getattr(exc, "winerror", None) not in _WINDOWS_SHARING_WINERRORS:
                raise
            if time.monotonic() >= deadline:
                logger.warning(
                    "Usage ledger rotation deferred after transient Windows lock on %s",
                    source.name,
                )
                return False
            time.sleep(_ROTATE_RETRY_INTERVAL_SEC)


class UsageLedger:
    """Append usage metadata to a caller-selected JSONL file.

    Rotation retains one ``.1`` backup. Appends and rotation are serialized
    across ledger instances in the current process.
    """

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path).resolve()

    def append(
        self,
        *,
        channel: str,
        provider: str,
        model: str,
        workspace_path: str | Path,
        tokens: TokenUsage | None = None,
        reported_cost_usd: float | None = None,
        api_estimated_cost_usd: float | None = None,
        stopped: bool = False,
    ) -> None:
        """Record one model call using identifiers, counts and reported cost."""
        workspace = os.path.normcase(str(Path(workspace_path).resolve()))
        counts = None if tokens is None else {
            key: value for key, value in tokens.items()
            if key in ("prompt_tokens", "completion_tokens", "cached_tokens", "cache_creation_tokens")
        }
        row = {
            "time": datetime.now(timezone.utc).isoformat(),
            "channel": channel,
            "provider": provider,
            "model": model,
            "tokens": counts,
            "reported_cost_usd": reported_cost_usd,
            "stopped": stopped,
            "workspace_hash": hashlib.sha256(os.fsencode(workspace)).hexdigest(),
        }
        if api_estimated_cost_usd is not None:
            row["api_estimated_cost_usd"] = api_estimated_cost_usd
        line = (json.dumps(row, ensure_ascii=False, allow_nan=False) + "\n").encode("utf-8")
        if len(line) > USAGE_ROTATE_BYTES:
            raise ValueError("Usage row exceeds the ledger rotation size.")

        with _usage_lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            try:
                size = self.path.stat().st_size
            except FileNotFoundError:
                size = 0
            try:
                if size + len(line) > USAGE_ROTATE_BYTES:
                    _rotate_ledger_file(self.path, self.path.with_name(self.path.name + ".1"))
                with self.path.open("ab") as ledger:
                    ledger.write(line)
            finally:
                _invalidate_total_cost_cache(os.path.normcase(str(self.path)))

    def total_cost(self) -> CostTotal:
        """Sum recorded charges and estimates in the retained usage history."""
        backup = self.path.with_name(self.path.name + ".1")
        ledger_key = os.path.normcase(str(self.path))
        with _usage_lock:
            backup_sig = _stat_signature(backup)
            current_sig = _stat_signature(self.path)
            cache_key: _TotalCostCacheKey = (ledger_key, backup_sig, current_sig)
            cached = _total_cost_cache.get(cache_key)
            if cached is not None:
                _total_cost_cache.move_to_end(cache_key)
                return CostTotal(amount=cached.amount, source=cached.source)

            total = CostTotal()
            cacheable = True
            for path, sig in ((backup, backup_sig), (self.path, current_sig)):
                if sig is None:
                    continue
                try:
                    with path.open(encoding="utf-8", errors="replace") as stream:
                        for line in stream:
                            try:
                                row = json.loads(line)
                            except (ValueError, RecursionError):
                                continue
                            if not isinstance(row, dict):
                                continue
                            amount = row.get("reported_cost_usd")
                            source: CostSource = "billed" if row.get("channel") == "api" else "api_estimate"
                            if amount is None:
                                amount = row.get("api_estimated_cost_usd")
                                source = "api_estimate"
                            if type(amount) in (int, float) and 0 <= amount < float("inf"):
                                try:
                                    total.add(float(amount), source)
                                except OverflowError:
                                    continue
                except OSError:
                    cacheable = False
                    continue

            if cacheable:
                _invalidate_total_cost_cache(ledger_key)
                _total_cost_cache[cache_key] = CostTotal(amount=total.amount, source=total.source)
                while len(_total_cost_cache) > _TOTAL_COST_CACHE_MAX:
                    _total_cost_cache.popitem(last=False)
        return total


USAGE_SUMMARY_PERIOD = "7d"
_USAGE_SUMMARY_WINDOW_SEC = 7 * 24 * 3600


def _ledger_cost(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)): return None
    try: amount = float(value)
    except (OverflowError, ValueError): return None
    return amount if math.isfinite(amount) and amount >= 0 else None
def _ledger_row_time(row: dict[str, object]) -> float | None:
    raw = row.get("time")
    if not isinstance(raw, str) or not raw.strip(): return None
    text = raw.strip()
    try:
        stamp = datetime.fromisoformat(f"{text[:-1]}+00:00" if text.endswith(("Z", "z")) else text)
        return (stamp.replace(tzinfo=timezone.utc) if stamp.tzinfo is None else stamp).timestamp()
    except (ValueError, OverflowError, OSError): return None
def summarize_provider_usage(path: str | Path, provider: str, *, now: float | None = None) -> dict[str, object]:
    """Aggregate one provider's retained 7-day calls, tokens and estimated cost."""
    ledger_path = Path(path); current = time.time() if now is None else float(now); cutoff = current - _USAGE_SUMMARY_WINDOW_SEC
    calls = tokens = 0; cost = 0.0
    with _usage_lock:
        for source_path in (ledger_path.with_name(ledger_path.name + ".1"), ledger_path):
            try: stream = source_path.open("r", encoding="utf-8", errors="replace")
            except OSError: continue
            with stream:
                for line in stream:
                    try: row = json.loads(line)
                    except (ValueError, RecursionError): continue
                    if not isinstance(row, dict) or row.get("provider") != provider: continue
                    stamp = _ledger_row_time(row)
                    if stamp is None or stamp < cutoff or stamp > current: continue
                    calls += 1
                    counts = row.get("tokens")
                    if isinstance(counts, dict):
                        tokens += sum(value for key in ("prompt_tokens", "completion_tokens")
                                      if isinstance(value := counts.get(key), int) and not isinstance(value, bool) and value > 0)
                    amount = _ledger_cost(row.get("reported_cost_usd"))
                    if amount is None: amount = _ledger_cost(row.get("api_estimated_cost_usd"))
                    if amount is not None: cost += amount
    if not math.isfinite(cost): cost = 0.0
    return {"calls": calls, "tokens": tokens, "estimated_cost_usd": round(cost, 6), "period": USAGE_SUMMARY_PERIOD}
