"""Local Studio assistant settings and persisted endpoint capability results."""

from __future__ import annotations

import json
import os
import tempfile
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from pathlib import Path
from time import monotonic, sleep
from typing import Literal, Self, cast
from urllib.parse import urlsplit

from .case_export import _replace_secrets
from .credentials import authentication_header_values
from .studio_storage import data_dir


AssistantMode = Literal["default", "cli", "api"]


@dataclass
class CliConfig:
    provider: str = ""
    model: str = ""
    effort: str | None = None


@dataclass
class ApiConfig:
    """An endpoint or a named HTTP provider, with optional non-secret headers."""

    source: str = "custom"
    base_url: str = ""
    model: str = ""
    effort: str | None = None
    headers: dict[str, str] = field(default_factory=dict)


@dataclass
class CustomEndpoint:
    """The one OpenAI-compatible service the user adds; choosing another provider leaves it set up."""

    base_url: str = ""
    headers: dict[str, str] = field(default_factory=dict)
    # Typed by hand when the service cannot list its models.
    models: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class ProbeResult:
    """Capabilities verified for one endpoint and model.

    ``plain`` checks a normal reply, ``sse_text`` checks streamed text, and
    ``tools`` and ``stream_tools`` check complete tool round trips in their
    respective modes. ``timestamp`` is an ISO 8601 UTC string. Supply a short
    ``reason`` with provider-specific secrets already removed. Known token
    formats are redacted locally without consulting the credentials store.
    """

    plain: bool
    sse_text: bool
    tools: bool
    stream_tools: bool
    timestamp: str
    reason: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "reason", _replace_secrets(self.reason, ())[0])


@dataclass
class AdvancedConfig:
    """Context windows accept 1 to 10,000,000 tokens, tool caps 1 to 1,000 calls,
    message lengths 1 to 1,000,000 characters, idle times 1 to 720 hours,
    and memory injection limits 0 to 20,000 characters. The compaction ratio
    is strictly between 0 and 1.
    """

    context_window_tokens: int = 128_000
    compact_ratio: float = 0.8
    tool_call_cap: int = 50
    max_message_chars: int = 100_000
    session_idle_hours: int = 24
    memory_inject_chars: int = 3_000


@dataclass
class AssistantConfig:
    mode: AssistantMode = "default"
    cli: CliConfig = field(default_factory=CliConfig)
    api: ApiConfig = field(default_factory=ApiConfig)
    custom: CustomEndpoint = field(default_factory=CustomEndpoint)
    probes: dict[tuple[str, str], ProbeResult] = field(default_factory=dict)
    advanced: AdvancedConfig = field(default_factory=AdvancedConfig)
    show_thinking: bool = False

    @classmethod
    def from_dict(cls, document: Mapping[str, object]) -> Self:
        """Read known fields from a JSON object, falling back field by field."""
        mode = document.get("mode")
        cli = _object(document.get("cli"))
        api = _object(document.get("api"))
        uses_custom = (_text(api.get("source")) or "custom") == "custom"
        # Files written before the endpoint had its own section keep it in the selection.
        custom = _object(document.get("custom")) or (api if uses_custom else {})
        address = custom if uses_custom else api
        names = custom.get("models")
        return cls(
            mode=cast(AssistantMode, mode) if mode in ("default", "cli", "api") else "default",
            cli=CliConfig(
                provider=_text(cli.get("provider")),
                model=_text(cli.get("model")),
                effort=_text(cli.get("effort")) or None,
            ),
            api=ApiConfig(
                source=_text(api.get("source")) or "custom",
                base_url=_non_secret_url(address.get("base_url")),
                model=_text(api.get("model")),
                effort=_text(api.get("effort")) or None,
                headers=_non_secret_headers(address.get("headers")),
            ),
            custom=CustomEndpoint(
                base_url=_non_secret_url(custom.get("base_url")),
                headers=_non_secret_headers(custom.get("headers")),
                models=[name for name in names if isinstance(name, str) and name.strip()][:50]
                if isinstance(names, list) else [],
            ),
            probes=_read_probes(document.get("probes")),
            advanced=_read_advanced(_object(document.get("advanced"))),
            show_thinking=document.get("show_thinking") is True,
        )

    def to_dict(self) -> dict[str, object]:
        """Return the JSON document, with probes grouped by base URL then model."""
        api = asdict(self.api)
        api["base_url"] = _non_secret_url(self.api.base_url)
        api["headers"] = _non_secret_headers(self.api.headers)
        probes: dict[str, dict[str, dict[str, object]]] = {}
        for (base_url, model), probe in self.probes.items():
            if _non_secret_url(base_url) and model:
                probes.setdefault(base_url, {})[model] = asdict(probe)
        custom = asdict(self.custom)
        custom["base_url"] = _non_secret_url(self.custom.base_url)
        custom["headers"] = _non_secret_headers(self.custom.headers)
        return {
            "mode": self.mode,
            "cli": asdict(self.cli),
            "api": api,
            **({"custom": custom} if custom["base_url"] else {}),
            "probes": probes,
            "advanced": asdict(_read_advanced(asdict(self.advanced))),
            "show_thinking": bool(self.show_thinking),
        }


