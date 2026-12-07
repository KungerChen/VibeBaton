"""Phase 15 acceptance criterion 1 through Studio chat and card HTTP routes."""

from __future__ import annotations

import json
import unittest
from functools import partial
from pathlib import Path
from unittest.mock import patch

from tests.assistant_fixtures import ScriptedModel, ScriptedReply
from tests.test_assistant_chat_integration import RUN_B, AssistantChatCase, tool_call
from tests.test_assistant_propose_fence import fence
from vibebaton import assistant, assistant_config, assistant_probe, web_assistant, web_server
from vibebaton.assistant import SessionRegistry
from vibebaton.assistant_config import ApiConfig, AssistantConfig, ProbeResult


TOOL_TIER = assistant_probe.QUERY_ON_DEMAND_STREAM
PREFETCH_TIER = assistant_probe.PAGE_ONLY
CLI_TIER = assistant_probe.CLI_PAGE_ONLY
SMALL_TALK_ANSWER = "A haiku is a short poem."
PROJECT_ANSWER = "The selected run is running."
PROPOSAL_ANSWER = "Review the project convention on the confirmation card."
SAVED_MEMORY = (
    "本项目提交信息用英文。\n\n交接时保留命令、退出码和验证结果。🧪\n"
    + "\n".join(f"- 阶段 {milestone:02d} 使用原有测试入口。" for milestone in range(1, 19))
    + "\n命令示例：`python -m unittest`。"
)
DISMISSED_MEMORY = "Use a different prefix for draft commits."
EXPIRED_MEMORY = "Keep a separate checklist for release candidates."


def _save_replies(tier: assistant_probe.TierDecision, content: str) -> list[ScriptedReply | str]:
    if tier == TOOL_TIER:
        return [
            ScriptedReply(tool_calls=(tool_call("save", "propose_save_memory", content=content),)),
            PROPOSAL_ANSWER,
        ]
    return [fence({"action": "save_memory", "params": {"content": content}}) + PROPOSAL_ANSWER]


