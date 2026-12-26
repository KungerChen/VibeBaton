"""Action contract tests for the project configuration actions."""

from __future__ import annotations

import http.client
import json
import tempfile
import threading
import unittest
from contextlib import closing
from pathlib import Path
from tomllib import loads
from unittest.mock import patch

from tests.assistant_fixtures import make_workspace_pair, snapshot_side_effects
from vibebaton import web_server
from vibebaton.assistant_actions import (
    ACTIONS, ActionContext, ActionError, CardRegistry, confirm_card, propose,
)
from vibebaton.assistant_actions_config import (
    APPROVAL_POLICY_ACTION, LIMITS_ACTION, MEMORY_ACTION, ROLE_MODEL_ACTION,
)
from vibebaton.assistant_memory import MAX_ITEMS, MemoryStore
from vibebaton.web_server import _CanvasHTTPServer, create_server


class _ConfigActionTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.repo_a, self.repo_b = make_workspace_pair(self.root)
        self.registry = CardRegistry()

    def server(self, repo: Path) -> _CanvasHTTPServer:
        return self.enterContext(create_server(
            repo, port=0, credentials_path=self.root / "credentials.json",
            assistant_config_path=self.root / "assistant_config.json",
            provider_probe=lambda config, **kwargs: {
                "ok": True, "provider": kwargs["provider"], "detail": "Fixture provider is ready",
                "latency_ms": 0.0, "install_hint": "",
            },
        ))

    def serve(self, server: _CanvasHTTPServer) -> None:
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(server.shutdown)

    def request(
        self, server: _CanvasHTTPServer, method: str, path: str, body: dict[str, object] | None = None,
    ) -> tuple[int, bytes]:
        with closing(http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)) as client:
            if body is None:
                client.request(method, path)
            else:
                client.request(method, path, json.dumps(body), {"Content-Type": "application/json"})
            with client.getresponse() as response:
                return response.status, response.read()

    def context(self, server: _CanvasHTTPServer, language: str = "zh") -> ActionContext:
        return ActionContext(server, "session", language, server.workspace_generation)

    def proposal(
        self, action: str, params: dict[str, object], ctx: ActionContext,
    ):
        return propose(action, params, ctx, self.registry, after_repo_read=True)

    def confirm(self, card, ctx: ActionContext) -> tuple[int, dict[str, object]]:
        definition = ACTIONS[card.action]
        lock = self.registry.lock_for(card.card_id)
        assert lock is not None
        with lock, ctx.server._launch_lock, ctx.server.config_lock:
            self.assertEqual(definition.fingerprint(card.params, ctx), card.fingerprint)
            self.registry.mark(card.card_id, "executing")
            status, body = definition.execute(card.params, ctx)
            self.assertEqual(status, 200, body)
            self.registry.mark(card.card_id, "executed", receipt=body)
        return status, body


class RegistrationTests(unittest.TestCase):
    def test_four_configuration_actions_are_registered_with_project_scope(self) -> None:
        for name in (APPROVAL_POLICY_ACTION, LIMITS_ACTION, ROLE_MODEL_ACTION, MEMORY_ACTION):
            with self.subTest(name=name):
                self.assertIn(name, ACTIONS)
                definition = ACTIONS[name]
                self.assertEqual((definition.scope, definition.lock_mode), ("project", "all"))
                self.assertEqual(definition.params_schema["type"], "object")


