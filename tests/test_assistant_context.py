"""Context clearing and compaction contracts for Studio chat."""

from __future__ import annotations

import unittest
from dataclasses import replace

from vibebaton.assistant import AssistantSession, estimate_tokens
from vibebaton.assistant_context import (
    clear_old_tool_results,
    compact_early_turns,
    estimate_messages_tokens,
    should_compact,
)
from vibebaton.assistant_transport import ChatMessage, ToolCall

RUN_ID = "run-20260101-abcd"
TASK_ID = "M2-T4"
COMMAND = "python -m unittest tests.test_assistant_context"


def _run_answer() -> str:
    return (
        f"Records show {RUN_ID} failed at task {TASK_ID} while running {COMMAND}; "
        "exit code 1. " + "event detail " * 40
    )


def _clear_messages() -> list[ChatMessage]:
    return [
        ChatMessage(role="system", content="You are the Studio assistant."),
        ChatMessage(role="user", content=f"Why did {RUN_ID} stop?"),
        ChatMessage(
            role="assistant",
            tool_calls=(
                ToolCall(id="call-1", name="get_run_state", arguments=f'{{"run_id": "{RUN_ID}"}}'),
            ),
        ),
        ChatMessage(role="tool", content=_run_answer(), tool_call_id="call-1"),
        ChatMessage(role="assistant", content=f"The run failed at task {TASK_ID}."),
        ChatMessage(role="user", content="Which command and exit code failed?"),
        ChatMessage(
            role="assistant",
            tool_calls=(
                ToolCall(
                    id="call-2",
                    name="get_task_detail",
                    arguments=f'{{"run_id": "{RUN_ID}", "task_id": "{TASK_ID}"}}',
                ),
            ),
        ),
        ChatMessage(
            role="tool",
            content=f"task {TASK_ID} exit code 1: " + "log line " * 20,
            tool_call_id="call-2",
        ),
        ChatMessage(role="assistant", content="The command failed with exit code 1."),
    ]


def _compaction_messages() -> list[ChatMessage]:
    early = (
        f"Records show {RUN_ID} stopped at task {TASK_ID}. The gate command {COMMAND} "
        f"returned exit code 1 and src/vibebaton/engine.py line 1234 owns the retry. "
        "I prefer short answers. " + "context detail " * 25
    )
    tool_result = (
        f"task {TASK_ID} exit code 1; command {COMMAND}; "
        "file src/vibebaton/engine.py line 1234; " + "gate output " * 30
    )
    return [
        ChatMessage(role="system", content="You are the Studio assistant."),
        ChatMessage(role="user", content=early),
        ChatMessage(
            role="assistant",
            tool_calls=(
                ToolCall(
                    id="call-gate",
                    name="get_gate_log",
                    arguments=f'{{"run_id": "{RUN_ID}", "log_key": "gate-1"}}',
                ),
            ),
        ),
        ChatMessage(role="tool", content=tool_result, tool_call_id="call-gate"),
        ChatMessage(role="user", content="What should I check next?"),
        ChatMessage(role="assistant", content="Re-run the gate log for the failed task."),
    ]


def _pending_tool_messages() -> list[ChatMessage]:
    return [
        ChatMessage(role="system", content="You are the Studio assistant."),
        ChatMessage(role="user", content="Why did the run stop?"),
        ChatMessage(
            role="assistant",
            tool_calls=(
                ToolCall(
                    id="call-old",
                    name="get_run_state",
                    arguments='{"run_id": "run-1"}',
                ),
            ),
        ),
        ChatMessage(role="tool", content="old detail " * 30, tool_call_id="call-old"),
        ChatMessage(role="assistant", content="The run failed at the gate."),
        ChatMessage(role="user", content="Show the gate log."),
        ChatMessage(
            role="assistant",
            tool_calls=(
                ToolCall(
                    id="call-now",
                    name="get_gate_log",
                    arguments='{"run_id": "run-1"}',
                ),
            ),
        ),
        ChatMessage(role="tool", content="new detail " * 30, tool_call_id="call-now"),
    ]


def _short_then_long_results() -> list[ChatMessage]:
    return [
        ChatMessage(role="system", content="You are the Studio assistant."),
        ChatMessage(role="user", content="Why did it stop?"),
        ChatMessage(
            role="assistant",
            tool_calls=(ToolCall(id="call-short", name="get_run_state", arguments="{}"),),
        ),
        ChatMessage(role="tool", content="{}", tool_call_id="call-short"),
        ChatMessage(role="assistant", content="It stopped at the gate."),
        ChatMessage(role="user", content="Show the gate log."),
        ChatMessage(
            role="assistant",
            tool_calls=(
                ToolCall(
                    id="call-long",
                    name="get_task_detail",
                    arguments='{"run_id": "run-20260101-abcd", "task_id": "M2-T4"}',
                ),
            ),
        ),
        ChatMessage(role="tool", content="detail " * 100, tool_call_id="call-long"),
        ChatMessage(role="assistant", content="Done."),
    ]


