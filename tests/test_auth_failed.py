"""Phase 17 contracts for classifying and handling provider authentication failures."""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest.mock import patch

from tests import repair_fixtures as fx
from tests.http_mock_server import MockChatCompletionsServer, MockResponse
from tests.test_engine_poll_and_cleanup import EngineHarness
from tests.test_web_server import WebServerTestCase
from vibebaton import cli, cli_registry, credentials, mcp_server
from vibebaton.cli_runner import CLIResult, run_provider_cli
from vibebaton.config import HotReloadConfig, ProviderConfig, load_config
from vibebaton.db import StateStore
from vibebaton.engine import OrchestrationEngine
from vibebaton.http_provider import run_http_provider
from vibebaton.schemas import MilestoneSpec, PlanDAG, RunStatus, TaskSpec, TaskStatus
from vibebaton.web_server import _run_snapshot


class CLIAuthClassificationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def _load_providers(self, toml: str) -> dict[str, ProviderConfig]:
        config_path = self.root / "baton.toml"
        config_path.write_text(toml, encoding="utf-8")
        return load_config(config_path).providers

    async def _run_cli(
        self,
        *,
        stdout: str = "",
        stderr: str = "",
        exit_code: int = 1,
        provider: ProviderConfig | None = None,
        meter_cli: bool = False,
    ) -> CLIResult:
        script = (
            "import sys\n"
            f"sys.stdout.buffer.write({stdout.encode('utf-8')!r})\n"
            f"sys.stderr.buffer.write({stderr.encode('utf-8')!r})\n"
            f"sys.exit({exit_code})\n"
        )
        return await run_provider_cli(
            replace(provider or ProviderConfig("agy_stub"), command=[sys.executable, "-c", script]),
            model="test-model",
            prompt="Review this change",
            workdir=self.root,
            prompt_file=self.root / "prompt.md",
            output_file=self.root / "result.json",
            meter_cli=meter_cli,
        )

    async def test_authentication_messages_on_stderr(self) -> None:
        for stderr in (
            "Failed to authenticate: OAuth session expired",
            "401 OAuth access token is invalid",
            "Not logged in",
            "Error: 401 Unauthorized",
            "OAUTH2 access token expired",
            "Unauthorised",
        ):
            with self.subTest(stderr=stderr):
                result = await self._run_cli(stderr=stderr)
                self.assertEqual((result.status, result.exit_code), ("auth_failed", 1))

    async def test_decodes_the_structured_error_before_matching(self) -> None:
        stdout = r'{"status":"ERROR","error":"Error: 4\u00301 \u0055nauthorized"}'
        result = await self._run_cli(stdout=stdout)
        self.assertEqual(result.status, "auth_failed")

    async def test_ignores_authentication_messages_in_stdout_body(self) -> None:
        for stdout in (
            "Error: 401 Unauthorized",
            json.dumps({"status": "ERROR", "response": "401 Unauthorized", "error": "Review failed"}),
            json.dumps({"message": "401 Unauthorized"}),
            json.dumps({"error": None, "is_error": False, "message": "401 Unauthorized"}),
            json.dumps({"event": "result", "result": {"status": "IN_PROGRESS", "message": "401 Unauthorized"}}),
            '401 Unauthorized\n{"type":"error","error":"Review failed"}',
        ):
            for meter_cli in (False, True):
                with self.subTest(stdout=stdout, meter_cli=meter_cli):
                    result = await self._run_cli(stdout=stdout, stderr="Review command failed", meter_cli=meter_cli)
                    self.assertEqual((result.status, result.exit_code), ("error", 1))

    async def test_successful_exit_with_authentication_text_stays_ok(self) -> None:
        result = await self._run_cli(stdout="Review complete", stderr="Not logged in", exit_code=0)
        self.assertEqual((result.status, result.exit_code), ("ok", 0))

    async def test_structured_error_with_zero_exit_classifies_auth_failure(self) -> None:
        auth_stdout = json.dumps({"status": "ERROR", "error": "Not logged in"})
        result = await self._run_cli(stdout=auth_stdout, exit_code=0)
        self.assertEqual((result.status, result.exit_code), ("auth_failed", 0))
        plain_stdout = json.dumps({"status": "ERROR", "error": "Review failed"})
        plain_result = await self._run_cli(stdout=plain_stdout, exit_code=0)
        self.assertEqual((plain_result.status, plain_result.exit_code), ("error", 0))

    async def test_metered_login_does_not_rescan_displayed_error_metadata(self) -> None:
        stdout = json.dumps({"status": "ERROR", "error": {"message": "Bad request", "request_id": "req-401"}})
        result = await self._run_cli(stdout=stdout, exit_code=0, meter_cli=True)
        self.assertEqual((result.status, result.exit_code), ("error", 0))
        self.assertIn("req-401", result.stderr)

    async def test_rate_limit_takes_priority_over_authentication_failure(self) -> None:
        result = await self._run_cli(stderr="Not logged in\nRate limit reached. Retry after 3 seconds.")
        self.assertEqual((result.status, result.retry_after_sec), ("rate_limited", 3.0))

    async def test_stderr_tail_counts_decoded_characters_before_adding_parsed_error(self) -> None:
        at_boundary = "Not logged in\né".ljust(4096, "x")
        stdout = json.dumps({"status": "ERROR", "error": "Review failed"})
        for meter_cli in (False, True):
            with self.subTest(meter_cli=meter_cli):
                inside = await self._run_cli(stdout=stdout, stderr=at_boundary, meter_cli=meter_cli)
                outside = await self._run_cli(stdout=stdout, stderr=at_boundary + "x", meter_cli=meter_cli)
                self.assertEqual((inside.status, outside.status), ("auth_failed", "error"))

    async def test_loads_a_case_insensitive_override_only_for_its_provider(self) -> None:
        providers = self._load_providers("""
[providers.default]

[providers.custom]
auth_error_regex = '^sign in again$'
""")
        self.assertEqual(
            providers["default"].auth_error_regex,
            r"(failed to authenticate|not logged in|oauth\S*\s.{0,40}(expired|invalid)|\b401\b|unauthori[sz]ed)",
        )
        self.assertEqual(providers["custom"].auth_error_regex, r"^sign in again$")
        custom_match = await self._run_cli(provider=providers["custom"], stderr="Sign In Again")
        default_only = await self._run_cli(provider=providers["custom"], stderr="Not logged in")
        self.assertEqual((custom_match.status, default_only.status), ("auth_failed", "error"))

    async def test_empty_regex_disables_classification(self) -> None:
        provider = self._load_providers('[providers.agy_stub]\nauth_error_regex = ""\n')["agy_stub"]
        self.assertEqual(provider.auth_error_regex, "")
        stdout = json.dumps({"status": "ERROR", "error": "Not logged in"})
        result = await self._run_cli(provider=provider, stdout=stdout, stderr="401 Unauthorized")
        self.assertEqual(result.status, "error")

    def test_invalid_regex_reports_the_provider_and_field(self) -> None:
        with self.assertRaisesRegex(ValueError, r"^Invalid providers\.broken\.auth_error_regex: .+$"):
            self._load_providers('[providers.broken]\nauth_error_regex = "["\n')


