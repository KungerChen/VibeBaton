"""Multi-vendor rate-limit, reset timestamp, and billing exhaustion parser."""

from __future__ import annotations

import json
import math
import re
import threading
import time
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from email.utils import parsedate_to_datetime
from typing import Literal, TypedDict

QuotaKind = Literal["window_cooldown", "billing_exhausted", ""]
WindowName = Literal["5h", "weekly"]
_VALID_WINDOWS: tuple[WindowName, ...] = ("5h", "weekly")


QuotaWindowSnapshot = TypedDict("QuotaWindowSnapshot", {"window": WindowName, "remaining_percent": float, "reset_at": int | float | None})
PassiveQuotaSnapshot = TypedDict("PassiveQuotaSnapshot", {"provider": str, "windows": list[QuotaWindowSnapshot], "fetched_at": int})

RELIABLE_RESET_PROVIDERS = frozenset({"claude_sub", "codex_sub", "openai_http", "anthropic_http"})

RATE_LIMIT_HEADER_NAMES = (
    "retry-after",
    "x-ratelimit-reset-requests",
    "x-ratelimit-reset-tokens",
    "anthropic-ratelimit-requests-reset",
    "anthropic-ratelimit-tokens-reset",
    "anthropic-ratelimit-input-tokens-reset",
    "anthropic-ratelimit-output-tokens-reset",
)

_ANTHROPIC_RESET_HEADERS = (
    "anthropic-ratelimit-requests-reset",
    "anthropic-ratelimit-tokens-reset",
    "anthropic-ratelimit-input-tokens-reset",
    "anthropic-ratelimit-output-tokens-reset",
)

_OPENAI_RESET_HEADERS = (
    "x-ratelimit-reset-requests",
    "x-ratelimit-reset-tokens",
)

_GO_DURATION_PART_RE = re.compile(r"(\d+(?:\.\d+)?)(ns|us|µs|μs|ms|s|m|h)")
_GOOGLE_RETRY_DELAY_RE = re.compile(r'"retryDelay"\s*:\s*"(\d+(?:\.\d+)?)s"', re.IGNORECASE)
_BILLING_EXHAUSTION_RE = re.compile(
    r"(?:\binsufficient_quota\b"
    r"|\binsufficient[ _]+balance\b"
    r"|credit balance is too low"
    r"|\bspend_control_reached\b"
    r"|\bbilling_hard_limit_reached\b)",
    re.IGNORECASE,
)
_RELATIVE_DURATION_RE = re.compile(
    r"(?:retry|try again|wait|reset)\s*(?:after|in)?\s*"
    r"(?:(\d+)\s*(?:hours?|hrs?|h)\s*)?"
    r"(?:(\d+(?:\.\d+)?)\s*(milliseconds?|ms|seconds?|secs?|s|minutes?|mins?|m)\b)"
    r"(?:\s*(\d+(?:\.\d+)?)\s*(seconds?|secs?|s)\b)?",
    re.IGNORECASE,
)
_RETRY_AFTER_TS_TEXT_RE = re.compile(
    r'"retry_after_timestamp"\s*:\s*(?:"([^"]+)"|(\d+(?:\.\d+)?))'
)
_RESETS_AT_TEXT_RE = re.compile(r'"(?:resetsAt|resets_at)"\s*:\s*(\d+(?:\.\d+)?)')

_GO_UNIT_SECONDS = {
    "h": 3600.0,
    "m": 60.0,
    "s": 1.0,
    "ms": 1e-3,
    "us": 1e-6,
    "µs": 1e-6,
    "μs": 1e-6,
    "ns": 1e-9,
}


@dataclass(frozen=True)
class QuotaInfo:
    """Normalized quota signal extracted from CLI output or HTTP error metadata."""

    quota_kind: QuotaKind = ""
    reset_at: float | None = None
    retry_after_sec: float | None = None
    reliable_reset: bool = False
    summary: str = ""


