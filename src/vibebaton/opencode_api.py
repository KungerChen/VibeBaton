"""OpenCode Console & Inference API client, model catalog cache, and protocol router."""

from __future__ import annotations

import csv
import http.client
import io
import json
import math
import os
import re
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from . import studio_settings
from ._atomic_fs import atomic_replace, suppress_unlink
from .config import ProviderConfig
from .credentials import _read_local_credentials, default_credentials_path

OPENCODE_HOST = "opencode.ai"
OPENCODE_CONSOLE_BASE = "https://opencode.ai/console"
OPENCODE_INFERENCE_BASE = "https://opencode.ai/inference"
OPENCODE_GO_INFERENCE_BASE = "https://opencode.ai/inference/go"
OPENCODE_PROVIDER_ID = "opencode_http"
OPENCODE_API_KEY_ENV = "OPENCODE_API_KEY"
OPENCODE_SESSION_HEADER = "x-opencode-session"
SUPPORTED_CHAT_APIS = ("chat-completions", "messages", "responses")
_DEFAULT_GO_SESSION_ID = str(uuid.uuid4())
_CACHE_TTL_SEC = 600.0
_MAX_BYTES = 16 * 1024 * 1024
_EFFORT_ORDER = ("minimal", "low", "medium", "high", "xhigh", "max", "ultra")
_EFFORT_RANK = {name: idx for idx, name in enumerate(_EFFORT_ORDER)}

OPENCODE_HTTP_PROVIDER = ProviderConfig(
    name=OPENCODE_PROVIDER_ID,
    type="http",
    base_url=OPENCODE_INFERENCE_BASE,
    api_key_env=OPENCODE_API_KEY_ENV,
    max_concurrency=4,
    cooldown_backoff_sec=[15, 60, 180],
    rate_limit_regex=r"(rate.?limit|429|quota|temporarily unavailable|overloaded)",
)

_CACHE_LOCK = threading.Lock()
_MEMORY_CACHE: dict[tuple[str, bool], tuple[float, dict[str, object]]] = {}
_STDLIB_URLOPEN = urllib.request.urlopen


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[override]
        parts = urllib.parse.urlsplit(newurl)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            if fp is not None and hasattr(fp, "close"):
                fp.close()
            raise ValueError("OpenCode API redirected to an unsupported URL scheme.")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class OpenCodeApiError(RuntimeError):
    """Structured failure from an OpenCode Console or Inference endpoint."""

    def __init__(self, status_code: int, message: str, code: str = "") -> None:
        super().__init__(message)
        self.status_code = status_code
        self.message = message
        self.code = code


@dataclass(frozen=True)
class OpenCodeModel:
    id: str
    name: str
    canonical_id: str = ""
    provider_bucket: str = "opencode"
    recommended_api: str = "chat-completions"
    base_url: str = ""
    efforts: tuple[str, ...] = ()
    context_window: int | None = None
    max_output: int | None = None
    cost_input: float | None = None
    cost_output: float | None = None
    cost_cache_read: float | None = None
    go_monthly_usage: dict[str, float] = field(default_factory=dict)
    go_zdr: bool | None = None
    go_training: bool | None = None

    def to_dict(self) -> dict[str, object]:
        data = asdict(self)
        data["efforts"] = list(self.efforts)
        return data

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> OpenCodeModel:
        raw_efforts = data.get("efforts")
        efforts = tuple(str(e) for e in raw_efforts if isinstance(e, str)) if isinstance(raw_efforts, list) else ()
        raw_go = data.get("go_monthly_usage")
        go_monthly = (
            {str(k): float(v) for k, v in raw_go.items() if isinstance(v, (int, float)) and not isinstance(v, bool)}
            if isinstance(raw_go, Mapping)
            else {}
        )
        raw_base_url = str(data.get("base_url") or "").strip()
        return cls(
            id=str(data.get("id") or ""),
            name=str(data.get("name") or data.get("id") or ""),
            canonical_id=str(data.get("canonical_id") or ""),
            provider_bucket=str(data.get("provider_bucket") or "opencode"),
            recommended_api=str(data.get("recommended_api") or "chat-completions"),
            base_url=raw_base_url if _is_valid_opencode_base_url(raw_base_url) else "",
            efforts=efforts,
            context_window=_opt_int(data.get("context_window")),
            max_output=_opt_int(data.get("max_output")),
            cost_input=_opt_float(data.get("cost_input")),
            cost_output=_opt_float(data.get("cost_output")),
            cost_cache_read=_opt_float(data.get("cost_cache_read")),
            go_monthly_usage=go_monthly,
            go_zdr=data.get("go_zdr") if isinstance(data.get("go_zdr"), bool) else None,
            go_training=data.get("go_training") if isinstance(data.get("go_training"), bool) else None,
        )