def _retained_turn_messages() -> list[ChatMessage]:
    return [
        ChatMessage(role="system", content="You are the Studio assistant."),
        ChatMessage(role="user", content="Early question. " * 10),
        ChatMessage(
            role="assistant",
            tool_calls=(
                ToolCall(
                    id="call-old",
                    name="get_run_state",
                    arguments='{"run_id": "run-1"}',
                ),
            ),
        ),
        ChatMessage(role="tool", content="Old result. " * 20, tool_call_id="call-old"),
        ChatMessage(role="user", content="What should I check next? " * 4),
        ChatMessage(
            role="assistant",
            tool_calls=(
                ToolCall(
                    id="call-new",
                    name="get_gate_log",
                    arguments='{"run_id": "run-1"}',
                ),
            ),
        ),
        ChatMessage(role="tool", content="New result. " * 10, tool_call_id="call-new"),
    ]


def _system_heavy_messages() -> list[ChatMessage]:
    return [
        ChatMessage(role="system", content="s" * 140),
        ChatMessage(role="user", content="a" * 24),
        ChatMessage(role="assistant", content="b" * 24),
        ChatMessage(role="user", content="c" * 24),
        ChatMessage(role="assistant", content="d" * 24),
    ]


class TestEstimateMessagesTokens(unittest.TestCase):
    def test_counts_message_content_and_retained_tool_calls(self) -> None:
        messages = [
            ChatMessage(role="user", content="abcd"),
            ChatMessage(
                role="assistant",
                tool_calls=(ToolCall(id="call-1", name="tool", arguments="{}"),),
            ),
            ChatMessage(role="tool", content="", tool_call_id="call-1"),
        ]
        self.assertEqual(estimate_messages_tokens(messages), 2 + 2 + 1)
        self.assertEqual(estimate_messages_tokens([]), 0)
        self.assertEqual(estimate_tokens("abcd"), 2)

    def test_should_compact_at_the_configured_share_of_the_window(self) -> None:
        at_limit = [ChatMessage(role="user", content="a" * 150)]
        below = [ChatMessage(role="user", content="a" * 148)]
        self.assertTrue(should_compact(at_limit, 100, 0.75))
        self.assertFalse(should_compact(below, 100, 0.75))


