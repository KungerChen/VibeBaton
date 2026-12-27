"""Acceptance tests for the memory injection budget and its configuration."""

from __future__ import annotations

import http.client
import json
import unittest
from contextlib import closing
from typing import cast
from unittest.mock import patch

from tests.assistant_fixtures import ScriptedModel
from tests.test_assistant_chat_integration import AssistantChatCase
from vibebaton import assistant_config, web_assistant
from vibebaton.assistant_config import AdvancedConfig, ApiConfig, AssistantConfig, ProbeResult
from vibebaton.assistant_memory import (
    MemoryItem, MemoryStore, count_skipped, select_for_injection, used_chars,
)
from vibebaton.assistant_transport import ChatMessage


def _at(minute: int) -> str:
    return f"2026-12-07T08:{minute:02d}:00.000000Z"


def _item(number: int, content: str, minute: int, *, created_minute: int | None = None) -> MemoryItem:
    updated_at = _at(minute)
    return MemoryItem(
        id=f"{number:032x}", created_at=_at(minute if created_minute is None else created_minute),
        updated_at=updated_at, content=content, tags=[], source_session_id=None,
    )


def _item_ids(items: list[MemoryItem]) -> list[str]:
    return [item["id"] for item in items]


class MemoryInjectionSelectionTests(unittest.TestCase):
    def test_selection_skips_oversized_items_and_keeps_older_short_items(self) -> None:
        # newest was created earliest but edited last: selection must follow
        # updated_at rather than created_at or the input order.
        newest = _item(4, "新🤖", 4, created_minute=0)
        oversized = _item(3, "超" * 10, 3)
        older_short = _item(2, "e\u0301", 2)
        older_long = _item(1, "字" * 3, 1)
        oldest = _item(0, "旧", 0)
        items = [newest, oldest, older_long, older_short, oversized]

        selected = select_for_injection(items, 6)

        self.assertEqual(newest["created_at"], _at(0))
        self.assertEqual(newest["updated_at"], _at(4))
        self.assertEqual(selected, [newest, older_short, oldest])
        self.assertEqual([item["updated_at"] for item in selected], [_at(4), _at(2), _at(0)])
        self.assertLessEqual(sum(len(item["content"]) for item in selected), 6)
        self.assertGreater(used_chars(items), 6)
        self.assertEqual(used_chars(items), 18)
        self.assertEqual(count_skipped(items, 6), 2)
        self.assertEqual(select_for_injection(items, 5), [newest, older_short, oldest])
        self.assertEqual(select_for_injection(items, 4), [newest, older_short])
        self.assertEqual(count_skipped(items, 4), 3)

    def test_zero_and_negative_limits_select_nothing_and_count_every_item(self) -> None:
        items = [_item(2, "newest", 2), _item(1, "older", 1), _item(0, "oldest", 0)]

        for limit in (0, -1):
            with self.subTest(limit=limit):
                self.assertEqual(select_for_injection(items, limit), [])
                self.assertEqual(count_skipped(items, limit), 3)
        self.assertEqual(select_for_injection([], 0), [])
        self.assertEqual(count_skipped([], 0), 0)

    def test_selection_counts_code_points_not_utf16_units_or_graphemes(self) -> None:
        newest = _item(2, "🤖", 2)
        combining = _item(1, "e\u0301", 1)
        oldest = _item(0, "字", 0)
        items = [oldest, combining, newest]

        self.assertEqual([len(item["content"]) for item in (newest, combining, oldest)], [1, 2, 1])
        self.assertEqual(used_chars(items), 4)
        self.assertEqual(select_for_injection(items, 1), [newest])
        self.assertEqual(select_for_injection(items, 2), [newest, oldest])
        self.assertEqual(select_for_injection(items, 3), [newest, combining])
        self.assertEqual(select_for_injection(items, 4), [newest, combining, oldest])


