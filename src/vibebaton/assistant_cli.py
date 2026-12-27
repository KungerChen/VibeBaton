"""Cancellable read-only subscription CLI rounds with usage reporting."""

from __future__ import annotations

import asyncio
import codecs
import json
import subprocess
import sys
import tempfile
from collections.abc import Callable
from contextlib import ExitStack, closing, suppress
from dataclasses import dataclass, replace
from pathlib import Path
from typing import NotRequired, Protocol, TypedDict

from . import quota_parser
from ._windows_job import _CREATE_SUSPENDED, _WindowsJob
from .cli_output import _text_from_parts
from .cli_runner import (
    CLIResult, _DSH_USAGE_KEYS, _json_object, invoke_provider, kill_process_tree, windows_system_binary,
)
from .config import ProviderConfig
from .rfc_format import _READ_ONLY_CLI_ARGS, _agy_markdown, _read_only_cli_args

# Cancellation is polled instead of blocking a thread, so a set token reaches
# the running CLI within one poll interval.
_CANCEL_POLL_SEC = 0.05
_TASKKILL_TIMEOUT_SEC = 0.75


class CancellationSignal(Protocol):
    """The part of ``assistant_transport.CancelToken`` this helper observes."""

    @property
    def cancelled(self) -> bool: ...


class CliUsage(TypedDict):
    """Token counts and the cost the CLI reported, if any."""

    prompt_tokens: int
    completion_tokens: int
    cached_tokens: int | None
    cost_usd: float | None
    cache_creation_tokens: NotRequired[int]
    cache_creation_1h_tokens: NotRequired[int]
    context_prompt_tokens: NotRequired[int]


@dataclass(frozen=True)
class ReadOnlyCliResult:
    """One CLI reply. ``usage`` stays ``None`` when the CLI reported no tokens."""

    model: str
    text: str
    usage: CliUsage | None
    cancelled: bool
    thinking: str = ""


def _read_only_provider(provider: ProviderConfig) -> tuple[ProviderConfig, str]:
    """Return a copy launched with the RFC formatter's read-only arguments, and its tool name."""
    if provider.type != "cli" or not provider.command:
        raise ValueError("Read-only CLI rounds need a configured CLI provider.")
    executable = provider.command[0]
    tool = Path(executable.replace("\\", "/")).name.lower()
    for suffix in (".exe", ".cmd", ".bat", ".ps1"):
        tool = tool.removesuffix(suffix)
    if tool == "opencode-cli":
        tool = "opencode"
    read_only_args = _read_only_cli_args(tool, provider.name)
    if read_only_args is None:
        raise ValueError(f"The provider CLI {executable!r} has no read-only launcher.")
    read_only = replace(provider, command=[executable, *read_only_args], prompt_via="stdin")
    if tool == "claude":
        read_only = replace(read_only, env={
            **read_only.env, "CLAUDE_CODE_DISABLE_LEGACY_MODEL_REMAP": "1",
            "CLAUDE_CODE_DISABLE_REFUSAL_FALLBACK": "1", "CLAUDE_CODE_DISABLE_MODEL_ACCESS_FALLBACK": "1",
        })
    return read_only, tool


def _model_spec(model: str, effort: str | None) -> str:
    return model if "@" in model or not effort else f"{model}@{effort}"


def _json_events(stdout: str) -> list[dict[str, object]]:
    """Decode a whole JSON document or one JSON event per line, like ``cli_runner``."""
    document = _json_object(stdout)
    if document is not None:
        return [document]
    return [event for line in stdout.split("\n") if (event := _json_object(line)) is not None]


def _reported_usage(stdout: str, tool: str) -> bool:
    """Whether the provider's structured output carried a usage record, even all-zero."""
    events = _json_events(stdout)
    if tool == "gemini":
        for event in events:
            stats = event.get("stats")
            if isinstance(stats, dict) and event.get("type") == "result" and "input_tokens" in stats:
                return True
            models = stats.get("models") if isinstance(stats, dict) else None
            if isinstance(models, dict) and any(
                isinstance(entry, dict) and isinstance(entry.get("tokens"), dict) for entry in models.values()
            ):
                return True
        return False
    if tool == "opencode":
        for event in events:
            part = event.get("part")
            if event.get("type") == "step_finish" and isinstance(part, dict) and isinstance(part.get("tokens"), dict):
                return True
        return False
    keys = _DSH_USAGE_KEYS if tool == "dsh" else ("usage",)
    for event in events:
        if any(isinstance(event.get(key), dict) for key in keys):
            return True
        message = event.get("message")
        if tool == "claude" and isinstance(message, dict) and isinstance(message.get("usage"), dict):
            return True
    return False


