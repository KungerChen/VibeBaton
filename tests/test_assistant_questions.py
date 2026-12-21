"""Contracts for AskUser question proposals and follow-up suggestion extraction."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from vibebaton import assistant
from vibebaton.assistant import TurnState
from vibebaton.assistant_questions import InvalidQuestion, format_question_log_text, propose_question
from vibebaton.assistant_suggestions import next_suggestions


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
            {"id": "opt_1", "label": 5},
            {"id": "opt_1", "label": "ok", "description": "d" * 121},
            {"id": "opt_1", "label": "ok", "description": "line\nbreak"},
            {"id": "opt_1", "label": "ok", "description": "```fence```"},
            {"id": "opt_1", "label": "ok", "description": "https://example.com"},
            {"id": "opt_1", "label": "ok", "description": 5},
        )
        for option in invalid_options:
            question = self.question(options=[option, {"id": "opt_2", "label": "Other"}])
            with self.subTest(option=option), self.assertRaises(InvalidQuestion):
                propose_question(self.payload(question), self.turn)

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


if __name__ == "__main__":
    unittest.main()
