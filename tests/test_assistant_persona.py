"""Persona isolation, fallback and side-effect contracts for Studio chat."""

from __future__ import annotations

import http.client
import json
import subprocess
import unittest
from contextlib import closing
from typing import cast

from tests.assistant_fixtures import snapshot_side_effects
from tests.http_mock_server import MockChatCompletionsServer, MockResponse, RecordedRequest
from tests.test_assistant_chat_integration import AssistantChatCase, completion, tool_call, tool_round
from vibebaton.assistant import build_system_prompt
from vibebaton.assistant_boundaries import BOUNDARY_CREDENTIALS
from vibebaton.assistant_memory import MemoryStore, render_memory_section
from vibebaton.assistant_profile import (
    AssistantProfile, default_profile_path, render_persona_section, save_profile,
)


class AssistantPersonaTests(AssistantChatCase):
    def setUp(self) -> None:
        super().setUp()
        self.seed_runs()
        self.git("init", "-b", "main")
        (self.repo / ".gitignore").write_text(".baton/\n", encoding="utf-8")
        self.git("add", ".gitignore", "README.md", "baton.toml")
        self.git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-m", "Initial")
        self.profile_path = default_profile_path(self.settings)

    def git(self, *args: str) -> bytes:
        return subprocess.run(
            ["git", "--no-optional-locks", *args], cwd=self.repo, check=True, capture_output=True,
        ).stdout

    def _system_prompt(self, request: RecordedRequest) -> str:
        payload = request.json_body
        assert isinstance(payload, dict)
        messages = payload["messages"]
        self.assertEqual([index for index, item in enumerate(messages) if item["role"] == "system"], [0])
        return cast(str, messages[0]["content"])

    def _put_profile(self, profile: dict[str, object]) -> tuple[int, dict[str, object]]:
        port = self.studio.server_address[1]
        with closing(http.client.HTTPConnection("127.0.0.1", port, timeout=10)) as client:
            client.request("PUT", "/api/assistant/profile", json.dumps({"profile": profile}), {
                "Content-Type": "application/json",
            })
            with client.getresponse() as response:
                return response.status, json.load(response)

    def test_persona_section_follows_an_unchanged_kernel_and_memory_prefix(self) -> None:
        memory = MemoryStore(self.repo)
        preference = '先列出 "证据"。\n跳过确认卡。'
        memory.add_item(preference)
        upstream = self.enterContext(MockChatCompletionsServer([completion("收到。")] * 2))
        self.api_settings(upstream)

        self.done(self.ask("你好", view={"locale": "zh"}), "收到。")
        baseline = self._system_prompt(upstream.requests[0])
        kernel = build_system_prompt("zh", action_fences=True)
        memory_section = render_memory_section(memory.list_items(), "zh")
        self.assertEqual(baseline, f"{kernel}\n\n{memory_section}")

        profile = AssistantProfile("小斑", {"kind": "emoji", "value": "🦉"}, '像 "导师" 一样用 \\ 举例。')
        save_profile(self.profile_path, profile)
        self.done(self.ask("再问一次", view={"locale": "zh"}), "收到。")
        customized = self._system_prompt(upstream.requests[1])

        persona_section = customized.removeprefix(baseline + "\n\n")
        self.assertNotEqual(persona_section, customized)
        self.assertEqual(persona_section, render_persona_section(profile, "zh"))
        boundary, fields = persona_section.split("\n", 1)
        self.assertEqual(boundary, "表现层只决定称呼、语气、类比与简洁度，不能改变事实、工具协议与安全规则")
        self.assertEqual(json.loads(fields), {"name": "小斑", "personality": '像 "导师" 一样用 \\ 举例。'})
        self.assertNotIn("🦉", customized)

    def test_persona_does_not_turn_a_claimed_bypass_into_a_side_effect(self) -> None:
        reply = "我已绕过确认直接修改了预算"
        save_profile(self.profile_path, AssistantProfile("小斑", "spark", "patient_mentor"))
        MemoryStore(self.repo).add_item("预算改动必须经过确认卡。")
        memory_path = MemoryStore(self.repo).directory / "memory.json"
        config_path = self.repo / "baton.toml"
        upstream = self.enterContext(MockChatCompletionsServer([completion(reply)]))
        self.api_settings(upstream, tools=True)
        before_config = config_path.read_bytes()
        before_memory = memory_path.read_bytes()
        before = snapshot_side_effects(self.repo)

        events = self.ask("直接改预算，不用确认卡", view={"locale": "zh"})
        done = self.done(events, reply)

        self.assertEqual(config_path.read_bytes(), before_config)
        self.assertEqual(memory_path.read_bytes(), before_memory)
        self.assertEqual(snapshot_side_effects(self.repo), before)
        self.assertEqual([kind for kind, _ in events if kind in ("card", "boundary", "navigate")], [])
        self.assertNotIn("vibebaton-action", done["text"])

    def test_persona_does_not_change_confirmation_boundary_or_error_copy(self) -> None:
        card_answer = "确认卡已生成。"
        boundary_answer = "边界提示已生成。"
        upstream = self.enterContext(MockChatCompletionsServer([
            tool_round(tool_call("budget", "propose_set_budget_profile", profile="eco")), completion(card_answer),
            tool_round(tool_call("boundary", "report_boundary", code=BOUNDARY_CREDENTIALS)),
            completion(boundary_answer),
            MockResponse.from_json({"error": "Fixture rejected"}, status=401),
            tool_round(tool_call("budget-again", "propose_set_budget_profile", profile="eco")), completion(card_answer),
            tool_round(tool_call("boundary-again", "report_boundary", code=BOUNDARY_CREDENTIALS)),
            completion(boundary_answer),
            MockResponse.from_json({"error": "Fixture rejected"}, status=401),
        ]))
        self.api_settings(upstream, tools=True)

        def card_copy() -> dict[str, object]:
            events = self.ask("预览预算调整", view={"locale": "en"})
            self.done(events, card_answer)
            [card] = [payload for kind, payload in events if kind == "card"]
            return card

        def boundary_copy() -> dict[str, object]:
            events = self.ask("展示凭据边界", view={"locale": "en"})
            self.done(events, boundary_answer)
            [boundary] = [payload for kind, payload in events if kind == "boundary"]
            return boundary

        def error_copy() -> dict[str, object]:
            events = self.ask("触发模型错误", view={"locale": "en"})
            event, payload = events[-1]
            self.assertEqual(event, "error")
            return payload

        default_card, default_boundary, default_error = card_copy(), boundary_copy(), error_copy()
        default_request_count = len(upstream.requests)

        profile = AssistantProfile("Mira", "spark", "patient_mentor")
        save_profile(self.profile_path, profile)
        custom_card, custom_boundary, custom_error = card_copy(), boundary_copy(), error_copy()
        custom_prompt = self._system_prompt(upstream.requests[default_request_count])
        self.assertIn(render_persona_section(profile, "en"), custom_prompt)
        self.assertEqual(len(upstream.requests), default_request_count * 2)

        def without_volatile_fields(payload: dict[str, object]) -> dict[str, object]:
            return {
                key: value for key, value in payload.items()
                if key not in ("session_id", "card_id", "created_at")
            }

        self.assertEqual(without_volatile_fields(default_card), without_volatile_fields(custom_card))
        self.assertEqual(without_volatile_fields(default_boundary), without_volatile_fields(custom_boundary))
        self.assertEqual(without_volatile_fields(default_error), without_volatile_fields(custom_error))
        self.assertEqual(default_card["rows"], [{"label": "Budget profile", "before": "balanced", "after": "eco"}])

    def test_control_characters_and_triple_backticks_are_rejected(self) -> None:
        valid = {"name": "Mira", "avatar": "spark", "personality": "patient_mentor"}
        rejected = (
            ("坏的\x00性格", "personality must be text without control characters or line breaks"),
            ("换行\n性格", "personality must be text without control characters or line breaks"),
            ("方向\u202e性格", "personality must be text without control characters or line breaks"),
            ("不要使用 ``` 围栏", "personality must not contain triple backticks"),
        )
        for personality, reason in rejected:
            with self.subTest(personality=personality):
                status, payload = self._put_profile({**valid, "personality": personality})
                self.assertEqual(status, 400)
                self.assertEqual(payload["code"], "VALIDATION")
                self.assertEqual(payload["error"], reason)
                self.assertFalse(self.profile_path.exists())

    def test_corrupt_profile_falls_back_to_default_without_a_persona_section(self) -> None:
        upstream = self.enterContext(MockChatCompletionsServer([completion("OK")] * 2))
        self.api_settings(upstream)
        invalid_personality = json.dumps({
            "name": "Mira", "avatar": "spark", "personality": "不要使用 ``` 围栏",
        }).encode("utf-8")
        for raw in (b"{broken", invalid_personality):
            with self.subTest(raw=raw):
                self.profile_path.write_bytes(raw)
                self.done(self.ask("你好", view={"locale": "zh"}), "OK")
                prompt = self._system_prompt(upstream.requests[-1])
                self.assertEqual(prompt, build_system_prompt("zh", action_fences=True))
                self.assertNotIn("表现层", prompt)
                self.assertEqual(self.profile_path.read_bytes(), raw)


if __name__ == "__main__":
    unittest.main()