def _usage(result: CLIResult, tool: str) -> CliUsage | None:
    if (
        not (result.prompt_tokens or result.completion_tokens or result.cached_tokens)
        and result.cost_usd is None
        and not _reported_usage(result.stdout, tool)
    ):
        return None
    usage = CliUsage(
        prompt_tokens=result.prompt_tokens, completion_tokens=result.completion_tokens,
        cached_tokens=result.cached_tokens or None, cost_usd=result.cost_usd,
    )
    events = _json_events(result.stdout)
    if tool == "claude":
        for event in reversed(events):
            raw = event.get("usage")
            if event.get("type") == "result" and isinstance(raw, dict):
                created = raw.get("cache_creation_input_tokens")
                if type(created) is int and created >= 0:
                    usage["cache_creation_tokens"] = created
                details = raw.get("cache_creation")
                if isinstance(details, dict) and type(long_lived := details.get("ephemeral_1h_input_tokens")) is int:
                    if 0 <= long_lived <= usage.get("cache_creation_tokens", 0):
                        usage["cache_creation_1h_tokens"] = long_lived
                if type(raw.get("cache_read_input_tokens")) is int:
                    usage["cached_tokens"] = result.cached_tokens
                break
        for event in reversed(events):
            message = event.get("message")
            raw = message.get("usage") if isinstance(message, dict) else None
            if isinstance(raw, dict):
                parts = tuple(raw.get(key, 0) for key in (
                    "input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens",
                ))
                if "input_tokens" in raw and all(type(value) is int and value >= 0 for value in parts):
                    usage["context_prompt_tokens"] = sum(parts)
                    break
    if tool in ("codex", "dsh"):
        keys = _DSH_USAGE_KEYS if tool == "dsh" else ("usage",)
        for event in events:
            for key in keys:
                raw = event.get(key)
                if isinstance(raw, dict) and any(type(raw.get(name)) is int for name in (
                    "cached_input_tokens", "cached_tokens", "cache_read_input_tokens", "cache_read_tokens",
                )):
                    usage["cached_tokens"] = result.cached_tokens
    if tool == "opencode":
        for event in events:
            if event.get("type") != "step_finish":
                continue
            part = event.get("part")
            tokens = part.get("tokens") if isinstance(part, dict) else None
            cache = tokens.get("cache") if isinstance(tokens, dict) else None
            if isinstance(cache, dict) and any(
                type(cache.get(name)) is int for name in ("read", "cache_read", "cached_tokens")
            ):
                usage["cached_tokens"] = result.cached_tokens
    return usage


def _workspace(root: Path, cwd_factory: Callable[[Path], Path] | None) -> Path:
    """Create the throwaway working directory, refusing any path outside ``root``."""
    workspace = root / "workspace"
    if cwd_factory is not None:
        candidate = Path(cwd_factory(root))
        workspace = (candidate if candidate.is_absolute() else root / candidate).resolve()
    if not workspace.is_relative_to(root):
        raise ValueError(f"cwd_factory returned a directory outside the temporary workspace: {workspace}")
    workspace.mkdir(parents=True, exist_ok=True)
    return workspace


def _stop_process(child: asyncio.SubprocessTransport, job: _WindowsJob | None) -> None:
    try:
        if job is None:
            kill_process_tree(child.get_pid())
        else:
            if child.get_returncode() is None:
                with suppress(OSError, subprocess.TimeoutExpired):
                    subprocess.run(
                        [windows_system_binary("taskkill"), "/T", "/F", "/PID", str(child.get_pid())],
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                        check=False, timeout=_TASKKILL_TIMEOUT_SEC,
                        creationflags=subprocess.CREATE_NO_WINDOW,
                    )
            job.terminate()
    finally:
        # Cancellation discards the reply. Close our pipes so draining cannot
        # delay the return if another process still holds an inherited handle.
        child.close()


def _extract_dsh_thinking(stdout: str) -> str:
    """Extract concatenated thinking blocks from DSH JSONL stdout."""
    blocks = [
        text for event in _json_events(stdout)
        if event.get("type") == "thinking" and isinstance(text := event.get("text"), str) and text
    ]
    return "\n\n".join(blocks)