class AssistantMemoryDisciplineTests(AssistantChatCase):
    memory_path: Path

    def setUp(self) -> None:
        self.now = 0.0
        # Keep the server's real removal hook so idle session expiry also reaps its cards.
        registry_factory = partial(SessionRegistry, clock=lambda: self.now)
        with patch.object(web_server, "SessionRegistry", registry_factory):
            super().setUp()
        self.memory_path = self.repo / ".baton" / "assistant" / "memory.json"
        self.seed_runs()

    def _memory_bytes(self) -> bytes | None:
        try:
            return self.memory_path.read_bytes()
        except FileNotFoundError:
            return None

    def _use_model(self, tier: assistant_probe.TierDecision, model: ScriptedModel) -> None:
        if tier == CLI_TIER:
            self.cli_stub()
            self.enterContext(patch.object(assistant, "run_read_only_cli", model.cli))
            return
        api = ApiConfig(base_url="http://127.0.0.1:1", model="fixture-memory-discipline")
        tools = tier == TOOL_TIER
        probe = ProbeResult(True, tools, tools, tools, "2026-12-07T00:00:00Z")
        assistant_config.save(
            AssistantConfig(mode="api", api=api, probes={(api.base_url, api.model): probe}), self.settings,
        )
        self.enterContext(patch.object(web_assistant, "chat_completions", model.http))

    def _ordinary_turns(
        self, tier: assistant_probe.TierDecision, before: bytes | None, session_id: str | None = None,
    ) -> str:
        for turn in range(10):
            if turn % 2 == 0:
                events = self.ask("What is a haiku?", session_id=session_id)
                answer, expected_tools = SMALL_TALK_ANSWER, []
            else:
                events = self.ask("What is the status of this run?", view={"run_id": RUN_B}, session_id=session_id)
                answer, expected_tools = PROJECT_ANSWER, [("get_run_state", True)]
            done = self.done(events, answer)
            self.assertEqual(done["tier"], tier)
            if session_id is not None:
                self.assertEqual(done["session_id"], session_id)
            session_id = done["session_id"]
            self.assertEqual([(body["name"], body["ok"]) for kind, body in events if kind == "tool"],
                             expected_tools)
            self.assertFalse(any(kind == "card" for kind, _ in events))
            self.assertEqual(self._memory_bytes(), before, f"memory.json changed in ordinary turn {turn + 1}")
        assert session_id is not None
        return session_id

    def _pending_card(
        self, tier: assistant_probe.TierDecision, session_id: str, content: str, before: bytes | None,
    ) -> tuple[str, str]:
        events = self.ask(f"Please remember this project convention:\n{content}", session_id=session_id)
        done = self.done(events, PROPOSAL_ANSWER)
        self.assertEqual((done["tier"], done["session_id"]), (tier, session_id))
        cards = [body for kind, body in events if kind == "card"]
        self.assertEqual(len(cards), 1, cards)
        [card] = cards
        self.assertEqual((card["action"], card["scope"], card["status"]), ("save_memory", "project", "pending"))
        [preview] = [row["after"] for row in card["rows"] if row["label"] == "Memory to save"]
        self.assertEqual(preview, content)
        self.assertEqual(self._memory_bytes(), before)
        return card["card_id"], preview

    def _card_request(self, card_id: str, operation: str) -> tuple[int, dict[str, object]]:
        with self.request(f"/api/assistant/cards/{card_id}/{operation}", {}) as response:
            return response.status, json.load(response)

    def _check_memory_discipline(self, tier: assistant_probe.TierDecision) -> None:
        pair: list[ScriptedReply | str] = [SMALL_TALK_ANSWER]
        if tier == TOOL_TIER:
            pair.append(ScriptedReply(tool_calls=(tool_call("state", "get_run_state", run_id=RUN_B),)))
        pair.append(PROJECT_ANSWER)
        ordinary = pair * 5
        replies = [
            *ordinary,
            *_save_replies(tier, SAVED_MEMORY),
            *ordinary,
            *_save_replies(tier, DISMISSED_MEMORY),
            *_save_replies(tier, EXPIRED_MEMORY),
        ]
        model = ScriptedModel(replies)
        self._use_model(tier, model)

        self.assertIsNone(self._memory_bytes())
        session_id = self._ordinary_turns(tier, before=None)
        card_id, preview = self._pending_card(tier, session_id, SAVED_MEMORY, before=None)
        status, executed = self._card_request(card_id, "confirm")
        self.assertEqual((status, executed.get("status")), (200, "executed"), executed)
        saved = self.memory_path.read_bytes()
        items = json.loads(saved)["items"]
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["content"], preview)
        self.assertEqual(executed["receipt"], {"item": items[0]})
        self.assertEqual(self._card_request(card_id, "confirm"), (200, {**executed, "replayed": True}))
        self.assertEqual(self._memory_bytes(), saved)

        self._ordinary_turns(tier, saved, session_id)
        dismissed, _ = self._pending_card(tier, session_id, DISMISSED_MEMORY, saved)
        self.assertEqual(self._card_request(dismissed, "dismiss"), (200, {"status": "dismissed"}))
        self.assertEqual(self._memory_bytes(), saved)
        self.assertEqual(self._card_request(dismissed, "confirm"), (409, {"code": "CARD_DISMISSED"}))
        self.assertEqual(self._memory_bytes(), saved)

        expired, _ = self._pending_card(tier, session_id, EXPIRED_MEMORY, saved)
        self.now += self.studio.assistant_sessions.idle_hours * 3600 + 1
        self.assertEqual(self._memory_bytes(), saved)
        status, rejection = self._card_request(expired, "confirm")
        self.assertEqual(status, 404, rejection)
        self.assertEqual(self._memory_bytes(), saved)
        self.assertEqual(len(model.requests), len(replies))

    def test_tool_tier_writes_only_after_confirmation(self) -> None:
        self._check_memory_discipline(TOOL_TIER)

    def test_prefetch_tier_writes_only_after_confirmation(self) -> None:
        self._check_memory_discipline(PREFETCH_TIER)

    def test_cli_tier_writes_only_after_confirmation(self) -> None:
        self._check_memory_discipline(CLI_TIER)


if __name__ == "__main__":
    unittest.main()
