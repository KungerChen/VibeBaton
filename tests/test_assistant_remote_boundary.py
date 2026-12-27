"""Remote sessions must not reach desktop-only operations through the Studio assistant.

Phase 29 limits credentials, CLI install and login, and workspace selection to the local desktop.
The assistant offered a second way in: its own configuration writes the stored key, and a confirmed
card runs the same workspace helpers without passing the route guard.
"""

from __future__ import annotations

import json
import unittest
from unittest.mock import patch

from tests import test_assistant_cards_api as cards_api
from tests import test_web_auth as remote_auth_tests
from tests.test_guided_api import GuidedApiTestCase
from vibebaton import web_auth, web_server
from vibebaton.assistant_actions import ACTIONS

# A request relayed by a proxy on this machine is not the local desktop, whoever sent it.
RELAYED = {"X-Forwarded-For": "203.0.113.9"}
DESKTOP_ONLY = (403, {"error": "This action is restricted to the local desktop Studio.", "code": "LOCAL_DESKTOP_ONLY"})
CONFIG = {"source": "custom", "base_url": "http://127.0.0.1:9/v1", "model": "probe-model", "api_key": "remote-key"}


class RelayedAssistantRequestTests(unittest.TestCase):
    """Loopback server with remote auth off; a forwarded header marks the request as not local."""

    # Borrowed as plain functions: importing the class itself would rerun its own tests here.
    setUp = cards_api.AssistantCardApiTests.setUp
    request = cards_api.AssistantCardApiTests.request
    propose = cards_api.AssistantCardApiTests.propose

    def confirm(self, card_id: str, headers: dict[str, str] | None = None) -> tuple[int, dict[str, object]]:
        return self.request("POST", f"/api/assistant/cards/{card_id}/confirm", headers=headers)

    def test_config_and_probe_are_refused_and_nothing_is_written(self) -> None:
        config_path = self.server.assistant_config_path
        credentials_path = self.server.credentials_path
        before = [path.read_bytes() if path.exists() else None for path in (config_path, credentials_path)]

        self.assertEqual(self.request("PUT", "/api/assistant/config", CONFIG, headers=RELAYED), DESKTOP_ONLY)
        with patch.object(web_server.web_assistant, "post_probe") as probe:
            self.assertEqual(self.request("POST", "/api/assistant/probe", {}, headers=RELAYED), DESKTOP_ONLY)
        probe.assert_not_called()

        after = [path.read_bytes() if path.exists() else None for path in (config_path, credentials_path)]
        self.assertEqual(after, before)

    def test_the_local_desktop_still_reads_and_writes_the_configuration(self) -> None:
        status, _ = self.request("GET", "/api/assistant/config", headers=RELAYED)
        self.assertEqual(status, 200)  # reading stays open to a remote session
        with patch.object(web_server.web_assistant, "put_config", return_value=(200, {"ok": True})) as put:
            self.assertEqual(self.request("PUT", "/api/assistant/config", CONFIG), (200, {"ok": True}))
        put.assert_called_once()
        with patch.object(web_server.web_assistant, "post_probe", return_value=(200, {"ok": True})) as probe:
            self.assertEqual(self.request("POST", "/api/assistant/probe", {}), (200, {"ok": True}))
        probe.assert_called_once()

    def test_every_relay_header_marks_the_request_as_remote(self) -> None:
        for header, value in (
            ("X-Forwarded-For", "203.0.113.9"), ("X-Forwarded-Host", "studio.example.com"),
            ("Forwarded", "for=203.0.113.9"), ("X-Real-IP", "203.0.113.9"),
        ):
            with self.subTest(header=header):
                self.assertEqual(
                    self.request("PUT", "/api/assistant/config", CONFIG, headers={header: value}), DESKTOP_ONLY,
                )

    def test_a_refusal_always_arrives_as_a_response(self) -> None:
        # Answering before the body is taken in used to reset some of these connections on Windows.
        for _ in range(200):
            self.assertEqual(self.request("PUT", "/api/assistant/config", CONFIG, headers=RELAYED), DESKTOP_ONLY)

    def test_switch_workspace_card_runs_only_from_the_local_desktop(self) -> None:
        card = self.propose("switch_workspace", {"path": str(self.repo_b)})

        self.assertEqual(self.confirm(card.card_id, RELAYED), DESKTOP_ONLY)
        self.assertEqual(self.server.repo_path, self.repo_a)
        stored = self.server.card_registry.get(card.card_id)
        assert stored is not None
        self.assertEqual(stored.status, "pending")  # the desktop can still confirm it

        status, body = self.confirm(card.card_id)
        self.assertEqual((status, body["status"]), (200, "executed"))
        self.assertEqual(self.server.repo_path, self.repo_b)

        # A replay must not tell a remote caller where the desktop is now.
        self.assertEqual(self.confirm(card.card_id, RELAYED), DESKTOP_ONLY)

    def test_init_git_card_is_refused_before_any_git_work(self) -> None:
        card = self.propose("init_git", {})
        with patch.object(web_server, "_post_workspace_init_git_locked") as init_git:
            self.assertEqual(self.confirm(card.card_id, RELAYED), DESKTOP_ONLY)
        init_git.assert_not_called()
        stored = self.server.card_registry.get(card.card_id)
        assert stored is not None
        self.assertEqual(stored.status, "pending")

    def test_a_remote_session_cannot_cancel_or_replace_a_desktop_only_card(self) -> None:
        card = self.propose("switch_workspace", {"path": str(self.repo_b)})
        for operation in ("dismiss", "refresh"):
            with self.subTest(operation=operation):
                path = f"/api/assistant/cards/{card.card_id}/{operation}"
                self.assertEqual(self.request("POST", path, headers=RELAYED), DESKTOP_ONLY)
                stored = self.server.card_registry.get(card.card_id)
                assert stored is not None
                self.assertEqual(stored.status, "pending")
        status, body = self.confirm(card.card_id)  # still the desktop's to decide
        self.assertEqual((status, body["status"]), (200, "executed"))

    def test_other_cards_still_run_for_a_remote_session(self) -> None:
        card = self.propose("set_budget_profile", {"profile": "eco"})
        status, body = self.confirm(card.card_id, RELAYED)
        self.assertEqual((status, body["status"]), (200, "executed"))
        other = self.propose("set_budget_profile", {"profile": "balanced"})
        status, body = self.request("POST", f"/api/assistant/cards/{other.card_id}/dismiss", headers=RELAYED)
        self.assertEqual((status, body["status"]), (200, "dismissed"))