def parse_go_duration_seconds(raw: str) -> float | None:
    """Parse Go-style durations such as ``'6m0s'`` or ``'1h2m3.5s'`` into seconds."""
    text = raw.strip()
    if not text or text.startswith("-"):
        return None
    pos = 0
    total = 0.0
    for match in _GO_DURATION_PART_RE.finditer(text):
        if match.start() != pos:
            return None
        amount = float(match.group(1))
        unit = match.group(2)
        if not math.isfinite(amount):
            return None
        total += amount * _GO_UNIT_SECONDS[unit]
        pos = match.end()
    if pos != len(text) or pos == 0 or not math.isfinite(total) or total <= 0:
        return None
    return total


def parse_iso_or_epoch_timestamp(raw: object) -> float | None:
    """Parse a Unix epoch or timezone-aware ISO-8601 timestamp; reject naive wall clocks."""
    if isinstance(raw, bool) or raw is None:
        return None
    if isinstance(raw, (int, float)):
        if abs(raw) > 253402300799999:  # Beyond year 9999 even for millisecond timestamps.
            return None
        value = float(raw)
        if not math.isfinite(value) or value < 1_000_000_000:
            return None
        return value / 1000.0 if value > 10_000_000_000 else value
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text:
        return None
    if re.fullmatch(r"\d+(?:\.\d+)?", text):
        return parse_iso_or_epoch_timestamp(float(text))
    iso_text = f"{text[:-1]}+00:00" if text.endswith(("Z", "z")) else text
    try:
        dt = datetime.fromisoformat(iso_text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return None
    try:
        ts = dt.timestamp()
    except (OverflowError, OSError, ValueError):
        return None
    return ts if math.isfinite(ts) and ts >= 1_000_000_000 else None


def _parse_http_retry_after(raw: str, *, now: float) -> float | None:
    text = raw.strip()
    if not text:
        return None
    try:
        sec = float(text)
    except ValueError:
        pass
    else:
        if math.isfinite(sec) and sec >= 0:
            return sec
        return None
    try:
        dt = parsedate_to_datetime(text)
    except (TypeError, ValueError):
        return None
    if dt.tzinfo is None:
        return None
    return max(0.0, dt.timestamp() - now)


def parse_relative_duration_seconds(text: str) -> float | None:
    """Parse explicit relative wait wording such as ``'try again in 6.514s'`` or ``'1h 20m'``."""
    match = _RELATIVE_DURATION_RE.search(text)
    if not match:
        return None
    hours = float(match.group(1)) if match.group(1) else 0.0
    amount = float(match.group(2))
    unit = match.group(3).lower()
    if unit == "ms" or unit.startswith("millisecond"):
        sec = amount / 1000.0
    elif unit.startswith("m"):
        sec = amount * 60.0
    else:
        sec = amount
    total = hours * 3600.0 + sec
    if match.group(4):
        total += float(match.group(4))
    return total if math.isfinite(total) and total >= 0 else None


def parse_google_retry_delay_seconds(text: str) -> float | None:
    """Extract positive seconds from Google RPC ``RetryInfo.retryDelay`` payloads."""
    match = _GOOGLE_RETRY_DELAY_RE.search(text)
    if not match:
        return None
    seconds = float(match.group(1))
    return seconds if math.isfinite(seconds) and seconds > 0 else None


def _iter_json_objects(text: str) -> Iterable[dict[str, object]]:
    stripped = text.strip()
    if not stripped:
        return
    if stripped.startswith("{"):
        try:
            doc = json.loads(stripped)
        except (ValueError, RecursionError):
            doc = None
        if isinstance(doc, dict):
            yield doc
            return
    for line in stripped.splitlines():
        candidate = line.strip()
        if not candidate.startswith("{"):
            continue
        try:
            doc = json.loads(candidate)
        except (ValueError, RecursionError):
            continue
        if isinstance(doc, dict):
            yield doc


def _walk_dicts(root: object) -> Iterable[dict[str, object]]:
    stack: list[object] = [root]
    while stack:
        node = stack.pop()
        if isinstance(node, dict):
            yield node
            stack.extend(reversed(node.values()))
        elif isinstance(node, list):
            stack.extend(reversed(node))


def _finite_number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)
    except (OverflowError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _percent_value(value: object) -> float | None:
    number = _finite_number(value)
    return round(number, 4) if number is not None and 0.0 <= number <= 100.0 else None


def _fraction_percent(value: object) -> float | None:
    number = _finite_number(value)
    return round(number * 100.0, 4) if number is not None and 0.0 <= number <= 1.0 else None


def _remaining_percent(raw: Mapping[str, object]) -> float | None:
    if (value := _percent_value(raw.get("remaining_percent"))) is not None:
        return value
    if (value := _fraction_percent(raw.get("remaining_fraction"))) is not None:
        return value
    if (used := _percent_value(raw.get("used_percent"))) is not None:
        return round(100.0 - used, 4)
    if (used := _fraction_percent(raw.get("used_fraction"))) is not None:
        return round(100.0 - used, 4)
    if "utilization" in raw:
        used = _finite_number(raw.get("utilization"))
        if used is not None and 0.0 <= used <= 100.0:
            used_percent = used * 100.0 if used <= 1.0 else used
            return round(100.0 - used_percent, 4)
    return None


def _window_snapshot(window: WindowName, remaining: float | None, raw_reset: object) -> QuotaWindowSnapshot | None:
    if remaining is None: return None
    reset_at: int | float | None = None
    if raw_reset is not None:
        stamp = parse_iso_or_epoch_timestamp(raw_reset)
        if stamp is None: return None
        reset_at = int(stamp) if stamp.is_integer() else stamp
    elif remaining != 100.0: return None
    return {"window": window, "remaining_percent": 0.0 if remaining == 0.0 else remaining, "reset_at": reset_at}
def _claude_window(info: Mapping[str, object]) -> WindowName | None:
    raw = info.get("rateLimitType", info.get("window")); kind = raw.strip().lower() if isinstance(raw, str) else ""
    return "5h" if kind in ("five_hour", "fivehour", "5h") else "weekly" if kind in ("seven_day", "weekly", "7d") else None
def parse_claude_quota_windows(stdout: str) -> list[QuotaWindowSnapshot]:
    """Extract passive 5h/weekly windows from Claude ``rate_limit_event`` lines."""
    if not isinstance(stdout, str): return []
    parsed: dict[WindowName, QuotaWindowSnapshot] = {}
    for event in _iter_json_objects(stdout):
        info = event.get("rate_limit_info")
        if event.get("type") != "rate_limit_event" or not isinstance(info, dict): continue
        if (window := _claude_window(info)) is None: continue
        raw_reset = info.get("resetsAt") if info.get("resetsAt") is not None else info.get("resets_at")
        if (candidate := _window_snapshot(window, _remaining_percent(info), raw_reset)) is not None: parsed[window] = candidate
    return [parsed[name] for name in _VALID_WINDOWS if name in parsed]
def _codex_window(key: str, raw: Mapping[str, object]) -> WindowName | None:
    if "window_minutes" in raw: return {300.0: "5h", 10080.0: "weekly"}.get(_finite_number(raw.get("window_minutes")))
    bucket = key.strip().lower()
    return "5h" if bucket in ("primary", "5h", "five_hour") else "weekly" if bucket in ("secondary", "weekly", "seven_day") else None
def parse_codex_quota_windows(stdout: str) -> list[QuotaWindowSnapshot]:
    """Extract passive 5h/weekly windows from nested Codex ``rate_limits`` events."""
    if not isinstance(stdout, str): return []
    parsed: dict[WindowName, QuotaWindowSnapshot] = {}
    for event in _iter_json_objects(stdout):
        for obj in _walk_dicts(event):
            limits = obj.get("rate_limits")
            if not isinstance(limits, dict): continue
            for key, raw in limits.items():
                if not isinstance(key, str) or not isinstance(raw, dict): continue
                if (window := _codex_window(key, raw)) is None: continue
                raw_reset = raw.get("resets_at") if raw.get("resets_at") is not None else raw.get("resetsAt")
                if (candidate := _window_snapshot(window, _remaining_percent(raw), raw_reset)) is not None: parsed[window] = candidate
    return [parsed[name] for name in _VALID_WINDOWS if name in parsed]
def parse_passive_quota_windows(provider_name: str, stdout: str) -> list[QuotaWindowSnapshot]:
    """Dispatch passive window extraction for Claude and Codex JSONL stdout."""
    if not isinstance(provider_name, str) or not isinstance(stdout, str): return []
    name = provider_name.strip().lower()
    if name.startswith("claude"): return parse_claude_quota_windows(stdout)
    return parse_codex_quota_windows(stdout) if name.startswith("codex") else []
_PASSIVE_QUOTA_LOCK = threading.Lock()
_PASSIVE_QUOTA_SNAPSHOTS: dict[str, PassiveQuotaSnapshot] = {}
def _copy_windows(windows: list[QuotaWindowSnapshot]) -> list[QuotaWindowSnapshot]:
    return [dict(item) for item in windows]  # type: ignore[return-value]
def record_passive_quota_windows(provider_name: str, stdout: str, *, now: float | None = None) -> list[QuotaWindowSnapshot]:
    """Store numeric-only passive windows for a successful provider round."""
    if not isinstance(provider_name, str) or not provider_name.strip(): return []
    windows = parse_passive_quota_windows(provider_name, stdout)
    if not windows: return []
    provider_key = provider_name.strip(); fetched_at = int(time.time() if now is None else now)
    with _PASSIVE_QUOTA_LOCK:
        _PASSIVE_QUOTA_SNAPSHOTS[provider_key] = {"provider": provider_key, "windows": _copy_windows(windows), "fetched_at": fetched_at}
    return windows
def get_passive_quota_snapshot(provider_name: str) -> PassiveQuotaSnapshot | None:
    """Return a detached copy of the latest passive snapshot for a provider."""
    if not isinstance(provider_name, str): return None
    with _PASSIVE_QUOTA_LOCK:
        snapshot = _PASSIVE_QUOTA_SNAPSHOTS.get(provider_name.strip())
        if snapshot is None: return None
        return {"provider": snapshot["provider"], "windows": _copy_windows(snapshot["windows"]), "fetched_at": snapshot["fetched_at"]}
def clear_passive_quota_snapshots(provider_name: str | None = None) -> None:
    """Drop one or all process-level passive window snapshots."""
    with _PASSIVE_QUOTA_LOCK:
        if provider_name is None: _PASSIVE_QUOTA_SNAPSHOTS.clear()
        else: _PASSIVE_QUOTA_SNAPSHOTS.pop(provider_name.strip(), None)
def _billing_reason_from_events(events: list[dict[str, object]]) -> str | None:
    for event in events:
        for obj in _walk_dicts(event):
            code = str(obj.get("code") or obj.get("type") or "").lower()
            if code in ("insufficient_quota", "billing_hard_limit_reached", "spend_control_reached"):
                msg = obj.get("message")
                return str(msg).strip() if isinstance(msg, str) and msg.strip() else code
            if obj.get("spend_control_reached") is True:
                return "spend_control_reached"
    return None


_MAX_DIAG_DEPTH = 64


def service_diagnostics(value: object) -> list[str]:
    """Keep provider error structure for quota_parser, with raw strings for configured patterns."""
    parts: list[str] = []

    def transport(item: object, depth: int = 0) -> object:
        if depth >= _MAX_DIAG_DEPTH:
            return None
        if isinstance(item, dict):
            if "role" in item or "content" in item:
                return None
            # Keep the exact hierarchy, including nested reset timestamps. A false
            # boolean must not become a billing signal via its serialized key.
            return {k: transport(v, depth + 1) for k, v in item.items()
                    if k not in ("choices", "output", "output_text", "response", "usage", "prompt", "messages",
                                 "request_id", "requestId", "trace_id", "traceId", "id")
                    and (k != "spend_control_reached" or v is True)}
        if isinstance(item, list):
            return [transport(v, depth + 1) for v in item]
        if isinstance(item, str) and item:
            parts.append(item)
        return item

    data = transport(value)
    if isinstance(data, (list, dict)) and data:
        parts.append(json.dumps(data, ensure_ascii=False))
    return parts


def has_billing_exhaustion_signal(text: str, http_status: int | None = None) -> bool:
    """Return True when HTTP status or response text indicates hard balance/quota exhaustion."""
    if http_status == 402:
        return True
    if not text:
        return False
    if _BILLING_EXHAUSTION_RE.search(text):
        return True
    events = list(_iter_json_objects(text))
    if _billing_reason_from_events(events) is not None:
        return True
    # Google 对按分钟的限额也用这句话。给了重试秒数的是冷却，不是欠费。
    return "exceeded your current quota" in text.lower() and not (
        parse_google_retry_delay_seconds(text) or parse_relative_duration_seconds(text))


def _is_reliable_provider(
    provider_name: str,
    provider_type: str,
    base_url: str,
    headers: Mapping[str, str],
) -> bool:
    name = provider_name.lower()
    if name in RELIABLE_RESET_PROVIDERS:
        return True
    if name.startswith(("agy", "gemini", "dsh")):
        return False
    if name.startswith(("claude", "codex", "anthropic", "openai")):
        return True
    if provider_type == "http":
        url = base_url.lower()
        if "anthropic" in url or "api.openai.com" in url:
            return True
        if any(key in headers for key in (*_ANTHROPIC_RESET_HEADERS, *_OPENAI_RESET_HEADERS)):
            return True
    return False


def _clean_summary(text: str) -> str:
    for line in reversed(text.splitlines()):
        cleaned = line.strip()
        if cleaned:
            return cleaned[:240]
    return ""


def _extract_claude_signal(events: list[dict[str, object]], combined: str, *, now: float) -> tuple[float | None, str]:
    reset_at: float | None = None
    summary = ""
    for event in reversed(events):
        if event.get("type") == "rate_limit_event" and isinstance(info := event.get("rate_limit_info"), dict):
            status = str(info.get("status", "")).lower()
            if status in ("allowed", "ok"):
                continue
            parsed = parse_iso_or_epoch_timestamp(info.get("resetsAt"))
            if parsed is not None and parsed > now:
                reset_at = parsed
                rate_type = str(info.get("rateLimitType") or "").strip()
                summary = f"{rate_type} limit" if rate_type else "claude rate limit"
                break
    if reset_at is None:
        for event in events:
            for obj in _walk_dicts(event):
                parsed = parse_iso_or_epoch_timestamp(obj.get("resetsAt"))
                if parsed is not None and parsed > now:
                    reset_at = parsed
                    break
            if reset_at is not None:
                break
    if reset_at is None and (m := _RESETS_AT_TEXT_RE.search(combined)):
        parsed = parse_iso_or_epoch_timestamp(m.group(1))
        if parsed is not None and parsed > now:
            reset_at = parsed
    return reset_at, summary


def _is_window_exhausted(raw: Mapping[str, object]) -> bool:
    if (used := _finite_number(raw.get("used_percent"))) is not None:
        return used >= 100.0
    if (used := _finite_number(raw.get("used_fraction"))) is not None:
        return used >= 1.0
    if (rem := _finite_number(raw.get("remaining_percent"))) is not None:
        return rem <= 0.0
    if (rem := _finite_number(raw.get("remaining_fraction"))) is not None:
        return rem <= 0.0
    rem = _remaining_percent(raw)
    return rem is not None and rem <= 0.0


def _extract_codex_signal(
    events: list[dict[str, object]], combined: str, *, now: float,
) -> tuple[float | None, float | None, str]:
    reset_at: float | None = None
    exhausted_reset: float | None = None
    exhausted_summary = ""
    fallback_reset: float | None = None
    fallback_summary = ""
    saw_exhausted_window = False
    retry_after: float | None = None
    summary = ""
    for event in reversed(events):
        for obj in _walk_dicts(event):
            if "retry_after_timestamp" in obj:
                parsed = parse_iso_or_epoch_timestamp(obj.get("retry_after_timestamp"))
                if parsed is not None and parsed > now:
                    reset_at = parsed if reset_at is None else max(reset_at, parsed)
                    summary = str(obj.get("message") or summary or "codex usage limit").strip()
            rate_limits = obj.get("rate_limits")
            if isinstance(rate_limits, dict):
                for bucket_name in ("primary", "secondary"):
                    bucket = rate_limits.get(bucket_name)
                    if not isinstance(bucket, dict):
                        continue
                    exhausted = _is_window_exhausted(bucket)
                    if exhausted:
                        saw_exhausted_window = True
                    raw_reset = bucket.get("resets_at") if bucket.get("resets_at") is not None else bucket.get("resetsAt")
                    parsed = parse_iso_or_epoch_timestamp(raw_reset)
                    if parsed is None or parsed <= now:
                        continue
                    if exhausted:
                        if exhausted_reset is None or parsed > exhausted_reset:
                            exhausted_reset = parsed
                            exhausted_summary = f"codex {bucket_name} rate limit"
                    elif fallback_reset is None or parsed > fallback_reset:
                        fallback_reset = parsed
                        fallback_summary = f"codex {bucket_name} rate limit"
    selected_limit_reset = exhausted_reset if saw_exhausted_window else fallback_reset
    selected_limit_summary = exhausted_summary if saw_exhausted_window else fallback_summary
    if selected_limit_reset is not None:
        reset_at = selected_limit_reset if reset_at is None else max(reset_at, selected_limit_reset)
        summary = summary or selected_limit_summary
    if reset_at is None and (m := _RETRY_AFTER_TS_TEXT_RE.search(combined)):
        parsed = parse_iso_or_epoch_timestamp(m.group(1) or m.group(2))
        if parsed is not None and parsed > now:
            reset_at = parsed
    if reset_at is None and not saw_exhausted_window and (m := _RESETS_AT_TEXT_RE.search(combined)):
        parsed = parse_iso_or_epoch_timestamp(m.group(1))
        if parsed is not None and parsed > now:
            reset_at = parsed
    retry_after = parse_relative_duration_seconds(combined)
    if reset_at is None and retry_after is not None and retry_after > 0:
        reset_at = now + retry_after
    return reset_at, retry_after, summary


def parse_quota_signal(
    provider_name: str,
    *,
    provider_type: str = "cli",
    base_url: str = "",
    stdout: str = "",
    stderr: str = "",
    headers: Mapping[str, str] | None = None,
    http_status: int | None = None,
    now: float | None = None,
) -> QuotaInfo:
    """Parse rate-limit cooldown, deterministic reset timestamp, and billing exhaustion."""
    now_ts = time.time() if now is None else float(now)
    lowered_headers = {str(k).lower(): str(v) for k, v in (headers or {}).items()}
    combined = "\n".join(part for part in (stderr, stdout) if part).strip()
    events = list(_iter_json_objects(combined))

    if has_billing_exhaustion_signal(combined, http_status=http_status):
        reason = _billing_reason_from_events(events) or _clean_summary(stderr or stdout) or "billing quota exhausted"
        return QuotaInfo(
            quota_kind="billing_exhausted",
            reset_at=None,
            retry_after_sec=None,
            reliable_reset=False,
            summary=reason[:240],
        )

    reliable_provider = _is_reliable_provider(provider_name, provider_type, base_url, lowered_headers)
    name = provider_name.lower()
    reset_at: float | None = None
    retry_after_sec: float | None = None
    reliable_reset = False
    summary = ""

    # 1. HTTP response headers (Anthropic ISO-8601 resets, OpenAI Go durations, standard Retry-After).
    anthropic_resets = [
        ts
        for header in _ANTHROPIC_RESET_HEADERS
        if header in lowered_headers and (ts := parse_iso_or_epoch_timestamp(lowered_headers[header])) is not None
        if ts > now_ts
    ]
    if anthropic_resets:
        reset_at = max(anthropic_resets)
        reliable_reset = True

    if reset_at is None:
        openai_secs: dict[str, float] = {}
        for header in _OPENAI_RESET_HEADERS:
            raw_val = lowered_headers.get(header)
            if not raw_val:
                continue
            sec = parse_go_duration_seconds(raw_val)
            if sec is not None:
                openai_secs[header] = sec
        if openai_secs:
            lowered_body = combined.lower()
            chosen: float | None = None
            if "token" in lowered_body and "x-ratelimit-reset-tokens" in openai_secs:
                chosen = openai_secs["x-ratelimit-reset-tokens"]
            elif ("request" in lowered_body or "rpm" in lowered_body or "rpd" in lowered_body) and "x-ratelimit-reset-requests" in openai_secs:
                chosen = openai_secs["x-ratelimit-reset-requests"]
            else:
                chosen = max(openai_secs.values())
            retry_after_sec = chosen
            reset_at = now_ts + chosen
            reliable_reset = True

    if "retry-after" in lowered_headers:
        ra_sec = _parse_http_retry_after(lowered_headers["retry-after"], now=now_ts)
        if ra_sec is not None:
            retry_after_sec = ra_sec
            if reset_at is None and reliable_provider and ra_sec > 0:
                reset_at = now_ts + ra_sec
                reliable_reset = True

    # 2. CLI structured JSONL & error text by provider family.
    if reset_at is None and (name.startswith("claude") or any(e.get("type") == "rate_limit_event" for e in events)):
        claude_reset, claude_summary = _extract_claude_signal(events, combined, now=now_ts)
        if claude_reset is not None:
            reset_at = claude_reset
            reliable_reset = True
        summary = claude_summary or summary

    if reset_at is None and (name.startswith("codex") or "retry_after_timestamp" in combined or "rate_limits" in combined):
        codex_reset, codex_retry, codex_summary = _extract_codex_signal(events, combined, now=now_ts)
        if codex_reset is not None:
            reset_at = codex_reset
            reliable_reset = True
        if retry_after_sec is None and codex_retry is not None:
            retry_after_sec = codex_retry
        summary = codex_summary or summary

    # 3. Google RPC RetryInfo (countdown-only, never marks reliable_reset for cross-hour sleep).
    if retry_after_sec is None:
        google_delay = parse_google_retry_delay_seconds(combined)
        if google_delay is not None:
            retry_after_sec = google_delay

    # 4. Generic relative duration fallback.
    if retry_after_sec is None:
        rel = parse_relative_duration_seconds(combined)
        if rel is not None:
            retry_after_sec = rel
            if reset_at is None and reliable_provider and rel > 0 and not name.startswith("claude"):
                reset_at = now_ts + rel
                reliable_reset = True

    # Keep summary concise and non-empty if we saw any error message.
    if not summary:
        summary = _clean_summary(stderr or stdout)

    return QuotaInfo(
        quota_kind="window_cooldown",
        reset_at=reset_at if reliable_reset else None,
        retry_after_sec=retry_after_sec,
        reliable_reset=reliable_reset,
        summary=summary[:240],
    )
