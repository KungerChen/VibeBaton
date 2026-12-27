"""Action contract and golden example for set_budget_profile."""

from __future__ import annotations

import http.client
import json
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from tests.assistant_fixtures import make_workspace_pair, snapshot_side_effects
from vibebaton.approval_policy import validate_idempotency_key
from vibebaton.assistant_actions import (
    ACTIONS, ActionContext, ActionError, Card, CardRegistry, CardStatus, Preview, card_to_event, confirm_card,
    dismiss_card, propose, refresh_card,
)
from vibebaton.assistant_boundaries import (
    BOUNDARY_CREDENTIALS, BOUNDARY_ENGINE_STATE, BOUNDARY_FINAL_MERGE, BOUNDARY_OUTSIDE_WORKSPACE,
    BOUNDARY_RUN_IN_PROGRESS, boundary_text,
)
from vibebaton.assistant_tools_actions import TOOLS
from vibebaton.config import ALLOWED_BUDGET_PROFILES
from vibebaton.web_server import _CanvasHTTPServer, create_server


BUDGET_ACTION = "set_budget_profile"


class ActionToolSchemaTests(unittest.TestCase):
    def test_open_view_offers_route_and_registry_location_arguments(self) -> None:
        tool = TOOLS["open_view"]
        self.assertEqual(tool.parameters, {
            "type": "object",
            "properties": {
                "route": {"type": "string"},
                "location": {"type": "string"},
                "params": {"type": "object", "additionalProperties": {"type": "string"}},
                "navigate_now": {"type": "boolean"},
            },
            "additionalProperties": False,
        })
        self.assertIn("either a route or a location ID with its params", tool.description)
        self.assertIn("navigate_now", tool.description)


class CardRegistryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.registry = CardRegistry()

    def create(self, session_id: str = "session") -> Card:
        home = Path.home().resolve()
        return self.registry.create(
            session_id=session_id, action=BUDGET_ACTION, params={"profile": "eco"},
            scope="project", preview=Preview([{"label": "Budget profile", "before": "balanced", "after": "eco"}],
                                             [], "balanced", False),
            workspace_path=home / "project", workspace_generation=3, after_repo_read=True,
        )

    def test_card_snapshot_and_public_event(self) -> None:
        card = self.create()
        self.assertRegex(card.card_id, r"^[0-9a-f]{32}$")
        self.assertEqual(validate_idempotency_key(card.card_id), card.card_id)
        self.assertNotEqual(self.create().card_id, card.card_id)
        self.assertEqual(card.workspace_path, str(Path("~") / "project"))
        self.assertEqual(card.status, "pending")
        event = card_to_event(card)
        self.assertEqual(event, {
            "card_id": card.card_id, "action": BUDGET_ACTION, "scope": "project",
            "rows": [{"label": "Budget profile", "before": "balanced", "after": "eco"}], "notes": [],
            "workspace_path": str(Path("~") / "project"), "workspace_generation": 3,
            "after_repo_read": True, "relaxing": False, "status": "pending", "receipt": None,
            "reason": None, "created_at": card.created_at, "replayed": False,
        })
        card.params["profile"] = "max_quality"
        card.rows[0]["after"] = "max_quality"
        stored = self.registry.get(card.card_id)
        assert stored is not None
        self.assertEqual(stored.params, {"profile": "eco"})
        self.assertEqual(stored.rows[0]["after"], "eco")

    def test_transitions_and_terminal_failure_replay(self) -> None:
        def mark(card: Card, status: CardStatus, *, reason: str | None = None) -> Card:
            lock = self.registry.lock_for(card.card_id)
            assert lock is not None
            with lock:
                updated = self.registry.mark(card.card_id, status, reason=reason)
            assert updated is not None
            self.assertEqual((updated.card_id, updated.status), (card.card_id, status))
            return updated

        stale = mark(self.create(), "stale", reason="state_changed")
        self.assertEqual(stale.reason, "state_changed")
        self.assertIsNone(self.registry.replay(stale.card_id))
        with self.assertRaisesRegex(ActionError, "invalid_card_transition"):
            mark(stale, "executing")

        card = self.create()
        dismissed = self.registry.dismiss(card.card_id)
        assert dismissed is not None
        self.assertEqual(dismissed.status, "dismissed")
        self.assertEqual(self.registry.dismiss(card.card_id), dismissed)
        self.assertIsNone(self.registry.replay(card.card_id))
        with self.assertRaisesRegex(ActionError, "invalid_card_transition"):
            mark(dismissed, "executing")

        card = self.create()
        with self.assertRaisesRegex(ActionError, "invalid_card_transition"):
            mark(card, "failed")
        executing = mark(card, "executing")
        self.assertIsNone(self.registry.replay(card.card_id))
        failed = mark(executing, "failed", reason="save_failed")
        with self.assertRaisesRegex(ActionError, "invalid_card_transition"):
            mark(failed, "executing")
        replay = self.registry.replay(failed.card_id)
        assert replay is not None
        self.assertEqual((replay.status, replay.reason, replay.replayed), ("failed", "save_failed", True))
        self.assertEqual(self.registry.get(card.card_id), failed)

    def test_one_execution_and_replay_under_a_per_card_lock(self) -> None:
        card = self.create()
        lock = self.registry.lock_for(card.card_id)
        assert lock is not None
        self.assertIs(self.registry.lock_for(card.card_id), lock)
        self.assertIsNot(self.registry.lock_for(self.create().card_id), lock)
        receipt = {"budget_profile": "eco"}
        executed = []

        def confirm() -> Card:
            with lock:
                replay = self.registry.replay(card.card_id)
                if replay is not None:
                    return replay
                self.registry.mark(card.card_id, "executing")
                executed.append(card.card_id)
                terminal = self.registry.mark(card.card_id, "executed", receipt=receipt)
                assert terminal is not None
                return terminal

        start = threading.Barrier(5)

        def parallel_confirm() -> Card:
            start.wait(timeout=5)
            return confirm()

        with ThreadPoolExecutor(max_workers=5) as pool:
            confirmations = [pool.submit(parallel_confirm) for _ in range(5)]
            results = [future.result(timeout=5) for future in confirmations]
        results.extend(confirm() for _ in range(3))
        self.assertEqual(executed, [card.card_id])
        self.assertEqual(sum(result.replayed for result in results), 7)
        for result in results:
            self.assertEqual((result.card_id, result.status, result.receipt), (card.card_id, "executed", receipt))
        receipt["budget_profile"] = "balanced"
        replay = self.registry.replay(card.card_id)
        assert replay is not None
        self.assertEqual(replay.receipt, {"budget_profile": "eco"})
        with lock, self.assertRaisesRegex(ActionError, "invalid_card_transition"):
            self.registry.mark(card.card_id, "executing")

    def test_session_removal_reaps_that_sessions_cards_and_locks(self) -> None:
        mine, another_mine, theirs = self.create("old"), self.create("old"), self.create("current")
        self.assertEqual(self.registry.reap_session("old"), 2)
        for card in (mine, another_mine):
            self.assertIsNone(self.registry.get(card.card_id))
            self.assertIsNone(self.registry.lock_for(card.card_id))
            self.assertIsNone(self.registry.dismiss(card.card_id))
        self.assertEqual(self.registry.get(theirs.card_id), theirs)