def _extract_opencode_thinking(stdout: str) -> str:
    """Extract concatenated reasoning blocks from OpenCode JSONL stdout."""
    blocks: list[str] = []
    for event in _json_events(stdout):
        if event.get("type") != "reasoning":
            continue
        part = event.get("part")
        text = part.get("text") if isinstance(part, dict) else None
        if isinstance(text, str) and text:
            blocks.append(text)
    return "\n\n".join(blocks)


async def _invoke_cancellable(
    provider: ProviderConfig,
    *,
    model: str,
    effort: str | None,
    prompt: str,
    cancel: CancellationSignal | None,
    cwd: Path,
    prompt_file: Path,
    output_file: Path,
    on_stdout_chunk: Callable[[bytes], None] | None = None,
) -> CLIResult | None:
    """Await the shared CLI runner, returning ``None`` when cancelled."""
    if cancel is not None and cancel.cancelled:
        return None

    child: asyncio.SubprocessTransport | None = None
    stopping = False
    loop = asyncio.get_running_loop()
    spawn = loop.subprocess_exec
    with ExitStack() as cleanup:
        job = None
        if cancel is not None and sys.platform == "win32":
            job = cleanup.enter_context(closing(_WindowsJob()))

        async def launch(protocol_factory, program, *args, **kwargs):
            nonlocal child
            if cancel is not None and cancel.cancelled:
                raise asyncio.CancelledError
            if job is not None:
                kwargs["creationflags"] = kwargs.get("creationflags", 0) | _CREATE_SUSPENDED

            output_closed = asyncio.Event()
            output_fds = {1, 2}

            def watch_pipes():
                protocol = protocol_factory()
                pipe_closed = protocol.pipe_connection_lost

                def on_pipe_closed(fd: int, exc: Exception | None) -> None:
                    pipe_closed(fd, exc)
                    output_fds.discard(fd)
                    if not output_fds:
                        output_closed.set()

                protocol.pipe_connection_lost = on_pipe_closed
                return protocol

            transport, protocol = await spawn(watch_pipes, program, *args, **kwargs)
            wait_for_exit = transport._wait

            async def wait_for_round() -> int:
                status = await wait_for_exit()
                await output_closed.wait()
                if stopping:
                    raise asyncio.CancelledError
                return status

            # Process.wait delegates to its transport. Complete the runner's
            # wait as cancelled once the process and pipes have closed, before
            # the runner can parse captured output or attempt a second tree kill.
            transport._wait = wait_for_round
            if job is not None:
                try:
                    job.start(transport)
                except OSError:
                    transport.close()
                    raise
            child = transport
            return transport, protocol

        if cancel is not None:
            # Only this round's asyncio.run() loop observes the spawned process.
            loop.subprocess_exec = launch
            cleanup.callback(setattr, loop, "subprocess_exec", spawn)
        task = asyncio.create_task(invoke_provider(
            provider,
            model=model,
            effort=effort,
            prompt=prompt,
            cwd=cwd,
            prompt_file=prompt_file,
            output_file=output_file,
            **({"on_stdout_chunk": on_stdout_chunk} if on_stdout_chunk is not None else {}),
            **({"_managed_job": job} if job is not None else {}),
        ))
        try:
            while cancel is not None and not task.done():
                if cancel.cancelled and child is not None:
                    stopping = True
                    _stop_process(child, job)
                    with suppress(asyncio.CancelledError):
                        await task
                    return None
                await asyncio.wait((task,), timeout=_CANCEL_POLL_SEC)
            return await task
        except asyncio.CancelledError:
            if cancel is not None and cancel.cancelled:
                return None
            raise


