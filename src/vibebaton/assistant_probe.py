"""Capability probes and pure channel-tier decisions for the Studio assistant."""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Final, Generic, Literal, Protocol, TypeVar

from .assistant_config import ApiConfig, AssistantConfig, AssistantMode, ProbeResult
from .assistant_transport import (
    ChatMessage,
    ContextTooLongError,
    TokenUsage,
    ToolCall,
    ToolSpec,
    TransportError,
    TransportResult,
    chat_completions,
)


ProbeCapability = Literal["plain", "sse_text", "tools", "stream_tools"]
ProbePhase = Literal["request", "tool_result"]
TierDecision = Literal[
    "query_on_demand_stream",
    "query_on_demand_typewriter",
    "page_only_stream",
    "page_only",
    "cli_page_only",
    "offline",
]
EndpointConfig = ApiConfig | AssistantConfig | Mapping[str, object]
HttpCandidate = ApiConfig | Mapping[str, object] | tuple[str, str] | tuple[str, str, str | None]
CliProvider = TypeVar("CliProvider")

QUERY_ON_DEMAND_STREAM: Final = "query_on_demand_stream"
QUERY_ON_DEMAND_TYPEWRITER: Final = "query_on_demand_typewriter"
PAGE_ONLY_STREAM: Final = "page_only_stream"
PAGE_ONLY: Final = "page_only"
CLI_PAGE_ONLY: Final = "cli_page_only"
OFFLINE: Final = "offline"

_PROBE_ARGUMENT = "capability-check"
_PROBE_VALUE = "vibebaton-probe-ok"
_PLAIN_PROMPT = "What is 2 + 2? Answer briefly."
_SSE_PROMPT = "Count from one to five, one number per line."
_TOOL_PROMPT = (
    f'Call probe_echo with the argument value set to "{_PROBE_ARGUMENT}". '
    "Then reply with the exact value from the tool result."
)
_PROBE_ECHO = ToolSpec(
    name="probe_echo",
    description="Return the fixed capability check result.",
    parameters={
        "type": "object",
        "properties": {"value": {"type": "string"}},
        "required": ["value"],
        "additionalProperties": False,
    },
)
_DEFAULT_TIMEOUT_SEC = 20.0
_HTTP_STATUS = re.compile(r"\bHTTP ([1-5][0-9]{2})\b", re.IGNORECASE)
_HTTP_FAILURE_REASONS = {
    401: "Authentication failed",
    402: "Quota exhausted or payment required",
    403: "Endpoint access forbidden",
    404: "Chat Completions address not found",
    405: "Chat Completions address rejected the request method",
    408: "The endpoint request timed out",
    429: "Rate limited or quota exhausted",
    504: "The endpoint request timed out",
}


class ProbeTransport(Protocol):
    """One Chat Completions turn, optionally delivering streamed text fragments."""

    def __call__(
        self,
        *,
        base_url: str,
        model: str,
        messages: Sequence[ChatMessage],
        api_key: str | None,
        headers: Mapping[str, str],
        effort: str | None,
        tools: Sequence[ToolSpec] | None,
        stream: bool,
        timeout_sec: float,
        on_delta: Callable[[str], None] | None,
    ) -> TransportResult: ...


@dataclass(frozen=True)
class ProbeCall:
    """One transport round trip made while probing, with its reported usage."""

    capability: ProbeCapability
    phase: ProbePhase
    ok: bool
    usage: TokenUsage | None = None
    reason: str = ""


@dataclass(frozen=True)
class ProbeOutcome(ProbeResult):
    """Probe results with diagnostics and usage from every attempted model turn."""

    effort_fallback: bool = False
    calls: tuple[ProbeCall, ...] = ()

    @property
    def ready(self) -> bool:
        """A successful plain answer is the prerequisite for every other capability."""
        return self.plain

    @property
    def record(self) -> ProbeResult:
        """The persisted shape expected by ``assistant_config.ProbeResult``."""
        return ProbeResult(
            plain=self.plain,
            sse_text=self.sse_text,
            tools=self.tools,
            stream_tools=self.stream_tools,
            timestamp=self.timestamp,
            reason=self.reason,
        )

    @property
    def usages(self) -> tuple[TokenUsage | None, ...]:
        """Usage for every attempted call, in order, so M2 can log each one."""
        return tuple(call.usage for call in self.calls)