class BoundaryTextTests(unittest.TestCase):
    def test_chinese_and_english_copy_have_the_same_fields_and_routes(self) -> None:
        for code in (BOUNDARY_ENGINE_STATE, BOUNDARY_CREDENTIALS, BOUNDARY_FINAL_MERGE,
                     BOUNDARY_OUTSIDE_WORKSPACE, BOUNDARY_RUN_IN_PROGRESS):
            with self.subTest(code=code):
                chinese, english = boundary_text(code, "zh"), boundary_text(code, "en")
                self.assertEqual(set(chinese), set(english))
                self.assertEqual(set(english), {"title", "reason", "alternative", "entry_route"})
                self.assertEqual(chinese["entry_route"], english["entry_route"])
                self.assertTrue(all(value.isascii() for value in english.values()))
                for key in ("title", "reason", "alternative"):
                    self.assertFalse(chinese[key].isascii())
                    self.assertTrue(english[key][0].isupper())
                english["title"] = "Edited"
                self.assertNotEqual(boundary_text(code, "en")["title"], english["title"])


class BudgetActionTests(unittest.TestCase):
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

    def test_golden_budget_action_matches_rest_from_proposal_to_receipt(self) -> None:
        assistant = self.server(self.repo_a)
        manual = self.server(self.repo_b)
        self.serve(manual)
        definition = ACTIONS[BUDGET_ACTION]
        ctx = ActionContext(assistant, "session", "zh", assistant.workspace_generation)
        before_a, before_b = snapshot_side_effects(self.repo_a), snapshot_side_effects(self.repo_b)
        self.assertEqual(before_a.baton_toml, before_b.baton_toml)

        card = propose(BUDGET_ACTION, {"profile": "eco"}, ctx, self.registry, after_repo_read=True)
        self.assertEqual((definition.scope, definition.lock_mode), ("project", "all"))
        self.assertEqual(card.rows, [{"label": "预算档位", "before": "balanced", "after": "eco"}])
        self.assertEqual((card.scope, card.fingerprint, card.after_repo_read, card.relaxing),
                         ("project", "balanced", True, False))
        self.assertEqual(snapshot_side_effects(self.repo_a), before_a)
        self.assertEqual(snapshot_side_effects(self.repo_b), before_b)

        lock = self.registry.lock_for(card.card_id)
        assert lock is not None
        with lock, assistant._launch_lock, assistant.config_lock:
            self.assertEqual(card.workspace_generation, assistant.workspace_generation)
            self.assertEqual(definition.fingerprint(card.params, ctx), card.fingerprint)
            self.registry.mark(card.card_id, "executing")
            status, body = definition.execute(card.params, ctx, card)
            self.assertEqual(status, 200, body)
            self.registry.mark(card.card_id, "executed", receipt=body)
        rest_status, rest_bytes = self.request(manual, "PUT", "/api/config/budget", {"budget_profile": "eco"})
        self.assertEqual((rest_status, rest_bytes), (status, json.dumps(body).encode("utf-8")))

        after_a, after_b = snapshot_side_effects(self.repo_a), snapshot_side_effects(self.repo_b)
        self.assertEqual(after_a.baton_toml, after_b.baton_toml)
        self.assertEqual(after_a.baton_toml, before_a.baton_toml.replace(b'"balanced"', b'"eco"', 1))
        self.assertEqual((after_a.events, after_a.run_states, after_a.baton_files),
                         (before_a.events, before_a.run_states, before_a.baton_files))
        self.assertEqual(after_a.git_status, after_b.git_status)
        replay = self.registry.replay(card.card_id)
        assert replay is not None
        self.assertEqual((replay.receipt, replay.replayed), (body, True))

    def test_budget_validation_and_fingerprint_read_current_toml(self) -> None:
        server = self.server(self.repo_a)
        ctx = ActionContext(server, "session", "en", server.workspace_generation)
        definition = ACTIONS[BUDGET_ACTION]
        for profile in ALLOWED_BUDGET_PROFILES:
            self.assertEqual(definition.validate({"profile": profile}, ctx), {"profile": profile})
        for params in ({}, {"profile": []}, {"profile": "fast"}, {"profile": "eco", "label": "Custom"}):
            with self.subTest(params=params), self.assertRaisesRegex(ActionError, "invalid_profile"):
                propose(BUDGET_ACTION, params, ctx, self.registry, after_repo_read=False)
        config = self.repo_a / "baton.toml"
        config.write_bytes(config.read_bytes().replace(b'"balanced"', b'"max_quality"', 1))
        card = propose(BUDGET_ACTION, {"profile": "eco"}, ctx, self.registry, after_repo_read=False)
        self.assertEqual(card.rows, [{"label": "Budget profile", "before": "max_quality", "after": "eco"}])
        self.assertEqual(card.fingerprint, "max_quality")

    def test_workspace_generations_and_late_proposal_refusal(self) -> None:
        server = self.server(self.repo_a)
        self.serve(server)
        ctx = ActionContext(server, "session", "en", server.workspace_generation)

        def workspace_request(method: str, endpoint: str, body: dict[str, object] | None = None) -> dict:
            status, raw = self.request(server, method, f"/api/workspace/{endpoint}", body)
            self.assertEqual(status, 200, raw)
            return json.loads(raw)

        first = workspace_request("GET", "info")
        self.assertEqual((first["path"], first["generation"]), (str(self.repo_a), 1))
        selected = workspace_request("POST", "select", {"path": str(self.repo_b)})
        self.assertEqual((selected["path"], selected["generation"]), (str(self.repo_b), 2))
        self.assertEqual(workspace_request("GET", "info"), selected)

        with patch.object(self.registry, "create") as create:
            with self.assertRaises(ActionError) as refused:
                propose(BUDGET_ACTION, {"profile": "eco"}, ctx, self.registry, after_repo_read=False)
            self.assertEqual(refused.exception.reason, "workspace_changed")
            create.assert_not_called()

        server.folder_picker = lambda initial: str(self.repo_a) if initial == self.repo_b else None
        browsed = workspace_request("POST", "browse")
        self.assertFalse(browsed["cancelled"])
        self.assertEqual((browsed["path"], browsed["workspace"]["generation"]), (str(self.repo_a), 3))
        self.assertEqual(workspace_request("GET", "info"), browsed["workspace"])
        with self.assertRaisesRegex(ActionError, "workspace_changed"):
            propose(BUDGET_ACTION, {"profile": "eco"}, ctx, self.registry, after_repo_read=False)

        cancelled = workspace_request("POST", "browse")
        self.assertTrue(cancelled["cancelled"])
        self.assertEqual(cancelled["workspace"], browsed["workspace"])
        status, _ = self.request(server, "POST", "/api/workspace/select", {"path": "relative"})
        self.assertEqual(status, 400)
        self.assertEqual(workspace_request("GET", "info"), browsed["workspace"])

    def test_refresh_card_rejects_terminal_cards_same_workspace_and_after_switch(self) -> None:
        server = self.server(self.repo_a)
        self.serve(server)
        registry, sessions = server.card_registry, server.assistant_sessions
        session = sessions.create(mode="project")
        logged: list[Card] = []

        def record_log(_srv: object, _ws: object, _src: object, card: Card) -> None:
            logged.append(card)

        with patch("vibebaton.assistant_actions._append_card_log", side_effect=record_log):
            def make_terminal(target: CardStatus) -> Card:
                ctx = ActionContext(server, session.session_id, "en", server.workspace_generation, "project")
                card = propose(BUDGET_ACTION, {"profile": "eco"}, ctx, registry, after_repo_read=True)
                if target == "executed":
                    st, _ = confirm_card(server, registry, sessions, card.card_id, local_desktop=True)
                    self.assertEqual(st, 200)
                elif target == "failed":
                    lock = registry.lock_for(card.card_id)
                    assert lock is not None
                    with lock:
                        registry.mark(card.card_id, "executing")
                        registry.mark(card.card_id, "failed", reason="save_failed")
                elif target == "dismissed":
                    st, _ = dismiss_card(registry, sessions, card.card_id, local_desktop=True)
                    self.assertEqual(st, 200)
                return card

            terminal_cards = {
                status: make_terminal(status)
                for status in ("executed", "failed", "dismissed")
            }
            initial_card_ids = set(registry._cards)

            # Same workspace: refresh must return 409 CARD_NOT_REFRESHABLE and mint nothing.
            logged.clear()
            for expected_status, card in terminal_cards.items():
                with self.subTest(phase="same_workspace", status=expected_status):
                    status_code, body = refresh_card(
                        server, registry, sessions, card.card_id, local_desktop=True,
                    )
                    self.assertEqual(status_code, 409)
                    self.assertEqual(body["code"], "CARD_NOT_REFRESHABLE")
                    self.assertEqual(body["status"], expected_status)
                    self.assertIsInstance(body["error"], str)
                    self.assertTrue(body["error"])
                    stored = registry.get(card.card_id)
                    assert stored is not None
                    self.assertEqual(stored.status, expected_status)
            self.assertEqual(set(registry._cards), initial_card_ids)
            self.assertEqual(logged, [])

            # After workspace switch: refresh must still return 409 and write no spurious "stale" log.
            switch_status, _ = self.request(server, "POST", "/api/workspace/select", {"path": str(self.repo_b)})
            self.assertEqual(switch_status, 200)
            for expected_status, card in terminal_cards.items():
                with self.subTest(phase="workspace_switched", status=expected_status):
                    status_code, raw = self.request(
                        server, "POST", f"/api/assistant/cards/{card.card_id}/refresh",
                    )
                    body = json.loads(raw)
                    self.assertEqual(status_code, 409)
                    self.assertEqual(body["code"], "CARD_NOT_REFRESHABLE")
                    self.assertEqual(body["status"], expected_status)
                    self.assertIsInstance(body["error"], str)
                    self.assertTrue(body["error"])
                    stored = registry.get(card.card_id)
                    assert stored is not None
                    self.assertEqual(stored.status, expected_status)
            self.assertEqual(set(registry._cards), initial_card_ids)
            self.assertEqual(logged, [])

    def test_dismiss_card_notes_outcome_only_on_pending_to_dismissed_transition(self) -> None:
        server = self.server(self.repo_a)
        registry, sessions = server.card_registry, server.assistant_sessions
        session = sessions.create(mode="project")
        ctx = ActionContext(server, session.session_id, "en", server.workspace_generation, "project")

        first = propose(BUDGET_ACTION, {"profile": "eco"}, ctx, registry, after_repo_read=True)
        with patch.object(sessions, "note_card_outcome", wraps=sessions.note_card_outcome) as note:
            self.assertEqual(dismiss_card(registry, sessions, first.card_id, local_desktop=True), (200, {"status": "dismissed"}))
            self.assertEqual(note.call_count, 1)
            history_after_first = list(session._prompt_history)
            self.assertEqual(len(history_after_first), 1)

            # Replaying dismiss_card must not record a duplicate outcome.
            self.assertEqual(dismiss_card(registry, sessions, first.card_id, local_desktop=True), (200, {"status": "dismissed"}))
            self.assertEqual(note.call_count, 1)
            self.assertEqual(session._prompt_history, history_after_first)

            # Dismissing an already-executed card (e.g. race with confirm_card) must not note a second outcome.
            second = propose(BUDGET_ACTION, {"profile": "eco"}, ctx, registry, after_repo_read=True)
            status, _ = confirm_card(server, registry, sessions, second.card_id, local_desktop=True)
            self.assertEqual(status, 200)
            self.assertEqual(note.call_count, 2)
            history_after_confirm = list(session._prompt_history)

            self.assertEqual(dismiss_card(registry, sessions, second.card_id, local_desktop=True), (200, {"status": "executed"}))
            self.assertEqual(note.call_count, 2)
            self.assertEqual(session._prompt_history, history_after_confirm)