class ApprovalPolicyActionTests(_ConfigActionTestCase):
    def test_action_matches_rest_and_reports_effective_gate_rows(self) -> None:
        assistant = self.server(self.repo_a)
        manual = self.server(self.repo_b)
        self.serve(manual)
        definition = ACTIONS[APPROVAL_POLICY_ACTION]
        ctx = self.context(assistant)
        before_a, before_b = snapshot_side_effects(self.repo_a), snapshot_side_effects(self.repo_b)
        self.assertEqual(before_a.baton_toml, before_b.baton_toml)

        card = self.proposal(APPROVAL_POLICY_ACTION, {"gates": ["final_merge"]}, ctx)
        self.assertEqual((definition.scope, definition.lock_mode), ("project", "all"))
        self.assertEqual(card.rows, [{
            "label": "审批关卡",
            "before": ["milestone_signoff", "final_merge"],
            "after": ["final_merge"],
        }])
        self.assertEqual(
            (card.scope, card.fingerprint, card.after_repo_read, card.relaxing),
            ("project", ["milestone_signoff", "final_merge"], True, True),
        )
        self.assertEqual(snapshot_side_effects(self.repo_a), before_a)
        self.assertEqual(snapshot_side_effects(self.repo_b), before_b)

        status, body = self.confirm(card, ctx)
        rest_status, rest_bytes = self.request(
            manual, "POST", "/api/config/roles",
            {"policies": {"approval_policy": ["final_merge"]}},
        )
        self.assertEqual((rest_status, json.loads(rest_bytes)), (status, body))

        after_a, after_b = snapshot_side_effects(self.repo_a), snapshot_side_effects(self.repo_b)
        self.assertEqual(after_a.baton_toml, after_b.baton_toml)
        self.assertNotEqual(after_a.baton_toml, before_a.baton_toml)
        config = loads(after_a.baton_toml.decode("utf-8"))
        self.assertEqual(config["policies"]["require_human_approval_at"], ["final_merge"])
        self.assertEqual((after_a.events, after_a.run_states, after_a.baton_files),
                         (before_a.events, before_a.run_states, before_a.baton_files))
        self.assertEqual(after_a.git_status, after_b.git_status)
        replay = self.registry.replay(card.card_id)
        assert replay is not None
        self.assertEqual((replay.receipt, replay.replayed), (body, True))

    def test_relaxation_matrix_compares_new_gates_with_current_effective_gates(self) -> None:
        server = self.server(self.repo_a)
        ctx = self.context(server)
        definition = ACTIONS[APPROVAL_POLICY_ACTION]
        self.assertEqual(
            definition.validate({"preset": "smart_guard"}, ctx),
            {"gates": ["milestone_amendment", "final_merge"]},
        )
        cases = (
            ({"preset": "step_by_step"}, False),
            ({"preset": "smart_guard"}, True),
            ({"preset": "final_gate_only"}, True),
            ({"gates": ["milestone_signoff", "final_merge"]}, False),
            ({"gates": ["milestone_amendment", "milestone_signoff", "final_merge"]}, False),
            ({"gates": ["final_merge"]}, True),
        )
        for params, expected in cases:
            with self.subTest(params=params):
                card = self.proposal(APPROVAL_POLICY_ACTION, params, ctx)
                self.assertEqual(card.relaxing, expected)
                self.assertEqual(card.rows[0]["before"], ["milestone_signoff", "final_merge"])

    def test_rejections_create_no_card(self) -> None:
        server = self.server(self.repo_a)
        ctx = self.context(server)
        cases = (
            {},
            {"preset": "smart_guard", "gates": ["final_merge"]},
            {"preset": "full_auto"},
            {"preset": "unknown"},
            {"preset": ["final_merge"]},
            {"gates": []},
            {"gates": ["milestone_signoff"]},
            {"gates": ["final_merge", "bogus"]},
            {"gates": "final_merge"},
            {"preset": "smart_guard", "extra": True},
        )
        with patch.object(self.registry, "create") as create:
            for params in cases:
                with self.subTest(params=params), self.assertRaises(ActionError) as raised:
                    self.proposal(APPROVAL_POLICY_ACTION, params, ctx)
                self.assertTrue(raised.exception.reason)
            create.assert_not_called()
        with self.assertRaises(ActionError) as missing_final_merge:
            self.proposal(APPROVAL_POLICY_ACTION, {"gates": ["milestone_signoff"]}, ctx)
        self.assertEqual(missing_final_merge.exception.reason, "invalid_approval_policy")