class TestClearOldToolResults(unittest.TestCase):
    def test_first_pass_clears_only_the_oldest_result_and_keeps_the_tool_call(self) -> None:
        messages = _clear_messages()
        original = list(messages)
        budget = estimate_messages_tokens(messages) - 20
        prompts: list[str] = []

        def summarize(prompt: str) -> str:
            prompts.append(prompt)
            return "unused"

        plan = compact_early_turns(messages, budget, summarize)

        self.assertEqual(prompts, [])
        self.assertEqual(plan.divider.kind, "cleared")
        self.assertEqual(plan.divider.archived_messages, (original[3],))
        self.assertEqual(plan.messages_to_send[2], original[2])
        self.assertEqual(plan.messages_to_send[2].tool_calls, original[2].tool_calls)
        self.assertEqual(plan.messages_to_send[3].tool_call_id, "call-1")
        self.assertIn("get_run_state", plan.messages_to_send[3].content or "")
        self.assertIn(original[2].tool_calls[0].arguments, plan.messages_to_send[3].content or "")
        self.assertEqual(plan.messages_to_send[7], original[7])
        self.assertLessEqual(estimate_messages_tokens(plan.messages_to_send), budget)
        self.assertEqual(messages, original)

    def test_placeholder_follows_the_ui_language(self) -> None:
        messages = _clear_messages()
        for locale, marker in (
            ("zh", "此处的查询结果已清除"),
            ("en", "This tool result was cleared"),
        ):
            with self.subTest(locale=locale):
                plan = clear_old_tool_results(messages, 0, locale=locale)
                results = [m.content or "" for m in plan.messages_to_send if m.role == "tool"]
                self.assertEqual(len(results), 2)
                for content in results:
                    self.assertIn(marker, content)
                    self.assertIn(RUN_ID, content)
                self.assertIn("get_run_state", results[0])
                self.assertIn("get_task_detail", results[1])
                self.assertIn(TASK_ID, results[1])
                self.assertEqual(
                    [m.content for m in plan.messages_to_send if m.tool_calls],
                    [m.content for m in messages if m.tool_calls],
                )

    def test_pending_tool_result_stays_verbatim_until_the_model_consumes_it(self) -> None:
        messages = _pending_tool_messages()
        original = list(messages)

        plan = clear_old_tool_results(messages, 0)

        sent = plan.messages_to_send
        self.assertEqual(plan.divider.kind, "cleared")
        self.assertEqual(plan.divider.archived_messages, (original[3],))
        self.assertIn("get_run_state", sent[3].content or "")
        self.assertNotIn("old detail", sent[3].content or "")
        self.assertEqual(sent[7], original[7])
        self.assertEqual(messages, original)

    def test_reused_call_ids_keep_the_arguments_of_each_tool_round(self) -> None:
        messages = _clear_messages()
        first_call = messages[2].tool_calls[0]
        second_call = replace(messages[6].tool_calls[0], id=first_call.id)
        messages[6] = replace(messages[6], tool_calls=(second_call,))
        messages[7] = replace(messages[7], tool_call_id=second_call.id)

        plan = clear_old_tool_results(messages, 0)

        self.assertEqual(plan.divider.archived_messages, (messages[3], messages[7]))
        for index, call in ((3, first_call), (7, second_call)):
            with self.subTest(tool=call.name):
                placeholder = plan.messages_to_send[index].content or ""
                self.assertIn(call.name, placeholder)
                self.assertIn(call.arguments, placeholder)

    def test_placeholder_that_would_grow_the_prompt_is_skipped(self) -> None:
        messages = _short_then_long_results()
        original = list(messages)
        prompts: list[str] = []

        def summarize(prompt: str) -> str:
            prompts.append(prompt)
            return "unused"

        plan = compact_early_turns(messages, 300, summarize)

        self.assertEqual(prompts, [])
        self.assertEqual(plan.divider.kind, "cleared")
        self.assertEqual(plan.divider.archived_messages, (original[7],))
        sent = plan.messages_to_send
        self.assertEqual(sent[3], original[3])
        self.assertIn("get_task_detail", sent[7].content or "")
        self.assertLessEqual(estimate_messages_tokens(sent), 300)


