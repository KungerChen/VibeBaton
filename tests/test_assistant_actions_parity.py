"""Byte-for-byte parity between configuration cards and manual REST edits.

The three project configuration actions execute through the same locked helpers
as their REST routes. Confirm each card over loopback HTTP against one fixture
copy, apply the equivalent manual REST change to an identical second copy, and
compare ``baton.toml`` byte for byte so comments and key order must survive.
"""

from __future__ import annotations

import http.client
import json
import tempfile
import threading
import unittest
from contextlib import closing
from pathlib import Path

from tests.assistant_fixtures import make_workspace_pair
from vibebaton.assistant_actions import ActionContext, propose
from vibebaton.assistant_actions_config import (
    APPROVAL_POLICY_ACTION, LIMITS_ACTION, ROLE_MODEL_ACTION,
)
from vibebaton.web_server import _CanvasHTTPServer, create_server


class _ActionRestParityTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.repo_a, self.repo_b = make_workspace_pair(self.root)
        self.assistant = self.server(self.repo_a)
        self.manual = self.server(self.repo_b)
        self.serve(self.assistant)
        self.serve(self.manual)
        self.session = self.assistant.assistant_sessions.create()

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
    ) -> tuple[int, dict[str, object]]:
        with closing(http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=10)) as client:
            if body is None:
                client.request(method, path)
            else:
                client.request(method, path, json.dumps(body), {"Content-Type": "application/json"})
            with client.getresponse() as response:
                return response.status, json.load(response)

    def assert_card_matches_rest(
        self, action: str, params: dict[str, object],
        method: str, path: str, body: dict[str, object],
    ) -> None:
        before = (self.repo_a / "baton.toml").read_bytes()
        self.assertEqual(before, (self.repo_b / "baton.toml").read_bytes())
        ctx = ActionContext(
            self.assistant, self.session.session_id, "zh", self.assistant.workspace_generation,
        )
        card = propose(action, params, ctx, self.assistant.card_registry, after_repo_read=True)
        status, result = self.request(
            self.assistant, "POST", f"/api/assistant/cards/{card.card_id}/confirm",
        )
        self.assertEqual(status, 200, result)
        self.assertEqual((result["status"], result.get("code")), ("executed", None))

        status, result = self.request(self.manual, method, path, body)
        self.assertEqual(status, 200, result)

        after_a = (self.repo_a / "baton.toml").read_bytes()
        after_b = (self.repo_b / "baton.toml").read_bytes()
        self.assertNotEqual(after_a, before)
        self.assertEqual(after_a, after_b)


class ApprovalPolicyCardParityTests(_ActionRestParityTestCase):
    def test_explicit_gates_match_the_rest_edit(self) -> None:
        self.assert_card_matches_rest(
            APPROVAL_POLICY_ACTION, {"gates": ["final_merge"]},
            "POST", "/api/config/roles",
            {"policies": {"approval_policy": ["final_merge"]}},
        )

    def test_preset_expansion_matches_the_rest_edit(self) -> None:
        self.assert_card_matches_rest(
            APPROVAL_POLICY_ACTION, {"preset": "smart_guard"},
            "POST", "/api/config/roles",
            {"policies": {"approval_policy": ["milestone_amendment", "final_merge"]}},
        )


class ProjectLimitsCardParityTests(_ActionRestParityTestCase):
    def test_cleared_invocations_and_float_minutes_match_the_rest_edit(self) -> None:
        self.assert_card_matches_rest(
            LIMITS_ACTION, {"max_invocations": None, "max_model_minutes": 12},
            "PUT", "/api/config/limits",
            {"max_invocations": 0, "max_model_minutes": 12.0, "max_reported_cost_usd": 5.0},
        )

    def test_partial_cost_edit_matches_the_rest_edit(self) -> None:
        self.assert_card_matches_rest(
            LIMITS_ACTION, {"max_reported_cost_usd": 9.5},
            "PUT", "/api/config/limits",
            {"max_invocations": 25, "max_model_minutes": 0.0, "max_reported_cost_usd": 9.5},
        )


class RoleModelCardParityTests(_ActionRestParityTestCase):
    def test_effort_normalization_matches_the_rest_edit(self) -> None:
        self.assert_card_matches_rest(
            ROLE_MODEL_ACTION, {"role": "L0", "model": "gpt-6.2-astra@max"},
            "PUT", "/api/config/roles/L0", {"model": "gpt-6.2-astra@max"},
        )

    def test_provider_change_matches_the_rest_edit(self) -> None:
        self.assert_card_matches_rest(
            ROLE_MODEL_ACTION, {"role": "L0", "model": "gpt-6.2-sol@high", "provider": "host_native"},
            "PUT", "/api/config/roles/L0", {"model": "gpt-6.2-sol@high", "provider": "host_native"},
        )
