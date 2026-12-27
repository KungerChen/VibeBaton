"""HTTP transport and shared helpers for OpenAI-compatible Chat Completions."""

from __future__ import annotations

import asyncio
import http.client
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Mapping
from contextlib import suppress
from contextvars import copy_context
from pathlib import Path
from types import SimpleNamespace
from typing import Literal

from . import anthropic_messages, openai_responses, opencode_api, pricing, quota_parser, studio_settings
from .cli_runner import CLIResult, _attach_interrupted_usage, parse_retry_after_seconds, unique_transport_object
from .config import PricingSettings, ProviderConfig
from .credentials import (
    _read_local_credentials,
    authentication_header_values,
    default_credentials_path,
    http_endpoint_detail,
)


_DEFAULT_HARD_TIMEOUT_SEC = 600
_MAX_RESPONSE_BYTES = 16 * 1024 * 1024
_REDACTED = "[redacted]"
_INVALID_BASE_URL = "Provider base_url must be an http(s) URL"


DEFAULT_MODEL_PRICING = pricing.DEFAULT_MODEL_PRICING


def resolve_http_api_key(
    provider: ProviderConfig, credentials_path: Path | None = None,
) -> str | None:
    """Read the configured key from the environment or user-local credentials.

    An explicit empty environment value disables the file fallback. The value
    is returned for authentication and kept out of diagnostics.
    """
    key_name = provider.api_key_env
    if not key_name:
        return None
    value = os.environ.get(key_name)
    if value is not None:
        return value or None

    try:
        local = _read_local_credentials(default_credentials_path(credentials_path), (key_name,))
    except (OSError, ValueError, RecursionError):
        return None
    return local.get(key_name)


def compute_token_cost_usd(
    model: str,
    prompt_tokens: int,
    completion_tokens: int,
    cached_tokens: int = 0,
    pricing_table: Mapping[str, Mapping[str, float]] | None = None,
) -> float | None:
    """Delegate token pricing while keeping the HTTP provider's public signature."""
    return pricing.compute_token_cost_usd(
        model, prompt_tokens, completion_tokens, cached_tokens, pricing_table,
    )


def build_chat_completions_request(
    provider: ProviderConfig, model: str, prompt: str, effort: str | None,
    *,
    credentials_path: Path | None = None,
) -> tuple[str, bytes, dict[str, str]]:
    """Build the target URL, JSON bytes, and configured request headers."""
    return _prepare_request(provider, model, prompt, effort, credentials_path)[:3]


def _prepare_request(
    provider: ProviderConfig, model: str, prompt: str, effort: str | None, credentials_path: Path | None,
) -> tuple[str, bytes, dict[str, str], str, str]:
    """Resolve the protocol once for the request, preflight, and response parser."""
    target = provider.base_url.strip()
    if opencode_api.is_opencode_url(target):
        protocol, target = opencode_api.resolve_opencode_target(
            model, base_url=target, credentials_path=credentials_path,
        )
    else:
        protocol = "messages" if anthropic_messages.is_anthropic_api(target) else "chat"
    base = urllib.parse.urlsplit(target)
    headers = {"Content-Type": "application/json", **provider.headers}
    if protocol in ("messages", "responses"):
        if protocol == "messages":
            resource = anthropic_messages.messages_resource_path
            builder = anthropic_messages.build_messages_payload
            if not any(name.lower() == "anthropic-version" for name in headers):
                headers["anthropic-version"] = anthropic_messages.ANTHROPIC_VERSION
        else:
            resource = openai_responses.responses_resource_path
            builder = openai_responses.build_responses_payload
        message = SimpleNamespace(role="user", content=prompt, tool_calls=(), tool_call_id=None)
        payload = builder(model=model, messages=(message,), effort=effort)
    else:
        resource = _chat_path
        payload = {"model": model, "messages": [{"role": "user", "content": prompt}]}
        if effort:
            payload["reasoning_effort"] = effort
    url = base._replace(path=resource(base.path), fragment="").geturl()
    safe, _ = http_endpoint_detail(target)
    display = urllib.parse.urlsplit(safe or http_endpoint_detail(provider.base_url)[0])
    endpoint = display._replace(path=resource(display.path)).geturl()
    return url, json.dumps(payload).encode("utf-8"), headers, protocol, endpoint