@dataclass(frozen=True)
class DefaultChoice(Generic[CliProvider]):
    """The selected channel, its tier, and the inputs needed to use it."""

    mode: Literal["api", "cli", "offline"]
    api: ApiConfig | None = None
    cli: CliProvider | None = None
    probe: ProbeResult | None = None
    tier: TierDecision = OFFLINE

    @property
    def ready(self) -> bool:
        return self.mode != "offline"


class _ProbeSession:
    """Run probe calls against one endpoint and keep effort/fallback state."""

    def __init__(
        self,
        config: ApiConfig,
        api_key: str | None,
        transport: ProbeTransport,
        timeout_sec: float,
    ) -> None:
        self.config = config
        self.api_key = api_key
        self.transport = transport
        self.timeout_sec = timeout_sec
        self.effort = config.effort or None
        self.effort_fallback = False
        self.calls: list[ProbeCall] = []

    def request(
        self,
        capability: ProbeCapability,
        messages: Sequence[ChatMessage],
        *,
        phase: ProbePhase = "request",
        stream: bool = False,
        tools: Sequence[ToolSpec] | None = None,
        fragments: list[str] | None = None,
    ) -> TransportResult | None:
        def send(effort: str | None) -> TransportResult:
            if fragments is not None:
                fragments.clear()
            return self.transport(
                base_url=self.config.base_url,
                model=self.config.model,
                messages=messages,
                api_key=self.api_key,
                headers=dict(self.config.headers),
                effort=effort,
                tools=tools,
                stream=stream,
                timeout_sec=self.timeout_sec,
                on_delta=fragments.append if fragments is not None else None,
            )

        try:
            result = send(self.effort)
        except (TransportError, OSError) as error:
            retry = _effort_retry(error) if self.effort else None
            reason = _failure_reason(error)
            if retry is None:
                self.record_call(capability, phase, None, reason)
                return None

            if retry == "explicit":
                self.effort = None
                self.effort_fallback = True
                reason = "The endpoint rejected the explicit reasoning effort"
            self.record_call(capability, phase, None, f"{reason}, retrying without reasoning effort")
            try:
                result = send(None)
            except (TransportError, OSError) as retry_error:
                self.record_call(capability, phase, None, _failure_reason(retry_error))
                return None
            if not result.cancelled:
                self.effort = None
                self.effort_fallback = True

        if result.cancelled:
            self.record_call(capability, phase, result, "The probe request was cancelled")
            return None
        return result

    def record_call(
        self,
        capability: ProbeCapability,
        phase: ProbePhase,
        result: TransportResult | None,
        reason: str = "",
    ) -> None:
        self.calls.append(ProbeCall(
            capability=capability,
            phase=phase,
            ok=not reason,
            usage=result.usage if result is not None else None,
            reason=reason,
        ))


def _http_status(reason: str) -> int | None:
    match = _HTTP_STATUS.search(reason)
    return int(match[1]) if match else None


def _effort_retry(error: TransportError | OSError) -> Literal["explicit", "possible"] | None:
    if not isinstance(error, TransportError) or isinstance(error, ContextTooLongError):
        return None
    status = _http_status(error.reason)
    if status in _HTTP_FAILURE_REASONS:
        return None
    reason = error.reason.lower()
    if "reasoning_effort" in reason or "reasoning effort" in reason or "output_config" in reason:
        return "explicit"
    # The HTTP transport discards provider error bodies. For an ambiguous
    # validation failure, dropping effort is confirmed only if the retry returns.
    if status in (400, 422) or reason == "the model returned an error":
        return "possible"
    return None