class TestCompactEarlyTurns(unittest.TestCase):
    def test_summarizes_once_with_the_retention_prompt_and_original_text(self) -> None:
        session = AssistantSession(messages=_compaction_messages())
        messages = session.messages
        original = list(messages)
        prompts: list[str] = []
        summary = (
            f"{RUN_ID} task {TASK_ID} failed {COMMAND} with exit code 1; "
            "see src/vibebaton/engine.py line 1234. User prefers short answers."
        )

        def summarize(prompt: str) -> str:
            prompts.append(prompt)
            return summary

        plan = compact_early_turns(messages, 150, summarize)

        self.assertEqual(len(prompts), 1)
        prompt = prompts[0]
        for requirement in (
            "verbatim",
            "run IDs",
            "task IDs",
            "commands",
            "exit codes",
            "file paths with line numbers",
            "user preferences",
        ):
            self.assertIn(requirement, prompt)
        self.assertIn(messages[1].content or "", prompt)
        self.assertIn(messages[3].content or "", prompt)

        sent = plan.messages_to_send
        self.assertEqual(plan.divider.kind, "compacted")
        self.assertEqual(sent[0], original[0])
        self.assertIn("Summary of the earlier conversation", sent[1].content or "")
        self.assertIn(summary, sent[1].content or "")
        self.assertEqual(sent[-2:], (original[4], original[5]))
        self.assertFalse(any((m.content or "") == original[1].content for m in sent))
        self.assertEqual(
            plan.divider.archived_messages,
            (original[1], original[2], original[3]),
        )
        self.assertEqual(session.messages, original)

    def test_summarize_failure_falls_back_to_recent_messages_with_a_note(self) -> None:
        messages = _compaction_messages()
        prompts: list[str] = []

        def summarize(prompt: str) -> str:
            prompts.append(prompt)
            raise RuntimeError("model unavailable")

        plan = compact_early_turns(messages, 150, summarize)

        self.assertEqual(len(prompts), 1)
        self.assertEqual(plan.divider.kind, "fallback")
        self.assertIn("only the most recent messages", plan.divider.note)
        sent = plan.messages_to_send
        self.assertTrue(
            any("Earlier conversation could not be condensed" in (m.content or "") for m in sent)
        )
        self.assertEqual(sent[-2:], (messages[4], messages[5]))
        self.assertFalse(any("context detail" in (m.content or "") for m in sent))
        self.assertIn(messages[1], plan.divider.archived_messages)
        self.assertIn(messages[3], plan.divider.archived_messages)

    def test_oversized_summary_falls_back_without_retrying(self) -> None:
        messages = _compaction_messages()
        budget = 150
        prompts: list[str] = []

        def summarize(prompt: str) -> str:
            prompts.append(prompt)
            return "Too much detail. " * budget

        plan = compact_early_turns(messages, budget, summarize, locale="zh")

        self.assertEqual(len(prompts), 1)
        self.assertEqual(plan.divider.kind, "fallback")
        self.assertIn("较早的对话未能整理", plan.divider.note)
        self.assertEqual(plan.messages_to_send[-2:], tuple(messages[-2:]))
        self.assertEqual(plan.divider.archived_messages, tuple(messages[1:-2]))
        self.assertLessEqual(estimate_messages_tokens(plan.messages_to_send), budget)

    def test_keeps_the_user_question_that_opened_the_retained_tool_turn(self) -> None:
        messages = _retained_turn_messages()
        prompts: list[str] = []

        def summarize(prompt: str) -> str:
            prompts.append(prompt)
            return "Condensed facts."

        plan = compact_early_turns(messages, 180, summarize)

        self.assertEqual(len(prompts), 1)
        sent = plan.messages_to_send
        self.assertEqual(plan.divider.kind, "compacted")
        self.assertTrue(any((m.content or "") == messages[4].content for m in sent))
        self.assertEqual(sent[-1], messages[6])
        self.assertFalse(any((m.content or "") == messages[1].content for m in sent))
        self.assertIn(messages[1], plan.divider.archived_messages)
        self.assertIn(messages[2], plan.divider.archived_messages)
        self.assertIn(messages[3], plan.divider.archived_messages)

    def test_keeps_whole_recent_turns_instead_of_reaching_back_to_the_old_one(self) -> None:
        messages = [
            ChatMessage(role="user", content="old question " * 80),
            ChatMessage(role="assistant", content="Noted."),
            ChatMessage(role="user", content="Continue."),
        ]
        prompts: list[str] = []

        def summarize(prompt: str) -> str:
            prompts.append(prompt)
            return "Earlier context."

        plan = compact_early_turns(messages, 100, summarize)

        self.assertEqual(len(prompts), 1)
        self.assertEqual(plan.divider.kind, "compacted")
        self.assertEqual(plan.messages_to_send[-1], messages[2])
        self.assertIn("Earlier context.", plan.messages_to_send[0].content or "")
        self.assertIn(messages[0], plan.divider.archived_messages)
        self.assertIn(messages[1], plan.divider.archived_messages)
        self.assertFalse(
            any((m.content or "") == messages[0].content for m in plan.messages_to_send)
        )

    def test_reserves_the_system_prompt_before_compacting(self) -> None:
        messages = _system_heavy_messages()
        prompts: list[str] = []

        def summarize(prompt: str) -> str:
            prompts.append(prompt)
            return "summary"

        plan = compact_early_turns(messages, 100, summarize)

        self.assertEqual(len(prompts), 1)
        sent = plan.messages_to_send
        self.assertEqual(plan.divider.kind, "compacted")
        self.assertEqual(sent[0], messages[0])
        self.assertIn("summary", sent[1].content or "")
        self.assertEqual(sent[-2:], (messages[3], messages[4]))
        self.assertEqual(plan.divider.archived_messages, (messages[1], messages[2]))
        self.assertLessEqual(estimate_messages_tokens(sent), 100)

    def test_reserves_the_system_prompt_in_the_fallback_budget(self) -> None:
        messages = _system_heavy_messages()
        prompts: list[str] = []

        def summarize(prompt: str) -> str:
            prompts.append(prompt)
            raise RuntimeError("model unavailable")

        plan = compact_early_turns(messages, 100, summarize)

        self.assertEqual(len(prompts), 1)
        sent = plan.messages_to_send
        self.assertEqual(plan.divider.kind, "fallback")
        self.assertEqual(sent[0], messages[0])
        self.assertEqual(sent[-2:], (messages[3], messages[4]))
        self.assertFalse(any("aaaa" in (m.content or "") for m in sent))
        self.assertEqual(plan.divider.archived_messages, (messages[1], messages[2]))
        self.assertIn("only the most recent messages", plan.divider.note)
        self.assertLessEqual(estimate_messages_tokens(sent), 100)


if __name__ == "__main__":
    unittest.main()
