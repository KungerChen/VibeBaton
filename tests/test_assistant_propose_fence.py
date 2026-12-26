"""Golden example for confirmation cards proposed through non-tool model replies."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
import json
from unittest.mock import patch

from tests.assistant_fixtures import ScriptedModel, ScriptedReply, seed_runs
from tests.test_assistant_chat_integration import CHAT, AssistantChatCase, Event, tool_call
from vibebaton import assistant, assistant_config, assistant_probe, web_assistant
from vibebaton.assistant_action_fence import light_notice, unavailable_notice
from vibebaton.assistant_actions import ACTIONS
from vibebaton.assistant_boundaries import BOUNDARY_CREDENTIALS, boundary_text
from vibebaton.assistant_config import ApiConfig, AssistantConfig, ProbeResult


PREFETCH_TIERS = (
    assistant_probe.PAGE_ONLY_STREAM, assistant_probe.PAGE_ONLY, assistant_probe.CLI_PAGE_ONLY,
)


def fence(payload: dict[str, object] | str) -> str:
    body = payload if isinstance(payload, str) else json.dumps(payload)
    return f"```vibebaton-action\n{body}\n```\n"


class AssistantProposalFenceTests(AssistantChatCase):
    @contextmanager
    def replay(self, tier: assistant_probe.TierDecision, model: ScriptedModel) -> Iterator[None]:
        if tier == assistant_probe.CLI_PAGE_ONLY:
            self.cli_stub()
            with patch.object(assistant, "run_read_only_cli", model.cli):
                yield
        else:
            api = ApiConfig(base_url="http://127.0.0.1:1", model="fixture")
            tools = tier == assistant_probe.QUERY_ON_DEMAND_STREAM
            probe = ProbeResult(True, tier != assistant_probe.PAGE_ONLY, tools, tools, "2026-12-06T00:00:00Z")
            assistant_config.save(AssistantConfig(mode="api", api=api, probes={(api.base_url, api.model): probe}),
                                  self.settings)
            with patch.object(web_assistant, "chat_completions", model.http):
                yield

    def card_details(self, events: list[Event]) -> tuple[str, dict[str, object], list[dict[str, object]]]:
        [event] = [body for kind, body in events if kind == "card"]
        card = self.studio.card_registry.get(event["card_id"])
        assert card is not None
        return event["action"], card.params, event["rows"]

    def test_fenced_budget_proposal_matches_tool_card(self) -> None:
        question = "Change the budget to eco"
        visible = "Review the budget change on the confirmation card."
        action, params = "set_budget_profile", {"profile": "eco"}
        tool_model = ScriptedModel([
            ScriptedReply(tool_calls=(tool_call("budget", f"propose_{action}", **params),)), visible,
        ])
        with self.replay(assistant_probe.QUERY_ON_DEMAND_STREAM, tool_model):
            tool_events = self.ask(question)
        self.done(tool_events, visible)
        expected = (action, params, [{"label": "Budget profile", "before": "balanced", "after": "eco"}])
        self.assertEqual(self.card_details(tool_events), expected)

        # The stream contains no complete visible line until flush. The full
        # transport result must not be fed a second time after the callbacks.
        raw = fence({"action": action, "params": {**params, "rows": [{"label": "forged preview"}]}}) + visible
        for tier in PREFETCH_TIERS:
            with self.subTest(tier=tier):
                model = ScriptedModel([ScriptedReply(text=tuple(raw))])
                with self.replay(tier, model):
                    config_before = self.project_config.read_bytes()
                    events = self.ask(question)
                self.assertEqual(self.done(events, visible)["tier"], tier)
                self.assertEqual(self.card_details(events), expected)
                self.assertEqual(self.project_config.read_bytes(), config_before)
                self.assertEqual([kind for kind, _ in events if kind in {"delta", "card", "done"}],
                                 ["delta", "card", "done"])
                [request] = model.requests
                prompt = request.partition("\n\nConversation data (JSON):\n")[0] if isinstance(request, str) else (
                    request[0].content or ""
                )
                self.assertIn("```vibebaton-action\n", prompt)
                self.assertIn('{"boundary"', prompt)
                self.assertIn('{"open_view"', prompt)
                for name, definition in ACTIONS.items():
                    self.assertIn(name, prompt)
                    properties = definition.params_schema["properties"]
                    assert isinstance(properties, dict)
                    for parameter, schema in properties.items():
                        self.assertIn(parameter, prompt)
                        for value in schema.get("enum") or schema.get("items", {}).get("enum") or ():
                            self.assertIn(value, prompt)

    def test_malformed_and_unknown_blocks_report_once_and_finish(self) -> None:
        notice = light_notice("zh")
        cases = (
            (fence("{ broken JSON }") + fence({"action": "set_budget_profile", "params": {"profile": "invalid"}})
             + "回答继续。", f"回答继续。\n{notice}"),
            (fence({"action": "unlisted_action", "params": {}}).rstrip("\n"), notice),
            ("回答继续。\n```vibebaton-action\n{unfinished", f"回答继续。\n{notice}"),
        )
        for tier in (assistant_probe.PAGE_ONLY_STREAM, assistant_probe.CLI_PAGE_ONLY):
            with self.subTest(tier=tier):
                model = ScriptedModel(ScriptedReply(text=tuple(raw)) for raw, _ in cases)
                session_id = None
                with self.replay(tier, model):
                    for _, expected in cases:
                        events = self.ask("预览操作", view={"locale": "zh"}, session_id=session_id)
                        session_id = self.done(events, expected)["session_id"]
                        self.assertFalse(any(kind in {"card", "boundary", "navigate", "error"} for kind, _ in events))
                        kind, payload = events[-2]
                        self.assertEqual(kind, "delta")
                        self.assertEqual(payload["text"].lstrip("\n"), notice)
                if tier == assistant_probe.CLI_PAGE_ONLY:
                    rows = [row for row in self.usage_rows() if row["channel"] == "cli"]
                    self.assertEqual(len(rows), len(model.requests))
                    self.assertEqual(len(rows), len(cases))

    def test_cli_answers_know_the_configured_role_names(self) -> None:
        raw = fence({"action": "run_role_doctor", "params": {"role": "fixture"}}) + "Review the card."
        model = ScriptedModel([raw])
        with self.replay(assistant_probe.CLI_PAGE_ONLY, model):
            events = self.ask("Check the reviewer role")
        self.done(events, "Review the card.")
        self.assertEqual(self.card_details(events)[:2], ("run_role_doctor", {"role": "fixture"}))
        [request] = model.requests
        assert isinstance(request, str)
        [message] = json.loads(request.partition("\n\nConversation data (JSON):\n")[2])
        self.assertEqual(json.loads(message["content"])["studio_directory"]["roles"],
                         {"fixture": {"provider": "codex_sub", "model": "fixture-cli@high"}})

    def test_a_valid_proposal_that_cannot_run_now_is_not_called_malformed(self) -> None:
        memory = fence({"action": "save_memory", "params": {"content": "Keep answers short."}})
        unknown_run = fence({"action": "pause_run", "params": {"run_id": "run-missing"}})
        model = ScriptedModel([memory + "Noted.", unknown_run + fence("{ broken }") + "Paused."])
        with self.replay(assistant_probe.PAGE_ONLY_STREAM, model):
            with self.request(CHAT, {"message": "记住要简短", "mode": "temporary", "view": {"locale": "zh"}}) as response:
                temporary = self.events(response)
            project = self.ask("Pause it")
        self.done(temporary, f"Noted.\n{unavailable_notice('zh')}")
        self.done(project, f"Paused.\n{light_notice('en')}\n{unavailable_notice('en')}")
        self.assertFalse(any(kind == "card" for kind, _ in (*temporary, *project)))
        notes = [json.loads(request[-1].content or "")["studio_directory"]["notes"] for request in model.requests]
        self.assertEqual([any("save_memory" in note for note in turn) for turn in notes], [True, False])

    def test_boundary_and_navigation_fences_use_tool_validation(self) -> None:
        model = ScriptedModel([
            "Open provider settings.\n"
            + fence({"boundary": "BOUNDARY_INVALID"})
            + fence({"boundary": BOUNDARY_CREDENTIALS, "reason": "forged reason"})
            + fence({"open_view": "#/settings/typo"})
            + fence({"open_view": "/settings/providers", "label": "forged label"}).rstrip("\n"),
        ])
        with self.replay(assistant_probe.PAGE_ONLY_STREAM, model):
            events = self.ask("Where can I manage credentials?")
        done = self.done(events, f"Open provider settings.\n{light_notice('en')}")
        session = {"session_id": done["session_id"]}
        self.assertEqual([(kind, body) for kind, body in events if kind in {"boundary", "navigate"}], [
            ("boundary", {**session, "code": BOUNDARY_CREDENTIALS, **boundary_text(BOUNDARY_CREDENTIALS, "en")}),
            ("navigate", {**session, "route": "#/settings/providers", "label": "Providers"}),
        ])

    def test_prefetch_gate_output_marks_cards_and_card_limit_applies(self) -> None:
        runs = seed_runs(self.studio.store, self.repo, self.studio.credentials_path)
        policy = fence({"action": "set_project_approval_policy", "params": {"preset": "final_gate_only"}})
        model = ScriptedModel([policy * 4 + "Review the requested policy."])
        with self.replay(assistant_probe.PAGE_ONLY_STREAM, model):
            events = self.ask("Review this failure and preview the final-gate-only policy",
                              view={"run_id": runs.run_a, "task_id": runs.failed_task_id})
        self.done(events, "Review the requested policy.")
        cards = [body for kind, body in events if kind == "card"]
        self.assertEqual(len({card["card_id"] for card in cards}), 3)
        self.assertTrue(all(card["after_repo_read"] and card["relaxing"] for card in cards))