class ProjectLimitsActionTests(_ConfigActionTestCase):
    def test_action_matches_rest_and_normalizes_null_and_omitted_limits(self) -> None:
        assistant = self.server(self.repo_a)
        manual = self.server(self.repo_b)
        self.serve(manual)
        definition = ACTIONS[LIMITS_ACTION]
        ctx = self.context(assistant)
        before_a, before_b = snapshot_side_effects(self.repo_a), snapshot_side_effects(self.repo_b)
        self.assertEqual(before_a.baton_toml, before_b.baton_toml)

        card = self.proposal(
            LIMITS_ACTION, {"max_invocations": None, "max_model_minutes": 12}, ctx,
        )
        self.assertEqual((definition.scope, definition.lock_mode), ("project", "all"))
        self.assertEqual(card.params, {"max_invocations": 0, "max_model_minutes": 12})
        self.assertEqual(card.rows, [
            {"label": "调用上限", "before": 25, "after": 0},
            {"label": "模型时长上限（分钟）", "before": 0.0, "after": 12.0},
            {"label": "报告费用上限（USD）", "before": 5.0, "after": 5.0},
        ])
        self.assertEqual(
            (card.scope, card.fingerprint, card.after_repo_read, card.relaxing),
            ("project", (25, 0.0, 5.0), True, True),
        )
        self.assertEqual(snapshot_side_effects(self.repo_a), before_a)
        self.assertEqual(snapshot_side_effects(self.repo_b), before_b)

        status, body = self.confirm(card, ctx)
        rest_status, rest_bytes = self.request(manual, "PUT", "/api/config/limits", {
            "max_invocations": 0, "max_model_minutes": 12.0, "max_reported_cost_usd": 5.0,
        })
        rest_body = json.loads(rest_bytes)
        self.assertEqual(rest_status, status)
        self.assertEqual(rest_body["limits"], body["limits"])

        after_a, after_b = snapshot_side_effects(self.repo_a), snapshot_side_effects(self.repo_b)
        self.assertEqual(after_a.baton_toml, after_b.baton_toml)
        self.assertNotEqual(after_a.baton_toml, before_a.baton_toml)
        limits = loads(after_a.baton_toml.decode("utf-8"))["limits"]
        self.assertEqual(limits, {
            "max_invocations": 0, "max_model_minutes": 12.0, "max_reported_cost_usd": 5.0,
        })
        self.assertEqual((after_a.events, after_a.run_states, after_a.baton_files),
                         (before_a.events, before_a.run_states, before_a.baton_files))
        self.assertEqual(after_a.git_status, after_b.git_status)

    def test_null_float_limits_are_sent_as_zero_and_omitted_fields_keep_current(self) -> None:
        server = self.server(self.repo_a)
        ctx = self.context(server)
        definition = ACTIONS[LIMITS_ACTION]
        self.assertEqual(
            definition.validate({"max_model_minutes": None, "max_reported_cost_usd": None}, ctx),
            {"max_model_minutes": 0, "max_reported_cost_usd": 0},
        )
        card = self.proposal(
            LIMITS_ACTION, {"max_model_minutes": None, "max_reported_cost_usd": None}, ctx,
        )
        self.assertEqual([row["after"] for row in card.rows], [25, 0.0, 0.0])
        self.assertTrue(card.relaxing)
        status, _ = self.confirm(card, ctx)
        self.assertEqual(status, 200)
        limits = loads((self.repo_a / "baton.toml").read_text(encoding="utf-8"))["limits"]
        self.assertEqual(limits, {
            "max_invocations": 25, "max_model_minutes": 0.0, "max_reported_cost_usd": 0.0,
        })

    def test_relaxation_matrix_treats_zero_as_infinity(self) -> None:
        server = self.server(self.repo_a)
        ctx = self.context(server)
        cases = (
            ({"max_invocations": 10}, False),
            ({"max_invocations": 30}, True),
            ({"max_invocations": 0}, True),
            ({"max_invocations": None}, True),
            ({"max_invocations": 25}, False),
            ({"max_model_minutes": 10}, False),
            ({"max_model_minutes": 0}, False),
            ({"max_reported_cost_usd": 6}, True),
            ({"max_reported_cost_usd": 4}, False),
            ({"max_reported_cost_usd": 0}, True),
            ({}, False),
        )
        for params, expected in cases:
            with self.subTest(params=params):
                card = self.proposal(LIMITS_ACTION, params, ctx)
                self.assertEqual(card.relaxing, expected)

    def test_rejections_create_no_card(self) -> None:
        server = self.server(self.repo_a)
        ctx = self.context(server)
        cases = (
            {"max_invocations": -1},
            {"max_invocations": True},
            {"max_invocations": 1.5},
            {"max_invocations": "10"},
            {"max_model_minutes": float("inf")},
            {"max_model_minutes": -0.1},
            {"max_reported_cost_usd": "5"},
            {"bogus": 1},
        )
        with patch.object(self.registry, "create") as create:
            for params in cases:
                with self.subTest(params=params), self.assertRaises(ActionError) as raised:
                    self.proposal(LIMITS_ACTION, params, ctx)
                self.assertTrue(raised.exception.reason)
            create.assert_not_called()


