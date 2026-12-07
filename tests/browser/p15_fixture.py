"""Serve disposable Phase 15 Studio workspaces with a scriptable model.

The browser driver owns the run directory and stops Studio by closing stdin.
Use --tier to choose how the same model script reaches the assistant.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from threading import Thread
from typing import Literal
from unittest.mock import patch

from tests.assistant_fixtures import WORKSPACE_MODEL, WORKSPACE_RUN_IDS, make_workspace_pair
from tests.browser.p13_fixture import isolate_home
from tests.browser.p14_fixture import ready_provider
from vibebaton import assistant, assistant_config, cli_registry, guided_session, web_assistant
from vibebaton.assistant_action_fence import ACTION_FENCE_INFO
from vibebaton.assistant_cli import CancellationSignal, ReadOnlyCliResult
from vibebaton.assistant_config import AdvancedConfig, ApiConfig, AssistantConfig, CliConfig, ProbeResult
from vibebaton.assistant_memory import MemoryStore
from vibebaton.assistant_transport import ChatMessage, ToolCall, ToolSpec, TransportResult
from vibebaton.config import ProviderConfig
from vibebaton.web_server import create_server


Tier = Literal["tools", "prefetch", "cli"]
TIERS: tuple[Tier, ...] = ("tools", "prefetch", "cli")
FIXTURE_EMAIL = "p15-fixture@example.com"
MEMORIES = {"A": f"P15 workspace A: release contact {FIXTURE_EMAIL}", "B": "P15 workspace B: release checklist"}
REMEMBER = {
    "en": {"question": "Remember: Use English for commit messages in this project",
           "content": "Use English for commit messages in this project"},
    "zh": {"question": "记住：本项目提交信息用英文", "content": "本项目提交信息用英文"},
}
MEMORY_LIMIT = 3000
ECHO_PREFIX = "Memory from system prompt: "
CLI_CONVERSATION_HEADER = "\n\nConversation data (JSON):\n"
MODEL = "p15-fixture"


def injected_memories(system: str) -> list[str]:
    """Read the localized memory data segment from the actual system prompt."""
    lines = system.splitlines()
    for index, line in enumerate(lines):
        if line in ("Project memory", "项目记忆"):
            memories = json.loads(lines[index + 2])
            assert isinstance(memories, list) and all(isinstance(item, str) for item in memories), memories
            return memories
    return []


def scripted_reply(system: str, user: str, *, tools: bool, after_tool: bool) -> TransportResult:
    """Remember requests propose a card. Any other request echoes injected memory."""
    question = json.loads(user)["question"] if user.startswith('{"question":') else user
    for locale, request in REMEMBER.items():
        if question != request["question"]:
            continue
        params = {"content": request["content"]}
        preview = "可以查看记忆预览。" if locale == "zh" else "Review the memory preview."
        if tools and not after_tool:
            call = ToolCall("p15-save", "propose_save_memory", json.dumps(params, ensure_ascii=False))
            return TransportResult(tool_calls=[call], finish_reason="tool_calls")
        if not tools and not after_tool:
            action = json.dumps({"action": "save_memory", "params": params}, ensure_ascii=False)
            preview = f"```{ACTION_FENCE_INFO}\n{action}\n```\n{preview}"
        return TransportResult(text=preview, finish_reason="stop")
    memories = injected_memories(system)
    echo = " | ".join(memories) if memories else "(none)"
    return TransportResult(text=ECHO_PREFIX + echo, finish_reason="stop")


def http_model(
    *, messages: Sequence[ChatMessage], tools: Sequence[ToolSpec] = (),
    on_delta: Callable[[str], None] | None = None, cancel_token: CancellationSignal | None = None,
    **options: object,
) -> TransportResult:
    if cancel_token is not None and cancel_token.cancelled:
        return TransportResult(cancelled=True)
    assert messages[0].role == "system"
    user_index = next(index for index in reversed(range(len(messages))) if messages[index].role == "user")
    after_tool = any(message.role == "tool" for message in messages[user_index + 1:])
    reply = scripted_reply(messages[0].content or "", messages[user_index].content or "",
                           tools=bool(tools), after_tool=after_tool)
    if on_delta is not None and reply.text:
        on_delta(reply.text)
    return reply


def cli_model(
    provider: ProviderConfig, model: str, effort: str | None, prompt: str, cancel: CancellationSignal | None,
) -> ReadOnlyCliResult:
    if cancel is not None and cancel.cancelled:
        return ReadOnlyCliResult(model, "", None, True)
    system, conversation = prompt.split(CLI_CONVERSATION_HEADER, 1)
    user = next(message["content"] for message in reversed(json.loads(conversation)) if message["role"] == "user")
    reply = scripted_reply(system, user, tools=False, after_tool=False)
    return ReadOnlyCliResult(model, reply.text, None, False)


def fixture_config(tier: Tier) -> AssistantConfig:
    advanced = AdvancedConfig(memory_inject_chars=MEMORY_LIMIT)
    if tier == "cli":
        return AssistantConfig(mode="cli", cli=CliConfig("codex_sub", WORKSPACE_MODEL, "high"), advanced=advanced)
    api = ApiConfig(base_url="http://127.0.0.1:1", model=MODEL)
    tools = tier == "tools"
    probe = ProbeResult(True, tools, tools, tools, "2026-12-07T00:00:00Z")
    return AssistantConfig(mode="api", api=api, probes={(api.base_url, api.model): probe}, advanced=advanced)


def serve(dist: Path, run_dir: Path, tier: Tier = "tools") -> None:
    if not (dist / "index.html").is_file():
        raise FileNotFoundError(f"Studio build missing at {dist}")
    home = run_dir / "home"
    isolate_home(home)
    os.environ["VIBEBATON_DISABLE_MODEL_SYNC"] = "1"
    local = home / ".vibebaton"
    local.mkdir()
    credentials = local / "credentials.json"
    credentials.write_text("{}\n", encoding="utf-8")
    settings = local / "assistant_config.json"
    profile = local / "profiles" / "assistant_profile.json"
    assistant_config.save(fixture_config(tier), settings)

    repo_a, repo_b = make_workspace_pair(run_dir / "workspaces")
    projects = {}
    for repo, run_id in zip((repo_a, repo_b), WORKSPACE_RUN_IDS, strict=True):
        memory = MEMORIES[repo.name]
        MemoryStore(repo).add_item(memory)
        session = guided_session.default_session()
        session.update(active_stage="build", active_run_id=run_id, workspace_path=str(repo))
        guided_session.save_session(repo, session)
        projects[repo.name] = {"path": str(repo), "runId": run_id, "memory": memory}

    scan: cli_registry.CliScanResult = {"drivers": [], "http_api_keys_present": [], "scanned_at": 0.0}
    if tier == "cli":
        scan["drivers"].append({
            "id": "codex", "status": "ready", "binary_path": str(local / "codex"), "version": MODEL,
            "prereq_missing": [], "reason_en": "Fixture provider is ready", "reason_zh": "替身已就绪",
        })
    with (
        patch.object(Path, "home", return_value=home),
        patch.object(cli_registry, "scan_host_clis", return_value=scan),
        patch.object(web_assistant, "_custom_models", return_value=[{"id": MODEL, "label": MODEL, "efforts": []}]),
        patch.object(web_assistant, "chat_completions", http_model),
        patch.object(assistant, "run_read_only_cli", cli_model),
        create_server(
            repo_a, port=0, static_dir=dist, credentials_path=credentials,
            assistant_config_path=settings, assistant_profile_path=profile, provider_probe=ready_provider,
        ) as server,
    ):
        def stop_on_eof() -> None:
            for _ in sys.stdin:
                pass
            server.shutdown()

        manifest = run_dir / "server.json"
        pending = manifest.with_suffix(".tmp")
        pending.write_text(json.dumps({
            "origin": f"http://127.0.0.1:{server.server_port}",
            "projects": projects,
            "tier": tier,
            "profilePath": str(profile),
            "remember": REMEMBER,
            "memoryLimit": MEMORY_LIMIT,
            "privateEmail": FIXTURE_EMAIL,
            "echoPrefix": ECHO_PREFIX,
        }, ensure_ascii=False), encoding="utf-8")
        pending.replace(manifest)
        Thread(target=stop_on_eof, daemon=True).start()
        server.serve_forever()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dist", type=Path)
    parser.add_argument("run_dir", type=Path)
    parser.add_argument("--tier", choices=TIERS, default="tools")
    args = parser.parse_args()
    serve(args.dist.resolve(), args.run_dir.resolve(), args.tier)