class DesktopOnlyActionParityTests(unittest.TestCase):
    def test_actions_backed_by_desktop_only_routes_are_marked(self) -> None:
        # Each of these executes the helper behind a route in _LOCAL_DESKTOP_ONLY_HANDLERS.
        routes = {
            "switch_workspace": "_post_workspace_select",
            "init_git": "_post_workspace_init_git",
            "execute_recovery": "_post_run_recovery",
        }
        self.assertLessEqual(set(routes.values()), web_server._LOCAL_DESKTOP_ONLY_HANDLERS)
        # resolve_decision is also restricted to local desktop at the assistant-card boundary.
        self.assertEqual(
            {name for name, action in ACTIONS.items() if action.local_desktop_only},
            set(routes) | {"resolve_decision"},
        )

    def test_an_action_that_reaches_a_desktop_only_helper_must_be_marked(self) -> None:
        # What the desktop-only routes call. A new action that names one of these needs the flag.
        helpers = {
            "_switch_workspace_locked", "_post_workspace_init_git_locked", "_resolve_decision_locked",
            "_execute_recovery_locked", "install_cli_driver", "launch_cli_login", "save_credentials",
        }
        for name, action in ACTIONS.items():
            execute = getattr(action.execute, "__wrapped__", action.execute)
            reached = helpers & set(execute.__code__.co_names)
            with self.subTest(action=name):
                self.assertEqual(bool(reached), action.local_desktop_only, sorted(reached))
        self.assertTrue(all(
            hasattr(web_server, helper) or helper in ("install_cli_driver", "launch_cli_login", "save_credentials")
            for helper in helpers
        ))

    def test_assistant_writes_of_host_secrets_are_desktop_only_routes(self) -> None:
        self.assertLessEqual(
            {"_put_assistant_config", "_post_assistant_probe"}, web_server._LOCAL_DESKTOP_ONLY_HANDLERS,
        )
        # Chat, cards and reads stay reachable: the card itself decides per action.
        self.assertTrue(web_server._LOCAL_DESKTOP_ONLY_HANDLERS.isdisjoint({
            "_get_assistant_config", "_post_assistant_chat", "_post_assistant_card_confirm",
            "_post_assistant_card_refresh", "_post_assistant_card_dismiss",
        }))