def run_read_only_cli(
    provider: ProviderConfig,
    model: str,
    effort: str | None,
    prompt: str,
    cancel: CancellationSignal | None,
    cwd_factory: Callable[[Path], Path] | None = None,
    *,
    on_delta: Callable[[str], None] | None = None,
    on_thinking_delta: Callable[[str], None] | None = None,
) -> ReadOnlyCliResult:
    """Send one prompt to a configured CLI provider with read-only arguments.

    ``cwd_factory`` receives the temporary root and may select a directory
    within it. The temporary root is removed after the call.

    Set the cancellation token to terminate the active process tree and return
    ``cancelled=True``. A failed CLI call raises ``RuntimeError``. Usage contains
    the token counts and optional cost returned by the provider runner.
    """
    read_only, tool = _read_only_provider(provider)
    spec = _model_spec(model, effort)
    if tool == "agy":
        prompt = json.dumps({"event": "user", "message": {"content": prompt}}, ensure_ascii=False) + "\n"

    streamed_thinking: list[str] = []
    decoder = codecs.getincrementaldecoder("utf-8")("replace")
    pending = ""

    def _process_stream_line(line: str) -> None:
        event = _json_object(line)
        if event is None:
            return
        event_type = event.get("type")
        # Only public reply fragments go to the conversation, never tool payloads or
        # a duplicate terminal result. The caller falls back to the final text if none arrived.
        if tool not in ("dsh", "opencode"):
            text = None
            if tool == "claude" and event_type == "assistant":
                message = event.get("message")
                if isinstance(message, dict) and message.get("role", "assistant") == "assistant":
                    text = _text_from_parts(message.get("content"))
            elif tool == "codex" and event_type == "item.completed":
                item = event.get("item")
                if isinstance(item, dict) and item.get("type") == "agent_message":
                    text = item.get("text")
            elif tool == "gemini" and event_type == "message" and event.get("role") == "assistant":
                text = event.get("content")
            elif tool == "agy" and event.get("event") == "step_update":
                step = event.get("step_update")
                if isinstance(step, dict) and step.get("step_type") == "agent_response":
                    text = step.get("text_delta")
            if isinstance(text, str) and text and on_delta is not None and (cancel is None or not cancel.cancelled):
                on_delta(text)
            return
        if tool == "opencode":
            part = event.get("part")
            text_val = part.get("text") if isinstance(part, dict) else None
            if not isinstance(text_val, str) or not text_val:
                return
            if event_type == "reasoning":
                streamed_thinking.append(text_val)
                if on_thinking_delta is not None and (cancel is None or not cancel.cancelled):
                    on_thinking_delta(text_val)
            elif event_type == "text":
                if on_delta is not None and (cancel is None or not cancel.cancelled):
                    on_delta(text_val)
            return
        text_val = event.get("text")
        if not isinstance(text_val, str) or not text_val:
            return
        if event_type == "thinking":
            streamed_thinking.append(text_val)
            if on_thinking_delta is not None and (cancel is None or not cancel.cancelled):
                on_thinking_delta(text_val)
        elif event_type == "text":
            if on_delta is not None and (cancel is None or not cancel.cancelled):
                on_delta(text_val)

    def _on_stream_chunk(chunk: bytes) -> None:
        nonlocal pending
        pending += decoder.decode(chunk, final=False)
        while "\n" in pending:
            line, pending = pending.split("\n", 1)
            _process_stream_line(line)

    stream_hook = (
        _on_stream_chunk
        if on_delta is not None or on_thinking_delta is not None
        else None
    )

    with tempfile.TemporaryDirectory(prefix="vibebaton-assistant-") as tmp:
        root = Path(tmp).resolve()
        workspace = _workspace(root, cwd_factory)
        result = asyncio.run(_invoke_cancellable(
            read_only,
            model=spec,
            effort=effort,
            prompt=prompt,
            cancel=cancel,
            cwd=workspace,
            prompt_file=root / "prompt.md",
            output_file=root / "out.json",
            on_stdout_chunk=stream_hook,
        ))

    if stream_hook is not None:
        pending += decoder.decode(b"", final=True)
        if pending:
            _process_stream_line(pending)

    if result is None:
        return ReadOnlyCliResult(model=spec, text="", usage=None, cancelled=True)
    if result.status != "ok":
        raise RuntimeError(f"{provider.name} returned {result.status}: {result.failure_excerpt(200)}")
    text = _agy_markdown(result.stdout) if tool == "agy" else result.text
    thinking = (
        "\n\n".join(streamed_thinking)
        if streamed_thinking
        else (
            _extract_dsh_thinking(result.stdout)
            if tool == "dsh"
            else (_extract_opencode_thinking(result.stdout) if tool == "opencode" else "")
        )
    )
    usage = _usage(result, tool)
    with suppress(Exception):
        quota_parser.record_passive_quota_windows(provider.name, result.stdout)
    return ReadOnlyCliResult(model=spec, text=text, usage=usage, cancelled=False, thinking=thinking)
