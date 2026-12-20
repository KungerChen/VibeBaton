"""Tests for Phase 34b M2: run-level chat continuity, chat log run_id, and conclusion-first presets."""

from __future__ import annotations

import json
import unittest
from typing import cast

from tests.http_mock_server import MockChatCompletionsServer, RecordedRequest
from tests.test_assistant_chat_integration import AssistantChatCase, completion, tool_call, tool_round
from vibebaton import assistant_export
from vibebaton.assistant import build_system_prompt
from vibebaton.assistant_memory import LogRecord, MemoryStore
from vibebaton.assistant_profile import (
    DEFAULT_PROFILE,
    AssistantProfile,
    default_profile_path,
    render_persona_section,
    save_profile,
)
from vibebaton.schemas import MilestoneSpec, PlanDAG, RunStatus, TaskSpec


def _register_run_with_two_tasks(case: AssistantChatCase, run_id: str) -> None:
    rfc = case.repo / "00_RFC.md"
    if not rfc.exists():
        rfc.write_text("# RFC\n", encoding="utf-8")
    case.studio.store.create_run(case.repo, rfc, mode="overnight", run_id=run_id)
    with case.studio.store._connect() as conn:
        conn.execute("UPDATE runs SET status = ? WHERE id = ?", (RunStatus.RUNNING.value, run_id))
    case.studio.store.register_plan(
        run_id,
        PlanDAG(
            rfc_version="v1.0",
            complexity_tier="S",
            milestones=[
                MilestoneSpec(
                    id="M1",
                    title="M1",
                    gate_commands=["pytest -q"],
                    tasks=[
                        TaskSpec(id="T1", title="Task 1", allowed_paths=["a.py"], verify_cmd="pytest -q"),
                        TaskSpec(id="T2", title="Task 2", allowed_paths=["b.py"], verify_cmd="pytest -q"),
                    ],
                )
            ],
        ),
    )


def _messages(request: RecordedRequest) -> list[dict[str, object]]:
    body = request.json_body
    assert isinstance(body, dict)
    return cast(list[dict[str, object]], body["messages"])