class PairedRemoteAssistantTests(GuidedApiTestCase):
    """The same boundary for a device that paired and holds a valid session cookie."""

    _raw_http = remote_auth_tests.WebServerRemoteAuthTests._raw_http

    def test_a_paired_session_cannot_rewrite_the_assistant_key_or_probe(self) -> None:
        status, headers, body = self._raw_http(
            "PUT", "/api/remote-auth/config",
            body={"enabled": True, "allow_plaintext_lan": False, "allow_remote_finalize": False},
        )
        self.assertEqual(status, 200, body)
        cookie = headers["set-cookie"]
        self.assertIn(f"{web_auth.COOKIE_NAME}=", cookie)
        desktop = {"Cookie": cookie.split(";", 1)[0]}
        tunnel = {"X-Forwarded-For": "203.0.113.10", "X-Forwarded-Proto": "https", "Host": "studio.example.com",
                  "Origin": "https://studio.example.com"}
        status, _, pair = self._raw_http(
            "POST",
            "/api/remote-auth/pair",
            body={"base_url": "https://studio.example.com"},
            headers=desktop,
        )
        self.assertEqual(status, 200, pair)
        status, headers, body = self._raw_http(
            "POST", "/api/remote-auth/login", body={"code": pair["pairing_code"], "device_label": "phone"},
            headers=tunnel,
        )
        self.assertEqual(status, 200, body)
        paired = {**tunnel, "Cookie": headers["set-cookie"].split(";", 1)[0]}

        status, _, body = self._raw_http("GET", "/api/assistant/config", headers=paired)
        self.assertEqual(status, 200, body)
        for method, path in (("PUT", "/api/assistant/config"), ("POST", "/api/assistant/probe")):
            with self.subTest(path=path):
                status, _, body = self._raw_http(method, path, body=CONFIG, headers=paired)
                self.assertEqual((status, json.dumps(body, sort_keys=True)), (403, json.dumps(DESKTOP_ONLY[1], sort_keys=True)))

    def test_assistant_chat_sse_stops_streaming_when_remote_session_is_revoked_mid_stream(self) -> None:
        status, headers, body = self._raw_http(
            "PUT", "/api/remote-auth/config",
            body={"enabled": True, "allow_plaintext_lan": False, "allow_remote_finalize": False},
        )
        self.assertEqual(status, 200, body)
        desktop = {"Cookie": headers["set-cookie"].split(";", 1)[0]}
        tunnel = {
            "X-Forwarded-For": "203.0.113.10", "X-Forwarded-Proto": "https",
            "Host": "studio.example.com", "Origin": "https://studio.example.com",
        }
        status, _, pair = self._raw_http(
            "POST", "/api/remote-auth/pair", body={"base_url": "https://studio.example.com"}, headers=desktop,
        )
        self.assertEqual(status, 200, pair)
        status, headers, body = self._raw_http(
            "POST", "/api/remote-auth/login", body={"code": pair["pairing_code"], "device_label": "phone"},
            headers=tunnel,
        )
        self.assertEqual(status, 200, body)
        paired = {**tunnel, "Cookie": headers["set-cookie"].split(";", 1)[0]}

        stopped_sessions: list[object] = []

        def fake_answer(session, _message, _view, _config, _transport, _store, _repo_root, _ledger, emit, **_kwargs):
            emit("token", {"text": "before-revoke"})
            self.server.remote_auth.revoke_sessions()
            emit("token", {"text": "after-revoke"})
            emit("done", {"stopped": True})

        with (
            patch.object(web_server.web_assistant, "answer", side_effect=fake_answer),
            patch.object(web_server.web_assistant, "stop", side_effect=lambda s: stopped_sessions.append(s) or True),
        ):
            status, hdrs, raw = self._raw_http(
                "POST", "/api/assistant/chat", body={"message": "hello", "view": {}}, headers=paired,
            )

        self.assertEqual(status, 200)
        self.assertIn("text/event-stream", hdrs.get("content-type", ""))
        self.assertIsInstance(raw, str)
        self.assertIn("before-revoke", raw)
        self.assertNotIn("after-revoke", raw)
        self.assertNotIn("event: done", raw)
        self.assertEqual(len(stopped_sessions), 1)


if __name__ == "__main__":
    unittest.main()