class RoleModelActionTests(_ConfigActionTestCase):
    def test_action_matches_rest_and_notes_the_normalized_spec(self) -> None:
        assistant = self.server(self.repo_a)
        manual = self.server(self.repo_b)
        self.serve(manual)
        definition = ACTIONS[ROLE_MODEL_ACTION]
        ctx = self.context(assistant)
        before_a, before_b = snapshot_side_effects(self.repo_a), snapshot_side_effects(self.repo_b)
        self.assertEqual(before_a.baton_toml, before_b.baton_toml)

        card = self.proposal(
            ROLE_MODEL_ACTION, {"role": "L0", "model": "gpt-6.2-astra@max"}, ctx,
        )
        self.assertEqual((definition.scope, definition.lock_mode), ("project", "all"))
        self.assertEqual(card.rows, [{
            "label": "角色模型", "before": "gpt-6.2-sol@high", "after": "gpt-6.2-astra@xhigh",
        }])
        self.assertEqual(card.notes, ["目标角色 L0", "模型规格已规范化为 gpt-6.2-astra@xhigh"])
        self.assertEqual(
            (card.scope, card.fingerprint, card.after_repo_read, card.relaxing),
            ("project", ("codex_sub", "gpt-6.2-sol@high"), True, False),
        )
        self.assertEqual(snapshot_side_effects(self.repo_a), before_a)
        self.assertEqual(snapshot_side_effects(self.repo_b), before_b)

        status, body = self.confirm(card, ctx)
        rest_status, rest_bytes = self.request(
            manual, "PUT", "/api/config/roles/L0", {"model": "gpt-6.2-astra@max"},
        )
        rest_body = json.loads(rest_bytes)
        self.assertEqual(rest_status, status)
        self.assertEqual(
            (rest_body["role_name"], rest_body["role"]), (body["role_name"], body["role"]),
        )

        after_a, after_b = snapshot_side_effects(self.repo_a), snapshot_side_effects(self.repo_b)
        self.assertEqual(after_a.baton_toml, after_b.baton_toml)
        self.assertNotEqual(after_a.baton_toml, before_a.baton_toml)
        config = loads(after_a.baton_toml.decode("utf-8"))
        self.assertEqual(config["roles"]["L0"]["model"], "gpt-6.2-astra@xhigh")
        self.assertEqual((after_a.events, after_a.run_states, after_a.baton_files),
                         (before_a.events, before_a.run_states, before_a.baton_files))
        self.assertEqual(after_a.git_status, after_b.git_status)

    def test_legal_fast_tier_is_kept_without_a_normalization_note(self) -> None:
        server = self.server(self.repo_a)
        ctx = self.context(server)
        card = self.proposal(ROLE_MODEL_ACTION, {
            "role": "L0", "model": "gpt-6.2-astra@high+fast", "provider": "codex_sub",
        }, ctx)
        self.assertEqual(card.rows[0]["after"], "gpt-6.2-astra@high+fast")
        self.assertEqual(card.notes, ["目标角色 L0"])
        status, _ = self.confirm(card, ctx)
        self.assertEqual(status, 200)
        role = loads((self.repo_a / "baton.toml").read_text(encoding="utf-8"))["roles"]["L0"]
        self.assertEqual((role["provider"], role["model"]), ("codex_sub", "gpt-6.2-astra@high+fast"))

    def test_provider_only_change_adds_a_provider_row(self) -> None:
        server = self.server(self.repo_a)
        ctx = self.context(server)
        card = self.proposal(ROLE_MODEL_ACTION, {
            "role": "L0", "model": "gpt-6.2-sol@high", "provider": "host_native",
        }, ctx)
        self.assertEqual(card.fingerprint, ("codex_sub", "gpt-6.2-sol@high"))
        self.assertEqual(card.rows, [
            {"label": "服务商", "before": "codex_sub", "after": "host_native"},
            {"label": "角色模型", "before": "gpt-6.2-sol@high", "after": "gpt-6.2-sol@high"},
        ])
        status, _ = self.confirm(card, ctx)
        self.assertEqual(status, 200)
        role = loads((self.repo_a / "baton.toml").read_text(encoding="utf-8"))["roles"]["L0"]
        self.assertEqual((role["provider"], role["model"]), ("host_native", "gpt-6.2-sol@high"))

    def test_fingerprint_tracks_the_provider_a_rest_edit_alone_changed(self) -> None:
        server = self.server(self.repo_a)
        self.serve(server)
        ctx = self.context(server)
        definition = ACTIONS[ROLE_MODEL_ACTION]
        card = self.proposal(
            ROLE_MODEL_ACTION, {"role": "L0", "model": "gpt-6.2-astra@max"}, ctx,
        )
        self.assertEqual(card.rows[0]["after"], "gpt-6.2-astra@xhigh")

        status, _ = self.request(
            server, "PUT", "/api/config/roles/L0",
            {"model": "gpt-6.2-sol@high", "provider": "host_native"},
        )
        self.assertEqual(status, 200)
        role = loads((self.repo_a / "baton.toml").read_text(encoding="utf-8"))["roles"]["L0"]
        self.assertEqual((role["provider"], role["model"]), ("host_native", "gpt-6.2-sol@high"))
        # The stored model string did not move; only the provider did, and that alone must stale the card.
        self.assertNotEqual(definition.fingerprint(card.params, ctx), card.fingerprint)

    def test_relaxation_is_always_false(self) -> None:
        server = self.server(self.repo_a)
        ctx = self.context(server)
        for model in ("gpt-6.2-sol@low", "gpt-6.2-astra@max", "gpt-6.2-sol@high"):
            with self.subTest(model=model):
                card = self.proposal(ROLE_MODEL_ACTION, {"role": "L0", "model": model}, ctx)
                self.assertFalse(card.relaxing)

    def test_rejections_create_no_card(self) -> None:
        server = self.server(self.repo_a)
        ctx = self.context(server)
        cases = (
            {},
            {"role": "L0"},
            {"role": "missing", "model": "gpt-6.2-sol@high"},
            {"role": "L0", "model": ""},
            {"role": "L0", "model": "   "},
            {"role": "L0", "model": 42},
            {"role": "L0", "model": "gpt-6.2-sol@high", "provider": "missing_provider"},
            {"role": "L0", "model": "gpt-6.2-sol@high", "provider": 3},
            {"role": "L0", "model": "gpt-6.2-sol@high", "extra": True},
        )
        with patch.object(self.registry, "create") as create:
            for params in cases:
                with self.subTest(params=params), self.assertRaises(ActionError) as raised:
                    self.proposal(ROLE_MODEL_ACTION, params, ctx)
                self.assertTrue(raised.exception.reason)
            create.assert_not_called()
        with self.assertRaises(ActionError) as unknown_role:
            self.proposal(ROLE_MODEL_ACTION, {"role": "missing", "model": "gpt-6.2-sol@high"}, ctx)
        self.assertEqual(unknown_role.exception.reason, "unknown_role")