def _opt_int(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _opt_float(value: object) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def is_opencode_url(base_url: str) -> bool:
    """Return True when ``base_url`` points at ``opencode.ai``."""
    try:
        host = (urllib.parse.urlsplit(base_url.strip()).hostname or "").lower()
    except ValueError:
        return False
    return host == OPENCODE_HOST or host.endswith(f".{OPENCODE_HOST}")


def _is_valid_opencode_base_url(base_url: str) -> bool:
    cleaned = base_url.strip()
    if not cleaned or not is_opencode_url(cleaned):
        return False
    try:
        return urllib.parse.urlsplit(cleaned).scheme == "https"
    except ValueError:
        return False


def is_opencode_go_url(base_url: str) -> bool:
    """Return True when ``base_url`` targets OpenCode Go inference routes."""
    if not is_opencode_url(base_url):
        return False
    try:
        path = urllib.parse.urlsplit(base_url.strip()).path.lower().rstrip("/")
    except ValueError:
        return False
    return path == "/inference/go" or path.startswith("/inference/go/")


def opencode_go_session_headers(
    base_url: str,
    existing_headers: Mapping[str, str] | None = None,
    *,
    session_id: str | None = None,
) -> dict[str, str]:
    """Return the required ``x-opencode-session`` header for OpenCode Go when absent."""
    if not is_opencode_go_url(base_url):
        return {}
    if existing_headers and any(
        k.lower() == OPENCODE_SESSION_HEADER and str(v).strip()
        for k, v in existing_headers.items()
    ):
        return {}
    sid = (session_id or "").strip() or _DEFAULT_GO_SESSION_ID
    return {OPENCODE_SESSION_HEADER: sid}


def resolve_opencode_api_key(credentials_path: Path | None = None) -> str | None:
    """Read ``OPENCODE_API_KEY`` from environment or local Studio credentials."""
    env_val = os.environ.get(OPENCODE_API_KEY_ENV)
    if env_val is not None:
        return env_val.strip() or None
    try:
        local = _read_local_credentials(default_credentials_path(credentials_path), (OPENCODE_API_KEY_ENV,))
    except (OSError, ValueError, RuntimeError):
        return None
    val = local.get(OPENCODE_API_KEY_ENV)
    return val.strip() or None if isinstance(val, str) else None


def is_free_model(model: OpenCodeModel) -> bool:
    """Return True when an OpenCode model is free-tier."""
    if model.cost_input is not None and model.cost_output is not None:
        return model.cost_input == 0.0 and model.cost_output == 0.0
    return model.id.lower().endswith("-free")


def cache_path(credentials_path: Path | None = None) -> Path:
    return default_credentials_path(credentials_path).parent / "opencode_models_cache.json"


def _sanitize(text: str, api_key: str | None) -> str:
    if not text or not api_key:
        return text
    return text.replace(api_key, "[redacted]")


def _http_get(
    url: str,
    api_key: str | None = None,
    *,
    timeout_sec: float = 15.0,
    accept: str = "application/json",
) -> bytes:
    headers = {"Accept": accept, "User-Agent": "VibeBaton/1.3"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    request = urllib.request.Request(url, method="GET")
    for name, value in headers.items():
        request.add_unredirected_header(name, value)
    open_fn = (
        urllib.request.build_opener(_SafeRedirectHandler()).open
        if urllib.request.urlopen is _STDLIB_URLOPEN
        else urllib.request.urlopen
    )
    try:
        with open_fn(request, timeout=timeout_sec) as response:
            raw = response.read(_MAX_BYTES + 1)
    except urllib.error.HTTPError as exc:
        with exc:
            body = exc.read(4096).decode("utf-8", errors="replace")
        code = ""
        msg = _sanitize(body.strip() or f"HTTP {exc.code}", api_key)
        try:
            parsed = json.loads(body)
        except (ValueError, RecursionError):
            parsed = None
        if isinstance(parsed, dict) and isinstance(err := parsed.get("error"), dict):
            code = str(err.get("code") or "")
            if isinstance(err.get("message"), str) and err["message"].strip():
                msg = _sanitize(err["message"].strip(), api_key)
        raise OpenCodeApiError(exc.code, msg, code=code) from None
    except (OSError, ValueError, http.client.HTTPException) as exc:
        raise OpenCodeApiError(502, _sanitize(str(exc), api_key)) from None
    if len(raw) > _MAX_BYTES:
        raise OpenCodeApiError(502, "OpenCode API response exceeded size limit")
    return raw


def _http_get_json(url: str, api_key: str | None = None, *, timeout_sec: float = 15.0) -> object:
    raw = _http_get(url, api_key, timeout_sec=timeout_sec, accept="application/json")
    try:
        return json.loads(raw)
    except (ValueError, RecursionError):
        raise OpenCodeApiError(502, "OpenCode API returned invalid JSON") from None


def _default_base_url(protocol: str, use_go: bool) -> str:
    prefix = OPENCODE_GO_INFERENCE_BASE if use_go else OPENCODE_INFERENCE_BASE
    if protocol == "messages":
        return f"{prefix}/anthropic/v1"
    return f"{prefix}/openai/v1"


def _sort_efforts(values: object) -> tuple[str, ...]:
    if not isinstance(values, list):
        return ()
    seen = dict.fromkeys(str(v).strip().lower() for v in values if isinstance(v, str) and v.strip())
    ordered = sorted((v for v in seen if v in _EFFORT_RANK), key=_EFFORT_RANK.__getitem__)
    extras = [v for v in seen if v not in _EFFORT_RANK]
    return tuple([*ordered, *extras])


def _parse_model_entry(item: Mapping[str, object], bucket: str, use_go: bool) -> OpenCodeModel | None:
    model_id = item.get("id")
    if not isinstance(model_id, str) or not model_id.strip():
        return None
    recommended = item.get("recommended_api")
    api_map = item.get("api")
    api_dict = api_map if isinstance(api_map, Mapping) else {}
    protocol = recommended if isinstance(recommended, str) and recommended in SUPPORTED_CHAT_APIS else ""
    if not protocol:
        for candidate in SUPPORTED_CHAT_APIS:
            if candidate in api_dict:
                protocol = candidate
                break
    if not protocol:
        if item.get("type") == "chat":
            protocol = "chat-completions"
        else:
            return None

    proto_entry = api_dict.get(protocol)
    base_url = ""
    if isinstance(proto_entry, Mapping) and isinstance(proto_entry.get("base_url"), str):
        base_url = proto_entry["base_url"].strip()
    if not _is_valid_opencode_base_url(base_url):
        base_url = _default_base_url(protocol, use_go)

    caps = item.get("capabilities")
    reasoning = caps.get("reasoning") if isinstance(caps, Mapping) else None
    efforts = _sort_efforts(reasoning.get("effort")) if isinstance(reasoning, Mapping) else ()

    limit = item.get("limit")
    ctx_limit = _opt_int(limit.get("context")) if isinstance(limit, Mapping) else None
    out_limit = _opt_int(limit.get("output")) if isinstance(limit, Mapping) else None

    cost = item.get("cost")
    text_cost = cost.get("text") if isinstance(cost, Mapping) else None
    cost_in = cost_out = cost_cache = None
    if isinstance(text_cost, Mapping):
        inp = text_cost.get("input")
        if isinstance(inp, Mapping):
            cost_in = _opt_float(inp.get("price"))
            cache = inp.get("cache")
            if isinstance(cache, Mapping):
                cost_cache = _opt_float(cache.get("read"))
        outp = text_cost.get("output")
        if isinstance(outp, Mapping):
            cost_out = _opt_float(outp.get("price"))

    go_info = item.get("go")
    go_monthly: dict[str, float] = {}
    go_zdr = go_training = None
    if isinstance(go_info, Mapping):
        raw_monthly = go_info.get("monthly_usage")
        if isinstance(raw_monthly, Mapping):
            go_monthly = {
                str(k): float(v)
                for k, v in raw_monthly.items()
                if isinstance(v, (int, float)) and not isinstance(v, bool)
            }
        if isinstance(go_info.get("zdr"), bool):
            go_zdr = go_info["zdr"]
        if isinstance(go_info.get("training"), bool):
            go_training = go_info["training"]

    return OpenCodeModel(
        id=model_id.strip(),
        name=str(item.get("name") or model_id).strip(),
        canonical_id=str(item.get("canonical_id") or "").strip(),
        provider_bucket=bucket,
        recommended_api=protocol,
        base_url=base_url,
        efforts=efforts,
        context_window=ctx_limit,
        max_output=out_limit,
        cost_input=cost_in,
        cost_output=cost_out,
        cost_cache_read=cost_cache,
        go_monthly_usage=go_monthly,
        go_zdr=go_zdr,
        go_training=go_training,
    )


def _read_disk_cache(path: Path) -> dict[str, object]:
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return {}
    return doc if isinstance(doc, dict) else {}


def _write_disk_cache(path: Path, doc: Mapping[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp: Path | None = None
    try:
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False, suffix=".tmp") as handle:
            tmp = Path(handle.name)
            json.dump(doc, handle, ensure_ascii=False, indent=2)
        atomic_replace(tmp, path)
    except BaseException:
        suppress_unlink(tmp)
        raise


def _parse_cached_bucket(doc: Mapping[str, object], bucket: str) -> list[OpenCodeModel]:
    section = doc.get(bucket)
    if not isinstance(section, Mapping):
        return []
    raw_models = section.get("models")
    if not isinstance(raw_models, list):
        return []
    models: list[OpenCodeModel] = []
    for row in raw_models:
        if isinstance(row, Mapping):
            parsed = OpenCodeModel.from_dict(row)
            if parsed.id:
                models.append(parsed)
    return models


def load_cached_models(
    *,
    use_go: bool,
    credentials_path: Path | None = None,
) -> list[OpenCodeModel]:
    """Load cached OpenCode chat models for ``use_go`` without performing network I/O."""
    bucket = "opencode-go" if use_go else "opencode"
    return _parse_cached_bucket(_read_disk_cache(cache_path(credentials_path)), bucket)


def load_cached_models_pair(
    *,
    credentials_path: Path | None = None,
) -> tuple[list[OpenCodeModel], list[OpenCodeModel]]:
    """Load both ``(go_models, std_models)`` from ``opencode_models_cache.json`` in a single read."""
    doc = _read_disk_cache(cache_path(credentials_path))
    return _parse_cached_bucket(doc, "opencode-go"), _parse_cached_bucket(doc, "opencode")


_DEFAULT_CACHE_PATH = cache_path
_DEFAULT_LOAD_CACHED_MODELS = load_cached_models
_DEFAULT_LOAD_CACHED_MODELS_PAIR = load_cached_models_pair


def load_cache_timestamp(*, use_go: bool, credentials_path: Path | None = None) -> float | None:
    bucket = "opencode-go" if use_go else "opencode"
    section = _read_disk_cache(cache_path(credentials_path)).get(bucket)
    if isinstance(section, Mapping):
        return _opt_float(section.get("cached_at"))
    return None


def fetch_me(api_key: str, *, timeout_sec: float = 15.0) -> dict[str, object]:
    """Call ``GET /console/api/v2/me`` to inspect workspace, role, and granted scopes."""
    data = _http_get_json(f"{OPENCODE_CONSOLE_BASE}/api/v2/me", api_key, timeout_sec=timeout_sec)
    if not isinstance(data, dict):
        raise OpenCodeApiError(502, "Invalid response from OpenCode /api/v2/me")
    return data


def fetch_models(
    api_key: str | None,
    *,
    use_go: bool,
    credentials_path: Path | None = None,
    force_refresh: bool = False,
    timeout_sec: float = 15.0,
) -> dict[str, object]:
    """Fetch OpenCode chat models for Go or non-Go mode and cache them locally."""
    bucket = "opencode-go" if use_go else "opencode"
    path = cache_path(credentials_path)
    key = (str(path), use_go)
    now = time.time()

    if not force_refresh:
        with _CACHE_LOCK:
            mem = _MEMORY_CACHE.get(key)
            if mem is not None and (now - mem[0]) < _CACHE_TTL_SEC:
                return dict(mem[1])
        disk = _read_disk_cache(path).get(bucket)
        if isinstance(disk, Mapping):
            cached_at = _opt_float(disk.get("cached_at"))
            raw_models = disk.get("models")
            if cached_at is not None and (now - cached_at) < _CACHE_TTL_SEC and isinstance(raw_models, list):
                payload = {
                    "use_go": use_go,
                    "provider_bucket": bucket,
                    "source": disk.get("source", "cache"),
                    "cached_at": cached_at,
                    "models": list(raw_models),
                }
                with _CACHE_LOCK:
                    _MEMORY_CACHE[key] = (cached_at, payload)
                return payload

    parsed_models: list[OpenCodeModel] = []
    sibling_bucket = "opencode" if use_go else "opencode-go"
    sibling_use_go = not use_go
    sibling_models: list[OpenCodeModel] = []
    source = "inference"

    if api_key:
        try:
            console_data = _http_get_json(f"{OPENCODE_CONSOLE_BASE}/api/v1/models", api_key, timeout_sec=timeout_sec)
            if isinstance(console_data, Mapping):
                if isinstance(provider_obj := console_data.get(bucket), Mapping):
                    raw_map = provider_obj.get("models")
                    if isinstance(raw_map, Mapping):
                        for entry in raw_map.values():
                            if isinstance(entry, Mapping):
                                model = _parse_model_entry(entry, bucket, use_go)
                                if model is not None:
                                    parsed_models.append(model)
                        source = "console"
                if isinstance(sibling_obj := console_data.get(sibling_bucket), Mapping):
                    sibling_map = sibling_obj.get("models")
                    if isinstance(sibling_map, Mapping):
                        for entry in sibling_map.values():
                            if isinstance(entry, Mapping):
                                model = _parse_model_entry(entry, sibling_bucket, sibling_use_go)
                                if model is not None:
                                    sibling_models.append(model)
        except OpenCodeApiError as exc:
            if exc.status_code == 401:
                raise

    if not parsed_models:
        inf_url = f"{OPENCODE_GO_INFERENCE_BASE}/v1/models" if use_go else f"{OPENCODE_INFERENCE_BASE}/v1/models"
        inf_data = _http_get_json(inf_url, api_key, timeout_sec=timeout_sec)
        if not isinstance(inf_data, Mapping) or not isinstance(rows := inf_data.get("data"), list):
            raise OpenCodeApiError(502, "OpenCode model list response is missing data")
        for row in rows:
            if isinstance(row, Mapping):
                model = _parse_model_entry(row, bucket, use_go)
                if model is not None:
                    parsed_models.append(model)
        source = "inference"

    serialized = [m.to_dict() for m in parsed_models]
    result_payload: dict[str, object] = {
        "use_go": use_go,
        "provider_bucket": bucket,
        "source": source,
        "cached_at": now,
        "models": serialized,
    }
    sibling_payload: dict[str, object] | None = None
    if sibling_models:
        sibling_payload = {
            "use_go": sibling_use_go,
            "provider_bucket": sibling_bucket,
            "source": "console",
            "cached_at": now,
            "models": [m.to_dict() for m in sibling_models],
        }
    with _CACHE_LOCK:
        disk_doc = _read_disk_cache(path)
        disk_doc[bucket] = result_payload
        if sibling_payload is not None:
            disk_doc[sibling_bucket] = sibling_payload
        try:
            _write_disk_cache(path, disk_doc)
        except OSError:
            pass
        _MEMORY_CACHE[key] = (now, result_payload)
        if sibling_payload is not None:
            _MEMORY_CACHE[(str(path), sibling_use_go)] = (now, sibling_payload)
    return result_payload


def resolve_opencode_target(
    model: str,
    *,
    base_url: str = OPENCODE_INFERENCE_BASE,
    credentials_path: Path | None = None,
) -> tuple[str, str]:
    """Return ``(protocol, effective_base_url)`` for an OpenCode model ID."""
    cleaned = base_url.strip().rstrip("/")
    path_lower = urllib.parse.urlsplit(cleaned).path.lower()
    if "/inference/go" in path_lower:
        use_go = True
    elif "/inference/openai" in path_lower or "/inference/anthropic" in path_lower:
        use_go = False
    else:
        use_go = studio_settings.load_opencode_use_go(default_credentials_path(credentials_path))

    bare_model = model.partition("@")[0].strip()
    for entry in load_cached_models(use_go=use_go, credentials_path=credentials_path):
        if entry.id == bare_model:
            resolved_url = entry.base_url.strip()
            if not _is_valid_opencode_base_url(resolved_url):
                resolved_url = _default_base_url(entry.recommended_api, use_go)
            return entry.recommended_api, resolved_url

    lower = bare_model.lower()
    if lower.startswith(("claude-", "qwen")):
        protocol = "messages"
    elif re.match(r"^(gpt-|o[134](?:-|$)|codex-)", lower):
        protocol = "responses"
    else:
        protocol = "chat-completions"
    return protocol, _default_base_url(protocol, use_go)


def _clean_csv_cell(value: object) -> str:
    text = str(value or "").strip()
    if len(text) >= 2 and text[0] == "'" and text[1] in ("=", "+", "-", "@"):
        return text[1:]
    return text


def _csv_int(value: object) -> int:
    try:
        return int(_clean_csv_cell(value) or "0")
    except ValueError:
        return 0


def _csv_float(value: object) -> float:
    try:
        return float(_clean_csv_cell(value) or "0")
    except ValueError:
        return 0.0


def fetch_go_quota(api_key: str) -> dict[str, object]:
    """Go reports percent used per rolling, weekly and monthly limit, shared across models."""
    data = _http_get_json(f"{OPENCODE_GO_INFERENCE_BASE}/v1/usage", api_key, timeout_sec=6.0)
    usage = data.get("usage") if isinstance(data, dict) else None
    meters: list[tuple[float, float]] = []
    blocked: list[float] = []
    if isinstance(usage, dict):
        for name in ("rolling", "weekly", "monthly"):
            meter = usage.get(name)
            if not isinstance(meter, dict) or meter.get("status") not in ("ok", "rate-limited"):
                continue
            used = meter.get("percent")
            if type(used) not in (int, float) or not 0 <= used <= 100:
                continue
            try:
                reset = datetime.fromisoformat(str(meter.get("resetsAt")).replace("Z", "+00:00"))
                if reset.tzinfo is None or reset.timestamp() <= time.time():
                    continue
            except (ValueError, OSError, OverflowError):
                continue
            limited = meter["status"] == "rate-limited"
            meters.append((0 if limited else 100 - used, reset.timestamp()))
            if limited:
                blocked.append(reset.timestamp())
    if not meters:
        raise OpenCodeApiError(502, "OpenCode Go did not report a valid usage window")
    remaining, reset_at = min(meters)
    return {"remaining_percent": remaining, "reset_at": max(blocked, default=reset_at),
            "cooldown_until": max(blocked, default=None), "provider_label": "OpenCode Go"}


def fetch_console_quota(api_key: str) -> dict[str, object]:
    """Sum this UTC calendar month only. A successful empty policy list confirms no budget."""
    today = datetime.now(timezone.utc).date()
    data = fetch_usage_export(api_key, range_str="90d" if today.day == 31 else "30d", timeout_sec=6.0)
    days = data.get("by_day")
    rows = [row for row in days if isinstance(row, dict) and
            today.replace(day=1).isoformat() <= str(row.get("day")) <= today.isoformat()] if isinstance(days, list) else []
    cost = round(sum(row["cost_usd"] for row in rows), 6)
    if not math.isfinite(cost):
        raise OpenCodeApiError(502, "Invalid Console usage total")
    result: dict[str, object] = {
        "monthly_cost_usd": cost, "requests": sum(row["requests"] for row in rows),
        "provider_label": "OpenCode", "unlimited": False,
    }
    try:
        policies = fetch_budget_policies(api_key, timeout_sec=6.0)
    except OpenCodeApiError:
        return result  # Usage and budget policy reads require separate Console scopes.
    result["unlimited"] = not policies
    # A model-filtered or per-member budget cannot be compared with the workspace total.
    limits = []
    for policy in policies:
        if policy.get("audience") != {"mode": "workspace"} or not isinstance(policy.get("rules"), list):
            continue
        for rule in policy["rules"]:
            if not isinstance(rule, dict) or rule.get("kind") != "budget" or rule.get("period") != "month":
                continue
            limit = rule.get("limitDollars")
            if (rule.get("per", "set") == "set" and not rule.get("selector") and not rule.get("endsAt")
                    and type(limit) in (int, float) and math.isfinite(limit) and limit >= 0):
                limits.append(limit)
    if limits:
        limit = min(limits)
        result["remaining_percent"] = max(0, min(100, round((limit - cost) * 100 / limit))) if limit else 0
        result["reset_at"] = datetime(today.year + today.month // 12, today.month % 12 + 1, 1,
                                      tzinfo=timezone.utc).timestamp()
    return result


def fetch_usage_export(
    api_key: str,
    *,
    range_str: str = "30d",
    timeout_sec: float = 20.0,
) -> dict[str, object]:
    """Fetch and aggregate ``GET /console/api/v2/usage/export?range=...`` CSV."""
    if range_str not in ("7d", "30d", "90d"):
        raise ValueError("range must be 7d, 30d, or 90d")
    raw = _http_get(
        f"{OPENCODE_CONSOLE_BASE}/api/v2/usage/export?range={range_str}",
        api_key,
        timeout_sec=timeout_sec,
        accept="text/csv",
    )
    text = raw.decode("utf-8", errors="replace")
    reader = csv.DictReader(io.StringIO(text))

    total_requests = total_in = total_out = total_cache_read = total_cache_write = 0
    total_cost = 0.0
    by_provider: dict[str, dict[str, object]] = {}
    by_model: dict[tuple[str, str], dict[str, object]] = {}
    by_day: dict[str, dict[str, object]] = {}

    for row in reader:
        if not isinstance(row, dict):
            continue
        day = _clean_csv_cell(row.get("day"))
        provider = _clean_csv_cell(row.get("provider")) or "unknown"
        model = _clean_csv_cell(row.get("model")) or "unknown"
        reqs = _csv_int(row.get("requests"))
        in_tok = _csv_int(row.get("input_tokens"))
        out_tok = _csv_int(row.get("output_tokens"))
        cache_r = _csv_int(row.get("cache_read_tokens"))
        cache_w = _csv_int(row.get("cache_write_5m_tokens")) + _csv_int(row.get("cache_write_1h_tokens"))
        cost = _csv_float(row.get("cost_usd"))

        total_requests += reqs
        total_in += in_tok
        total_out += out_tok
        total_cache_read += cache_r
        total_cache_write += cache_w
        total_cost += cost

        prov_bucket = by_provider.setdefault(provider, {
            "provider": provider,
            "requests": 0,
            "input_tokens": 0,
            "output_tokens": 0,
            "cache_read_tokens": 0,
            "cost_usd": 0.0,
        })
        prov_bucket["requests"] = int(prov_bucket["requests"]) + reqs
        prov_bucket["input_tokens"] = int(prov_bucket["input_tokens"]) + in_tok
        prov_bucket["output_tokens"] = int(prov_bucket["output_tokens"]) + out_tok
        prov_bucket["cache_read_tokens"] = int(prov_bucket["cache_read_tokens"]) + cache_r
        prov_bucket["cost_usd"] = round(float(prov_bucket["cost_usd"]) + cost, 6)

        model_bucket = by_model.setdefault((provider, model), {
            "provider": provider,
            "model": model,
            "requests": 0,
            "input_tokens": 0,
            "output_tokens": 0,
            "cache_read_tokens": 0,
            "cost_usd": 0.0,
        })
        model_bucket["requests"] = int(model_bucket["requests"]) + reqs
        model_bucket["input_tokens"] = int(model_bucket["input_tokens"]) + in_tok
        model_bucket["output_tokens"] = int(model_bucket["output_tokens"]) + out_tok
        model_bucket["cache_read_tokens"] = int(model_bucket["cache_read_tokens"]) + cache_r
        model_bucket["cost_usd"] = round(float(model_bucket["cost_usd"]) + cost, 6)

        if day:
            day_bucket = by_day.setdefault(day, {"day": day, "requests": 0, "cost_usd": 0.0})
            day_bucket["requests"] = int(day_bucket["requests"]) + reqs
            day_bucket["cost_usd"] = round(float(day_bucket["cost_usd"]) + cost, 6)

    models_sorted = sorted(
        by_model.values(),
        key=lambda item: (-float(item["cost_usd"]), -int(item["requests"]), str(item["model"])),
    )
    providers_sorted = sorted(
        by_provider.values(),
        key=lambda item: (-float(item["cost_usd"]), -int(item["requests"]), str(item["provider"])),
    )
    days_sorted = sorted(by_day.values(), key=lambda item: str(item["day"]), reverse=True)
    return {
        "range": range_str,
        "totals": {
            "requests": total_requests,
            "input_tokens": total_in,
            "output_tokens": total_out,
            "cache_read_tokens": total_cache_read,
            "cache_write_tokens": total_cache_write,
            "cost_usd": round(total_cost, 6),
        },
        "by_provider": providers_sorted,
        "by_model": models_sorted,
        "by_day": days_sorted,
    }


def fetch_budget_policies(api_key: str, *, timeout_sec: float = 15.0) -> list[dict[str, object]]:
    """Fetch ``GET /console/api/v2/budget-policies``."""
    data = _http_get_json(f"{OPENCODE_CONSOLE_BASE}/api/v2/budget-policies", api_key, timeout_sec=timeout_sec)
    if isinstance(data, list):
        return [item for item in data if isinstance(item, dict)]
    if isinstance(data, dict) and isinstance(policies := data.get("policies"), list):
        return [item for item in policies if isinstance(item, dict)]
    if isinstance(data, dict) and isinstance(rows := data.get("data"), list):
        return [item for item in rows if isinstance(item, dict)]
    raise OpenCodeApiError(502, "Invalid OpenCode budget policy response")