class TestAssistantRunChat(AssistantChatCase):
    def test_same_run_task_and_tool_tier_switch_keep_history_and_label_prefetch_task(self) -> None:
        _register_run_with_two_tasks(self, "run-a")
        _register_run_with_two_tasks(self, "run-b")
        upstream = self.enterContext(MockChatCompletionsServer([
            tool_round(tool_call("c1", "get_run_state", run_id="run-a")),
            completion("Reply 1"),
            completion("Reply 2"),
            completion("Reply 3"),
            completion("Reply 4"),
        ]))

        # Turn 1: tool tier, run-a / T1
        self.api_settings(upstream, tools=True)
        sid = self.done(self.ask("Check T1", view={"run_id": "run-a", "task_id": "T1", "locale": "en"}), "Reply 1")["session_id"]

        # Turn 2: tool tier, run-a / T2 -> keeps full history including tool_calls and role=tool
        self.done(self.ask("Check T2", view={"run_id": "run-a", "task_id": "T2", "locale": "en"}, session_id=sid), "Reply 2")
        msgs2 = _messages(upstream.requests[2])
        self.assertTrue(any(m["role"] == "user" and m["content"] == "Check T1" for m in msgs2))
        self.assertTrue(any(m["role"] == "assistant" and m["content"] == "Reply 1" for m in msgs2))
        self.assertTrue(any(m["role"] == "tool" or m.get("tool_calls") for m in msgs2))

        # Turn 3: non-tool prefetch tier, run-a / T2 -> keeps plain history, strips tool messages, labels task_id
        self.api_settings(upstream, tools=False)
        self.done(self.ask("Summarize T2", view={"run_id": "run-a", "task_id": "T2", "locale": "en"}, session_id=sid), "Reply 3")
        msgs3 = _messages(upstream.requests[3])
        self.assertTrue(any(m["role"] == "user" and m["content"] == "Check T1" for m in msgs3))
        self.assertTrue(any(m["role"] == "assistant" and m["content"] == "Reply 2" for m in msgs3))
        self.assertFalse(any(m["role"] == "tool" or m.get("tool_calls") for m in msgs3))
        last_payload = json.loads(cast(str, msgs3[-1]["content"]))
        self.assertEqual(last_payload["current_view"], {"run_id": "run-a", "task_id": "T2"})

        # Turn 4: switching run_id resets prompt history (isolated)
        self.done(self.ask("Check run B", view={"run_id": "run-b", "task_id": "T1", "locale": "en"}, session_id=sid), "Reply 4")
        msgs4 = _messages(upstream.requests[4])
        self.assertFalse(any(m["role"] == "user" and m["content"] == "Check T1" for m in msgs4))

    def test_chat_logs_record_run_id_and_legacy_logs_without_run_id_stay_readable(self) -> None:
        _register_run_with_two_tasks(self, "run-log-1")
        upstream = self.enterContext(MockChatCompletionsServer([completion("Logged reply")]))
        self.api_settings(upstream, tools=False)
        sid = self.done(self.ask("Hello run", view={"run_id": "run-log-1", "locale": "en"}), "Logged reply")["session_id"]

        store = MemoryStore(self.repo)
        # Seed a legacy log file without run_id.
        legacy_id = "0" * 32
        store.append_records(legacy_id, [
            LogRecord(id="1" * 32, at="2026-01-01T00:00:00.000000Z", role="user", text="Legacy prompt"),
            LogRecord(id="2" * 32, at="2026-01-01T00:00:01.000000Z", role="assistant", text="Legacy reply"),
        ])

        sessions = {s["session_id"]: s for s in store.list_sessions()}
        self.assertEqual(sessions[sid].get("run_id"), "run-log-1")
        self.assertNotIn("run_id", sessions[legacy_id])

        _, md = assistant_export.build_export(store, "all", None, None, "markdown", False, None)
        self.assertIn("- Run: run-log-1", md)
        self.assertIn("Legacy prompt", md)

    def test_conclusion_first_only_for_non_default_preset_and_default_prompt_untouched(self) -> None:
        # Default profiles return empty persona section -> system prompt stays untouched.
        self.assertEqual(render_persona_section(DEFAULT_PROFILE("en"), "en"), "")
        self.assertEqual(render_persona_section(DEFAULT_PROFILE("zh"), "zh"), "")
        self.assertNotIn("response_order", build_system_prompt("en", action_fences=True))

        # Non-default built-in preset includes conclusion-first response_order.
        zh_preset = render_persona_section(AssistantProfile("导师", "book", "patient_mentor"), "zh")
        _, zh_json = zh_preset.split("\n", 1)
        self.assertEqual(json.loads(zh_json)["response_order"], "先给结论，再给依据与下一步")

        en_preset = render_persona_section(AssistantProfile("Architect", "compass", "rigorous_architect"), "en")
        _, en_json = en_preset.split("\n", 1)
        self.assertEqual(
            json.loads(en_json)["response_order"],
            "Lead with the conclusion first, then evidence and next steps.",
        )

        # Custom freeform personality keeps legacy exact {"name", "personality"} payload.
        custom = render_persona_section(AssistantProfile("小斑", "spark", "custom style"), "zh")
        _, custom_json = custom.split("\n", 1)
        self.assertEqual(json.loads(custom_json), {"name": "小斑", "personality": "custom style"})

        # End-to-end check with saved non-default preset.
        save_profile(default_profile_path(self.settings), AssistantProfile("Architect", "compass", "rigorous_architect"))
        upstream = self.enterContext(MockChatCompletionsServer([completion("OK")]))
        self.api_settings(upstream, tools=False)
        self.done(self.ask("Status?", view={"locale": "en"}), "OK")
        sys_prompt = cast(str, _messages(upstream.requests[0])[0]["content"])
        self.assertIn("Lead with the conclusion first", sys_prompt)


if __name__ == "__main__":
    unittest.main()
