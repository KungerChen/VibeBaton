"""Loopback HTTP coverage for workspace ownership across two assistant chats."""

from __future__ import annotations

import json
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any
from unittest.mock import patch

from tests.assistant_fixtures import (
    WORKSPACE_RUN_IDS, ScriptedModel, ScriptedReply, make_workspace_pair, snapshot_side_effects,
)
from tests.test_assistant_chat_integration import CHAT, AssistantChatCase, Event, tool_call
from vibebaton import assistant_config, web_assistant, web_server
from vibebaton.assistant_config import ApiConfig, AssistantConfig, ProbeResult
from vibebaton.config import BatonConfig, load_config
from vibebaton.credentials import ProbeResult as CredentialsProbeResult
from vibebaton.db import StateStore


def _ready_provider(config: BatonConfig, /, **kwargs: object) -> CredentialsProbeResult:
    return {
        "ok": True, "provider": "codex_sub", "detail": "Fixture provider is ready",
        "latency_ms": 0.0, "install_hint": "",
    }


class AssistantWorkspaceSwitchTests(AssistantChatCase):
    """Two chats share one server whose workspace changes under them."""

    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.repo_a, self.repo_b = make_workspace_pair(self.root)
        self.repo = self.repo_a
        self.run_a, self.run_b = WORKSPACE_RUN_IDS
        self.settings = self.root / "assistant_config.json"
        self.studio = self.enterContext(web_server.create_server(
            self.repo_a, port=0, credentials_path=self.root / "credentials.json",
            assistant_config_path=self.settings, provider_probe=_ready_provider,
        ))
        thread = threading.Thread(target=self.studio.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(self.studio.shutdown)
        self.configure_model(tools=True)
        bootstrap_model = ScriptedModel(["First chat ready.", "Second chat ready."])
        with patch.object(web_assistant, "chat_completions", bootstrap_model.http):
            self.chat_one_id = self.done(self.ask("Open the first chat"), "First chat ready.")["session_id"]
            self.chat_two_id = self.done(self.ask("Open the second chat"), "Second chat ready.")["session_id"]
        self.assertNotEqual(self.chat_one_id, self.chat_two_id)

    def configure_model(self, *, tools: bool) -> None:
        api = ApiConfig(base_url="http://127.0.0.1:1", model="fixture")
        probe = ProbeResult(True, False, tools, False, "2026-12-06T00:00:00Z")
        assistant_config.save(
            AssistantConfig(mode="api", api=api, probes={(api.base_url, api.model): probe}),
            self.settings,
        )

    def post_json(self, path: str, body: dict[str, object] | None = None) -> tuple[int, dict[str, Any]]:
        with self.request(path, body if body is not None else {}) as response:
            return response.status, json.load(response)

    def card_request(self, card_id: object, operation: str) -> tuple[int, dict[str, Any]]:
        return self.post_json(f"/api/assistant/cards/{card_id}/{operation}")

    def only_card(self, events: list[Event]) -> dict[str, Any]:
        cards = [body for event, body in events if event == "card"]
        self.assertEqual(len(cards), 1, events)
        return cards[0]

    def assert_stale(self, card_id: str, reason: str) -> None:
        self.assertEqual(
            self.card_request(card_id, "confirm"),
            (409, {"code": "CARD_STALE", "reason": reason}),
        )
        stored = self.studio.card_registry.get(card_id)
        assert stored is not None
        self.assertEqual((stored.status, stored.reason), ("stale", reason))

    def append_event(self, repo: Path, run_id: str, message: str) -> None:
        StateStore(repo / ".baton" / "state.sqlite", workspace=repo).log_event(
            run_id, "workspace_switch_marker", message=message,
        )

    def tool_reply(self, model: ScriptedModel, call_id: str) -> dict[str, Any]:
        request = model.requests[-1]
        assert isinstance(request, tuple)
        message = next(item for item in request if item.role == "tool" and item.tool_call_id == call_id)
        return json.loads(message.content or "{}")

    def test_chat_rejects_a_stale_workspace_before_calling_either_model(self) -> None:
        endpoints = ("https://alpha.example.test/v1", "https://beta.example.test/v1")
        for repo, endpoint in zip((self.repo_a, self.repo_b), endpoints):
            with (repo / "baton.toml").open("a", encoding="utf-8") as config:
                config.write(f'\n[providers.shared]\ntype = "http"\nbase_url = "{endpoint}"\napi_key_env = ""\n')
        probe = ProbeResult(True, False, False, False, "2026-12-06T00:00:00Z")
        assistant_config.save(AssistantConfig(
            mode="api", api=ApiConfig(source="shared", model="fixture"),
            probes={(endpoint, "fixture"): probe for endpoint in endpoints},
        ), self.settings)
        models = {endpoint: ScriptedModel([reply]) for endpoint, reply in zip(endpoints, ("Alpha answer", "Beta answer"))}

        def complete(*, base_url: str, **options: Any):
            return models[base_url].http(**options)

        source = {"path": str(self.repo_a), "generation": 1}
        target = {"path": str(self.repo_b), "generation": 2}
        request = {"message": "Show this project's current status", "session_id": self.chat_one_id}
        with patch.object(web_assistant, "chat_completions", side_effect=complete) as transport:
            with self.request(CHAT, {**request, "expected_workspace": source}) as response:
                self.assertEqual(self.done(self.events(response), "Alpha answer")["workspace"], source)

            status, switched = self.post_json("/api/workspace/select", {"path": str(self.repo_b)})
            self.assertEqual(status, 200, switched)
            transport.reset_mock()
            for stale in (source, {**source, "generation": 2}, {**target, "generation": 1}):
                with self.subTest(stale=stale), self.request(CHAT, {**request, "expected_workspace": stale}) as response:
                    self.assertEqual(response.status, 409)
                    self.assertEqual(json.load(response)["code"], "WORKSPACE_CHANGED")
            for invalid in (None, {}, {**target, "generation": True}, {**target, "generation": 0}):
                with self.subTest(invalid=invalid), self.request(CHAT, {**request, "expected_workspace": invalid}) as response:
                    self.assertEqual(response.status, 400)
            transport.assert_not_called()
            self.assertEqual([len(model.requests) for model in models.values()], [1, 0])

            with self.request(CHAT, {**request, "expected_workspace": target}) as response:
                self.assertEqual(self.done(self.events(response), "Beta answer")["workspace"], target)
            self.assertEqual([len(model.requests) for model in models.values()], [1, 1])

    def test_identity_read_names_the_workspace_without_running_git(self) -> None:
        status, full = self.get("/api/workspace/info")
        self.assertEqual(status, 200)
        with patch.object(web_server, "_git", side_effect=AssertionError("git ran")), \
                patch.object(web_server, "is_git_repository", side_effect=AssertionError("git ran")):
            status, identity = self.get("/api/workspace/info?identity=1")
        self.assertEqual(status, 200)
        self.assertEqual(identity, {"path": full["path"], "generation": full["generation"]})

    def test_switch_from_the_second_chat_stales_the_first_chats_budget_card(self) -> None:
        self.assertEqual(self.get("/api/workspace/info")[1]["generation"], 1)
        model = ScriptedModel([
            ScriptedReply(tool_calls=(tool_call("budget", "propose_set_budget_profile", profile="eco"),)),
            "Budget preview ready.",
            ScriptedReply(tool_calls=(
                tool_call("switch", "propose_switch_workspace", path=str(self.repo_b)),
            )),
            "Switch preview ready.",
        ])
        before_a = snapshot_side_effects(self.repo_a)
        before_b = snapshot_side_effects(self.repo_b)
        with patch.object(web_assistant, "chat_completions", model.http):
            budget_events = self.ask("Preview a cheaper budget", session_id=self.chat_one_id)
            self.assertEqual(self.done(budget_events, "Budget preview ready.")["session_id"],
                             self.chat_one_id)
            budget = self.only_card(budget_events)
            self.assertEqual(
                (budget["action"], budget["status"], budget["session_id"]),
                ("set_budget_profile", "pending", self.chat_one_id),
            )

            switch_events = self.ask("Switch to the other workspace", session_id=self.chat_two_id)
            self.assertEqual(self.done(switch_events, "Switch preview ready.")["session_id"],
                             self.chat_two_id)
            switch = self.only_card(switch_events)
            self.assertEqual((switch["action"], switch["session_id"]),
                             ("switch_workspace", self.chat_two_id))
            self.assertEqual(switch["notes"], [
                f"Unfinished runs in this project: 1 ({self.run_a}). "
                "Switching affects all tabs of this Studio service.",
            ])
            status, result = self.card_request(switch["card_id"], "confirm")
            self.assertEqual(status, 200, result)
            self.assertEqual(result["status"], "executed")
            self.assertEqual(
                (result["receipt"]["path"], result["receipt"]["generation"]),
                (str(self.repo_b), 2),
            )

        status, info = self.get("/api/workspace/info")
        self.assertEqual((status, info["path"], info["generation"]), (200, str(self.repo_b), 2))
        self.assert_stale(str(budget["card_id"]), "workspace_changed")
        self.assertEqual(
            self.card_request(budget["card_id"], "refresh"),
            (409, {"code": "CARD_STALE", "reason": "workspace_changed"}),
        )
        self.assertEqual(snapshot_side_effects(self.repo_a), before_a)
        self.assertEqual(snapshot_side_effects(self.repo_b), before_b)
        for repo in (self.repo_a, self.repo_b):
            self.assertEqual(load_config(repo / "baton.toml").policies.budget_profile, "balanced")

    def test_switch_back_reads_events_appended_to_the_original_workspace(self) -> None:
        marker = "event-appended-while-in-b"
        model = ScriptedModel([
            ScriptedReply(tool_calls=(
                tool_call("to-b", "propose_switch_workspace", path=str(self.repo_b)),
            )),
            "Switched to B.",
            ScriptedReply(tool_calls=(
                tool_call("to-a", "propose_switch_workspace", path=str(self.repo_a)),
            )),
            "Switched back to A.",
        ])
        with patch.object(web_assistant, "chat_completions", model.http):
            first_events = self.ask("Switch to B", session_id=self.chat_two_id)
            self.done(first_events, "Switched to B.")
            to_b = self.only_card(first_events)
            status, first = self.card_request(to_b["card_id"], "confirm")
            self.assertEqual(status, 200, first)
            self.assertEqual((first["receipt"]["path"], first["receipt"]["generation"]),
                             (str(self.repo_b), 2))

            self.append_event(self.repo_a, self.run_a, marker)
            status, missing = self.get(f"/api/runs/{self.run_a}")
            self.assertEqual(status, 404, missing)
            self.assertEqual(self.studio.store.get_run(self.run_b)["status"], "RUNNING")

            second_events = self.ask("Switch back to A", session_id=self.chat_two_id)
            self.done(second_events, "Switched back to A.")
            to_a = self.only_card(second_events)
            status, second = self.card_request(to_a["card_id"], "confirm")
            self.assertEqual(status, 200, second)
            self.assertEqual((second["receipt"]["path"], second["receipt"]["generation"]),
                             (str(self.repo_a), 3))

        status, snapshot = self.get(f"/api/runs/{self.run_a}")
        self.assertEqual(status, 200, snapshot)
        self.assertEqual(snapshot["run"]["id"], self.run_a)
        self.assertEqual(snapshot["run"]["status"], "RUNNING")
        events = [event for event in snapshot["events"] if event["kind"] == "workspace_switch_marker"]
        self.assertEqual([event["message"] for event in events], [marker])
        self.assertEqual(self.get("/api/workspace/info")[1]["generation"], 3)

    def test_blocked_answer_keeps_its_origin_and_rejects_a_late_proposal(self) -> None:
        setup_model = ScriptedModel([
            ScriptedReply(tool_calls=(tool_call("budget", "propose_set_budget_profile", profile="eco"),)),
            "Budget preview ready.",
            ScriptedReply(tool_calls=(
                tool_call("switch", "propose_switch_workspace", path=str(self.repo_b)),
            )),
            "Switch preview ready.",
        ])
        with patch.object(web_assistant, "chat_completions", setup_model.http):
            budget_events = self.ask("Preview a cheaper budget", session_id=self.chat_one_id)
            self.done(budget_events, "Budget preview ready.")
            budget = self.only_card(budget_events)
            self.assertEqual(budget["session_id"], self.chat_one_id)
            switch_events = self.ask("Switch to the other workspace", session_id=self.chat_two_id)
            self.done(switch_events, "Switch preview ready.")
            switch = self.only_card(switch_events)
            self.assertEqual(switch["session_id"], self.chat_two_id)

        release = threading.Event()
        blocked_model = ScriptedModel([
            ScriptedReply(
                tool_calls=(tool_call("late", "propose_set_budget_profile", profile="eco"),),
                wait_for=release,
            ),
            "The workspace changed.",
        ])
        with patch.object(web_assistant, "chat_completions", blocked_model.http):
            with ThreadPoolExecutor(max_workers=1) as pool:
                future = pool.submit(self.ask, "Change the budget now", session_id=self.chat_one_id)
                try:
                    self.assertTrue(blocked_model.started.wait(5))
                    status, confirmed = self.card_request(switch["card_id"], "confirm")
                    self.assertEqual(status, 200, confirmed)
                    self.assertEqual(
                        (confirmed["receipt"]["path"], confirmed["receipt"]["generation"]),
                        (str(self.repo_b), 2),
                    )
                finally:
                    release.set()
                events = future.result(timeout=15)

        done = self.done(events, "The workspace changed.")
        self.assertEqual(done["workspace"], {"path": str(self.repo_a), "generation": 1})
        self.assertFalse(any(event == "card" for event, _ in events))
        self.assertEqual(self.tool_reply(blocked_model, "late")["data"]["reason"], "workspace_changed")
        self.assert_stale(str(budget["card_id"]), "workspace_changed")

    def test_round_trip_requires_refresh_for_the_pre_switch_card(self) -> None:
        model = ScriptedModel([
            ScriptedReply(tool_calls=(tool_call("budget", "propose_set_budget_profile", profile="eco"),)),
            "Budget preview ready.",
            ScriptedReply(tool_calls=(
                tool_call("to-b", "propose_switch_workspace", path=str(self.repo_b)),
            )),
            "Switched to B.",
            ScriptedReply(tool_calls=(
                tool_call("to-a", "propose_switch_workspace", path=str(self.repo_a)),
            )),
            "Switched back to A.",
        ])
        with patch.object(web_assistant, "chat_completions", model.http):
            budget_events = self.ask("Preview a cheaper budget", session_id=self.chat_one_id)
            self.done(budget_events, "Budget preview ready.")
            budget = self.only_card(budget_events)

            to_b_events = self.ask("Switch to B", session_id=self.chat_two_id)
            self.done(to_b_events, "Switched to B.")
            to_b = self.only_card(to_b_events)
            status, first = self.card_request(to_b["card_id"], "confirm")
            self.assertEqual((status, first["receipt"]["generation"]), (200, 2))

            to_a_events = self.ask("Switch back to A", session_id=self.chat_two_id)
            self.done(to_a_events, "Switched back to A.")
            to_a = self.only_card(to_a_events)
            status, second = self.card_request(to_a["card_id"], "confirm")
            self.assertEqual((status, second["receipt"]["generation"]), (200, 3))

        self.assertEqual(self.get("/api/workspace/info")[1]["generation"], 3)
        self.assert_stale(str(budget["card_id"]), "workspace_changed")
        status, refreshed = self.card_request(budget["card_id"], "refresh")
        self.assertEqual(status, 200, refreshed)
        self.assertEqual((refreshed["workspace_generation"], refreshed["status"]), (3, "pending"))
        self.assertNotEqual(refreshed["card_id"], budget["card_id"])
        self.assertEqual(load_config(self.repo_a / "baton.toml").policies.budget_profile, "balanced")

    def test_next_question_reads_from_the_switched_workspace(self) -> None:
        self.configure_model(tools=False)
        self.append_event(self.repo_a, self.run_a, "alpha-workspace-marker")
        self.append_event(self.repo_b, self.run_b, "beta-workspace-marker")
        model = ScriptedModel(["A run reviewed.", "B run reviewed."])
        with patch.object(web_assistant, "chat_completions", model.http):
            first_events = self.ask(
                "What is the selected run doing?", session_id=self.chat_one_id,
                view={"run_id": self.run_a},
            )
            first_done = self.done(first_events, "A run reviewed.")
            status, switched = self.post_json("/api/workspace/select", {"path": str(self.repo_b)})
            self.assertEqual((status, switched["path"], switched["generation"]),
                             (200, str(self.repo_b), 2))
            second_events = self.ask(
                "What is the selected run doing now?", session_id=self.chat_one_id,
                view={"run_id": self.run_b},
            )
            second_done = self.done(second_events, "B run reviewed.")

        self.assertEqual(first_done["session_id"], second_done["session_id"])
        self.assertEqual(first_done["workspace"], {"path": str(self.repo_a), "generation": 1})
        self.assertEqual(second_done["workspace"], {"path": str(self.repo_b), "generation": 2})
        first_request, second_request = model.requests
        assert isinstance(first_request, tuple) and isinstance(second_request, tuple)
        first_facts = json.loads(first_request[-1].content or "{}")["current_view_facts"]
        second_facts = json.loads(second_request[-1].content or "{}")["current_view_facts"]
        self.assertEqual(first_facts["get_run_state"]["data"]["run"]["run_id"], self.run_a)
        self.assertIn("alpha-workspace-marker", json.dumps(first_facts))
        self.assertNotIn(self.run_b, json.dumps([message.content for message in first_request]))
        self.assertEqual(second_facts["get_run_state"]["data"]["run"]["run_id"], self.run_b)
        self.assertIn("beta-workspace-marker", json.dumps(second_facts))
        serialized_second = json.dumps([message.content for message in second_request])
        self.assertNotIn(self.run_a, serialized_second)
        self.assertNotIn("alpha-workspace-marker", serialized_second)


if __name__ == "__main__":
    unittest.main()
