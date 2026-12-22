"""Golden example of a model proposal, SSE card, and explicit HTTP confirmation."""

from __future__ import annotations

import json
import threading
from typing import Any, TypedDict
from unittest.mock import patch

from tests.assistant_fixtures import ScriptedModel, ScriptedReply, seed_runs, snapshot_side_effects
from tests.test_assistant_chat_integration import CHAT, AssistantChatCase, tool_call
from vibebaton import assistant, assistant_config, web_assistant
from vibebaton.assistant_actions import ACTIONS
from vibebaton.assistant_boundaries import BOUNDARY_CREDENTIALS, BOUNDARY_FINAL_MERGE, boundary_text
from vibebaton.assistant_config import ApiConfig, AssistantConfig, ProbeResult
from vibebaton.assistant_transport import TransportError, TransportResult
from vibebaton.config import load_config
from vibebaton.schemas import RunStatus


class ToolReply(TypedDict):
    ok: bool
    data: dict[str, object]


class AssistantProposalToolsTests(AssistantChatCase):
    def setUp(self) -> None:
        super().setUp()
        self.runs = seed_runs(self.studio.store, self.repo, self.studio.credentials_path)
        self.configure_model()

    def configure_model(self, *, tools: bool = True) -> None:
        api = ApiConfig(base_url="http://127.0.0.1:1", model="fixture")
        probe = ProbeResult(True, True, tools, tools, "2026-12-06T00:00:00Z")
        assistant_config.save(AssistantConfig(mode="api", api=api, probes={(api.base_url, api.model): probe}),
                              self.settings)

    def test_run_cards_in_one_answer_name_their_validated_targets(self) -> None:
        run_ids = tuple(self.studio.store.create_run(self.repo, self.repo / "README.md") for _ in range(2))
        for action, status, params, locale, label in (
            ("pause_run", RunStatus.RUNNING, {}, "en", "Target run"),
            ("set_run_approval_policy", RunStatus.RUNNING, {"preset": "final_gate_only"}, "en", "Target run"),
            ("resume_run", RunStatus.PAUSED, {}, "zh", "目标运行"),
        ):
            with self.subTest(action=action):
                for run_id in run_ids:
                    self.studio.store.update_run_status(run_id, status)
                model = ScriptedModel([
                    ScriptedReply(tool_calls=tuple(
                        tool_call(run_id, f"propose_{action}", run_id=run_id, **params) for run_id in run_ids
                    )),
                    "Review the two previews.",
                ])
                with patch.object(web_assistant, "chat_completions", side_effect=model.http):
                    events = self.ask("Show both changes", view={"locale": locale})

                cards = [body for event, body in events if event == "card"]
                self.assertEqual([(card["action"], card["scope"]) for card in cards], [(action, "run")] * 2)
                self.assertEqual(cards[0]["rows"], cards[1]["rows"])
                self.assertEqual([card["notes"] for card in cards], [[f"{label} {run_id}"] for run_id in run_ids])

    def test_role_model_cards_in_one_answer_name_their_validated_roles(self) -> None:
        with self.project_config.open("a", encoding="utf-8") as config:
            for role in ("L0", "L1"):
                config.write(f'\n[roles.{role}]\nprovider = "codex_sub"\nmodel = "gpt-6.2-sol@high"\n')
        before = snapshot_side_effects(self.repo)
        for locale, label in (("en", "Target role"), ("zh", "目标角色")):
            with self.subTest(locale=locale):
                model = ScriptedModel([
                    ScriptedReply(tool_calls=tuple(
                        tool_call(role, "propose_set_role_model", role=role, model="gpt-6.2-astra@high")
                        for role in ("L0", "L1")
                    )),
                    "Review the two role model changes.",
                ])
                with patch.object(web_assistant, "chat_completions", side_effect=model.http):
                    events = self.ask("Show both changes", view={"locale": locale})

                cards = [body for event, body in events if event == "card"]
                self.assertEqual([(card["action"], card["status"]) for card in cards],
                                 [("set_role_model", "pending")] * 2)
                self.assertEqual(cards[0]["rows"], cards[1]["rows"])
                self.assertEqual([card["notes"] for card in cards], [[f"{label} L0"], [f"{label} L1"]])
        self.assertEqual(snapshot_side_effects(self.repo), before)

    def test_budget_proposal_leaves_workspace_intact_until_confirmed(self) -> None:
        model = ScriptedModel([
            ScriptedReply(tool_calls=(tool_call(
                "budget", "propose_set_budget_profile", profile="eco", summary="省钱",
                rows=[{"label": "模型自定义文案"}], notes=["未经验证的承诺"],
            ),)),
            "Confirm the budget change on the card.",
        ])
        before = snapshot_side_effects(self.repo)
        with patch.object(web_assistant, "chat_completions", side_effect=model.http) as transport:
            events = self.ask("Change the budget to cheap")

        done = self.done(events, "Confirm the budget change on the card.")
        [card] = [body for event, body in events if event == "card"]
        self.assertEqual(done["workspace"], {"path": str(self.repo), "generation": 1})
        self.assertEqual(card["workspace_path"], done["workspace"]["path"])
        self.assertEqual(card["workspace_generation"], done["workspace"]["generation"])
        self.assertEqual(card["action"], "set_budget_profile")
        self.assertEqual(card["scope"], "project")
        self.assertEqual(card["rows"], [{"label": "Budget profile", "before": "balanced", "after": "eco"}])
        self.assertEqual(card["notes"], [])
        self.assertEqual(card["status"], "pending")
        self.assertIs(card["after_repo_read"], False)
        self.assertIs(card["relaxing"], False)
        self.assertEqual(snapshot_side_effects(self.repo), before)

        offered = {tool.name: tool.parameters for tool in transport.call_args_list[0].kwargs["tools"]}
        proposals = {name: schema for name, schema in offered.items() if name.startswith("propose_")}
        self.assertEqual(proposals, {f"propose_{name}": definition.params_schema for name, definition in ACTIONS.items()})
        self.assertLessEqual({"open_view", "report_boundary"}, offered.keys())
        request = model.requests[0]
        assert isinstance(request, tuple)
        for name in ACTIONS:
            self.assertIn(name, request[0].content or "")
        self.assertEqual(self.tool_replies(model)["budget"]["data"], {
            "message": "Confirmation card generated, waiting for the user.",
            "scope": card["scope"], "rows": card["rows"],
        })

        with self.request(f"/api/assistant/cards/{card['card_id']}/confirm", {}) as response:
            receipt = json.load(response)
            self.assertEqual(response.status, 200, receipt)
        self.assertEqual(receipt["status"], "executed")
        self.assertEqual(load_config(self.project_config).policies.budget_profile, "eco")

    def test_the_next_turn_knows_how_each_card_ended(self) -> None:
        # "Change it back" needs the model to know the change ran and what the old value was.
        model = ScriptedModel([
            ScriptedReply(tool_calls=(tool_call("budget", "propose_set_budget_profile", profile="eco"),)),
            "Confirm the budget change on the card.",
            ScriptedReply(tool_calls=(tool_call("budget2", "propose_set_budget_profile", profile="max_quality"),)),
            "Confirm on the card.",
            "Proposing the previous value again.",
        ])
        with patch.object(web_assistant, "chat_completions", side_effect=model.http):
            first = self.ask("Change the budget to cheap")
            session_id = self.done(first, "Confirm the budget change on the card.")["session_id"]
            [card] = [body for event, body in first if event == "card"]
            with self.request(f"/api/assistant/cards/{card['card_id']}/confirm", {}) as response:
                self.assertEqual(response.status, 200)
            second = self.ask("Use the best quality instead", session_id=session_id)
            self.done(second, "Confirm on the card.")
            [other] = [body for event, body in second if event == "card"]
            with self.request(f"/api/assistant/cards/{other['card_id']}/dismiss", {}) as response:
                self.assertEqual(response.status, 200)
            self.done(self.ask("Change it back", session_id=session_id), "Proposing the previous value again.")

        last = model.requests[-1]
        assert isinstance(last, tuple)
        notes = [message.content or "" for message in last if message.role == "assistant"]
        executed = [note for note in notes if "set_budget_profile" in note and "executed" in note]
        self.assertEqual(len(executed), 1, notes)
        self.assertIn("balanced -> eco", executed[0])
        self.assertTrue(any("set_budget_profile" in note and "dismissed" in note for note in notes), notes)

    def test_stream_carries_origin_before_a_boundary_and_model_error(self) -> None:
        model = ScriptedModel([ScriptedReply(tool_calls=(tool_call("boundary", "report_boundary", code=BOUNDARY_FINAL_MERGE),))])

        def transport(**kwargs: Any) -> TransportResult:
            if model.requests:
                raise TransportError("The fixture model dropped the second reply")
            return model.http(**kwargs)

        with patch.object(web_assistant, "chat_completions", side_effect=transport):
            events = self.ask("Can you merge this run?")

        first, *_, last = events
        self.assertEqual((first[0], first[1]["phase"]), ("status", "starting"))
        self.assertEqual(first[1]["workspace"], {"path": str(self.repo), "generation": 1})
        self.assertEqual([payload["code"] for kind, payload in events if kind == "boundary"], [BOUNDARY_FINAL_MERGE])
        self.assertEqual((last[0], last[1]["code"]), ("error", "MODEL_ERROR"))

    def test_invalid_arguments_and_per_answer_card_limit(self) -> None:
        calls = tuple(tool_call(f"budget-{index}", "propose_set_budget_profile", profile="eco") for index in range(4))
        model = ScriptedModel([
            ScriptedReply(tool_calls=(
                tool_call("bad-profile", "propose_set_budget_profile", profile="cheap"),
                tool_call("bad-target", "propose_scan_cli_registry", repo_path=str(self.repo)),
                *calls[:2],
            )),
            ScriptedReply(tool_calls=calls[2:]),
            "Three cards are ready.",
            ScriptedReply(tool_calls=(tool_call("new-budget", "propose_set_budget_profile", profile="eco"),)),
            "A new card is ready.",
        ])
        before = snapshot_side_effects(self.repo)
        with patch.object(web_assistant, "chat_completions", model.http):
            events = self.ask("Preview four changes")
            first = self.done(events, "Three cards are ready.")
            self.assertEqual(len({body["card_id"] for event, body in events if event == "card"}), 3)
            replies = self.tool_replies(model)
            self.assertEqual(replies["bad-profile"]["data"]["reason"], "invalid_profile")
            self.assertEqual(replies["bad-target"]["data"]["reason"], "invalid_params")
            self.assertFalse(replies["budget-3"]["ok"])
            self.assertIn("three confirmation cards", replies["budget-3"]["data"]["reason"])
            self.assertEqual([body["ok"] for event, body in events if event == "tool"],
                             [False, False, True, True, True, False])

            next_events = self.ask("Preview one more change", session_id=first["session_id"])
            self.done(next_events, "A new card is ready.")
            self.assertEqual(sum(event == "card" for event, _ in next_events), 1)
        self.assertEqual(snapshot_side_effects(self.repo), before)

    def test_run_links_must_name_a_recorded_run_and_carry_an_explicit_jump(self) -> None:
        model = ScriptedModel([
            ScriptedReply(tool_calls=(
                tool_call("ghost", "open_view", route="#/run/run-20990101-000000-ffffff/build"),
                tool_call("go", "open_view", route=f"#/run/{self.runs.run_a}/build", navigate_now=True),
                tool_call("link", "open_view", route=f"#/run/{self.runs.run_a}/build"),
            )),
            "Opening the run.",
        ])
        with patch.object(web_assistant, "chat_completions", model.http):
            events = self.ask("Take me to the running build")
        self.done(events, "Opening the run.")
        replies = self.tool_replies(model)
        self.assertFalse(replies["ghost"]["ok"])
        self.assertIn("not recorded", replies["ghost"]["data"]["reason"])
        navigations = [body for event, body in events if event == "navigate"]
        self.assertEqual([body.get("navigate_now") for body in navigations], [True, None])
        self.assertEqual({body["route"] for body in navigations}, {f"#/run/{self.runs.run_a}/build"})

    def test_navigation_and_boundary_events_use_validated_localized_values(self) -> None:
        code = BOUNDARY_CREDENTIALS
        model = ScriptedModel([
            ScriptedReply(tool_calls=(
                tool_call("navigate", "open_view", route="/settings/providers"),
                tool_call("invalid-nav", "open_view", route="#/settings/typo"),
                tool_call("boundary", "report_boundary", code=code),
                tool_call("invalid-code", "report_boundary", code="BOUNDARY_INVALID"),
                tool_call("forged-copy", "report_boundary", code=code, reason="模型自定义文案"),
                tool_call("signoff", "report_boundary", code=BOUNDARY_FINAL_MERGE),
            )),
            "可以在设置中管理凭据。",
        ])
        before = snapshot_side_effects(self.repo)
        with patch.object(web_assistant, "chat_completions", model.http):
            events = self.ask("打开提供方设置", view={"locale": "zh", "run_id": self.runs.run_a})

        done = self.done(events, "可以在设置中管理凭据。")
        session = {"session_id": done["session_id"]}
        signoff = boundary_text(BOUNDARY_FINAL_MERGE, "zh")
        signoff["entry_route"] = f"#/run/{self.runs.run_a}/signoff"
        self.assertEqual([(event, body) for event, body in events if event in ("card", "boundary", "navigate")], [
            ("navigate", {**session, "route": "#/settings/providers", "label": "AI 工具与密钥"}),
            ("boundary", {**session, "code": code, **boundary_text(code, "zh")}),
            ("boundary", {**session, "code": BOUNDARY_FINAL_MERGE, **signoff}),
        ])
        replies = self.tool_replies(model)
        for name in ("invalid-nav", "invalid-code", "forged-copy"):
            self.assertFalse(replies[name]["ok"])
        self.assertEqual(snapshot_side_effects(self.repo), before)

    def test_repo_and_gate_reads_mark_subsequent_cards(self) -> None:
        for read in (
            tool_call("read", "read_repo_file", path="README.md"),
            tool_call("read", "search_repo_code", query="checksum", path="README.md"),
            tool_call("read", "list_repo_files"),
            tool_call("read", "get_gate_log", run_id=self.runs.run_a, log_key=self.runs.log_key),
        ):
            with self.subTest(tool=read.name):
                model = ScriptedModel([
                    ScriptedReply(tool_calls=(read, tool_call("policy", "propose_set_project_approval_policy",
                                                             preset="final_gate_only"))),
                    "Review the requested policy change.",
                ])
                with patch.object(web_assistant, "chat_completions", model.http):
                    events = self.ask("Check the evidence and show a final-gate-only policy preview")
                self.done(events, "Review the requested policy change.")
                self.assertTrue(self.tool_replies(model)["read"]["ok"])
                [card] = [body for event, body in events if event == "card"]
                self.assertIs(card["after_repo_read"], True)
                self.assertIs(card["relaxing"], True)

    def test_gate_output_from_run_tools_marks_subsequent_cards(self) -> None:
        for read in (
            tool_call("read", "get_task_detail", run_id=self.runs.run_a, task_id=self.runs.failed_task_id),
            tool_call("read", "get_failure_diagnosis", run_id=self.runs.run_a),
        ):
            with self.subTest(tool=read.name):
                model = ScriptedModel([
                    ScriptedReply(tool_calls=(read, tool_call("policy", "propose_set_project_approval_policy",
                                                             preset="final_gate_only"))),
                    "Review the requested policy change.",
                ])
                with patch.object(web_assistant, "chat_completions", model.http):
                    events = self.ask("Check the failure and show a final-gate-only policy preview")
                self.done(events, "Review the requested policy change.")
                reply = self.tool_replies(model)["read"]
                self.assertTrue(reply["ok"], reply)
                self.assertTrue(assistant._has_gate_output(reply["data"]), reply)
                [card] = [body for event, body in events if event == "card"]
                self.assertIs(card["after_repo_read"], True)
                self.assertIs(card["relaxing"], True)

    def test_run_tools_without_gate_output_leave_cards_unmarked(self) -> None:
        model = ScriptedModel([
            ScriptedReply(tool_calls=(tool_call("read", "get_failure_diagnosis", run_id=self.runs.run_b),
                                      tool_call("policy", "propose_set_project_approval_policy",
                                                preset="final_gate_only"))),
            "Review the requested policy change.",
        ])
        with patch.object(web_assistant, "chat_completions", model.http):
            events = self.ask("Show a final-gate-only policy preview")
        self.done(events, "Review the requested policy change.")
        [card] = [body for event, body in events if event == "card"]
        self.assertIs(card["after_repo_read"], False)

    def test_api_requests_use_the_assistant_timeout_instead_of_the_transport_default(self) -> None:
        for tools in (True, False):
            with self.subTest(tools=tools):
                self.configure_model(tools=tools)
                model = ScriptedModel(["A slow model still answers."])
                with patch.object(web_assistant, "chat_completions", side_effect=model.http) as transport:
                    self.done(self.ask("Take your time"), "A slow model still answers.")
                self.assertTrue(transport.call_args_list)
                for call in transport.call_args_list:
                    self.assertEqual(call.kwargs.get("timeout_sec"), assistant.ASSISTANT_API_TIMEOUT_SEC)
                self.assertGreater(assistant.ASSISTANT_API_TIMEOUT_SEC, 60)

    def test_prefetch_marks_turns_containing_gate_output(self) -> None:
        self.configure_model(tools=False)
        for view, expected in (({"run_id": self.runs.run_a, "task_id": self.runs.failed_task_id}, True),
                               ({"run_id": self.runs.run_a}, True), ({"run_id": self.runs.run_b}, False)):
            with self.subTest(view=view):
                model = ScriptedModel(["Review the recorded facts."])
                with (patch.object(assistant, "_prefetch", wraps=assistant._prefetch) as prefetch,
                      patch.object(web_assistant, "chat_completions", model.http)):
                    self.done(self.ask("What happened in this run?", view=view), "Review the recorded facts.")
                context = prefetch.call_args.args[0]
                self.assertIs(context.turn.after_repo_read, expected)

    def test_workspace_switch_refuses_a_late_proposal_and_preserves_done_origin(self) -> None:
        next_repo = self.root / "next-workspace"
        next_repo.mkdir()
        (next_repo / "baton.toml").write_text("", encoding="utf-8")
        release = threading.Event()
        model = ScriptedModel([
            ScriptedReply(tool_calls=(tool_call("late", "propose_set_budget_profile", profile="eco"),),
                          wait_for=release),
            "The workspace changed.",
        ])
        with (patch.object(web_assistant, "chat_completions", model.http),
              self.request(CHAT, {"message": "Change the budget to cheap"}) as response):
            try:
                self.assertTrue(model.started.wait(5))
                with self.request("/api/workspace/select", {"path": str(next_repo)}) as switched:
                    result = json.load(switched)
                    self.assertEqual(switched.status, 200, result)
                    self.assertEqual(result["generation"], 2)
            finally:
                release.set()
            events = self.events(response)

        done = self.done(events, "The workspace changed.")
        self.assertEqual(done["workspace"], {"path": str(self.repo), "generation": 1})
        self.assertFalse(any(event == "card" for event, _ in events))
        self.assertEqual(self.tool_replies(model)["late"]["data"]["reason"], "workspace_changed")

    @staticmethod
    def tool_replies(model: ScriptedModel) -> dict[str, ToolReply]:
        request = model.requests[-1]
        assert isinstance(request, tuple)
        return {message.tool_call_id: json.loads(message.content) for message in request
                if message.role == "tool" and message.tool_call_id is not None and message.content is not None}