def _chat_path(path: str) -> str:
    return f"{path.rstrip('/')}/chat/completions"


def _missing_api_key_message(provider: ProviderConfig) -> str:
    if not provider.api_key_env:
        return "API key not configured (provider api_key_env is empty)"
    return (
        f"API key not configured (env {provider.api_key_env} "
        "or ~/.vibebaton/credentials.json)"
    )


def _sanitize(message: str, provider: ProviderConfig, api_key: str | None) -> str:
    if not message:
        return message
    secrets = authentication_header_values(provider.headers)
    if api_key:
        secrets.add(api_key)
    secrets.discard("")
    if not secrets:
        return message
    ordered = sorted(secrets, key=lambda secret: (-len(secret), secret))
    pattern = re.compile("|".join(re.escape(secret) for secret in ordered))
    return pattern.sub(_REDACTED, message)


def _is_rate_limited(provider: ProviderConfig, status: int, body_text: str) -> bool:
    if status in (402, 429) or quota_parser.has_billing_exhaustion_signal(body_text, http_status=status):
        return True
    pattern = provider.rate_limit_regex
    try:
        return bool(pattern and re.search(pattern, body_text, re.IGNORECASE))
    except re.error:
        return False


def _is_auth_error(provider: ProviderConfig, signals: tuple[str, ...]) -> bool:
    pattern = provider.auth_error_regex
    if not pattern:
        return False
    try:
        return any(re.search(pattern, signal, re.IGNORECASE) for signal in signals)
    except re.error:
        return False


def _extract_rate_limit_headers(response_headers: object) -> dict[str, str]:
    if response_headers is None:
        return {}
    getter = getattr(response_headers, "get", None)
    if not callable(getter):
        return {}
    collected: dict[str, str] = {}
    for name in quota_parser.RATE_LIMIT_HEADER_NAMES:
        val = getter(name)
        if isinstance(val, str) and val.strip():
            collected[name] = val.strip()
    return collected


def _retry_after_sec(value: str | None, body_text: str) -> float | None:
    if value is not None:
        try:
            seconds = int(value)
            if seconds >= 0:
                return float(seconds)
        except (ValueError, OverflowError):
            pass
    try:
        return parse_retry_after_seconds(body_text)
    except (ValueError, OverflowError):
        return None


_DEFAULT_URLOPEN = urllib.request.urlopen


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[override]
        parts = urllib.parse.urlsplit(newurl)
        if parts.scheme.lower() not in ("http", "https") or not parts.hostname:
            if fp is not None and hasattr(fp, "close"):
                fp.close()
            raise ValueError("HTTP provider redirected to an unsupported URL.")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _post_chat_completions_with_headers(
    url: str, payload: bytes, headers: Mapping[str, str], timeout_sec: float,
) -> tuple[int, dict[str, str], bytes]:
    request = urllib.request.Request(url, data=payload, method="POST")
    # A provider may use any header name for authentication. Bind all configured
    # values to this request so urllib never copies them to a redirect target.
    for name, value in headers.items():
        request.add_unredirected_header(name, value)
    open_url = (
        urllib.request.build_opener(_SafeRedirectHandler()).open
        if urllib.request.urlopen is _DEFAULT_URLOPEN
        else urllib.request.urlopen
    )
    try:
        response = open_url(request, timeout=timeout_sec)
    except urllib.error.HTTPError as exc:
        response = exc
    with response:
        final_url = getattr(response, "geturl", lambda: None)()
        if isinstance(final_url, str) and final_url:
            final_parts = urllib.parse.urlsplit(final_url)
            if final_parts.scheme not in ("http", "https") or not final_parts.hostname:
                raise ValueError("HTTP provider redirected to an unsupported URL.")
        rate_headers = _extract_rate_limit_headers(response.headers)
        try:
            raw = response.read(_MAX_RESPONSE_BYTES + 1)
        except TypeError:
            raw = response.read()
        if isinstance(raw, (bytes, bytearray)) and len(raw) > _MAX_RESPONSE_BYTES:
            raise ValueError(f"HTTP response exceeded {_MAX_RESPONSE_BYTES} bytes.")
        return response.status, rate_headers, raw