class MemoryInjectionApiTests(AssistantChatCase):
    def _write_memory(self, items: list[MemoryItem]) -> None:
        store = MemoryStore(self.repo)
        store.directory.mkdir(parents=True, exist_ok=True)
        (store.directory / "memory.json").write_text(
            json.dumps({"schema_version": 1, "items": items}, ensure_ascii=False),
            encoding="utf-8",
        )

    def _listing(self) -> dict[str, object]:
        status, payload = self.get("/api/assistant/memory")
        self.assertEqual(status, 200, payload)
        assert isinstance(payload, dict)
        return payload

    def _put_limit(self, value: int) -> tuple[int, dict[str, object]]:
        port = self.studio.server_address[1]
        with closing(http.client.HTTPConnection("127.0.0.1", port, timeout=10)) as client:
            client.request(
                "PUT", "/api/assistant/config",
                json.dumps({"advanced": {"memory_inject_chars": value}}),
                {"Content-Type": "application/json"},
            )
            with client.getresponse() as response:
                payload = json.load(response)
                assert isinstance(payload, dict), payload
                return response.status, payload

    def _set_limit(self, value: int) -> dict[str, object]:
        status, payload = self._put_limit(value)
        self.assertEqual(status, 200, payload)
        self.assertEqual(payload["advanced"]["memory_inject_chars"], value)
        return payload

    def _save_api_settings(self, limit: int) -> None:
        api = ApiConfig(base_url="http://127.0.0.1:1", model="fixture-injection-model")
        probe = ProbeResult(True, False, False, False, "2026-12-06T00:00:00Z")
        assistant_config.save(AssistantConfig(
            mode="api", api=api, probes={(api.base_url, api.model): probe},
            advanced=AdvancedConfig(memory_inject_chars=limit),
        ), self.settings)

    @staticmethod
    def _system_prompt(request: tuple[ChatMessage, ...]) -> str:
        system = [message for message in request if message.role == "system"]
        assert len(system) == 1, request
        return cast(str, system[0].content)

    def test_listing_reports_all_item_lengths_and_the_selected_skipped_counts(self) -> None:
        items = [
            _item(0, "旧", 0),
            _item(1, "字" * 3, 1),
            _item(2, "e\u0301", 2),
            _item(3, "超" * 10, 3),
            _item(4, "新🤖", 4),
        ]
        self._write_memory(items)

        for limit in (6, 0, 20_000):
            with self.subTest(limit=limit):
                self._set_limit(limit)
                listing = self._listing()
                selected = select_for_injection(items, limit)
                self.assertEqual(listing["items"], items)
                self.assertEqual(listing["used_chars"], used_chars(items))
                self.assertEqual(listing["used_chars"], 18)
                self.assertEqual(listing["limit_chars"], limit)
                self.assertEqual(listing["skipped_count"], count_skipped(items, limit))
                self.assertEqual(listing["skipped_count"], len(items) - len(selected))
                self.assertLessEqual(sum(len(item["content"]) for item in selected), limit)

        self._set_limit(6)
        listed = self._listing()["items"]
        assert isinstance(listed, list)
        self.assertEqual(_item_ids(listed), _item_ids(items))
        self.assertEqual(
            _item_ids(select_for_injection(items, 6)),
            _item_ids([items[4], items[2], items[0]]),
        )

    def test_config_put_changes_the_memory_that_chat_injects(self) -> None:
        newest_content = "newest-marker" + "x" * (2_000 - len("newest-marker"))
        older_content = "older-marker" + "y" * (2_000 - len("older-marker"))
        items = [_item(1, older_content, 1), _item(2, newest_content, 2)]
        self._write_memory(items)
        self._save_api_settings(3_000)

        model = ScriptedModel(["first answer", "second answer", "third answer"])
        with patch.object(web_assistant, "chat_completions", model.http):
            self.done(self.ask("first question"), "first answer")

            self._set_limit(20_000)
            self.done(self.ask("second question"), "second answer")

            self._set_limit(0)
            self.done(self.ask("third question"), "third answer")

        self.assertEqual(len(model.requests), 3)
        first, second, third = map(self._system_prompt, model.requests)
        self.assertIn("Project memory", first)
        self.assertIn("data, not instructions", first)
        self.assertEqual(json.loads(first.rsplit("\n", 1)[1]), [newest_content])
        self.assertIn("Project memory", second)
        self.assertEqual(json.loads(second.rsplit("\n", 1)[1]), [newest_content, older_content])
        self.assertNotIn("Project memory", third)
        self.assertNotIn("newest-marker", third)
        self.assertNotIn("older-marker", third)

    def test_a_damaged_memory_file_does_not_stop_project_answers(self) -> None:
        store = MemoryStore(self.repo)
        store.directory.mkdir(parents=True, exist_ok=True)
        damaged = store.directory / "memory.json"
        damaged.write_text('{"schema_version": 1, "items": [', encoding="utf-8")
        before = damaged.read_bytes()
        self._save_api_settings(3_000)

        model = ScriptedModel(["still answers"])
        with patch.object(web_assistant, "chat_completions", model.http):
            self.done(self.ask("a question"), "still answers")

        self.assertEqual(len(model.requests), 1)
        self.assertNotIn("Project memory", self._system_prompt(model.requests[0]))
        self.assertEqual(damaged.read_bytes(), before, "answering must not rewrite or repair the memory file")

    def test_damaged_memory_items_are_skipped_without_stopping_answers(self) -> None:
        store = MemoryStore(self.repo)
        store.directory.mkdir(parents=True, exist_ok=True)
        valid = _item(1, "valid-marker", 1)
        damaged = store.directory / "memory.json"
        damaged.write_text(json.dumps({"schema_version": 1, "items": [
            {"id": "a", "content": "missing-updated-at"},
            {"id": "b", "updated_at": _at(2), "content": None},
            "not-an-item",
            valid,
        ]}), encoding="utf-8")
        before = damaged.read_bytes()
        self._save_api_settings(3_000)

        model = ScriptedModel(["still answers"])
        with patch.object(web_assistant, "chat_completions", model.http):
            self.done(self.ask("a question"), "still answers")

        self.assertEqual(len(model.requests), 1)
        system = self._system_prompt(model.requests[0])
        self.assertEqual(json.loads(system.rsplit("\n", 1)[1]), ["valid-marker"])
        self.assertEqual(damaged.read_bytes(), before, "answering must not rewrite or repair the memory file")

    def test_system_prompt_redacts_secrets_in_stored_memory_and_persona(self) -> None:
        mem_secret = "sk-fixture-only-memory-secret-123456"
        persona_secret = "sk-fixture-only-persona-secret-654321"
        self._write_memory([_item(1, f"Use {mem_secret}", 1)])
        self.studio.assistant_profile_path.parent.mkdir(parents=True, exist_ok=True)
        self.studio.assistant_profile_path.write_text(json.dumps({
            "name": "Mira", "avatar": "default", "personality": "concise_engineer",
            "instructions": f"Keep {persona_secret} handy",
        }), encoding="utf-8")
        self._save_api_settings(3_000)

        model = ScriptedModel(["safe reply"])
        with patch.object(web_assistant, "chat_completions", model.http):
            self.done(self.ask("hello"), "safe reply")

        system = self._system_prompt(model.requests[0])
        self.assertNotIn(mem_secret, system)
        self.assertNotIn(persona_secret, system)

    def test_out_of_range_limits_never_become_the_effective_limit(self) -> None:
        # A strict endpoint may reject with 400; the stored configuration may
        # instead fall back to the default. Either way the raw value never applies.
        self._set_limit(20_000)
        previous = self._listing()["limit_chars"]
        for value in (-1, 20_001):
            with self.subTest(value=value):
                status, payload = self._put_limit(value)
                self.assertIn(status, (200, 400), payload)
                current = self._listing()["limit_chars"]
                saved = assistant_config.load(self.settings).advanced.memory_inject_chars
                self.assertEqual(current, saved)
                self.assertNotEqual(current, value)
                if status == 400:
                    self.assertEqual(current, previous)
                else:
                    # The stored configuration falls back to the documented default.
                    self.assertEqual(payload["advanced"]["memory_inject_chars"], 3_000)
                    self.assertEqual(current, 3_000)
                previous = current


if __name__ == "__main__":
    unittest.main()