class HTTPAuthClassificationTests(unittest.IsolatedAsyncioTestCase):
    async def test_401_is_auth_failed_and_403_is_error(self) -> None:
        key_env = "VIBEBATON_HTTP_AUTH_TEST_KEY"
        self.enterContext(patch.dict(os.environ, {key_env: "fixture-api-key", "no_proxy": "127.0.0.1"}))
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        cases = [(401, "auth_failed"), (403, "error")]
        responses = [MockResponse(status=code, body=b"Unauthorized. Rate limit reached.") for code, _ in cases]
        with MockChatCompletionsServer(responses) as server:
            provider = ProviderConfig("gateway", type="http", base_url=server.base_url, api_key_env=key_env)
            for code, expected in cases:
                with self.subTest(code=code):
                    result = await run_http_provider(
                        provider, prompt="Review this change", model="test-model", effort=None,
                        output_file=None, cwd=root, credentials_path=root / "credentials.json",
                    )
                    self.assertEqual((result.status, result.exit_code), (expected, code))


_PRIMARY = "codex_sub"
_AUTH_FAILED = CLIResult("auth_failed", 1, "", "Not logged in", 0, [])
_OK = CLIResult("ok", 0, "", "", 0, [])
_PASS = replace(_OK, stdout='{"verdict": "PASS", "summary": "OK"}')
_MINOR_FIX = replace(_OK, stdout='{"verdict": "MINOR_FIX", "summary": "Fix the issue"}')
_AUTH_DETAILS: dict[str, str | None] = {
    "reason": "auth_expired", "provider": _PRIMARY, "login_cmd": "codex login", "api_key_env": None,
}
_FALLBACK_TARGET = {"provider": "backup", "model": "backup-model"}
_TASK_BUDGET_FIELDS = ("attempts", "self_heal_count", "escalated", "review_reject_count")
_HANDLING_CASES = (
    ("task execute", "bulk_worker", "T2", "M2"),
    ("task review", "micro_orchestrator", "T2", "M2"),
    ("planning", "tactical_planner", None, None),
    ("milestone fix", "critical_executor", None, "M2"),
    ("milestone review", "milestone_reviewer", None, "M2"),
)


def _events(store: StateStore, run_id: str, kind: str) -> list[dict[str, Any]]:
    return [
        {**event, "payload": json.loads(event["payload_json"])}
        for event in store.get_events(run_id, limit=-1) if event["kind"] == kind
    ]


def _task_budgets(store: StateStore, run_id: str) -> dict[str, tuple[int, ...]]:
    return {row["id"]: tuple(row[field] for field in _TASK_BUDGET_FIELDS) for row in store.get_tasks(run_id)}


def _assert_auth_decision(
    case: unittest.TestCase, store: StateStore, run_id: str, task_id: str | None, milestone_id: str | None,
    *, expected: dict[str, str | None] | None = None,
) -> str:
    details = _AUTH_DETAILS if expected is None else expected
    case.assertEqual(store.get_run(run_id)["status"], RunStatus.WAITING_HUMAN)
    decision, = store.list_open_decisions(run_id)
    case.assertEqual((decision["decision_kind"], decision["task_id"], decision["milestone_id"]),
                     ("general", task_id, milestone_id))
    case.assertTrue(details.keys().isdisjoint(decision))
    waiting, = _events(store, run_id, "waiting_human_decision")
    attention, = _events(store, run_id, "human_attention_required")
    expired, = _events(store, run_id, "provider_auth_expired")
    case.assertEqual(waiting["payload"]["decision_id"], decision["decision_id"])
    case.assertEqual(attention["payload"]["category"], "waiting_human")
    case.assertEqual((expired["task_id"], expired["milestone_id"]), (task_id, milestone_id))
    projected, = _run_snapshot(store, run_id)["open_decisions"]
    for payload in (waiting["payload"], attention["payload"], expired["payload"], projected):
        case.assertEqual({key: payload[key] for key in details}, details)
    return decision["decision_id"]