def _post_chat_completions(
    url: str, payload: bytes, headers: Mapping[str, str], timeout_sec: float,
) -> tuple[int, str | None, bytes]:
    status, rate_headers, raw = _post_chat_completions_with_headers(url, payload, headers, timeout_sec)
    return status, rate_headers.get("retry-after"), raw


def parse_chat_completions_response(body: bytes) -> tuple[str, int, int, int]:
    """Return the first choice's text, prompt, completion, and cached token counts.

    Omitted usage fields default to zero. Malformed JSON, missing text, and
    invalid counts raise ``ValueError``.
    """
    return _parse_completion_with_usage(body)[:4]


def _parse_completion_with_usage(body: bytes) -> tuple[str, int, int, int, bool]:
    """Keep missing usage distinct from explicitly reported zero counts for billing."""
    data = json.loads(body)
    try:
        text = data["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError):
        raise ValueError("Chat Completions response is missing message content.") from None
    if not isinstance(text, str):
        raise ValueError("Chat Completions message content must be text.")

    return text, *_chat_usage(data.get("usage"))


def _chat_usage(usage: object) -> tuple[int, int, int, bool]:
    if usage is None:
        return 0, 0, 0, False
    if not isinstance(usage, dict):
        raise ValueError("Chat Completions usage must be an object.")
    details = usage.get("prompt_tokens_details")
    if details is None:
        details = {}
    if not isinstance(details, dict):
        raise ValueError("Chat Completions prompt token details must be an object.")

    prompt_tokens = usage.get("prompt_tokens", 0)
    completion_tokens = usage.get("completion_tokens", 0)
    cached_tokens = details.get("cached_tokens", usage.get("prompt_cache_hit_tokens", 0))
    if any(type(count) is not int or count < 0 for count in (prompt_tokens, completion_tokens, cached_tokens)):
        raise ValueError("Chat Completions token counts must be non-negative integers.")
    if cached_tokens > prompt_tokens:
        raise ValueError("Chat Completions cached tokens exceed prompt tokens.")
    reported = "prompt_tokens" in usage or "completion_tokens" in usage
    return prompt_tokens, completion_tokens, cached_tokens, reported


class HTTPNotSent(CLIResult):
    """Local configuration prevented dispatch. Preserve the original error fields for legacy callers."""


async def run_http_provider(
    provider: ProviderConfig,
    *,
    prompt: str,
    model: str,
    effort: str | None,
    output_file: Path | None,
    cwd: Path,
    credentials_path: Path | None = None,
    hard_timeout_sec: float | None = None,
    pricing_settings: PricingSettings | None = None,
    review: bool = False,
    metered: bool = False,
) -> CLIResult:
    """Run the blocking urllib transport in a worker thread and return a CLIResult."""
    started = time.monotonic()
    api_key = resolve_http_api_key(provider, credentials_path)
    command: list[str] = []

    def cost(prompt_tokens: int, completion_tokens: int, cached_tokens: int, reported: bool) -> float | None:
        if not reported:
            return None
        counts = (model, prompt_tokens, completion_tokens, cached_tokens)
        table = provider.model_pricing or None
        if pricing_settings and (pricing_settings.custom or pricing_settings.cache_path or pricing_settings.custom_path):
            return pricing.compute_token_cost_usd(
                *counts, pricing_table=table, custom_pricing=pricing_settings.custom,
                cache_path=pricing_settings.cache_path, custom_path=pricing_settings.custom_path,
            )
        return compute_token_cost_usd(*counts, pricing_table=table)

    error_usage = (0, 0, 0, False)

    def failure(
        status: Literal["error", "rate_limited", "timeout", "auth_failed"],
        message: str,
        exit_code: int = 1,
        *,
        retry_after_sec: float | None = None,
        quota_kind: str = "",
        reset_at: float | None = None,
        quota_summary: str = "",
        reliable_reset: bool = False,
        result_type: type[CLIResult] = CLIResult,
    ) -> CLIResult:
        tokens_in, tokens_out, cached, reported = error_usage
        try:
            billed = cost(tokens_in, tokens_out, cached, reported)
        except (ValueError, OverflowError):
            tokens_in = tokens_out = cached = 0
            billed = None
        return result_type(
            status=status,
            prompt_tokens=tokens_in, completion_tokens=tokens_out, cached_tokens=cached, cost_usd=billed,
            exit_code=exit_code,
            stdout="",
            stderr=_sanitize(message, provider, api_key)[:500],
            duration_sec=time.monotonic() - started,
            command=command,
            retry_after_sec=retry_after_sec,
            quota_kind=quota_kind,
            reset_at=reset_at,
            quota_summary=_sanitize(quota_summary, provider, api_key)[:300].encode(
                "utf-8", "backslashreplace").decode("utf-8") if quota_summary else "",
            reliable_reset=reliable_reset,
        )

    if not api_key:
        return failure("error", _missing_api_key_message(provider), result_type=HTTPNotSent)
    _, error = http_endpoint_detail(provider.base_url)
    if error:
        return failure("error", _INVALID_BASE_URL, result_type=HTTPNotSent)

    url, payload, headers, protocol, target = _prepare_request(provider, model, prompt, effort, credentials_path)
    anthropic, use_responses = protocol == "messages", protocol == "responses"
    if anthropic:
        headers = anthropic_messages.apply_anthropic_headers(
            headers, api_key=api_key, url=url, credentials_path=credentials_path,
        )
    else:
        headers = {"Authorization": f"Bearer {api_key}", **headers}
        if not use_responses:
            headers.update(studio_settings.anthropic_workspace_headers(url, credentials_path, headers))
    headers.update(opencode_api.opencode_go_session_headers(url, headers))
    if metered:
        # Exercise the same stdlib encoders in memory. Only endheaders/send would open a socket.
        try:
            request = urllib.request.Request(url, data=payload, method="POST")
            probe = http.client.HTTPConnection(request.host)
            probe.putrequest("POST", request.selector)
            for name, value in headers.items():
                if "\r" in value or "\n" in value:
                    raise ValueError
                probe.putheader(name.title(), value)
        except (ValueError, http.client.InvalidURL):
            return failure("error", "Invalid HTTP request target or headers", result_type=HTTPNotSent)
    command.append(_sanitize(f"POST {target}", provider, api_key))
    timeout_sec = hard_timeout_sec if hard_timeout_sec is not None else provider.hard_timeout_sec
    if timeout_sec is None:
        timeout_sec = _DEFAULT_HARD_TIMEOUT_SEC

    parse_usage = (openai_responses._parse_usage if use_responses else
                   anthropic_messages._parse_messages_usage if anthropic else _chat_usage)
    send = (_post_chat_completions_with_headers, url, payload, headers, timeout_sec)
    response = None

    def delivered_usage() -> tuple[int, int, int, bool]:
        # Never wait for a late response or replace the interruption with a transport or parsing error.
        if response is not None and response.done() and not response.cancelled() and response.exception() is None:
            with suppress(Exception):
                doc = json.loads(response.result()[2], object_pairs_hook=unique_transport_object)
                counts = parse_usage(doc.get("usage"))
                if counts[3] and counts[2] <= counts[0]:
                    return counts
        return 0, 0, 0, False

    try:
        if metered and timeout_sec > 0:
            # Keep the worker's future: a response can be delivered just before this task is cancelled.
            async with asyncio.timeout(timeout_sec):
                response = asyncio.get_running_loop().run_in_executor(None, copy_context().run, *send)
                http_status, rate_headers, raw = await response
        else:
            http_status, rate_headers, raw = await asyncio.wait_for(asyncio.to_thread(*send), timeout=timeout_sec)
    except asyncio.CancelledError as exc:
        prompt_tokens, completion_tokens, cached_tokens, reported = delivered_usage()
        if reported:
            with suppress(Exception):
                usage: dict[str, int | float] = dict(
                    prompt_tokens=prompt_tokens, completion_tokens=completion_tokens, cached_tokens=cached_tokens,
                )
                amount = cost(prompt_tokens, completion_tokens, cached_tokens, reported)
                if amount is not None:
                    usage["cost_usd"] = amount
                _attach_interrupted_usage(exc, usage)
        raise
    except (OSError, ValueError, http.client.HTTPException) as exc:
        reason = exc.reason if isinstance(exc, urllib.error.URLError) else exc
        detail = str(reason)
        normalized = detail.strip().lower()
        if isinstance(reason, TimeoutError) or (
            isinstance(exc, urllib.error.URLError) and (normalized == "timeout" or "timed out" in normalized)
        ):
            error_usage = delivered_usage()
            return failure("timeout", f"HTTP request timed out after {timeout_sec:g}s")
        return failure("error", f"HTTP request failed: {detail}")

    completion = None
    message = f"HTTP {http_status}"
    error_detail = ""
    diagnostics: list[str] = []
    if review or metered:
        # Only a transport envelope can supply a service error or usage.
        # Keep partial model output out of quota/authentication matching.
        try:
            doc = json.loads(raw, object_pairs_hook=unique_transport_object)
            if not isinstance(doc, dict):
                raise ValueError("Invalid provider response")
            if review:
                incomplete = doc.get("status") not in (None, "completed", "success", "ok")
                diagnostics.extend(quota_parser.service_diagnostics(doc.get("error")))
                if http_status != 200 or incomplete or doc.get("error"):
                    diagnostics.extend(quota_parser.service_diagnostics(doc.get("message")))
                    diagnostics.extend(quota_parser.service_diagnostics(doc.get("detail")))
                error_detail = "\n".join(diagnostics)
                if doc.get("error") and not error_detail:
                    error_detail = "Provider error"
            else:
                # A failed response may contain both a service error and partial model output.
                fields = ("error", "errors", "message", "detail", "code", "type", "reason", "status",
                          "spend_control_reached", "retry_after", "reset_at")
                diagnostics.extend(quota_parser.service_diagnostics({key: doc[key] for key in fields if key in doc}))
            if not use_responses and not anthropic:
                choices = doc.get("choices")
                if isinstance(choices, list) and choices and isinstance(choices[0], dict):
                    choice = choices[0]
                    content = choice.get("message")
                    # Keep all explicit service diagnostics. Neither a generic outer
                    # status nor a generic inner error may hide a more specific signal.
                    nested = [choice.get("error")]
                    if isinstance(content, dict):
                        nested.append(content.get("error"))
                    for problem in nested:
                        diagnostics.extend(quota_parser.service_diagnostics(problem))
                    if review:
                        error_detail = "\n".join(diagnostics) or error_detail
                        if (any(nested) or choice.get("finish_reason", "stop") != "stop"
                                or isinstance(content, dict) and (content.get("role", "assistant") != "assistant"
                                                                 or content.get("refusal"))):
                            error_detail = error_detail or "Chat completion did not finish"
            error_usage = parse_usage(doc.get("usage"))
            if anthropic and review and (doc.get("role", "assistant") != "assistant"
                                         or doc.get("stop_reason", "end_turn") not in ("end_turn", "stop_sequence")):
                error_detail = error_detail or "Messages generation incomplete"
            if review and incomplete and not error_detail:
                error_detail = "Provider did not complete the review"
            if error_usage[2] > error_usage[0]:
                error_usage = (0, 0, 0, False)
                error_detail = error_detail or "Invalid cached token count"
        except (ValueError, TypeError, IndexError, OverflowError, RecursionError):
            if http_status != 200 and not raw.lstrip().startswith((b"{", b"[")):
                error_detail = raw.decode("utf-8", errors="replace").strip()
            error_detail = error_detail or "Malformed provider response"
    if http_status == 200 and not error_detail:
        try:
            if anthropic:
                completion = anthropic_messages.parse_messages_completion_for_provider(raw)
            elif use_responses:
                completion = openai_responses.parse_responses_completion_for_http(raw, review=review)
            else:
                completion = _parse_completion_with_usage(raw)
            if metered and not review and not completion[0].strip():
                return failure("error", "Provider returned no text.", http_status)
        except (ValueError, RecursionError) as exc:
            kind = "Messages" if anthropic else ("Responses" if use_responses else "Chat Completions")
            message = f"Malformed {kind} response: {exc}"

    # Valid completions can mention rate limits or contain 429 in their usage.
    if completion is None:
        if review or metered:
            body_text = error_detail if review else "\n".join(diagnostics) or error_detail
            body_text = body_text.encode("utf-8", "backslashreplace").decode("utf-8")
        else:
            body_text = raw.decode("utf-8", errors="replace").strip()
        if body_text:
            message = f"{message}: {body_text}"
        signals = (body_text, *diagnostics)
        if http_status == 401 or (review and _is_auth_error(provider, signals)):
            return failure("auth_failed", message, http_status)
        if http_status != 403 and any(_is_rate_limited(provider, http_status, signal) for signal in signals):
            quota_info = quota_parser.parse_quota_signal(
                provider.name,
                provider_type="http",
                base_url=provider.base_url,
                stderr=body_text,
                headers=rate_headers,
                http_status=http_status,
            )
            retry_after_val = (
                quota_info.retry_after_sec
                if quota_info.retry_after_sec is not None
                else _retry_after_sec(rate_headers.get("retry-after"), body_text)
            )
            return failure(
                "rate_limited",
                message,
                http_status,
                retry_after_sec=retry_after_val,
                quota_kind=quota_info.quota_kind or "window_cooldown",
                reset_at=quota_info.reset_at,
                quota_summary=quota_info.summary,
                reliable_reset=quota_info.reliable_reset,
            )
        return failure("error", message, http_status)

    text, prompt_tokens, completion_tokens, cached_tokens, reported = completion
    text = _sanitize(text, provider, api_key)
    try:
        cost_usd = cost(prompt_tokens, completion_tokens, cached_tokens, reported)
    except (ValueError, OverflowError):
        if not (review or metered):
            raise
        return failure("error", "Invalid review token counts" if review else "Invalid token counts", http_status)

    if output_file is not None:
        try:
            output_file.parent.mkdir(parents=True, exist_ok=True)
            output_file.write_bytes(text.encode("utf-8"))
        except (OSError, UnicodeError) as exc:
            return failure("error", f"Could not write output file: {exc}", http_status)

    return CLIResult(
        status="ok",
        exit_code=0,
        stdout=text,
        stderr="",
        duration_sec=time.monotonic() - started,
        command=command,
        output_file_text=text if output_file is not None else None,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        cached_tokens=cached_tokens,
        cost_usd=cost_usd,
    )


def probe_http_provider(
    provider: ProviderConfig, credentials_path: Path | None = None,
) -> tuple[bool, str]:
    """Check HTTP endpoint configuration and credentials and return readiness details."""
    endpoint, error = http_endpoint_detail(provider.base_url)
    if error:
        return False, _INVALID_BASE_URL
    api_key = resolve_http_api_key(provider, credentials_path)
    if api_key is None:
        return False, _missing_api_key_message(provider)
    source = "env" if os.environ.get(provider.api_key_env) else "local_file"
    return True, f"{_sanitize(endpoint, provider, api_key)} key via {source}"