def _failure_reason(error: TransportError | OSError) -> str:
    """Return a fixed diagnostic without copying provider text into probe results."""
    reason = error.reason.lower() if isinstance(error, TransportError) else ""
    if isinstance(error, TimeoutError) or "timed out" in reason:
        return "The endpoint request timed out"
    if isinstance(error, ConnectionRefusedError) or "connection refused" in reason:
        return "Connection refused"
    if isinstance(error, OSError) or reason == "network request failed":
        return "Could not reach the endpoint address"
    if "api base url" in reason:
        return "The API base URL must be an HTTP(S) URL with a host"
    if status := _http_status(reason):
        return f"{_HTTP_FAILURE_REASONS.get(status, 'Chat Completions request failed')} (HTTP {status})"
    if isinstance(error, ContextTooLongError):
        return "The probe exceeded the model's context window"
    return "The endpoint did not return a usable Chat Completions response"


def _endpoint_settings(config: EndpointConfig) -> ApiConfig:
    if isinstance(config, ApiConfig):
        return config
    if isinstance(config, AssistantConfig):
        return config.api
    nested = config.get("api")
    return AssistantConfig.from_dict({"api": nested if isinstance(nested, Mapping) else config}).api


def _probe_plain(session: _ProbeSession) -> bool:
    result = session.request("plain", [ChatMessage(role="user", content=_PLAIN_PROMPT)])
    if result is None:
        return False
    ok = bool(result.text.strip()) and not result.tool_calls
    reason = "" if ok else "The endpoint did not return a plain text answer"
    session.record_call("plain", "request", result, reason)
    return ok


def _probe_sse_text(session: _ProbeSession) -> bool:
    fragments: list[str] = []
    result = session.request(
        "sse_text",
        [ChatMessage(role="user", content=_SSE_PROMPT)],
        stream=True,
        fragments=fragments,
    )
    if result is None:
        return False
    ok = sum(bool(fragment) for fragment in fragments) >= 2 and (
        "".join(fragments) == result.text and bool(result.text.strip())
    )
    reason = "" if ok else "The endpoint did not stream at least two joinable text fragments"
    session.record_call("sse_text", "request", result, reason)
    return ok


def _valid_probe_call(calls: Sequence[ToolCall]) -> ToolCall | None:
    if len(calls) != 1:
        return None
    call = calls[0]
    if not call.id.strip() or call.name != _PROBE_ECHO.name:
        return None
    try:
        arguments = json.loads(call.arguments)
    except (ValueError, RecursionError):
        return None
    return call if arguments == {"value": _PROBE_ARGUMENT} else None


def _probe_tool_round_trip(
    session: _ProbeSession,
    *,
    stream: bool,
) -> bool:
    capability: ProbeCapability = "stream_tools" if stream else "tools"
    messages = (ChatMessage(role="user", content=_TOOL_PROMPT),)
    first = session.request(
        capability,
        messages,
        stream=stream,
        tools=(_PROBE_ECHO,),
    )
    if first is None:
        return False
    call = _valid_probe_call(first.tool_calls)
    if call is None:
        reason = "The endpoint did not call probe_echo with the expected argument"
        session.record_call(capability, "request", first, reason)
        return False
    session.record_call(capability, "request", first)

    final = session.request(
        capability,
        (
            *messages,
            ChatMessage(role="assistant", content=first.text or None, tool_calls=(call,)),
            ChatMessage(role="tool", content=json.dumps({"value": _PROBE_VALUE}), tool_call_id=call.id),
        ),
        phase="tool_result",
        stream=stream,
        tools=(_PROBE_ECHO,),
    )
    if final is None:
        return False
    reason = ""
    if final.tool_calls:
        reason = "The endpoint requested another tool call instead of a final answer"
    elif _PROBE_VALUE not in final.text:
        reason = "The final answer did not contain the probe value"
    session.record_call(capability, "tool_result", final, reason)
    return not reason