class AuthHandlingTests(EngineHarness):
    def write_config(self, *, poll_interval_sec: float) -> None:
        self.config_path.write_text(json.dumps({
            "daemon": {"prevent_sleep_windows": False, "poll_interval_sec": poll_interval_sec},
            "notifications": {"enabled": False}, "pricing": {"auto_sync": False},
            "policies": {"auto_resolve_merge_conflicts": False, "max_review_rejects": 2,
                         "require_human_approval_at": ["final_merge"]},
            "providers": {_PRIMARY: {"command": ["codex"]}, "backup": {}, "other": {}},
            "roles": {role: {"provider": _PRIMARY, "model": role} for role in (
                "bulk_worker", "critical_executor", "micro_orchestrator", "tactical_planner", "milestone_reviewer",
            )},
        }), encoding="utf-8")

    def setUp(self) -> None:
        super().setUp()
        self.enterContext(patch("vibebaton.engine.get_diff_against", return_value=""))
        self.gates = self.enterContext(patch.object(self.engine, "_run_gates", wraps=self.engine._run_gates))

    def _scenario(self, stage: str, role: str, *, fallback: bool = False) -> str:
        self.write_config(poll_interval_sec=1.0)
        if fallback:
            config = json.loads(self.config_path.read_text(encoding="utf-8"))
            config["roles"][role]["fallback"] = [_FALLBACK_TARGET]
            self.config_path.write_text(json.dumps(config), encoding="utf-8")
        planner_case = stage == "planning"
        milestone_case = stage.startswith("milestone")
        plan = PlanDAG("v1", "M", [
            MilestoneSpec("M1", "Completed milestone", tasks=[TaskSpec("T0", "Completed task", reviewer_role=None)]),
            MilestoneSpec("M2", "Current milestone", gate_commands=["verify-milestone"], tasks=[
                TaskSpec("T1", "Completed sibling", reviewer_role=None),
                TaskSpec("T2", "Current task", depends_on=["T1"], allowed_paths=["result.txt"]),
            ]),
        ])
        plan_path = self.repo / "plan.json"
        plan_path.write_text(json.dumps(plan.to_dict()), encoding="utf-8")
        # This sequence charges and voids legacy approval and milestone fix rounds.
        run_id = self.store.create_run(self.repo, self.rfc_path, plan_path=None if planner_case else plan_path)
        fx.legacy_sample(self.store, run_id)
        if not planner_case:
            self.store.register_plan(run_id, plan)
            self.store.update_milestone(run_id, "M1", TaskStatus.PASSED)
            for task_id in ("T0", "T1"):
                self.store.update_task(run_id, task_id, status=TaskStatus.PASSED, attempts=1)
            escalated = stage == "task review"
            self.store.update_task(
                run_id, "T2", status=TaskStatus.PASSED if milestone_case else TaskStatus.PENDING,
                attempts=3, self_heal_count=1, review_reject_count=1, escalated=int(escalated),
                current_role="critical_executor" if escalated else "bulk_worker",
            )
            if escalated:
                self.store.log_event(run_id, "task_escalated", task_id="T2", milestone_id="M2",
                                     payload={"reason": "mechanical_gate_failure"})
        self.gates.reset_mock()
        self.cli.reset_mock()
        return run_id

    def _stub_roles(self, stage: str, role: str, *, fail_auth: bool) -> None:
        # Only the selected role fails. The milestone first requests a real fix round when needed.
        fix_requested = False

        async def invoke(provider: ProviderConfig, *, extra_env: dict[str, str], **_: Any) -> CLIResult:
            nonlocal fix_requested
            target = extra_env["VIBEBATON_ROLE"]
            if fail_auth and target == role and provider.name == _PRIMARY:
                return _AUTH_FAILED
            if target == "tactical_planner":
                return replace(_OK, stdout=(self.repo / "plan.json").read_text(encoding="utf-8"))
            if stage == "milestone fix" and target == "milestone_reviewer" and not fix_requested:
                fix_requested = True
                return _MINOR_FIX
            return _PASS if target in ("micro_orchestrator", "milestone_reviewer") else _OK

        self.cli.side_effect = invoke

    async def test_each_role_falls_back_and_continues(self) -> None:
        for stage, role, task_id, milestone_id in _HANDLING_CASES:
            with self.subTest(stage=stage):
                run_id = self._scenario(stage, role, fallback=True)
                self._stub_roles(stage, role, fail_auth=True)

                status = await self.engine.execute_run(run_id)

                self.assertEqual(status, RunStatus.READY_FOR_FINAL_GATE, self.store.get_run(run_id)["summary"])
                switches = _events(self.store, run_id, "role_fallback")
                self.assertTrue(switches)
                self.assertEqual({(e["actor"], e["task_id"], e["milestone_id"], e["payload"]["reason"])
                                  for e in switches}, {(role, task_id, milestone_id, "auth_failed")})
                self.assertEqual(self.store.list_open_decisions(run_id), [])
                self.assertEqual(_events(self.store, run_id, "provider_auth_expired"), [])
                self.assertEqual(_events(self.store, run_id, "milestone_fix_round_voided"), [])

    async def test_each_role_waits_at_its_scope_without_charging_the_interrupted_attempt(self) -> None:
        for stage, role, task_id, milestone_id in _HANDLING_CASES:
            with self.subTest(stage=stage):
                run_id = self._scenario(stage, role)
                self._stub_roles(stage, role, fail_auth=True)
                before = _task_budgets(self.store, run_id)

                status = await self.engine.execute_run(run_id)

                self.assertEqual(status, RunStatus.WAITING_HUMAN, self.store.get_run(run_id)["summary"])
                decision_id = _assert_auth_decision(self, self.store, run_id, task_id, milestone_id)
                self.assertEqual(_task_budgets(self.store, run_id), before)
                self.assertEqual(_events(self.store, run_id, "task_exec_error"), [])
                self.assertEqual(_events(self.store, run_id, "task_review_rejected"), [])
                self.assertEqual(_events(self.store, run_id, "plan_schema_error"), [])
                self.assertEqual(_events(self.store, run_id, "milestone_fix_error"), [])
                if stage == "milestone fix":
                    started, = _events(self.store, run_id, "milestone_fix_round")
                    voided, = _events(self.store, run_id, "milestone_fix_round_voided")
                    self.assertEqual((started["payload"]["round"], voided["payload"]["round"]), (1, 1))

                calls_before = len(_events(self.store, run_id, "role_invoked"))
                gates_before = self.gates.await_count
                approved = self.store.resolve_decision(run_id, "approve", decision_id=decision_id)
                self.assertEqual(approved["run_status"], RunStatus.RUNNING)
                self.assertEqual(_task_budgets(self.store, run_id), before)
                self._stub_roles(stage, role, fail_auth=False)

                status = await self.engine.execute_run(run_id)

                self.assertEqual(status, RunStatus.READY_FOR_FINAL_GATE, self.store.get_run(run_id)["summary"])
                resumed = _events(self.store, run_id, "role_invoked")[calls_before:]
                self.assertTrue(resumed)
                if stage == "planning":
                    calls = [e for e in _events(self.store, run_id, "role_invoked")
                             if e["actor"].startswith("tactical_planner:")]
                    self.assertEqual([e["payload"]["artifact_key"] for e in calls], ["plan_attempt_1"] * 2)
                    continue
                self.assertGreater(self.gates.await_count, gates_before)
                self.assertFalse(any(e["milestone_id"] == "M1" or e["task_id"] in ("T0", "T1") for e in resumed))
                if task_id:
                    self.assertEqual(resumed[0]["payload"]["artifact_key"], "T2_exec_4")
                    self.assertEqual(_task_budgets(self.store, run_id)[task_id], (4, *before[task_id][1:]))
                else:
                    self.assertTrue(all(e["task_id"] is None for e in resumed))
                    self.assertEqual(_task_budgets(self.store, run_id), before)
                    self.assertEqual(resumed[0]["payload"]["artifact_key"], "milestone_M2_review_r0")
                    if stage == "milestone fix":
                        self.assertEqual([e["payload"]["round"] for e in
                                          _events(self.store, run_id, "milestone_fix_round")], [1, 1])

    async def test_reject_or_revise_pauses_an_auth_decision(self) -> None:
        for action in ("reject", "revise"):
            with self.subTest(action=action):
                run_id = self._scenario("planning", "tactical_planner")
                self._stub_roles("planning", "tactical_planner", fail_auth=True)
                self.assertEqual(await self.engine.execute_run(run_id), RunStatus.WAITING_HUMAN)
                decision, = self.store.list_open_decisions(run_id)

                result = self.store.resolve_decision(run_id, action, decision_id=decision["decision_id"])

                self.assertEqual(result["run_status"], RunStatus.PAUSED)
                self.assertEqual(self.store.get_run(run_id)["status"], RunStatus.PAUSED)
                self.assertEqual(self.store.list_open_decisions(run_id), [])

    async def test_fallback_order_and_first_non_auth_result(self) -> None:
        config = json.loads(self.config_path.read_text(encoding="utf-8"))
        config["roles"]["micro_orchestrator"]["fallback"] = [
            {"provider": "removed", "model": "gone"},
            {"provider": "other", "model": "other-model"},
            _FALLBACK_TARGET,
        ]
        self.config_path.write_text(json.dumps(config), encoding="utf-8")
        self.engine.config_loader.reload(force=True)
        error = CLIResult("error", 1, "", "Review command failed", 0, [])
        for replies, expected_providers, expected_actor in (
            ([_AUTH_FAILED, _AUTH_FAILED, error], [_PRIMARY, "other", "backup"], "backup:backup-model"),
            ([_AUTH_FAILED, error], [_PRIMARY, "other"], "other:other-model"),
            ([error, _AUTH_FAILED, _AUTH_FAILED], [_PRIMARY, "other", "backup"], f"{_PRIMARY}:micro_orchestrator"),
        ):
            with self.subTest(providers=expected_providers, first=replies[0].status):
                run_id = self.store.create_run(self.repo, self.rfc_path)
                self.cli.reset_mock()
                self.cli.side_effect = replies

                result, actor = await self.engine._invoke_role(
                    run_id, "micro_orchestrator", "Review", self.repo, "review", {}, fallback_on_error=True,
                )

                self.assertEqual((result, actor), (error, expected_actor))
                self.assertEqual([call.args[0].name for call in self.cli.await_args_list], expected_providers)
                self.assertEqual([e["payload"]["reason"] for e in _events(self.store, run_id, "role_fallback")],
                                 [reply.status for reply in replies[:-1]])

    async def test_all_targets_expire_and_use_the_overridden_primary_http_hint(self) -> None:
        config = json.loads(self.config_path.read_text(encoding="utf-8"))
        key_env = "VIBEBATON_TEST_GATEWAY_KEY"
        config["providers"]["gateway"] = {"type": "http", "base_url": "http://127.0.0.1:0", "api_key_env": key_env}
        config["roles"]["tactical_planner"]["fallback"] = [
            {"provider": "other", "model": "other-model"}, _FALLBACK_TARGET,
        ]
        self.config_path.write_text(json.dumps(config), encoding="utf-8")
        run_id = self.store.create_run(self.repo, self.rfc_path, model_overrides={"tactical_planner": "gateway:test"})

        with patch("vibebaton.engine.invoke_provider", return_value=_AUTH_FAILED) as invoke:
            self.assertEqual(await self.engine.execute_run(run_id), RunStatus.WAITING_HUMAN)

        self.assertEqual([call.args[0].name for call in invoke.await_args_list], ["gateway", "other", "backup"])
        self.assertEqual([e["payload"]["reason"] for e in _events(self.store, run_id, "role_fallback")],
                         ["auth_failed", "auth_failed"])
        _assert_auth_decision(self, self.store, run_id, None, None, expected={
            "reason": "auth_expired", "provider": "gateway", "login_cmd": None, "api_key_env": key_env,
        })

    async def test_voided_rounds_only_cancel_charges_in_the_same_retry_segment(self) -> None:
        run_id = self._scenario("milestone review", "milestone_reviewer")
        for kind, number in (
            ("milestone_fix_round", 1),
            ("failure_retried", None),
            ("milestone_fix_round_voided", 1),
            ("milestone_fix_round", 1),
            ("milestone_fix_round_voided", 0),
            ("milestone_fix_round", 2),
            ("milestone_fix_round_voided", 2),
        ):
            self.store.log_event(run_id, kind, milestone_id="M2" if number is not None else None,
                                 payload={"round": number} if number is not None else None)
        self._stub_roles("milestone review", "milestone_reviewer", fail_auth=False)

        self.assertEqual(await self.engine.execute_run(run_id), RunStatus.READY_FOR_FINAL_GATE)

        review, = _events(self.store, run_id, "role_invoked")
        self.assertEqual(review["payload"]["artifact_key"], "milestone_M2_review_r1")

    def test_open_decision_projects_only_the_event_metadata(self) -> None:
        run_id = self.store.create_run(self.repo, self.rfc_path)
        empty = self.store.open_decision(run_id, "general", None, None, None, reason="", details={"provider": "unused"})
        tagged = self.store.open_decision(run_id, "general", None, None, None, reason="auth_expired", details={})
        gate = self.store.open_decision(
            run_id, "general", None, None, None, reason="gate_environment_error",
            details={"command": "verify", "environment_error": "FileNotFoundError", "decision_id": "ignored"},
        )

        optional_keys = {*_AUTH_DETAILS, "command", "environment_error"}
        projections = _run_snapshot(self.store, run_id)["open_decisions"]
        for view in ([e["payload"] for e in _events(self.store, run_id, "waiting_human_decision")], projections):
            indexed = {entry["decision_id"]: entry for entry in view}
            self.assertEqual(set(indexed), {empty, tagged, gate})
            self.assertTrue(optional_keys.isdisjoint(indexed[empty]))
            self.assertEqual({key: indexed[tagged][key] for key in optional_keys & indexed[tagged].keys()},
                             {"reason": "auth_expired"})
            self.assertEqual({key: indexed[gate][key] for key in optional_keys & indexed[gate].keys()}, {
                "reason": "gate_environment_error", "command": "verify", "environment_error": "FileNotFoundError",
            })


