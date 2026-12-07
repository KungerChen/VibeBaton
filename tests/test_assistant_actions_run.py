"""Run action tests: pause, resume and per-run approval policy.

Each action must produce the same receipts and events as its REST route while
previews leave the run store untouched and the card id is the policy write's
idempotency key.
"""

from __future__ import annotations

import http.client
import json
import tempfile
import threading
import unittest
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from tests.assistant_fixtures import WORKSPACE_RUN_IDS, make_workspace_pair, snapshot_side_effects
from vibebaton import assistant_actions_run
from vibebaton.assistant_actions import ACTIONS, ActionContext, ActionError, Card, CardRegistry, propose
from vibebaton.web_server import _CanvasHTTPServer, create_server

PAUSE_ACTION = "pause_run"
RESUME_ACTION = "resume_run"
APPROVAL_POLICY_ACTION = "set_run_approval_policy"
PROJECT_DEFAULT_GATES = ["milestone_signoff", "final_merge"]
STEP_BY_STEP_GATES = [
    "task_scope_amendment", "milestone_amendment", "milestone_signoff", "final_merge",
]


class _RunActionTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.repo_a, self.repo_b = make_workspace_pair(self.root)
        self.run_a, self.run_b = WORKSPACE_RUN_IDS
        self.registry = CardRegistry()

    def server(
        self, repo: Path, spawner: Callable[[Path, Path, str], int] | None = None,
    ) -> _CanvasHTTPServer:
        return self.enterContext(create_server(
            repo, port=0, daemon_spawner=spawner,
            credentials_path=self.root / "credentials.json",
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

    def proposal(self, action: str, params: dict[str, object], ctx: ActionContext) -> Card:
        return propose(action, params, ctx, self.registry, after_repo_read=True)

    def confirm(self, card: Card, ctx: ActionContext) -> tuple[int, dict[str, object]]:
        definition = ACTIONS[card.action]
        lock = self.registry.lock_for(card.card_id)
        assert lock is not None
        with lock, ctx.server._launch_lock:
            self.assertEqual(definition.fingerprint(card.params, ctx), card.fingerprint)
            self.registry.mark(card.card_id, "executing")
            status, body = definition.execute(card.params, ctx, card)
            self.assertEqual(status, 200, body)
            self.registry.mark(card.card_id, "executed", receipt=body)
        return status, body

    @staticmethod
    def appended_events(before, after) -> list[dict[str, object]]:
        return [
            {
                "kind": event[4], "actor": event[5], "message": event[6],
                "payload": json.loads(event[7]),
            }
            for event in after.events[len(before.events):]
        ]


class RegistrationTests(unittest.TestCase):
    def test_three_run_actions_use_run_scope_and_the_launch_lock(self) -> None:
        for name in (PAUSE_ACTION, RESUME_ACTION, APPROVAL_POLICY_ACTION):
            with self.subTest(name=name):
                self.assertIn(name, ACTIONS)
                definition = ACTIONS[name]
                self.assertEqual(definition.execute.__module__, assistant_actions_run.__name__)
                self.assertEqual((definition.scope, definition.lock_mode), ("run", "launch_only"))
                self.assertEqual(definition.params_schema["type"], "object")
                self.assertIs(definition.params_schema["additionalProperties"], False)


class PauseRunActionTests(_RunActionTestCase):
    def test_pause_matches_the_control_route_events(self) -> None:
        assistant = self.server(self.repo_a)
        manual = self.server(self.repo_b)
        self.serve(manual)
        ctx = self.context(assistant)
        before_a, before_b = snapshot_side_effects(self.repo_a), snapshot_side_effects(self.repo_b)

        card = self.proposal(PAUSE_ACTION, {"run_id": self.run_a}, ctx)
        self.assertEqual(card.rows, [{"label": "运行状态", "before": "RUNNING", "after": "PAUSED"}])
        self.assertEqual((card.scope, card.fingerprint, card.relaxing), ("run", "RUNNING", False))
        self.assertEqual(snapshot_side_effects(self.repo_a), before_a)
        self.assertEqual(snapshot_side_effects(self.repo_b), before_b)

        status, body = self.confirm(card, ctx)
        rest_status, _ = self.request(
            manual, "POST", f"/api/runs/{self.run_b}/control", {"action": "pause"},
        )
        self.assertEqual(rest_status, status)
        self.assertEqual(body, {"run_id": self.run_a, "status": "PAUSED"})

        after_a, after_b = snapshot_side_effects(self.repo_a), snapshot_side_effects(self.repo_b)
        expected = [{
            "kind": "run_paused", "actor": "human",
            "message": "Run pause requested from the canvas", "payload": {},
        }]
        self.assertEqual(self.appended_events(before_a, after_a), expected)
        self.assertEqual(self.appended_events(before_b, after_b), expected)
        self.assertEqual(assistant.store.get_run(self.run_a)["status"], "PAUSED")
        self.assertEqual(manual.store.get_run(self.run_b)["status"], "PAUSED")


class ResumeRunActionTests(_RunActionTestCase):
    def test_resume_spawns_exactly_one_daemon_and_returns_to_running(self) -> None:
        spawned: list[tuple[Path, Path, str]] = []

        def spawner(repo: Path, config_path: Path, run_id: str) -> int:
            spawned.append((repo, config_path, run_id))
            return 4242

        assistant = self.server(self.repo_a, spawner)
        assistant.store.pause_run(self.run_a)
        ctx = self.context(assistant)
        before = snapshot_side_effects(self.repo_a)

        card = self.proposal(RESUME_ACTION, {"run_id": self.run_a}, ctx)
        self.assertEqual(card.rows, [{"label": "运行状态", "before": "PAUSED", "after": "RUNNING"}])
        self.assertEqual((card.scope, card.fingerprint), ("run", "PAUSED"))

        status, body = self.confirm(card, ctx)
        self.assertEqual(status, 200)
        self.assertEqual(body, {"run_id": self.run_a, "status": "RUNNING", "daemon_pid": 4242})
        self.assertEqual(len(spawned), 1)
        self.assertEqual(spawned[0], (self.repo_a.resolve(), (self.repo_a / "baton.toml").resolve(), self.run_a))
        self.assertEqual(assistant.store.get_run(self.run_a)["status"], "RUNNING")

        events = self.appended_events(before, snapshot_side_effects(self.repo_a))
        self.assertEqual([event["kind"] for event in events], ["run_resumed", "daemon_spawned"])
        self.assertEqual(events[0]["actor"], "human")
        self.assertEqual(events[0]["message"], "Run resume requested from the canvas")
        self.assertEqual(events[1]["message"], "Detached daemon started (pid=4242)")


class RunApprovalPolicyActionTests(_RunActionTestCase):
    def test_preset_and_gates_match_the_rest_route_and_bump_the_version(self) -> None:
        assistant = self.server(self.repo_a)
        manual = self.server(self.repo_b)
        self.serve(manual)
        ctx = self.context(assistant)
        before_a, before_b = snapshot_side_effects(self.repo_a), snapshot_side_effects(self.repo_b)

        preset_card = self.proposal(
            APPROVAL_POLICY_ACTION, {"run_id": self.run_a, "preset": "step_by_step"}, ctx,
        )
        self.assertEqual(preset_card.params, {"run_id": self.run_a, "gates": STEP_BY_STEP_GATES})
        self.assertEqual(preset_card.rows, [{
            "label": "审批关卡", "before": PROJECT_DEFAULT_GATES, "after": STEP_BY_STEP_GATES,
        }])
        self.assertEqual(
            (preset_card.scope, preset_card.fingerprint, preset_card.relaxing), ("run", 0, False),
        )
        first_status, first = self.confirm(preset_card, ctx)
        self.assertEqual(
            (first_status, first["version"], first["preset"], first["gates"]),
            (200, 1, "step_by_step", STEP_BY_STEP_GATES),
        )

        gates_card = self.proposal(
            APPROVAL_POLICY_ACTION, {"run_id": self.run_a, "gates": ["final_merge"]}, ctx,
        )
        self.assertEqual((gates_card.fingerprint, gates_card.relaxing), (1, True))
        self.assertEqual(
            gates_card.rows,
            [{"label": "审批关卡", "before": STEP_BY_STEP_GATES, "after": ["final_merge"]}],
        )
        second_status, second = self.confirm(gates_card, ctx)
        self.assertEqual(
            (second_status, second["version"], second["preset"], second["gates"]),
            (200, 2, "final_gate_only", ["final_merge"]),
        )

        manual_first_status, manual_first_bytes = self.request(
            manual, "POST", f"/api/runs/{self.run_b}/approval-policy", {
                "gates": STEP_BY_STEP_GATES,
                "expected_policy_version": 0,
                "idempotency_key": "manual-step-by-step",
            },
        )
        manual_second_status, manual_second_bytes = self.request(
            manual, "POST", f"/api/runs/{self.run_b}/approval-policy", {
                "gates": ["final_merge"],
                "expected_policy_version": 1,
                "idempotency_key": "manual-final-gate",
            },
        )
        self.assertEqual((manual_first_status, manual_first_bytes), (first_status, json.dumps(first).encode("utf-8")))
        self.assertEqual(
            (manual_second_status, manual_second_bytes), (second_status, json.dumps(second).encode("utf-8")),
        )

        after_a, after_b = snapshot_side_effects(self.repo_a), snapshot_side_effects(self.repo_b)
        self.assertEqual(self.appended_events(before_a, after_a), self.appended_events(before_b, after_b))
        self.assertEqual(
            [event["payload"]["version"] for event in self.appended_events(before_a, after_a)], [1, 2],
        )
        self.assertEqual(
            assistant.store.effective_approval_policy_snapshot(self.run_a).policy.version, 2,
        )
        self.assertEqual(manual.store.effective_approval_policy_snapshot(self.run_b).policy.version, 2)
        self.assertEqual(after_a.baton_toml, before_a.baton_toml)
        self.assertEqual(after_b.baton_toml, before_b.baton_toml)
        self.assertEqual(
            (assistant.store.get_run(self.run_a)["status"], manual.store.get_run(self.run_b)["status"]),
            ("RUNNING", "RUNNING"),
        )

    def test_replaying_with_the_real_card_id_returns_the_first_receipt(self) -> None:
        assistant = self.server(self.repo_a)
        self.serve(assistant)
        ctx = self.context(assistant)
        definition = ACTIONS[APPROVAL_POLICY_ACTION]
        card = self.proposal(
            APPROVAL_POLICY_ACTION, {"run_id": self.run_a, "preset": "final_gate_only"}, ctx,
        )
        with self.assertRaisesRegex(ActionError, "card_required"):
            definition.execute(card.params, ctx)
        status, first = self.confirm(card, ctx)
        self.assertEqual((status, first["version"]), (200, 1))

        replay_status, replay_bytes = self.request(
            assistant, "POST", f"/api/runs/{self.run_a}/approval-policy", {
                "gates": card.params["gates"],
                "expected_policy_version": card.fingerprint,
                "idempotency_key": card.card_id,
            },
        )
        self.assertEqual((replay_status, json.loads(replay_bytes)), (status, first))
        self.assertEqual(
            assistant.store.effective_approval_policy_snapshot(self.run_a).policy.version, 1,
        )
        updated = [
            event for event in assistant.store.get_events(self.run_a, limit=-1)
            if event["kind"] == "approval_policy_updated"
        ]
        self.assertEqual(len(updated), 1)


class PreviewAndValidationTests(_RunActionTestCase):
    def test_previews_leave_the_events_table_and_run_store_unchanged(self) -> None:
        assistant = self.server(self.repo_a)
        ctx = self.context(assistant)
        before = snapshot_side_effects(self.repo_a)

        pause_card = self.proposal(PAUSE_ACTION, {"run_id": self.run_a}, ctx)
        resume_card = self.proposal(RESUME_ACTION, {"run_id": self.run_a}, ctx)
        preset_card = self.proposal(
            APPROVAL_POLICY_ACTION, {"run_id": self.run_a, "preset": "smart_guard"}, ctx,
        )
        gates_card = self.proposal(
            APPROVAL_POLICY_ACTION, {"run_id": self.run_a, "gates": ["final_merge"]}, ctx,
        )
        self.assertEqual(
            (pause_card.fingerprint, resume_card.fingerprint, preset_card.fingerprint, gates_card.fingerprint),
            ("RUNNING", "RUNNING", 0, 0),
        )
        self.assertEqual(preset_card.rows[0]["before"], PROJECT_DEFAULT_GATES)
        self.assertEqual(snapshot_side_effects(self.repo_a), before)

    def test_foreign_and_unknown_runs_are_rejected_with_a_reason(self) -> None:
        assistant = self.server(self.repo_a)
        ctx = self.context(assistant)
        cases = (
            (PAUSE_ACTION, {}, "invalid_params"),
            (PAUSE_ACTION, {"run_id": self.run_b}, "unknown_run"),
            (PAUSE_ACTION, {"run_id": "run-missing"}, "unknown_run"),
            (PAUSE_ACTION, {"run_id": self.run_a, "extra": True}, "invalid_params"),
            (PAUSE_ACTION, {"run_id": 42}, "invalid_params"),
            (RESUME_ACTION, {"run_id": self.run_b}, "unknown_run"),
            (APPROVAL_POLICY_ACTION, {"run_id": self.run_a}, "invalid_params"),
            (APPROVAL_POLICY_ACTION, {"run_id": self.run_a, "preset": "smart_guard",
                                      "gates": ["final_merge"]}, "invalid_params"),
            (APPROVAL_POLICY_ACTION, {"run_id": self.run_a, "preset": "full_auto"},
             "invalid_approval_policy"),
            (APPROVAL_POLICY_ACTION, {"run_id": self.run_a, "preset": "unknown"},
             "invalid_approval_policy"),
            (APPROVAL_POLICY_ACTION, {"run_id": self.run_a, "preset": []}, "invalid_approval_policy"),
            (APPROVAL_POLICY_ACTION, {"run_id": self.run_a, "gates": []}, "invalid_approval_policy"),
            (APPROVAL_POLICY_ACTION, {"run_id": self.run_a, "gates": ["milestone_signoff"]},
             "invalid_approval_policy"),
            (APPROVAL_POLICY_ACTION, {"run_id": self.run_a, "gates": "final_merge"},
             "invalid_approval_policy"),
            (APPROVAL_POLICY_ACTION, {"run_id": self.run_a, "gates": ["final_merge"], "extra": True},
             "invalid_params"),
            (APPROVAL_POLICY_ACTION, {"run_id": self.run_b, "gates": ["final_merge"]}, "unknown_run"),
        )
        with patch.object(self.registry, "create") as create:
            for action, params, reason in cases:
                with self.subTest(action=action, params=params):
                    with self.assertRaises(ActionError) as raised:
                        self.proposal(action, params, ctx)
                    self.assertEqual(raised.exception.reason, reason)
            create.assert_not_called()

    def test_fingerprints_track_run_status_and_policy_version(self) -> None:
        assistant = self.server(self.repo_a)
        ctx = self.context(assistant)
        pause_card = self.proposal(PAUSE_ACTION, {"run_id": self.run_a}, ctx)
        approval_card = self.proposal(
            APPROVAL_POLICY_ACTION, {"run_id": self.run_a, "preset": "final_gate_only"}, ctx,
        )

        assistant.store.pause_run(self.run_a)
        assistant.store.append_policy_baseline(self.run_a, ["final_merge"], 0, "manual-key")

        self.assertEqual(ACTIONS[PAUSE_ACTION].fingerprint(pause_card.params, ctx), "PAUSED")
        self.assertNotEqual(ACTIONS[PAUSE_ACTION].fingerprint(pause_card.params, ctx), pause_card.fingerprint)
        self.assertEqual(ACTIONS[APPROVAL_POLICY_ACTION].fingerprint(approval_card.params, ctx), 1)
        self.assertNotEqual(
            ACTIONS[APPROVAL_POLICY_ACTION].fingerprint(approval_card.params, ctx), approval_card.fingerprint,
        )
        refreshed = self.proposal(
            APPROVAL_POLICY_ACTION, {"run_id": self.run_a, "gates": ["final_merge"]}, ctx,
        )
        self.assertEqual(refreshed.rows, [{"label": "审批关卡", "before": ["final_merge"], "after": ["final_merge"]}])
        self.assertEqual((refreshed.fingerprint, refreshed.relaxing), (1, False))


if __name__ == "__main__":
    unittest.main()