def probe_endpoint(
    config: EndpointConfig,
    api_key: str | None,
    transport: ProbeTransport = chat_completions,
    timeout_sec: float = _DEFAULT_TIMEOUT_SEC,
) -> ProbeOutcome:
    """Probe plain text, SSE text, and both tool round trips for one endpoint.

    ``config`` supplies ``base_url``, ``model``, optional ``effort`` and
    non-secret headers. A failed plain answer stops the probe and returns a
    redacted reason. After a successful plain answer the other three checks run
    independently. Each attempted call is recorded with its reported usage.
    Persist ``outcome.record`` and pass ``outcome.calls`` to the usage ledger.
    """
    api = _endpoint_settings(config)
    timestamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    if not api.base_url.strip() or not api.model.strip():
        return ProbeOutcome(
            plain=False,
            sse_text=False,
            tools=False,
            stream_tools=False,
            timestamp=timestamp,
            reason="The assistant endpoint configuration is incomplete",
        )

    session = _ProbeSession(api, api_key, transport, timeout_sec)
    plain = _probe_plain(session)
    reason = session.calls[-1].reason
    sse_text = tools = stream_tools = False
    if plain:
        sse_text = _probe_sse_text(session)
        tools = _probe_tool_round_trip(session, stream=False)
        stream_tools = _probe_tool_round_trip(session, stream=True)
    return ProbeOutcome(
        plain=plain,
        sse_text=sse_text,
        tools=tools,
        stream_tools=stream_tools,
        timestamp=timestamp,
        reason=reason,
        effort_fallback=session.effort_fallback,
        calls=tuple(session.calls),
    )


def _flag(record: ProbeResult | Mapping[str, object] | None, name: ProbeCapability) -> bool:
    if isinstance(record, Mapping):
        return record.get(name) is True
    return getattr(record, name, False) is True


def decide_tier(
    probe_record: ProbeResult | Mapping[str, object] | None,
    mode: AssistantMode,
    cli_ready: bool,
) -> TierDecision:
    """Choose the assistant tier from verified capabilities without performing I/O.

    HTTP tool round trips (either form) allow on-demand project lookup. A plain
    HTTP answer alone allows page-only prefetch. A ready CLI is always page-only,
    non-streamed. ``default`` prefers HTTP, then CLI, then the offline guide.
    """
    if mode in ("api", "default") and _flag(probe_record, "plain"):
        if _flag(probe_record, "stream_tools"):
            return QUERY_ON_DEMAND_STREAM
        if _flag(probe_record, "tools"):
            return QUERY_ON_DEMAND_TYPEWRITER
        return PAGE_ONLY_STREAM if _flag(probe_record, "sse_text") else PAGE_ONLY
    return CLI_PAGE_ONLY if mode in ("cli", "default") and cli_ready else OFFLINE


def _stored_probe(config: AssistantConfig | Mapping[str, object], api: ApiConfig) -> ProbeResult | None:
    key = api.base_url, api.model
    if isinstance(config, AssistantConfig):
        return config.probes.get(key)
    probes = config.get("probes")
    if not isinstance(probes, Mapping):
        return None
    record = probes.get(key)
    if record is None and isinstance(models := probes.get(api.base_url), Mapping):
        record = models.get(api.model)
    if isinstance(record, ProbeResult):
        return record
    if isinstance(record, Mapping):
        return AssistantConfig.from_dict({"probes": {api.base_url: {api.model: record}}}).probes.get(key)
    return None


def choose_default(
    config: AssistantConfig | Mapping[str, object],
    http_candidates_in_models_order: Sequence[HttpCandidate],
    ready_cli_providers_in_readiness_order: Sequence[CliProvider | None],
) -> DefaultChoice[CliProvider]:
    """Select the default channel without probing or otherwise touching the network.

    HTTP candidates are considered in the supplied model-list order. A candidate
    is eligible only when its ``(base_url, model)`` has a stored probe record
    whose plain answer passed. The caller supplies the ready CLIs with read-only
    launch support in readiness order.
    """
    for candidate in http_candidates_in_models_order:
        if isinstance(candidate, tuple):
            base_url, model, *effort = candidate
            api = ApiConfig(base_url=base_url, model=model, effort=effort[0] if effort else None)
        else:
            api = _endpoint_settings(candidate)
        if not api.base_url.strip() or not api.model.strip():
            continue
        record = _stored_probe(config, api)
        if record is not None and record.plain:
            return DefaultChoice(mode="api", api=api, probe=record, tier=decide_tier(record, "api", False))

    for provider in ready_cli_providers_in_readiness_order:
        if provider is not None:
            return DefaultChoice(mode="cli", cli=provider, tier=CLI_PAGE_ONLY)
    return DefaultChoice(mode="offline")