class ConflictAuthHandlingTests(unittest.IsolatedAsyncioTestCase):
    """Use a real squash conflict so the resolver exception crosses git_ops and the engine thread."""

    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.enterContext(patch.dict(os.environ, {
            "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_AUTHOR_NAME": "VibeBaton Test", "GIT_AUTHOR_EMAIL": "test@vibebaton.local",
            "GIT_COMMITTER_NAME": "VibeBaton Test", "GIT_COMMITTER_EMAIL": "test@vibebaton.local",
        }))
        self._git("init", "-b", "main")
        (self.repo / ".gitignore").write_text("/.baton/\n", encoding="utf-8")
        (self.repo / "features.txt").write_text("features = search\n", encoding="utf-8")
        self._git("add", ".")
        self._git("commit", "-m", "Seed the feature list")
        rfc = self.root / "rfc.md"
        rfc.write_text("# Extend the feature list\n", encoding="utf-8")
        plan = PlanDAG("v1", "M", [MilestoneSpec("M1", "Features", tasks=[TaskSpec("T1", "Extend features")])])
        plan_path = self.root / "plan.json"
        plan_path.write_text(json.dumps(plan.to_dict()), encoding="utf-8")
        self.store = StateStore(self.repo / ".baton" / "state.sqlite")
        # Both paused conflict workflows use the original reviewer and resolver replies.
        self.run_id = self.store.create_run(self.repo, rfc, plan_path=plan_path)
        fx.legacy_sample(self.store, self.run_id)
        self.store.register_plan(self.run_id, plan)
        self.store.update_task(self.run_id, "T1", status=TaskStatus.PASSED, attempts=2, self_heal_count=1)
        self._commit_features("dev", "search, alerts")
        milestone = self.store.get_milestones(self.run_id)[0]["branch_name"]
        self._commit_features(milestone, "search, export")
        self._git("switch", "main")

    def _git(self, *args: str) -> str:
        return subprocess.run(
            ["git", *args], cwd=self.repo, check=True, capture_output=True, text=True, encoding="utf-8",
        ).stdout

    def _commit_features(self, branch: str, features: str) -> None:
        self._git("switch", "-c", branch, "main")
        (self.repo / "features.txt").write_text(f"features = {features}\n", encoding="utf-8")
        self._git("commit", "-am", f"Update features on {branch}")

    def _engine(self, *, fallback: bool) -> OrchestrationEngine:
        config = self.root / "baton.json"
        config.write_text(json.dumps({
            "daemon": {"prevent_sleep_windows": False, "worktree_root": str(self.root / "worktrees")},
            "notifications": {"enabled": False}, "pricing": {"auto_sync": False},
            "policies": {"auto_resolve_merge_conflicts": True, "max_conflict_resolve_attempts": 1,
                         "require_human_approval_at": ["final_merge"]},
            "providers": {_PRIMARY: {"command": ["codex"]}, "backup": {}},
            "roles": {
                "milestone_reviewer": {"provider": _PRIMARY, "model": "reviewer"},
                "conflict_resolver": {"provider": _PRIMARY, "model": "resolver",
                                      "fallback": [_FALLBACK_TARGET] if fallback else []},
            },
        }), encoding="utf-8")
        return OrchestrationEngine(self.repo, HotReloadConfig(config), self.store)

    async def _run(self, engine: OrchestrationEngine, *, primary_ready: bool = False) -> RunStatus:
        async def invoke(provider: ProviderConfig, *, cwd: Path, extra_env: dict[str, str], **_: Any) -> CLIResult:
            role = extra_env["VIBEBATON_ROLE"]
            if role == "milestone_reviewer":
                return _PASS
            self.assertEqual(role, "conflict_resolver")  # The already-passed task is never re-dispatched.
            if provider.name == _PRIMARY and not primary_ready:
                return _AUTH_FAILED
            (cwd / "features.txt").write_text("features = search, alerts, export\n", encoding="utf-8")
            return _OK

        with patch("vibebaton.engine.invoke_provider", side_effect=invoke):
            return await engine.execute_run(self.run_id)

    async def test_conflict_resolution_switches_to_fallback(self) -> None:
        status = await self._run(self._engine(fallback=True))

        self.assertEqual(status, RunStatus.READY_FOR_FINAL_GATE, self.store.get_run(self.run_id)["summary"])
        switched, = _events(self.store, self.run_id, "role_fallback")
        self.assertEqual((switched["actor"], switched["payload"]["reason"]), ("conflict_resolver", "auth_failed"))
        self.assertEqual(self.store.list_open_decisions(self.run_id), [])
        self.assertEqual(self._git("show", "dev:features.txt"), "features = search, alerts, export\n")

    async def test_conflict_resolution_waits_without_charging_and_remerges_after_approve(self) -> None:
        engine = self._engine(fallback=False)
        before = _task_budgets(self.store, self.run_id)

        status = await self._run(engine)

        self.assertEqual(status, RunStatus.WAITING_HUMAN, self.store.get_run(self.run_id)["summary"])
        decision_id = _assert_auth_decision(self, self.store, self.run_id, None, "M1")
        detected_before = _events(self.store, self.run_id, "merge_conflict_detected")
        self.assertEqual(len(detected_before), 1)
        self.assertEqual(_events(self.store, self.run_id, "merge_conflict_failed"), [])
        self.assertEqual(_task_budgets(self.store, self.run_id), before)
        self.assertEqual(self._git("show", "dev:features.txt"), "features = search, alerts\n")
        self.store.resolve_decision(self.run_id, "approve", decision_id=decision_id)

        status = await self._run(engine, primary_ready=True)

        self.assertEqual(status, RunStatus.READY_FOR_FINAL_GATE, self.store.get_run(self.run_id)["summary"])
        self.assertEqual(len(_events(self.store, self.run_id, "merge_conflict_detected")), len(detected_before) + 1)
        self.assertEqual(_events(self.store, self.run_id, "merge_conflict_failed"), [])
        resolved, = _events(self.store, self.run_id, "merge_conflict_resolved")
        self.assertEqual(resolved["payload"]["attempts"], 1)
        self.assertEqual(_task_budgets(self.store, self.run_id), before)
        self.assertEqual(self._git("show", "dev:features.txt"), "features = search, alerts, export\n")


