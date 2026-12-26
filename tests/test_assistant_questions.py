"""Contracts for AskUser question proposals and follow-up suggestion extraction."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.assistant_fixtures import ScriptedModel, ScriptedReply
from tests.test_assistant_chat_integration import AssistantChatCase, tool_call
from vibebaton import assistant, assistant_config, web_assistant
from vibebaton.assistant import TurnState
from vibebaton.assistant_action_fence import FenceStripper, light_notice
from vibebaton.assistant_actions import ActionContext
from vibebaton.assistant_config import ApiConfig, AssistantConfig, ProbeResult
from vibebaton.assistant_memory import MemoryStore
from vibebaton.assistant_questions import InvalidQuestion, format_question_log_text, propose_question, question_instructions
from vibebaton.assistant_suggestions import next_suggestions
from vibebaton.assistant_tools import ToolContext, call_tool
from vibebaton.config import load_config


def action_fence(payload: object) -> str:
    return f"```vibebaton-action\n{json.dumps(payload)}\n```\n"


class _EventStore:
    def __init__(self, events: list[dict[str, object]]) -> None:
        self.events = events

    def get_events(self, run_id: str, *, limit: int = 8) -> list[dict[str, object]]:
        return self.events[:limit]


class AssistantQuestionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.turn = TurnState(workspace_path=self.root / "project", workspace_generation=7)

    def question(self, **updates: object) -> dict[str, object]:
        item: dict[str, object] = {
            "id": "q_1",
            "prompt": "Which approach should we use?",
            "options": [
                {"id": "opt_1", "label": "Fast path", "description": "Ship the smaller change.", "recommended": True},
                {"id": "opt_2", "label": "Thorough path"},
            ],
        }
        item.update(updates)
        return item

    def payload(self, question: dict[str, object] | None = None) -> dict[str, object]:
        return {"questions": [question if question is not None else self.question()]}

    def test_valid_payload_assigns_server_fields_and_keeps_option_metadata(self) -> None:
        first = propose_question(self.payload(), self.turn)
        second = propose_question(self.payload(), self.turn)

        self.assertRegex(first["question_group_id"], r"^[0-9a-f]{12}$")
        self.assertNotEqual(first["question_group_id"], second["question_group_id"])
        self.assertEqual(first["workspace_path"], str(self.turn.workspace_path))
        self.assertEqual(first["workspace_generation"], 7)
        self.assertEqual(first["questions"], [{
            "id": "q_1",
            "prompt": "Which approach should we use?",
            "options": [
                {"id": "opt_1", "label": "Fast path", "description": "Ship the smaller change.", "recommended": True},
                {"id": "opt_2", "label": "Thorough path"},
            ],
            "allow_custom": True,
        }])

    def test_question_and_option_bounds_accept_exact_limits(self) -> None:
        limit_payload = {
            "questions": [
                {
                    "id": f"q_{question_index}",
                    "prompt": "p" * 300,
                    "options": [
                        {"id": f"opt_{option_index}", "label": "l" * 60}
                        for option_index in range(1, 7)
                    ],
                }
                for question_index in range(1, 5)
            ],
        }
        result = propose_question(limit_payload, self.turn)
        self.assertEqual(len(result["questions"]), 4)
        self.assertTrue(all(len(question["options"]) == 6 for question in result["questions"]))
        self.assertEqual([question["id"] for question in result["questions"]], ["q_1", "q_2", "q_3", "q_4"])
        self.assertEqual(
            [option["id"] for option in result["questions"][0]["options"]],
            ["opt_1", "opt_2", "opt_3", "opt_4", "opt_5", "opt_6"],
        )

        minimal = propose_question(self.payload(self.question(
            prompt="p",
            options=[
                {"id": "opt_1", "label": "a"},
                {"id": "opt_2", "label": "b"},
            ],
        )), self.turn)
        self.assertEqual([option["id"] for option in minimal["questions"][0]["options"]], ["opt_1", "opt_2"])

        description = propose_question(self.payload(self.question(options=[
            {"id": "opt_1", "label": "a", "description": "d" * 120},
            {"id": "opt_2", "label": "b", "recommended": False},
        ])), self.turn)
        self.assertEqual(description["questions"][0]["options"][0]["description"], "d" * 120)
        self.assertIs(description["questions"][0]["options"][1]["recommended"], False)

    def test_allow_custom_defaults_true_and_can_be_disabled(self) -> None:
        default = propose_question(self.payload(), self.turn)
        self.assertIs(default["questions"][0]["allow_custom"], True)
        disabled = propose_question(self.payload(self.question(allow_custom=False)), self.turn)
        self.assertIs(disabled["questions"][0]["allow_custom"], False)

    def test_counts_outside_bounds_are_rejected(self) -> None:
        for count in (0, 5):
            with self.subTest(question_count=count), self.assertRaises(InvalidQuestion):
                propose_question({"questions": [self.question() for _ in range(count)]}, self.turn)
        for count in (1, 7):
            options = [{"id": f"opt_{index}", "label": f"Option {index}"} for index in range(1, count + 1)]
            with self.subTest(option_count=count), self.assertRaises(InvalidQuestion):
                propose_question(self.payload(self.question(options=options)), self.turn)
        for invalid in (None, [], "questions", {}, {"questions": "nope"}):
            with self.subTest(raw=invalid), self.assertRaises(InvalidQuestion):
                propose_question(invalid, self.turn)

    def test_prompt_label_and_description_text_limits_and_plain_text_rules(self) -> None:
        invalid_questions = (
            self.question(prompt=""),
            self.question(prompt=" " * 4),
            self.question(prompt="p" * 301),
            self.question(prompt="Use ```json``` here"),
            self.question(prompt="Visit https://example.com"),
            self.question(prompt=1),
        )
        for question in invalid_questions:
            with self.subTest(question=question), self.assertRaises(InvalidQuestion):
                propose_question(self.payload(question), self.turn)

        invalid_options = (
            {"id": "opt_1", "label": ""},
            {"id": "opt_1", "label": " "},
            {"id": "opt_1", "label": "l" * 61},
            {"id": "opt_1", "label": "line\nbreak"},
            {"id": "opt_1", "label": "line\rbreak"},
            {"id": "opt_1", "label": "mark ``` fence"},
            {"id": "opt_1", "label": "tilde ~~~ fence"},
            {"id": "opt_1", "label": "https://example.com"},
            {"id": "opt_1", "label": "www.example.com"},
            {"id": "opt_1", "label": "see [docs](https://example.com)"},
            {"id": "opt_1", "label": "data:text/plain,hello"},
            {"id": "opt_1", "label": "-data:text/plain,hello"},
            {"id": "opt_1", "label": "data: text/plain,hello"},
            {"id": "opt_1", "label": "data: text/plain; charset=utf-8,hello"},
            {"id": "opt_1", "label": "data: text/plain;name=a%20b.txt,hello"},
            {"id": "opt_1", "label": "data: text/plain;name=a~b.txt,hello"},
            {"id": "opt_1", "label": 'data: text/plain;filename="a b.txt",hello'},
            {"id": "opt_1", "label": 'data: text/plain;filename="a;b.txt",hello'},
            {"id": "opt_1", "label": 'data: text/plain;filename="a,b.txt",hello'},
            {"id": "opt_1", "label": "data: ;base64,SGVsbG8="},
            {"id": "opt_1", "label": "data: ,hello"},
            {"id": "opt_1", "label": "javascript:alert(1)"},
            {"id": "opt_1", "label": "-javascript:alert(1)"},
            {"id": "opt_1", "label": "javascript: alert(1)"},
            {"id": "opt_1", "label": "vbscript: msgbox(1)"},
            {"id": "opt_1", "label": "tel:+15551234"},
            {"id": "opt_1", "label": "facetime:+15551234567"},
            {"id": "opt_1", "label": "facetime-audio:+15551234567"},
            {"id": "opt_1", "label": "custom-call:+15551234567"},
            {"id": "opt_1", "label": "bitcoin:1BoatSLRHtKNngkdXEeobR76b53LETtpyT?amount=1"},
            {"id": "opt_1", "label": "sip:alice@example.com"},
            {"id": "opt_1", "label": "acct:bob@example.org"},
            {"id": "opt_1", "label": "https:example.org/path"},
            {"id": "opt_1", "label": "https:/example.org/path"},
            {"id": "opt_1", "label": "http:example.org"},
            {"id": "opt_1", "label": "//example.org/path"},
            {"id": "opt_1", "label": "//user@example.org/path"},
            {"id": "opt_1", "label": "//localhost/path"},
            {"id": "opt_1", "label": 5},
            {"id": "opt_1", "label": "ok", "description": "d" * 121},
            {"id": "opt_1", "label": "ok", "description": "line\nbreak"},
            {"id": "opt_1", "label": "ok", "description": "```fence```"},
            {"id": "opt_1", "label": "ok", "description": "https://example.com"},
            {"id": "opt_1", "label": "ok", "description": "sip:alice@example.com"},
            {"id": "opt_1", "label": "ok", "description": "javascript: alert(1)"},
            {"id": "opt_1", "label": "ok", "description": 5},
        )
        for option in invalid_options:
            question = self.question(options=[option, {"id": "opt_2", "label": "Other"}])
            with self.subTest(option=option), self.assertRaises(InvalidQuestion):
                propose_question(self.payload(question), self.turn)

        for label in (
            "Option: fast path",
            "Data: keep current",
            "Data: read/write access",
            "Data: read/write access, local only",
            "Time:10am",
            "Ratio 1:2",
            "Score:+10 points",
            "Score:+1000000 points",
            "Version:1.2",
            "metadata:yes",
        ):
            with self.subTest(allowed_label=label):
                ok = propose_question(
                    self.payload(self.question(options=[{"id": "opt_1", "label": label}, {"id": "opt_2", "label": "Other"}])),
                    self.turn,
                )
                self.assertEqual(ok["questions"][0]["options"][0]["label"], label)

        import time
        started = time.monotonic()
        semicolon_label = "data: " + (";" * 40)
        ok = propose_question(
            self.payload(self.question(options=[{"id": "opt_1", "label": semicolon_label}, {"id": "opt_2", "label": "Other"}])),
            self.turn,
        )
        self.assertEqual(ok["questions"][0]["options"][0]["label"], semicolon_label)
        self.assertLess(time.monotonic() - started, 0.2)

        multiline = propose_question(self.payload(self.question(prompt="First line\nSecond line")), self.turn)
        self.assertEqual(multiline["questions"][0]["prompt"], "First line\nSecond line")

    def test_recommended_must_be_strict_boolean_and_at_most_one_per_question(self) -> None:
        for recommended in (1, 0, "true", None, []):
            question = self.question(options=[
                {"id": "opt_1", "label": "a", "recommended": recommended},
                {"id": "opt_2", "label": "b"},
            ])
            with self.subTest(recommended=recommended), self.assertRaises(InvalidQuestion):
                propose_question(self.payload(question), self.turn)
        both = self.question(options=[
            {"id": "opt_1", "label": "a", "recommended": True},
            {"id": "opt_2", "label": "b", "recommended": True},
        ])
        with self.assertRaises(InvalidQuestion):
            propose_question(self.payload(both), self.turn)

    def test_allow_custom_must_be_strict_boolean(self) -> None:
        for value in (1, 0, "true", None):
            with self.subTest(value=value), self.assertRaises(InvalidQuestion):
                propose_question(self.payload(self.question(allow_custom=value)), self.turn)

    def test_multi_select_and_extra_fields_are_rejected_at_every_level(self) -> None:
        cases = (
            {"questions": [self.question()], "multi_select": True},
            {"questions": [self.question()], "question_group_id": "client-id"},
            {"questions": [self.question()], "workspace_path": "/client"},
            {"questions": [self.question()], "workspace_generation": 99},
            {"questions": [self.question()], "hidden": "instructions"},
            {"questions": [self.question(multi_select=True)]},
            {"questions": [self.question(multi_select=False)]},
            {"questions": [self.question(hidden="instructions")]},
            {"questions": [self.question(options=[
                {"id": "opt_1", "label": "a", "multi_select": False}, {"id": "opt_2", "label": "b"},
            ])]},
            {"questions": [self.question(options=[
                {"id": "opt_1", "label": "a", "value": "a"}, {"id": "opt_2", "label": "b"},
            ])]},
        )
        for raw in cases:
            with self.subTest(raw=raw), self.assertRaises(InvalidQuestion):
                propose_question(raw, self.turn)

    def test_noncanonical_or_missing_required_fields_are_rejected(self) -> None:
        invalid_questions = (
            {"prompt": "Question?", "options": [{"label": "a"}, {"label": "b"}]},
            self.question(id="q_2"),
            self.question(id="x"),
            self.question(id=None),
            self.question(prompt=1, options=[{"id": "opt_1", "label": "a"}, {"id": "opt_2", "label": "b"}]),
            {"id": "q_1", "options": [{"id": "opt_1", "label": "a"}, {"id": "opt_2", "label": "b"}]},
            {"id": "q_1", "prompt": "Question?", "options": "nope"},
            {"id": "q_1", "prompt": "Question?", "options": []},
            self.question(options=[{"id": "opt_2", "label": "a"}, {"id": "opt_2", "label": "b"}]),
            self.question(options=[{"id": "opt_0", "label": "a"}, {"id": "opt_2", "label": "b"}]),
            self.question(options=[{"id": 1, "label": "a"}, {"id": "opt_2", "label": "b"}]),
            self.question(options=[{"id": "opt_1"}, {"id": "opt_2", "label": "b"}]),
            self.question(options=[{"label": "a"}, {"label": "b"}]),
            self.question(options=[{"id": "opt_1", "label": "a"}]),
        )
        for question in invalid_questions:
            with self.subTest(question=question), self.assertRaises(InvalidQuestion):
                propose_question(self.payload(question), self.turn)

    def test_format_question_log_text_renders_plain_numbered_options(self) -> None:
        payload = propose_question({
            "questions": [
                self.question(prompt="Pick one?"),
                {
                    "id": "q_2",
                    "prompt": "Second?",
                    "options": [
                        {"id": "opt_1", "label": "Alpha", "description": "First choice"},
                        {"id": "opt_2", "label": "Beta", "recommended": True},
                    ],
                    "allow_custom": False,
                },
            ],
        }, self.turn)
        text = format_question_log_text(payload)
        self.assertIn("Question 1: Pick one?", text)
        self.assertIn("1. Fast path - Ship the smaller change. [Recommended]", text)
        self.assertIn("2. Thorough path", text)
        self.assertIn("Question 2: Second?", text)
        self.assertIn("2. Beta [Recommended]", text)
        self.assertEqual(format_question_log_text({}), "")
        self.assertEqual(format_question_log_text({"questions": "bad"}), "")


class AssistantSuggestionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.turn = TurnState(workspace_path=self.root, workspace_generation=1)

    def test_question_event_in_emitted_or_queued_events_suppresses_suggestions(self) -> None:
        question_events = ("question", {"questions": []})
        self.turn.events.append(question_events)
        self.assertEqual(assistant._next_suggestions("project", self.turn, {}, None, False), [])

        turn = TurnState(workspace_path=self.root, workspace_generation=1)
        turn.emitted_events.append(question_events)
        self.assertEqual(next_suggestions("project", turn, {"locale": "zh"}, None, False), [])

    def test_follow_up_suggestions_keep_temporary_and_card_behavior(self) -> None:
        temporary = next_suggestions("temporary", self.turn, {"locale": "zh"}, None, False)
        self.assertEqual(temporary, ["能举个例子吗？", "请用更简单的话解释。", "请总结要点。"])
        default = next_suggestions("project", self.turn, {"locale": "en"}, None, False)
        self.assertEqual(default, ["Summarize progress in this workspace.", "What decisions are pending?"])
        self.turn.events.append(("card", {}))
        card = next_suggestions("project", self.turn, {"locale": "en"}, None, False)
        self.assertEqual(card, ["What would this change affect?", "How can I verify the result?"])

    def test_run_events_and_failure_select_targeted_suggestions(self) -> None:
        rejected = _EventStore([{"kind": "milestone_rejected", "milestone_id": "M2"}])
        self.assertEqual(
            next_suggestions("project", self.turn, {"locale": "en", "run_id": "run-1"}, rejected, False),
            ["Why was M2 sent back?", "What should I check next?"],
        )
        gate_failed = _EventStore([{"kind": "milestone_gate_failed"}])
        self.assertEqual(
            next_suggestions("project", self.turn, {"locale": "zh", "run_id": "run-1"}, gate_failed, False),
            ["哪项门禁没有通过？", "给我看相关证据。"],
        )
        healthy = _EventStore([{"kind": "role_invoked"}])
        self.assertEqual(
            next_suggestions("project", self.turn, {"locale": "en", "run_id": "run-1"}, healthy, True),
            ["Where did the run fail?", "Show me the relevant evidence."],
        )
        self.assertEqual(
            next_suggestions("project", self.turn, {"locale": "en", "run_id": "run-1"}, healthy, False),
            ["How far has the run progressed?", "What needs my attention next?"],
        )


class AssistantQuestionToolTests(AssistantChatCase):
    def setUp(self) -> None:
        super().setUp()
        self.turn = TurnState(self.repo, 1)
        self.turn.action_context = ActionContext(self.studio, "a" * 32, "en", 1)
        self.context = ToolContext(
            self.studio.store, self.repo, load_config(self.project_config), {"locale": "en"}, turn=self.turn,
        )

    def payload(self, prompt: str = "Which approach should we use?") -> dict[str, object]:
        return {"questions": [{
            "id": "q_1",
            "prompt": prompt,
            "options": [
                {"id": "opt_1", "label": "Fast path", "description": "Ship the smaller change.", "recommended": True},
                {"id": "opt_2", "label": "Thorough path"},
            ],
        }]}

    def fresh_context(self) -> tuple[TurnState, ToolContext]:
        turn = TurnState(self.repo, 1)
        turn.action_context = ActionContext(self.studio, "a" * 32, "en", 1)
        return turn, ToolContext(
            self.studio.store, self.repo, load_config(self.project_config), {"locale": "en"}, turn=turn,
        )

    def test_question_and_question_keeps_only_the_first_question(self) -> None:
        first = call_tool("ask_user", self.context, self.payload("First?"))
        second = call_tool("ask_user", self.context, self.payload("Second?"))

        self.assertTrue(first.ok, first.data)
        self.assertFalse(second.ok)
        self.assertIn("question", str(second.data["reason"]).lower())
        self.assertTrue(self.turn.asked)
        questions = [payload for kind, payload in self.turn.events if kind == "question"]
        self.assertEqual([question["questions"][0]["prompt"] for question in questions], ["First?"])
        self.assertEqual(len(self.turn.events), 1)

    def test_question_and_card_are_mutually_exclusive_in_both_directions(self) -> None:
        first = call_tool("ask_user", self.context, self.payload())
        blocked_card = call_tool("propose_set_budget_profile", self.context, {"profile": "eco"})
        self.assertTrue(first.ok, first.data)
        self.assertFalse(blocked_card.ok)
        self.assertIn("card", str(blocked_card.data["reason"]).lower())
        self.assertFalse(any(kind == "card" for kind, _ in self.turn.events))

        turn, context = self.fresh_context()
        card = call_tool("propose_set_budget_profile", context, {"profile": "eco"})
        blocked_question = call_tool("ask_user", context, self.payload())
        self.assertTrue(card.ok, card.data)
        self.assertFalse(blocked_question.ok)
        self.assertIn("card", str(blocked_question.data["reason"]).lower())
        self.assertFalse(turn.asked)
        self.assertFalse(any(kind == "question" for kind, _ in turn.events))

    def test_question_downgrades_navigate_now_and_allows_plain_navigation_and_boundary(self) -> None:
        question = call_tool("ask_user", self.context, self.payload())
        self.assertTrue(question.ok, question.data)
        navigation = call_tool("open_view", self.context, {"route": "#/blueprint", "navigate_now": True})
        self.assertTrue(navigation.ok, navigation.data)
        self.assertNotIn("navigate_now", navigation.data)
        plain = call_tool("open_view", self.context, {"route": "#/settings/providers"})
        boundary = call_tool("report_boundary", self.context, {"code": "BOUNDARY_CREDENTIALS"})
        self.assertTrue(plain.ok, plain.data)
        self.assertTrue(boundary.ok, boundary.data)

        events = list(self.turn.events)
        self.assertEqual([kind for kind, _ in events], ["question", "navigate", "navigate", "boundary"])
        self.assertNotIn("navigate_now", events[1][1])
        self.assertEqual(events[2][1], {"route": "#/settings/providers", "label": "Providers"})

        turn, context = self.fresh_context()
        early = call_tool("open_view", context, {"route": "#/blueprint", "navigate_now": True})
        self.assertTrue(early.ok, early.data)
        late = call_tool("ask_user", context, self.payload())
        self.assertTrue(late.ok, late.data)
        self.assertEqual([kind for kind, _ in turn.events], ["navigate", "question"])
        self.assertNotIn("navigate_now", turn.events[0][1])

    def test_the_example_shown_to_fence_channels_is_a_valid_question(self) -> None:
        [example] = [line for line in question_instructions(True).splitlines() if line.startswith("{")]
        stripper = FenceStripper()
        stripper.feed(action_fence(json.loads(example)))
        [block] = stripper.blocks()
        result = call_tool("ask_user", self.fresh_context()[1], block)
        self.assertTrue(result.ok, result.data)

    def test_fence_parser_accepts_question_and_ask_user_shapes(self) -> None:
        questions = self.payload()["questions"]
        for payload, expected in (
            ({"questions": questions}, questions),
            ({"ask_user": {"questions": questions}}, questions),
            ({"ask_user": questions, "summary": "ignored"}, questions),
        ):
            with self.subTest(payload=payload):
                stripper = FenceStripper()
                self.assertEqual(stripper.feed(action_fence(payload) + "After."), "")
                self.assertEqual(stripper.flush(), "After.")
                self.assertEqual(stripper.malformed, 0)
                self.assertEqual(stripper.blocks(), [{"questions": expected}])


class AssistantQuestionWireTests(AssistantChatCase):
    def setUp(self) -> None:
        super().setUp()
        api = ApiConfig(base_url="http://127.0.0.1:1", model="fixture")
        probe = ProbeResult(True, True, True, True, "2026-12-06T00:00:00Z")
        assistant_config.save(
            AssistantConfig(mode="api", api=api, probes={(api.base_url, api.model): probe}),
            self.settings,
        )

    def payload(self, prompt: str = "Which approach should we use?") -> dict[str, object]:
        return {"questions": [{
            "id": "q_1",
            "prompt": prompt,
            "options": [
                {"id": "opt_1", "label": "Fast path", "description": "Ship the smaller change.", "recommended": True},
                {"id": "opt_2", "label": "Thorough path"},
            ],
        }]}

    def expected_questions(self, prompt: str = "Which approach should we use?") -> list[dict[str, object]]:
        return [{
            "id": "q_1",
            "prompt": prompt,
            "options": [
                {"id": "opt_1", "label": "Fast path", "description": "Ship the smaller change.", "recommended": True},
                {"id": "opt_2", "label": "Thorough path"},
            ],
            "allow_custom": True,
        }]

    def test_api_ask_user_terminates_loop_skips_batch_and_logs_plain_text(self) -> None:
        model = ScriptedModel([ScriptedReply(tool_calls=(
            tool_call("ask", "ask_user", **self.payload()),
            tool_call("budget", "propose_set_budget_profile", profile="eco"),
        ))])
        with patch.object(web_assistant, "chat_completions", model.http):
            events = self.ask("Ask me before changing the budget")

        done = self.done(events, "")
        self.assertEqual(len(model.requests), 1)
        self.assertEqual([body["name"] for kind, body in events if kind == "tool"], ["ask_user"])
        self.assertFalse(any(kind == "card" for kind, _ in events))
        self.assertEqual(done["suggestions"], [])
        [question] = [body for kind, body in events if kind == "question"]
        self.assertEqual(question["session_id"], done["session_id"])
        self.assertRegex(question["question_group_id"], r"^[0-9a-f]{12}$")
        self.assertEqual(question["workspace_path"], str(self.repo))
        self.assertEqual(question["workspace_generation"], done["workspace"]["generation"])
        self.assertEqual(question["questions"], self.expected_questions())

        session = self.studio.assistant_sessions.get(done["session_id"])
        assert session is not None
        tool_messages = {
            message.tool_call_id: json.loads(message.content or "{}")
            for message in session._prompt_history if message.role == "tool"
        }
        self.assertTrue(tool_messages["ask"]["ok"])
        self.assertFalse(tool_messages["budget"]["ok"])
        self.assertIn("question", tool_messages["budget"]["data"]["reason"].lower())

        records = MemoryStore(self.repo).read_session(done["session_id"])
        self.assertEqual([record["role"] for record in records], ["user", "assistant"])
        self.assertEqual(records[0]["text"], "Ask me before changing the budget")
        self.assertEqual(records[1]["text"], format_question_log_text(self.payload()))

    def test_api_multi_round_navigation_downgrades_when_later_round_asks(self) -> None:
        model = ScriptedModel([
            ScriptedReply(tool_calls=(
                tool_call("go", "open_view", route="#/blueprint", navigate_now=True),
            )),
            ScriptedReply(tool_calls=(
                tool_call("ask", "ask_user", **self.payload()),
            )),
        ])
        with patch.object(web_assistant, "chat_completions", model.http):
            events = self.ask("Open the blueprint and ask me which path to take")

        done = self.done(events, "")
        self.assertEqual(len(model.requests), 2)
        [navigation] = [body for kind, body in events if kind == "navigate"]
        self.assertEqual(navigation["route"], "#/blueprint")
        self.assertNotIn("navigate_now", navigation)
        [question] = [body for kind, body in events if kind == "question"]
        self.assertEqual(question["questions"], self.expected_questions())
        self.assertEqual(done["suggestions"], [])

    def test_cli_fence_emits_validated_question_and_plain_text_log(self) -> None:
        self.cli_stub()
        model = ScriptedModel([action_fence(self.payload()) + "Please choose one."])
        with patch.object(assistant, "run_read_only_cli", model.cli):
            events = self.ask("Ask me which path to take")

        done = self.done(events, "Please choose one.")
        self.assertEqual(done["suggestions"], [])
        [question] = [body for kind, body in events if kind == "question"]
        self.assertEqual(question["session_id"], done["session_id"])
        self.assertRegex(question["question_group_id"], r"^[0-9a-f]{12}$")
        self.assertEqual(question["workspace_path"], str(self.repo))
        self.assertEqual(question["workspace_generation"], done["workspace"]["generation"])
        self.assertEqual(question["questions"], self.expected_questions())
        records = MemoryStore(self.repo).read_session(done["session_id"])
        self.assertEqual([record["role"] for record in records], ["user", "assistant", "assistant"])
        self.assertEqual(records[2]["text"], format_question_log_text(self.payload()))

    def test_cli_fence_mutual_exclusion_and_navigation_downgrade(self) -> None:
        self.cli_stub()
        budget = {"action": "set_budget_profile", "params": {"profile": "eco"}}
        cases = (
            ("question_then_card", action_fence(self.payload()) + action_fence(budget) + "Pick one."),
            ("card_then_question", action_fence(budget) + action_fence(self.payload()) + "Card ready."),
            ("question_then_question",
             action_fence(self.payload("First?")) + action_fence(self.payload("Second?")) + "Only once."),
        )
        for case, raw in cases:
            with self.subTest(case=case):
                model = ScriptedModel([raw])
                with patch.object(assistant, "run_read_only_cli", model.cli):
                    events = self.ask(f"Mutual exclusion {case}")
                expected_text = raw.rsplit("```\n", 1)[-1]
                self.done(events, expected_text)
                kinds = [kind for kind, _ in events if kind in {"card", "question"}]
                if case == "card_then_question":
                    self.assertEqual(kinds, ["card"])
                elif case == "question_then_card":
                    self.assertEqual(kinds, ["question"])
                else:
                    self.assertEqual(kinds, ["question"])
                    [question] = [body for kind, body in events if kind == "question"]
                    self.assertEqual(question["questions"][0]["prompt"], "First?")

        mixed = (
            action_fence(self.payload())
            + action_fence({"open_view": "#/blueprint", "navigate_now": True})
            + action_fence({"open_view": "#/settings/providers"})
            + action_fence({"boundary": "BOUNDARY_CREDENTIALS"})
            + "Here."
        )
        model = ScriptedModel([mixed])
        with patch.object(assistant, "run_read_only_cli", model.cli):
            events = self.ask("Open the page and ask a question")
        self.done(events, "Here.")
        self.assertEqual(
            [kind for kind, _ in events if kind in {"question", "navigate", "boundary"}],
            ["question", "navigate", "navigate", "boundary"],
        )
        navigations = [body for kind, body in events if kind == "navigate"]
        self.assertTrue(all("navigate_now" not in body for body in navigations))

        invalid = "No question.\n" + action_fence({"questions": []})
        model = ScriptedModel([invalid])
        with patch.object(assistant, "run_read_only_cli", model.cli):
            events = self.ask("Ask nothing")
        self.done(events, f"No question.\n{light_notice('en')}")
        self.assertFalse(any(kind == "question" for kind, _ in events))


if __name__ == "__main__":
    unittest.main()