class SaveMemoryActionTests(_ConfigActionTestCase):
    CONTENT = "Use English for commit messages"

    def test_temporary_session_proposal_is_rejected_without_a_card(self) -> None:
        server = self.server(self.repo_a)
        session = server.assistant_sessions.create(mode="temporary")
        ctx = ActionContext(
            server, session.session_id, "zh", server.workspace_generation, session.mode,
        )
        with patch.object(self.registry, "create") as create, self.assertRaises(ActionError) as raised:
            self.proposal(MEMORY_ACTION, {"content": self.CONTENT}, ctx)
        self.assertEqual(raised.exception.reason, "temporary_conversation")
        create.assert_not_called()

    def test_preview_shows_the_full_content_and_current_usage(self) -> None:
        (self.root / "assistant_config.json").write_text(
            json.dumps({"advanced": {"memory_inject_chars": 50}}), encoding="utf-8",
        )
        server = self.server(self.repo_a)
        store = MemoryStore(self.repo_a)
        store.add_item("abcd")
        store.add_item("efghij")
        ctx = self.context(server)
        content = "Remember the release checklist"
        before = (store.directory / "memory.json").read_bytes()

        card = self.proposal(MEMORY_ACTION, {"content": content, "tags": ["release"]}, ctx)

        self.assertEqual(card.params, {"content": content, "tags": ["release"]})
        self.assertEqual(card.rows, [
            {"label": "将保存的记忆", "before": "", "after": content},
            {"label": "记忆占用", "before": "10 / 50", "after": f"{10 + len(content)} / 50"},
        ])
        self.assertEqual(card.notes, [])
        self.assertIs(card.fingerprint, False)
        self.assertFalse(card.relaxing)
        self.assertEqual((store.directory / "memory.json").read_bytes(), before)

        english = self.proposal(
            MEMORY_ACTION, {"content": content}, self.context(server, "en"),
        )
        self.assertEqual([row["label"] for row in english.rows], ["Memory to save", "Memory usage"])

    def test_fingerprint_only_tracks_whether_the_store_is_full(self) -> None:
        server = self.server(self.repo_a)
        ctx = self.context(server)
        definition = ACTIONS[MEMORY_ACTION]
        card = self.proposal(MEMORY_ACTION, {"content": self.CONTENT}, ctx)
        self.assertIs(card.fingerprint, False)
        self.assertIs(definition.fingerprint(card.params, ctx), False)

        item = MemoryStore(self.repo_a).add_item("A different preference")
        self.assertIs(definition.fingerprint(card.params, ctx), False)
        self.assertEqual(definition.fingerprint(card.params, ctx), card.fingerprint)
        MemoryStore(self.repo_a).delete_items([item["id"]])
        self.assertEqual(definition.fingerprint(card.params, ctx), card.fingerprint)

        status, _ = self.confirm(card, ctx)
        self.assertEqual(status, 200)
        self.assertEqual(
            [entry["content"] for entry in MemoryStore(self.repo_a).list_items()],
            [self.CONTENT],
        )

    def test_fingerprint_treats_missing_and_damaged_storage_as_empty(self) -> None:
        server = self.server(self.repo_a)
        ctx = self.context(server)
        definition = ACTIONS[MEMORY_ACTION]
        self.assertFalse((self.repo_a / ".baton" / "assistant").exists())
        self.assertIs(definition.fingerprint({"content": self.CONTENT}, ctx), False)

        path = self.repo_a / ".baton" / "assistant" / "memory.json"
        path.parent.mkdir(parents=True)
        path.write_text("{not json", encoding="utf-8")
        self.assertIs(definition.fingerprint({"content": self.CONTENT}, ctx), False)

        card = self.proposal(MEMORY_ACTION, {"content": self.CONTENT}, ctx)
        status, _ = self.confirm(card, ctx)
        self.assertEqual(status, 200)
        self.assertEqual([entry["content"] for entry in MemoryStore(self.repo_a).list_items()], [self.CONTENT])

    def test_full_store_rejects_the_save_without_writing(self) -> None:
        server = self.server(self.repo_a)
        ctx = self.context(server)
        store = MemoryStore(self.repo_a)
        for number in range(MAX_ITEMS):
            store.add_item(f"Item {number}")

        card = self.proposal(MEMORY_ACTION, {"content": self.CONTENT}, ctx)
        self.assertIs(card.fingerprint, True)
        status, body = confirm_card(server, self.registry, server.assistant_sessions, card.card_id, local_desktop=True)
        self.assertEqual((status, body["code"]), (409, "CARD_FAILED"))
        self.assertIn("500-item store", body["reason"])
        stored = self.registry.get(card.card_id)
        assert stored is not None
        self.assertEqual(stored.status, "failed")
        self.assertEqual(len(store.list_items()), MAX_ITEMS)

    def test_execute_calls_the_shared_locked_helper_exactly_once(self) -> None:
        server = self.server(self.repo_a)
        ctx = self.context(server)
        content = self.CONTENT
        card = self.proposal(MEMORY_ACTION, {"content": content, "tags": ["git"]}, ctx)
        real_save = web_server._save_memory_locked
        calls = []

        def counting(server_arg, body):
            calls.append((server_arg, body))
            return real_save(server_arg, body)

        with patch.object(web_server, "_save_memory_locked", side_effect=counting) as save:
            status, _ = self.confirm(card, ctx)
        self.assertEqual(status, 200)
        save.assert_called_once()
        self.assertEqual(len(calls), 1)
        self.assertIs(calls[0][0], server)
        self.assertEqual(calls[0][1], {"content": content, "tags": ["git"]})
        self.assertEqual(
            [(item["content"], item["tags"]) for item in MemoryStore(self.repo_a).list_items()],
            [(content, ["git"])],
        )

    def test_suspected_secret_fails_the_card(self) -> None:
        server = self.server(self.repo_a)
        ctx = self.context(server)
        card = self.proposal(MEMORY_ACTION, {"content": "Remember sk-fixture-only-123456789"}, ctx)
        status, body = confirm_card(server, self.registry, server.assistant_sessions, card.card_id, local_desktop=True)
        self.assertEqual((status, body["code"]), (409, "CARD_FAILED"))
        self.assertIn("suspected secret", body["reason"])
        stored = self.registry.get(card.card_id)
        assert stored is not None
        self.assertEqual(stored.status, "failed")
        self.assertFalse(MemoryStore(self.repo_a).directory.exists())

    def test_invalid_content_and_tags_are_rejected_without_a_card(self) -> None:
        server = self.server(self.repo_a)
        ctx = self.context(server)
        cases = (
            {},
            {"content": ""},
            {"content": "字" * 2_001},
            {"content": 42},
            {"content": self.CONTENT, "tags": "git"},
            {"content": self.CONTENT, "tags": ["tag"] * 9},
            {"content": self.CONTENT, "tags": ["字" * 33]},
            {"content": self.CONTENT, "extra": True},
        )
        with patch.object(self.registry, "create") as create:
            for params in cases:
                with self.subTest(params=params), self.assertRaises(ActionError) as raised:
                    self.proposal(MEMORY_ACTION, params, ctx)
                self.assertTrue(raised.exception.reason)
            create.assert_not_called()