class AuthResumeRescanTests(WebServerTestCase):
    """Drive the decision APIs against SQLite with simulated local driver probes."""

    def setUp(self) -> None:
        super().setUp()
        self.store = self.server.store
        self.authenticated: set[str] = set()
        self.enterContext(patch.object(credentials, "default_credentials_path",
                                       side_effect=lambda path=None: path or self.credentials_path))
        self.enterContext(patch.object(cli_registry, "_SCAN_CACHE", {}))
        self.enterContext(patch.object(cli_registry, "resolve_cli_binary", side_effect=lambda binary: binary))
        self.enterContext(patch.object(cli_registry, "_probe", side_effect=self._probe_driver))
        self.rescan = self.enterContext(patch.object(cli_registry, "rescan_drivers", wraps=cli_registry.rescan_drivers))
        self.enterContext(patch.object(cli, "_spawn_detached_daemon", self.fake_spawner))
        self.enterContext(patch.object(mcp_server, "_spawn_detached_daemon", self.fake_spawner))

    def _probe_driver(self, binary: str, argv: list[str], **_: Any) -> tuple[int, str]:
        if argv == ["--version"]:
            return 0, "1.0"
        return (0, "") if binary in self.authenticated else (1, "Not logged in")

    def _run(self) -> str:
        return self.store.create_run(self.repo, self.repo / "RFC.md")

    def _open_auth(self, run_id: str, provider: str, task_id: str | None = None) -> str:
        return self.store.open_decision(
            run_id, "general", "M1" if task_id else None, task_id, None,
            reason="auth_expired", details={"provider": provider},
        )

    def _web_resolve(self, run_id: str, **body: Any) -> tuple[int, dict[str, Any]]:
        status, _, payload = self.send_json(f"/api/runs/{run_id}/resolve", {"decision": "approve", **body})
        return status, payload

    def _cli_resolve(self, run_id: str, decision: str = "approve", decision_id: str | None = None,
                     idempotency_key: str | None = None) -> tuple[int, str]:
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as stderr:
            status = cli.main(["resolve", "--repo", str(self.repo), "--run-id", run_id, "--decision", decision,
                               "--resume", *(["--decision-id", decision_id] if decision_id else []),
                               *(["--idempotency-key", idempotency_key] if idempotency_key else [])])
        return status, stderr.getvalue()

    def _mcp_resolve(self, run_id: str, decision: str = "approve", decision_id: str | None = None,
                     idempotency_key: str | None = None) -> tuple[bool, str]:
        reply = mcp_server.VibeBatonMCPServer(self.repo).handle_request({
            "jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
                "name": "baton_resolve", "arguments": {
                    "run_id": run_id, "decision": decision, **({"decision_id": decision_id} if decision_id else {}),
                    **({"idempotency_key": idempotency_key} if idempotency_key else {}),
                },
            },
        })
        self.assertIsNotNone(reply)
        result = reply["result"]
        return result["isError"], result["content"][0]["text"]

    def _assert_driver_scopes(self, *driver_ids: str) -> None:
        self.assertEqual([tuple(call.args[0]) for call in self.rescan.call_args_list], [(name,) for name in driver_ids])
        self.rescan.reset_mock()

    def _assert_waiting(self, run_id: str, *decision_ids: str) -> None:
        self.assertEqual(self.store.get_run(run_id)["status"], RunStatus.WAITING_HUMAN)
        self.assertEqual([row["decision_id"] for row in self.store.list_open_decisions(run_id)], list(decision_ids))
        self.assertEqual(self.spawn_calls, [])

    def _assert_resumed(self, run_id: str) -> None:
        self.assertEqual(self.store.get_run(run_id)["status"], RunStatus.RUNNING)
        self.assertEqual(self.store.list_open_decisions(run_id), [])
        self.assertEqual(self.spawn_calls, [(self.repo, self.config_path, run_id)])

    def test_golden_example_web_approval_rescans_only_the_selected_decision(self) -> None:
        run_id = self._run()
        sibling = self._open_auth(run_id, "claude_sub")
        selected = self._open_auth(run_id, _PRIMARY)
        self.store.log_event(
            run_id, "human_attention_required",
            payload={**_AUTH_DETAILS, "category": "waiting_human", "provider": "claude_sub"},
        )
        request = {"decision_id": selected, "idempotency_key": "approve-codex"}

        self.assertEqual(self._web_resolve(run_id, **request), (409, {
            "code": "PROVIDER_STILL_NOT_READY", "provider": _PRIMARY, "reason": "not_authenticated",
            "login_cmd": "codex login", "api_key_env": None,
        }))
        self._assert_driver_scopes("codex")
        self._assert_waiting(run_id, sibling, selected)
        self.assertEqual(_events(self.store, run_id, "human_decision"), [])

        self.authenticated.add("codex")
        approved = self._web_resolve(run_id, **request)
        self.assertEqual(approved, (200, {"decision": "approve", "run_id": run_id, "daemon_pid": None}))
        self._assert_driver_scopes("codex")
        self._assert_waiting(run_id, sibling)
        self.assertEqual(self._web_resolve(run_id, **request), approved)
        self._assert_driver_scopes()

        self.authenticated.add("claude")
        self.assertEqual(self._web_resolve(run_id, decision_id=sibling)[0], 200)
        self._assert_driver_scopes("claude")
        self._assert_resumed(run_id)

    def test_legacy_web_approval_uses_the_task_selector(self) -> None:
        run_id = self._run()
        self.store.register_plan(run_id, PlanDAG("v1", "M", [MilestoneSpec("M1", "Checks", tasks=[
            TaskSpec("M1-T1", "First task"), TaskSpec("M1-T2", "Second task"),
        ])]))
        sibling = self._open_auth(run_id, "claude_sub", "M1-T1")
        selected = self._open_auth(run_id, _PRIMARY, "M1-T2")

        status, payload = self._web_resolve(run_id)
        self.assertEqual((status, payload.get("code")), (409, "RUN_STATE_CONFLICT"))
        self._assert_driver_scopes()
        self._assert_waiting(run_id, sibling, selected)

        status, payload = self._web_resolve(run_id, task_id="M1-T2", choice="approve")
        self.assertEqual((status, payload["provider"]), (409, _PRIMARY))
        self._assert_driver_scopes("codex")
        self._assert_waiting(run_id, sibling, selected)

        self.authenticated.add("codex")
        self.assertEqual(self._web_resolve(run_id, task_id="M1-T2", choice="approve")[0], 200)
        self._assert_driver_scopes("codex")
        self._assert_waiting(run_id, sibling)
        self.assertEqual(self.store.get_task(run_id, "M1-T2")["status"], TaskStatus.PENDING)

    def test_web_auth_approval_keeps_decision_until_executor_exits(self) -> None:
        run_id = self._run()
        token = self.store.claim_run_execution(run_id)
        self.addCleanup(self.store.release_run_execution, run_id, token)
        decision_id = self._open_auth(run_id, _PRIMARY)
        self.authenticated.add("codex")
        request = {"decision_id": decision_id, "idempotency_key": "resume-after-exit"}

        with patch("vibebaton.web_server._EXECUTOR_EXIT_WAIT_SEC", 0):
            status, payload = self._web_resolve(run_id, **request)
        self.assertEqual((status, payload.get("code")), (409, "RUN_BUSY"))
        self._assert_waiting(run_id, decision_id)
        self.assertEqual(_events(self.store, run_id, "human_decision"), [])

        self.store.release_run_execution(run_id, token)
        self.assertEqual(self._web_resolve(run_id, **request)[0], 200)
        self._assert_resumed(run_id)

    def test_inbox_and_briefing_list_every_open_decision(self) -> None:
        run_id = self._run()
        self.store.register_plan(run_id, PlanDAG("v1", "M", [MilestoneSpec("M1", "Checks", tasks=[
            TaskSpec("M1-T1", "First task"), TaskSpec("M1-T2", "Second task"),
        ])]))
        self.assertEqual(self.send_json("/api/briefing/seen", {})[0], 200)
        claude_details = {**_AUTH_DETAILS, "provider": "claude_sub", "login_cmd": "claude auth login"}
        first = self.store.open_decision(
            run_id, "general", "M1", "M1-T1", None, reason="auth_expired", details=claude_details,
        )
        second = self.store.open_decision(
            run_id, "general", "M1", "M1-T2", None, reason="auth_expired", details=_AUTH_DETAILS,
        )
        # Attention can be deduplicated and still name a previously displayed task.
        self.store.log_event(
            run_id, "human_attention_required", milestone_id="M1", task_id="M1-T1",
            payload={"category": "waiting_human", **_AUTH_DETAILS},
        )

        def waiting_items() -> dict[str, dict[str, Any]]:
            status, _, inbox = self.get("/api/inbox")
            self.assertEqual(status, 200)
            status, _, briefing = self.get("/api/briefing")
            self.assertEqual(status, 200)
            self.assertEqual(briefing["runs"][0]["waiting"], inbox["items"])
            self.assertEqual(len({item["id"] for item in inbox["items"]}), len(inbox["items"]))
            return {item["decision_id"]: item for item in inbox["items"]}

        items = waiting_items()
        self.assertEqual(set(items), {first, second})
        for decision_id, task_id, details in ((first, "M1-T1", claude_details), (second, "M1-T2", _AUTH_DETAILS)):
            item = items[decision_id]
            self.assertEqual(item["target"], {"stage": "build", "milestone_id": "M1", "task_id": task_id})
            self.assertEqual({key: item[key] for key in details}, details)

        self.authenticated.add("claude")
        self.assertEqual(self._web_resolve(run_id, decision_id=first)[0], 200)
        self._assert_waiting(run_id, second)
        self.assertEqual(set(waiting_items()), {second})

        third = self.store.open_decision(run_id, "general", "M1", "M1-T1", None, prompt="Approve the change?")
        fourth = self.store.open_decision(run_id, "general", "M1", "M1-T1", None, prompt="Drop the old case?")
        items = waiting_items()
        self.assertEqual(set(items), {second, third, fourth})
        self.assertEqual([items[key]["message"] for key in (third, fourth)], ["Approve the change?", "Drop the old case?"])
        self.assertEqual(items[third]["target"]["task_id"], "M1-T1")
        self.assertTrue(items[third].keys().isdisjoint(_AUTH_DETAILS))

        # Two questions about one task: naming only the task must not answer both.
        status, refused = self._web_resolve(run_id, task_id="M1-T1")
        self.assertEqual(status, 409)
        self.assertIn(third, refused["error"])
        self.assertIn(fourth, refused["error"])
        self.assertEqual({row["decision_id"] for row in self.store.list_open_decisions(run_id)}, {second, third, fourth})
        # Each decision carries its own question, however many events have come since.
        detail = self.get(f"/api/runs/{run_id}")[2]
        self.assertEqual({row["decision_id"]: row["prompt"] for row in detail["open_decisions"] if row["decision_id"] != second},
                         {third: "Approve the change?", fourth: "Drop the old case?"})

    def test_web_http_approval_checks_key_presence_without_scanning_drivers(self) -> None:
        run_id = self._run()
        selected = self._open_auth(run_id, "gemini_http")

        self.assertEqual(self._web_resolve(run_id), (409, {
            "code": "PROVIDER_STILL_NOT_READY", "provider": "gemini_http", "reason": "missing_key",
            "login_cmd": None, "api_key_env": "GEMINI_API_KEY",
        }))
        self._assert_waiting(run_id, selected)

        credentials.save_credentials({"GEMINI_API_KEY": "fixture-key"}, self.credentials_path)
        self.assertEqual(self._web_resolve(run_id)[0], 200)
        self._assert_driver_scopes()
        self._assert_resumed(run_id)

    def test_web_replay_without_an_id_does_not_check_a_new_decision(self) -> None:
        entries = ((self._web_resolve, 200), (self._cli_resolve, 0), (self._mcp_resolve, False))
        for origin, ok in entries:
            modes = (False,) if origin == self._web_resolve else (False, True)
            for legacy in modes:
                with self.subTest(origin=origin.__name__, legacy=legacy):
                    run_id = self._run()
                    self.rescan.reset_mock()
                    self.spawn_calls.clear()
                    self.authenticated = {"codex"}
                    if legacy:
                        self.store.update_run_status(run_id, RunStatus.WAITING_HUMAN)
                        expected = ()
                    else:
                        self._open_auth(run_id, _PRIMARY)
                        expected = ("codex",)
                    approved = origin(run_id, idempotency_key="implicit-codex")
                    self.assertEqual(approved[0], ok)
                    self._assert_driver_scopes(*expected)

                    sibling = self._open_auth(run_id, "claude_sub")
                    for replay, success in entries:
                        first = replay(run_id, idempotency_key="implicit-codex")
                        self.assertEqual(first[0], success)
                        self.assertEqual(replay(run_id, idempotency_key="implicit-codex"), first)
                        if replay == origin:
                            self.assertEqual(first, approved)
                    self._assert_driver_scopes()
                    self.assertEqual([row["decision_id"] for row in self.store.list_open_decisions(run_id)], [sibling])
                    self.assertEqual(len(_events(self.store, run_id, "human_decision")), 1)
                    self.assertEqual(len(self.spawn_calls), 1)
                    self.authenticated.add("claude")
                    self.assertEqual(origin(run_id, idempotency_key="next")[0], ok)
                    self._assert_driver_scopes("claude")
                    self.assertFalse(self.store.list_open_decisions(run_id))
                    self.assertEqual(len(self.spawn_calls), 2)

    def test_cli_and_mcp_must_name_one_of_several_open_decisions(self) -> None:
        for resolve, ok, rejected in ((self._cli_resolve, 0, 1), (self._mcp_resolve, False, True)):
            with self.subTest(entry=resolve.__name__):
                run_id = self._run()
                codex = self._open_auth(run_id, _PRIMARY)
                claude = self._open_auth(run_id, "claude_sub")
                question = self.store.open_decision(run_id, "general", None, None, None, prompt="Drop the old case?")

                for decision in ("approve", "reject"):
                    status, message = resolve(run_id, decision)
                    self.assertEqual(status, rejected)
                    for listed in (codex, claude, question, "Drop the old case?"):
                        self.assertIn(listed, message)
                self._assert_driver_scopes()
                self._assert_waiting(run_id, codex, claude, question)
                self.assertEqual(_events(self.store, run_id, "human_decision"), [])

                # Only the named decision's provider has to be ready.
                status, message = resolve(run_id, decision_id=codex)
                self.assertEqual(status, rejected)
                self.assertIn("codex login", message)
                self.assertNotIn("claude auth login", message)
                self._assert_driver_scopes("codex")
                self.authenticated.add("codex")
                self.assertEqual(resolve(run_id, decision_id=codex)[0], ok)
                self._assert_driver_scopes("codex")
                self._assert_waiting(run_id, claude, question)

                self.assertEqual(resolve(run_id, decision_id=question)[0], ok)
                self._assert_driver_scopes()
                self._assert_waiting(run_id, claude)

                # The last one left needs no ID.
                self.assertEqual(resolve(run_id)[0], rejected)
                self.authenticated.add("claude")
                self.assertEqual(resolve(run_id)[0], ok)
                self._assert_driver_scopes("claude", "claude")
                self._assert_resumed(run_id)
                self.authenticated.clear()
                self.spawn_calls.clear()

    def test_ordinary_approvals_and_auth_rejections_skip_rescan(self) -> None:
        for resolve, ok in ((self._web_resolve, 200), (self._cli_resolve, 0), (self._mcp_resolve, False)):
            with self.subTest(entry=resolve.__name__):
                run_id = self._run()
                self.store.open_decision(run_id, "general", None, None, None)
                self.assertEqual(resolve(run_id)[0], ok)
                self._assert_resumed(run_id)
                self.spawn_calls.clear()

                run_id = self._run()
                self._open_auth(run_id, _PRIMARY)
                self.assertEqual(resolve(run_id, decision="reject")[0], ok)
                self.assertEqual(self.store.get_run(run_id)["status"], RunStatus.PAUSED)
                self.assertEqual(self.store.list_open_decisions(run_id), [])
                self.assertEqual(self.spawn_calls, [])
        self._assert_driver_scopes()