def _object(value: object) -> Mapping[str, object]:
    return value if isinstance(value, Mapping) else {}


def _text(value: object) -> str:
    return value if isinstance(value, str) else ""


def _non_secret_url(value: object) -> str:
    url = _text(value)
    try:
        has_user_info = urlsplit(url).username is not None
    except ValueError:
        return ""
    return url if not has_user_info and not _replace_secrets(url, ())[1] else ""


def _non_secret_headers(value: object) -> dict[str, str]:
    return {
        name: header for name, header in _object(value).items()
        if isinstance(header, str)
        and not authentication_header_values({name: header})
        and not _replace_secrets(header, ())[1]
    }


def _read_probes(value: object) -> dict[tuple[str, str], ProbeResult]:
    probes = {}
    for base_url, models in _object(value).items():
        if not _non_secret_url(base_url):
            continue
        for model, record in _object(models).items():
            fields = _object(record)
            timestamp = _text(fields.get("timestamp"))
            if model and timestamp:
                probes[base_url, model] = ProbeResult(
                    plain=fields.get("plain") is True,
                    sse_text=fields.get("sse_text") is True,
                    tools=fields.get("tools") is True,
                    stream_tools=fields.get("stream_tools") is True,
                    timestamp=timestamp,
                    reason=_text(fields.get("reason")),
                )
    return probes


def _bounded_int(value: object, maximum: int, default: int, *, minimum: int = 1) -> int:
    if isinstance(value, int) and not isinstance(value, bool) and minimum <= value <= maximum:
        return value
    return default


def _read_advanced(fields: Mapping[str, object]) -> AdvancedConfig:
    defaults = AdvancedConfig()
    ratio = fields.get("compact_ratio")
    return AdvancedConfig(
        context_window_tokens=_bounded_int(
            fields.get("context_window_tokens"), 10_000_000, defaults.context_window_tokens,
        ),
        compact_ratio=float(ratio) if isinstance(ratio, (int, float)) and 0 < ratio < 1 else defaults.compact_ratio,
        tool_call_cap=_bounded_int(fields.get("tool_call_cap"), 1_000, defaults.tool_call_cap),
        max_message_chars=_bounded_int(fields.get("max_message_chars"), 1_000_000, defaults.max_message_chars),
        session_idle_hours=_bounded_int(fields.get("session_idle_hours"), 720, defaults.session_idle_hours),
        memory_inject_chars=_bounded_int(
            fields.get("memory_inject_chars"), 20_000, defaults.memory_inject_chars, minimum=0,
        ),
    )


def _config_path(path: str | Path | None) -> Path:
    return Path(path) if path is not None else data_dir() / "assistant_config.json"


def load(path: str | Path | None = None) -> AssistantConfig:
    """Read the supplied path or the user-local file. Missing or invalid JSON uses defaults."""
    try:
        document = json.loads(_config_path(path).read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError, RecursionError):
        return AssistantConfig()
    return AssistantConfig.from_dict(_object(document))


def save(config: AssistantConfig, path: str | Path | None = None) -> None:
    """Write complete JSON beside the destination and install it with ``os.replace``."""
    document = json.dumps(config.to_dict(), ensure_ascii=False, allow_nan=False, indent=2)
    _write_atomic_text(_config_path(path), document + "\n")


def _write_atomic_text(destination: Path, text: str) -> None:
    """Publish a complete UTF-8 file and remove the temporary file on failure."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", newline="\n", dir=destination.parent, delete=False,
    )
    temporary_path = Path(temporary.name)
    try:
        with temporary:
            temporary.write(text)
            temporary.flush()
            os.fsync(temporary.fileno())
        deadline = monotonic() + 0.25
        while True:
            try:
                os.replace(temporary_path, destination)
                break
            except PermissionError as exc:
                # A Windows reader can briefly deny deletion of the old file.
                if getattr(exc, "winerror", None) not in (5, 32) or monotonic() >= deadline:
                    raise
                sleep(0.01)
    finally:
        temporary_path.unlink(missing_ok=True)
