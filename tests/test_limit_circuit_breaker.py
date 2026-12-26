"""Red-first contract tests for Studio Workbench Phase 7 — Milestone 1: Metering and the Breaker.

Covers:
1. ``vibebaton.config``: ``LimitSettings``, ``BatonConfig.limits``, TOML/dict parsing & validation.
2. ``vibebaton.report.compute_run_limit_state``: pure deterministic metering, baseline, and pause rules.
3. ``vibebaton.engine.OrchestrationEngine``: ``limits_in_force``, circuit breaker, concurrency, pause/resume.
4. ``vibebaton.report``: ``compute_run_telemetry`` attention, ``derive_inbox``, and ``derive_briefing``.
"""

from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

# An editable install can point at the main checkout rather than this worktree.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from tests import repair_fixtures as fx
from tests.lineage_fixtures import LineageFixture
from vibebaton import config as config_module
from vibebaton.cli_runner import CLIResult
from vibebaton.config import BatonConfig, HotReloadConfig, parse_config_dict
from vibebaton.db import StateStore
from vibebaton.engine import OrchestrationEngine
from vibebaton.report import compute_run_telemetry, derive_briefing, derive_inbox
from vibebaton.schemas import MilestoneSpec, PlanDAG, RunStatus, TaskSpec

EXAMPLE_CONFIG = Path(__file__).resolve().parents[1] / "baton.example.toml"
ROLES = (
    "tactical_planner",
    "critical_executor",
    "bulk_worker",
    "micro_orchestrator",
    "milestone_reviewer",
    "brainstorm_and_final_gate",
)
EXPECTED_BRIEFING_COUNT_KEYS = frozenset(
    {
        "run_completed",
        "run_failed",
        "run_paused",
        "run_resumed",
        "milestones_passed",
        "milestones_rejected",
        "tasks_passed",
        "tasks_failed",
        "tasks_escalated",
        "gate_passed",
        "gate_failed",
        "decisions_resolved",
        "diagnoses",
        "failure_actions",
        "failure_actions_auto",
        "diagnosis_activity",
        "plan_lint_warnings",
        "other",
    }
)
FORBIDDEN_FAILURE_EVENTS = frozenset(
    {"task_exec_error", "run_exception", "milestone_rejected", "merge_conflict_failed"}
)


def _compute_run_limit_state(events: list[dict[str, Any]]) -> dict[str, Any]:
    from vibebaton.report import compute_run_limit_state

    return compute_run_limit_state(events)


def _base_config_dict(limits: Any = None) -> dict[str, Any]:
    raw: dict[str, Any] = {
        "daemon": {"base_branch": "main", "dev_branch": "dev", "prevent_sleep_windows": False},
        "notifications": {"enabled": False},
        "pricing": {"auto_sync": False},
        "policies": {"auto_resolve_merge_conflicts": False},
        "providers": {"fake": {"command": [sys.executable, "-c", "pass"], "max_concurrency": 2}},
        "roles": {role: {"provider": "fake", "model": "fake-model"} for role in ROLES},
    }
    if limits is not None:
        raw["limits"] = limits
    return raw


def _format_toml_limits(
    *,
    max_invocations: int | None = None,
    max_model_minutes: float | int | None = None,
    max_reported_cost_usd: float | int | None = None,
) -> str:
    lines = [
        "[daemon]",
        'base_branch = "main"',
        'dev_branch = "dev"',
        "prevent_sleep_windows = false",
        "",
        "[notifications]",
        "enabled = false",
        "",
        "[pricing]",
        "auto_sync = false",
        "",
        "[policies]",
        "auto_resolve_merge_conflicts = false",
        "",
        "[providers.fake]",
        'type = "cli"',
        "max_concurrency = 2",
        f'command = ["{sys.executable.replace(chr(92), chr(92) * 2)}", "-c", "pass", "{{model}}"]',
        "",
    ]
    for role in ROLES:
        lines.extend([f"[roles.{role}]", 'provider = "fake"', 'model = "fake-model"', ""])
    limit_entries: list[str] = []
    if max_invocations is not None:
        limit_entries.append(f"max_invocations = {max_invocations}")
    if max_model_minutes is not None:
        limit_entries.append(f"max_model_minutes = {max_model_minutes}")
    if max_reported_cost_usd is not None:
        limit_entries.append(f"max_reported_cost_usd = {max_reported_cost_usd}")
    if limit_entries:
        lines.append("[limits]")
        lines.extend(limit_entries)
        lines.append("")
    return "\n".join(lines)


def _event(
    event_id: int,
    kind: str,
    *,
    actor: str = "engine",
    task_id: str | None = None,
    milestone_id: str | None = None,
    message: str = "",
    payload: dict[str, Any] | None = None,
    created_at: float | None = None,
) -> dict[str, Any]:
    return {
        "id": event_id,
        "run_id": "run-test",
        "task_id": task_id,
        "milestone_id": milestone_id,
        "kind": kind,
        "actor": actor,
        "message": message,
        "payload_json": json.dumps(payload or {}, ensure_ascii=False),
        "created_at": 1000.0 + event_id if created_at is None else created_at,
    }


def _single_task_plan(*, reviewer_role: str | None = "micro_orchestrator") -> dict[str, Any]:
    return {
        "rfc_version": "v1",
        "complexity_tier": "S",
        "summary": "Single task plan",
        "milestones": [
            {
                "id": "M1",
                "title": "Milestone 1",
                "reviewer_role": "milestone_reviewer",
                "gate_commands": [],
                "tasks": [
                    {
                        "id": "T1",
                        "title": "Implement feature",
                        "tier": "routine",
                        "assignee_role": "bulk_worker",
                        "reviewer_role": reviewer_role,
                        "depends_on": [],
                        "allowed_paths": ["out/**"],
                    }
                ],
            }
        ],
    }


class TestLimitConfig(unittest.TestCase):
    """Contract tests for LimitSettings and BatonConfig.limits parsing/validation."""

    def test_limit_settings_defaults_and_has_any_limit(self) -> None:
        LimitSettings = config_module.LimitSettings
        default = LimitSettings()
        self.assertEqual(default.max_invocations, 0)
        self.assertEqual(default.max_model_minutes, 0.0)
        self.assertEqual(default.max_reported_cost_usd, 0.0)
        self.assertIs(default.has_any_limit, False)

        self.assertIs(LimitSettings(max_invocations=1).has_any_limit, True)
        self.assertIs(LimitSettings(max_model_minutes=0.05).has_any_limit, True)
        self.assertIs(LimitSettings(max_reported_cost_usd=0.01).has_any_limit, True)
        self.assertIs(LimitSettings(0, 0.0, 0.0).has_any_limit, False)

        cfg = BatonConfig(daemon=config_module.DaemonSettings(), policies=config_module.PolicySettings(),
                          providers={}, roles={})
        self.assertEqual(cfg.limits, LimitSettings(0, 0.0, 0.0))
        self.assertIs(cfg.limits.has_any_limit, False)

    def test_parse_config_dict_and_example_toml_without_limits(self) -> None:
        LimitSettings = config_module.LimitSettings
        for raw in (
            _base_config_dict(),
            _base_config_dict({}),
            _base_config_dict({"max_invocations": 0, "max_model_minutes": 0.0, "max_reported_cost_usd": 0}),
        ):
            with self.subTest(limits=raw.get("limits")):
                cfg = parse_config_dict(raw)
                self.assertEqual(cfg.limits, LimitSettings(0, 0.0, 0.0))
                self.assertIs(cfg.limits.has_any_limit, False)

        example_cfg = HotReloadConfig(EXAMPLE_CONFIG).current
        self.assertEqual(example_cfg.limits, LimitSettings(0, 0.0, 0.0))
        self.assertIs(example_cfg.limits.has_any_limit, False)

    def test_parse_config_dict_accepts_valid_limits_and_whole_ints_as_floats(self) -> None:
        cfg = parse_config_dict(_base_config_dict({
            "max_invocations": 25,
            "max_model_minutes": 5,
            "max_reported_cost_usd": 2,
        }))
        self.assertEqual(cfg.limits.max_invocations, 25)
        self.assertEqual(cfg.limits.max_model_minutes, 5.0)
        self.assertEqual(cfg.limits.max_reported_cost_usd, 2.0)
        self.assertIs(type(cfg.limits.max_model_minutes), float)
        self.assertIs(type(cfg.limits.max_reported_cost_usd), float)
        self.assertIs(cfg.limits.has_any_limit, True)

        with tempfile.TemporaryDirectory() as tmp:
            toml_path = Path(tmp) / "baton.toml"
            toml_path.write_text(
                _format_toml_limits(max_invocations=10, max_model_minutes=1.5, max_reported_cost_usd=0.25),
                encoding="utf-8",
            )
            toml_cfg = HotReloadConfig(toml_path).current
            self.assertEqual(toml_cfg.limits.max_invocations, 10)
            self.assertAlmostEqual(toml_cfg.limits.max_model_minutes, 1.5)
            self.assertAlmostEqual(toml_cfg.limits.max_reported_cost_usd, 0.25)
            self.assertIs(toml_cfg.limits.has_any_limit, True)

    def test_parse_config_dict_rejects_non_mapping_and_unknown_keys(self) -> None:
        for bad_limits in ("bad", [1], 42):
            with self.subTest(bad_limits=bad_limits):
                with self.assertRaisesRegex(ValueError, "limits"):
                    parse_config_dict(_base_config_dict(bad_limits))

        for bad_key in ("max_tokens", "max_invocation"):
            with self.subTest(bad_key=bad_key):
                with self.assertRaisesRegex(ValueError, rf"limits\.{bad_key}"):
                    parse_config_dict(_base_config_dict({bad_key: 10}))

    def test_parse_config_dict_rejects_invalid_limit_values(self) -> None:
        for bad_invocations in (-1, True, False, 1.5, 1.0, "5", [1]):
            with self.subTest(field="max_invocations", value=bad_invocations):
                with self.assertRaisesRegex(ValueError, r"limits\.max_invocations"):
                    parse_config_dict(_base_config_dict({"max_invocations": bad_invocations}))

        for field in ("max_model_minutes", "max_reported_cost_usd"):
            for bad_float in (-0.1, True, False, float("nan"), float("inf"), float("-inf"), "1.5", []):
                with self.subTest(field=field, value=bad_float):
                    with self.assertRaisesRegex(ValueError, rf"limits\.{field}"):
                        parse_config_dict(_base_config_dict({field: bad_float}))


class TestComputeRunLimitState(unittest.TestCase):
    """Contract tests for pure deterministic compute_run_limit_state(events)."""

    def test_empty_and_zero_limits_events_return_default_state(self) -> None:
        empty_state = _compute_run_limit_state([])
        self.assertEqual(
            empty_state,
            {
                "had_limits_event": False,
                "limits": None,
                "limits_event_id": 0,
                "baseline_event_id": 0,
                "usage": {
                    "invocations": 0,
                    "model_duration_sec": 0.0,
                    "model_minutes": 0.0,
                    "reported_cost_usd": 0.0,
                    "unreported_cost_invocations": 0,
                },
                "reached": None,
                "limit_pause": None,
            },
        )

        events = [
            _event(1, "limits_in_force", payload={
                "max_invocations": 0, "max_model_minutes": 0.0, "max_reported_cost_usd": 0.0, "reason": "start",
            }),
            _event(2, "role_invoked", actor="bulk_worker:fake-model", task_id="T1"),
            _event(3, "role_completed", actor="bulk_worker:fake-model", task_id="T1",
                   payload={"duration_sec": 30.0, "cost_usd": 0.5}),
        ]
        snapshot = json.dumps(events)
        state = _compute_run_limit_state(events)
        self.assertEqual(json.dumps(events), snapshot)
        self.assertIs(state["had_limits_event"], True)
        self.assertIsNone(state["limits"])
        self.assertEqual(state["limits_event_id"], 1)
        self.assertEqual(state["baseline_event_id"], 0)
        self.assertEqual(state["usage"]["invocations"], 1)
        self.assertEqual(state["usage"]["model_duration_sec"], 30.0)
        self.assertEqual(state["usage"]["reported_cost_usd"], 0.5)
        self.assertIsNone(state["reached"])
        self.assertIsNone(state["limit_pause"])
        self.assertEqual(_compute_run_limit_state(events), state)

    def test_minute_limit_compares_exact_seconds_before_display_rounding(self) -> None:
        for minutes, durations, reached in ((1, [13.008, 20.08, 26.912], True), (0.13, [7.8], True),
                                            (0.13, [7.7999], False)):
            events = [_event(1, "limits_in_force", payload={"max_model_minutes": minutes})]
            events.extend(_event(i, "role_completed", payload={"duration_sec": d}) for i, d in enumerate(durations, 2))
            self.assertEqual(bool(_compute_run_limit_state(events)["reached"]), reached, durations)

    def test_usage_counts_inflight_completed_unreported_cost_and_panel_events(self) -> None:
        events = [
            _event(1, "limits_in_force", payload={
                "max_invocations": 10, "max_model_minutes": 5.0, "max_reported_cost_usd": 2.0, "reason": "start",
            }),
            # Completed call #1 with exact cost and sub-millisecond duration rounding
            _event(2, "role_invoked", actor="bulk_worker:m1", task_id="T1"),
            _event(3, "role_completed", actor="bulk_worker:m1", task_id="T1", payload={
                "duration_sec": 30.1234, "prompt_tokens": 100, "completion_tokens": 50, "cost_usd": 0.125,
            }),
            # Completed call #2 with tokens (known model) but NO cost_usd -> NO pricing-table guess
            _event(4, "role_invoked", actor="bulk_worker:gpt-4o-mini", task_id="T2"),
            _event(5, "role_completed", actor="bulk_worker:gpt-4o-mini", task_id="T2", payload={
                "model": "gpt-4o-mini", "duration_sec": 15.0, "prompt_tokens": 1000, "completion_tokens": 500,
            }),
            # Completed call #3 with invalid cost_usd values -> counted as unreported
            _event(6, "role_invoked", actor="bulk_worker:m1", task_id="T3"),
            _event(7, "role_completed", actor="bulk_worker:m1", task_id="T3", payload={
                "duration_sec": 5.0, "cost_usd": None,
            }),
            _event(8, "role_invoked", actor="bulk_worker:m1", task_id="T4"),
            _event(9, "role_completed", actor="bulk_worker:m1", task_id="T4", payload={
                "duration_sec": 5.0, "cost_usd": -0.25,
            }),
            # Panel events: reported cost contributes, missing cost increments unreported_cost_invocations
            _event(10, "panel_member_completed", actor="panel:ux", payload={"cost_usd": 0.25}),
            _event(11, "panel_synthesized", actor="panel:synth", payload={"tokens_in": 400, "tokens_out": 200}),
            # In-flight invocation #5 without role_completed
            _event(12, "role_invoked", actor="critical_executor:m2", task_id="T5"),
        ]
        state = _compute_run_limit_state(events)
        self.assertEqual(state["limits"], {
            "max_invocations": 10, "max_model_minutes": 5.0, "max_reported_cost_usd": 2.0,
        })
        self.assertEqual(state["usage"], {
            "invocations": 5,
            "model_duration_sec": 55.123,
            "model_minutes": round(55.123 / 60.0, 4),
            "reported_cost_usd": 0.375,
            "unreported_cost_invocations": 4,
        })
        self.assertIsNone(state["reached"])
        self.assertIsNone(state["limit_pause"])

    def test_baseline_and_limit_pause_lifecycle_across_limit_and_human_pauses(self) -> None:
        base_events = [
            _event(1, "limits_in_force", payload={
                "max_invocations": 2, "max_model_minutes": 0.0, "max_reported_cost_usd": 0.0, "reason": "start",
            }),
            _event(2, "role_invoked", actor="a:m", task_id="T1"),
            _event(3, "role_completed", actor="a:m", task_id="T1", payload={"duration_sec": 1.0, "cost_usd": 0.1}),
            _event(4, "role_invoked", actor="a:m", task_id="T2"),
            _event(5, "role_completed", actor="a:m", task_id="T2", payload={"duration_sec": 1.0, "cost_usd": 0.1}),
            _event(6, "limit_reached", message="Reached max_invocations (2 of 2 invocations)", payload={
                "limit": "max_invocations",
                "limit_value": 2,
                "measured_value": 2,
                "unit": "invocations",
                "limits": {"max_invocations": 2, "max_model_minutes": 0.0, "max_reported_cost_usd": 0.0},
                "usage": {
                    "invocations": 2,
                    "model_duration_sec": 2.0,
                    "model_minutes": round(2.0 / 60.0, 4),
                    "reported_cost_usd": 0.2,
                    "unreported_cost_invocations": 0,
                },
                "baseline_event_id": 0,
            }),
        ]

        # While still paused on limit_reached, baseline stays 0 and limit_pause is populated.
        paused_state = _compute_run_limit_state(base_events)
        self.assertEqual(paused_state["baseline_event_id"], 0)
        self.assertEqual(paused_state["usage"]["invocations"], 2)
        self.assertEqual(paused_state["reached"], {
            "limit": "max_invocations", "limit_value": 2, "measured_value": 2, "unit": "invocations",
        })
        self.assertIsNotNone(paused_state["limit_pause"])
        assert paused_state["limit_pause"] is not None
        self.assertEqual(paused_state["limit_pause"]["event_id"], 6)
        self.assertEqual(paused_state["limit_pause"]["limit"], "max_invocations")
        self.assertEqual(paused_state["limit_pause"]["limit_value"], 2)
        self.assertEqual(paused_state["limit_pause"]["measured_value"], 2)
        self.assertEqual(paused_state["limit_pause"]["unit"], "invocations")
        self.assertEqual(paused_state["limit_pause"]["baseline_event_id"], 0)

        # A run_paused or run_resumed after limit_reached clears limit_pause even before limits_in_force.
        for clearing_kind in ("run_paused", "run_resumed"):
            cleared = _compute_run_limit_state([*base_events, _event(7, clearing_kind)])
            self.assertIsNone(cleared["limit_pause"])

        # Resuming logs limits_in_force -> advances baseline_event_id to 8 and resets usage.
        resumed_events = [
            *base_events,
            _event(7, "run_resumed"),
            _event(8, "limits_in_force", payload={
                "max_invocations": 2, "max_model_minutes": 0.0, "max_reported_cost_usd": 0.0, "reason": "resume",
            }),
            _event(9, "role_invoked", actor="a:m", task_id="T3"),
            _event(10, "role_completed", actor="a:m", task_id="T3", payload={"duration_sec": 2.0, "cost_usd": 0.3}),
        ]
        resumed_state = _compute_run_limit_state(resumed_events)
        self.assertEqual(resumed_state["baseline_event_id"], 8)
        self.assertEqual(resumed_state["usage"]["invocations"], 1)
        self.assertIsNone(resumed_state["reached"])
        self.assertIsNone(resumed_state["limit_pause"])

        # A subsequent human pause + resume (without limit_reached) must NOT advance baseline_event_id!
        human_pause_events = [
            *resumed_events,
            _event(11, "run_paused", actor="human", message="Paused by human"),
            _event(12, "run_resumed", actor="human", message="Resumed by human"),
            _event(13, "limits_in_force", payload={
                "max_invocations": 2, "max_model_minutes": 0.0, "max_reported_cost_usd": 0.0, "reason": "resume",
            }),
        ]
        after_human = _compute_run_limit_state(human_pause_events)
        self.assertEqual(after_human["limits_event_id"], 13)
        self.assertEqual(after_human["baseline_event_id"], 8)
        self.assertEqual(after_human["usage"]["invocations"], 1)

    def test_compute_run_limit_state_agrees_with_telemetry_billing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            rfc = repo / ".baton" / "00_RFC.md"
            rfc.parent.mkdir(parents=True, exist_ok=True)
            rfc.write_text("# Billing Parity\n", encoding="utf-8")
            store = StateStore(repo / ".baton" / "state.sqlite")
            run_id = store.create_run(repo, rfc, run_id="run-billing-parity")
            store.update_run_status(run_id, RunStatus.RUNNING)
            store.log_event(run_id, "limits_in_force", payload={
                "max_invocations": 10, "max_model_minutes": 10.0, "max_reported_cost_usd": 10.0, "reason": "start",
            })
            for idx, cost in enumerate((0.123456, 0.25), start=1):
                store.log_event(run_id, "role_invoked", actor="bulk_worker:fake-model", task_id=f"T{idx}")
                store.log_event(run_id, "role_completed", actor="bulk_worker:fake-model", task_id=f"T{idx}", payload={
                    "role": "bulk_worker", "provider": "fake", "model": "fake-model",
                    "duration_sec": 12.5, "prompt_tokens": 100, "completion_tokens": 50, "cost_usd": cost,
                })
            events = store.get_events(run_id, limit=-1)
            limit_state = _compute_run_limit_state(events)
            telemetry = compute_run_telemetry(store, run_id)

            self.assertEqual(limit_state["baseline_event_id"], 0)
            self.assertEqual(limit_state["usage"]["invocations"], telemetry["billing"]["total_calls"])
            self.assertEqual(
                limit_state["usage"]["reported_cost_usd"],
                telemetry["billing"]["total_cost_usd"] or 0.0,
            )


class TestEngineLimitCircuitBreaker(unittest.IsolatedAsyncioTestCase):
    """Integration tests for OrchestrationEngine metering & circuit breaker."""

    def setUp(self) -> None:
        self.fixture = LineageFixture()
        self.addCleanup(self.fixture.cleanup)
        self.repo = self.fixture.repo
        baton = self.repo / ".baton"
        baton.mkdir()
        self.rfc = baton / "00_RFC.md"
        self.rfc.write_text("# Limit Breaker Test RFC\n\nImplement the requested file.\n\n## Verification & Acceptance Criteria\n1. Create the requested output.\n", encoding="utf-8")
        self.config_path = self.fixture.root / "baton.toml"
        self.config_path.write_text(_format_toml_limits(), encoding="utf-8")
        self.store = StateStore(baton / "state.sqlite")
        self.config_loader = HotReloadConfig(self.config_path)
        self.engine = OrchestrationEngine(self.repo, self.config_loader, self.store)
        self.enterContext(patch("vibebaton.engine.pricing.trigger_background_pricing_sync"))

        self.invocations: list[tuple[str, str]] = []
        self.plan_payload: dict[str, Any] = _single_task_plan()
        self.invoke_hook: Any = None
        self.enterContext(patch("vibebaton.engine.invoke_provider", side_effect=self._fake_invoke_provider))

    def _write_limits(
        self,
        *,
        max_invocations: int | None = None,
        max_model_minutes: float | int | None = None,
        max_reported_cost_usd: float | int | None = None,
    ) -> None:
        self.config_path.write_text(
            _format_toml_limits(
                max_invocations=max_invocations,
                max_model_minutes=max_model_minutes,
                max_reported_cost_usd=max_reported_cost_usd,
            ),
            encoding="utf-8",
        )

    async def _fake_invoke_provider(self, provider: Any, **kwargs: Any) -> CLIResult:
        extra_env = kwargs.get("extra_env") or {}
        role = str(extra_env.get("VIBEBATON_ROLE") or "")
        task_id = str(extra_env.get("VIBEBATON_TASK_ID") or "")
        cwd = Path(kwargs["cwd"])
        call_index = len(self.invocations) + 1
        self.invocations.append((role, task_id))

        duration_sec = 0.1
        cost_usd: float | None = 0.05
        prompt_tokens = 100
        completion_tokens = 50
        if self.invoke_hook is not None:
            hook_res = self.invoke_hook(call_index=call_index, role=role, task_id=task_id, cwd=cwd, kwargs=kwargs)
            if asyncio.iscoroutine(hook_res):
                hook_res = await hook_res
            if isinstance(hook_res, dict):
                duration_sec = hook_res.get("duration_sec", duration_sec)
                cost_usd = hook_res.get("cost_usd", cost_usd)
                prompt_tokens = hook_res.get("prompt_tokens", prompt_tokens)
                completion_tokens = hook_res.get("completion_tokens", completion_tokens)

        if role == "tactical_planner":
            stdout = json.dumps(self.plan_payload)
        elif role in ("bulk_worker", "critical_executor"):
            target = cwd / "out" / f"{task_id or 'fix'}_{call_index}.txt"
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(f"done {call_index}\n", encoding="utf-8")
            stdout = "implemented"
        elif role.startswith("panel_"):
            stdout = f"# {role} report"
        else:
            stdout = fx.pass_review(kwargs["prompt"], "Looks good")

        return CLIResult(
            status="ok",
            exit_code=0,
            stdout=stdout,
            stderr="",
            duration_sec=duration_sec,
            command=["fake"],
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            cost_usd=cost_usd,
        )

    def _events(self, run_id: str, kind: str | None = None) -> list[dict[str, Any]]:
        events = self.store.get_events(run_id, limit=-1)
        return events if kind is None else [e for e in events if e["kind"] == kind]

    async def test_lowering_provider_concurrency_counts_calls_already_in_flight(self) -> None:
        entered, release = asyncio.Event(), asyncio.Event()
        async def hold_first(*, call_index, **kwargs):
            if call_index == 1:
                entered.set()
                await release.wait()
        self.invoke_hook = hold_first
        rid = self.store.create_run(self.repo, self.rfc)
        args = dict(run_id=rid, role_name="tactical_planner", prompt="test", workdir=self.repo, model_overrides={})
        first = asyncio.create_task(self.engine._invoke_role(**args, artifact_key="first"))
        await asyncio.wait_for(entered.wait(), timeout=5)
        self.config_path.write_text(_format_toml_limits().replace("max_concurrency = 2", "max_concurrency = 1"), encoding="utf-8")
        self.config_loader.reload(force=True)
        second = asyncio.create_task(self.engine._invoke_role(**args, artifact_key="second"))
        try:
            await asyncio.sleep(0)
            self.assertEqual(len(self.invocations), 1)
        finally:
            release.set()
            await asyncio.wait_for(asyncio.gather(first, second), timeout=5)
        self.assertEqual(len(self.invocations), 2)

    async def test_no_limits_and_zero_limits_record_no_limit_events_and_finish(self) -> None:
        for limits_kwargs in ({}, {"max_invocations": 0, "max_model_minutes": 0.0, "max_reported_cost_usd": 0.0}):
            with self.subTest(limits=limits_kwargs):
                self.invocations.clear()
                self._write_limits(**limits_kwargs)
                run_id = self.engine.create_run(self.rfc)
                status = await self.engine.execute_run(run_id)
                self.assertEqual(status, RunStatus.READY_FOR_FINAL_GATE)
                self.assertEqual(self._events(run_id, "limits_in_force"), [])
                self.assertEqual(self._events(run_id, "limit_reached"), [])
                # Mark terminal so the next subTest can launch in the same repo.
                self.store.update_run_status(run_id, RunStatus.COMPLETED)

    async def test_panel_obeys_each_allowance_and_resumes_from_finished_reports(self) -> None:
        self._write_limits(max_invocations=1)
        run_id = self.engine.create_run(self.rfc, mode="panel")
        for count in range(1, 5):
            status = await (self.engine.execute_run(run_id) if count == 1 else self.engine.resume_run(run_id))
            self.assertEqual(status, RunStatus.PAUSED)
            self.assertEqual(len(self.invocations), count)
            self.assertEqual(len(self._events(run_id, "limit_reached")), count)
            state = _compute_run_limit_state(self._events(run_id))
            self.assertEqual(state["usage"]["invocations"], 1)
            self.assertEqual(state["usage"]["reported_cost_usd"], 0.05)
            self.assertEqual(state["usage"]["model_duration_sec"], 0.1)
        self.assertEqual(len({role for role, _ in self.invocations}), 4)
        self.assertEqual(self.invocations[-1][0], "panel_synthesizer")
        self.assertEqual(len(self._events(run_id, "panel_member_completed")), 3)
        self.assertEqual(len(self._events(run_id, "panel_synthesized")), 1)
        billing = compute_run_telemetry(self.store, run_id)["billing"]
        self.assertEqual(billing["total_calls"], 4)
        self.assertAlmostEqual(billing["total_cost_usd"], 0.20)

    async def test_one_failed_specialist_does_not_consume_every_new_allowance(self) -> None:
        self._write_limits(max_invocations=1)
        run_id = self.engine.create_run(self.rfc, mode="panel")

        async def fail_first(provider, **kwargs):
            result = await self._fake_invoke_provider(provider, **kwargs)
            if self.invocations[-1] == self.invocations[0]:
                result.status = "error"
                result.exit_code = 1
            return result

        with patch("vibebaton.engine.invoke_provider", side_effect=fail_first):
            self.assertEqual(await self.engine.execute_run(run_id), RunStatus.PAUSED)
            self.assertEqual(await self.engine.resume_run(run_id), RunStatus.PAUSED)
        self.assertEqual(len(set(self.invocations)), 2)

    async def test_max_invocations_pauses_before_n_plus_1_and_emits_single_limit_attention(self) -> None:
        # Planner (#1) + task build (#2) succeed; task review (#3) is blocked before dispatch.
        self._write_limits(max_invocations=2)
        run_id = self.engine.create_run(self.rfc)

        status = await self.engine.execute_run(run_id)
        self.assertEqual(status, RunStatus.PAUSED)
        run = self.store.get_run(run_id)
        assert run is not None
        self.assertEqual(run["status"], RunStatus.PAUSED.value)

        invoked = self._events(run_id, "role_invoked")
        self.assertEqual(len(invoked), 2)
        self.assertEqual(len(self.invocations), 2)

        in_force = self._events(run_id, "limits_in_force")
        self.assertEqual(len(in_force), 1)
        self.assertEqual(in_force[0]["actor"], "engine")
        self.assertEqual(json.loads(in_force[0]["payload_json"]), {
            "max_invocations": 2,
            "max_model_minutes": 0.0,
            "max_reported_cost_usd": 0.0,
            "reason": "start",
        })

        reached = self._events(run_id, "limit_reached")
        self.assertEqual(len(reached), 1)
        reached_payload = json.loads(reached[0]["payload_json"])
        self.assertEqual(reached_payload["limit"], "max_invocations")
        self.assertEqual(reached_payload["limit_value"], 2)
        self.assertEqual(reached_payload["measured_value"], 2)
        self.assertEqual(reached_payload["unit"], "invocations")
        self.assertEqual(reached_payload["baseline_event_id"], 0)
        self.assertEqual(reached_payload["limits"]["max_invocations"], 2)
        self.assertEqual(reached_payload["usage"]["invocations"], 2)

        attention = self._events(run_id, "human_attention_required")
        self.assertEqual(len(attention), 1)
        att_payload = json.loads(attention[0]["payload_json"])
        self.assertEqual(att_payload["category"], "paused")
        self.assertEqual(att_payload["severity"], "warning")
        self.assertEqual(att_payload["title"], "Run limit reached")
        self.assertIn("limit", att_payload)
        self.assertNotIn("paused by the user or host", att_payload["message"].lower())

        kinds = {e["kind"] for e in self._events(run_id)}
        self.assertTrue(FORBIDDEN_FAILURE_EVENTS.isdisjoint(kinds))

    async def test_max_invocations_concurrent_ready_tasks_never_exceeds_limit(self) -> None:
        self._write_limits(max_invocations=1)
        plan_file = self.fixture.root / "concurrent_plan.json"
        plan_file.write_text(json.dumps({
            "rfc_version": "v1",
            "complexity_tier": "S",
            "summary": "Two concurrent tasks",
            "milestones": [{
                "id": "M1",
                "title": "Parallel Milestone",
                "reviewer_role": "milestone_reviewer",
                "gate_commands": [],
                "tasks": [
                    {"id": "T1", "title": "Task 1", "tier": "routine", "assignee_role": "bulk_worker",
                     "reviewer_role": None, "depends_on": [], "allowed_paths": ["out/**"]},
                    {"id": "T2", "title": "Task 2", "tier": "routine", "assignee_role": "bulk_worker",
                     "reviewer_role": None, "depends_on": [], "allowed_paths": ["out/**"]},
                ],
            }],
        }), encoding="utf-8")

        async def slow_invoke(**kwargs: Any) -> dict[str, Any]:
            await asyncio.sleep(0.05)
            return {}

        self.invoke_hook = slow_invoke
        run_id = self.engine.create_run(self.rfc, plan_path=plan_file)
        status = await self.engine.execute_run(run_id)

        self.assertEqual(status, RunStatus.PAUSED)
        self.assertEqual(len(self._events(run_id, "role_invoked")), 1)
        self.assertEqual(len(self.invocations), 1)
        self.assertEqual(len(self._events(run_id, "limit_reached")), 1)

    async def test_max_model_minutes_pauses_on_completed_duration_excluding_cooldown(self) -> None:
        # 0.01 minutes = 0.6s model time. Cooldown wait of 1.0s exceeds 0.6s wall clock
        # and must NOT trigger the breaker; only completed invocation duration_sec counts.
        self._write_limits(max_model_minutes=0.01)
        plan_file = self.fixture.root / "time_plan.json"
        plan_file.write_text(json.dumps(_single_task_plan(reviewer_role="micro_orchestrator")), encoding="utf-8")

        def timed_invoke(*, call_index: int, **_: Any) -> dict[str, Any]:
            # Call 1 reports 0.2s (< 0.6s); Call 2 reports 0.5s (total 0.7s >= 0.6s -> blocks Call 3).
            return {"duration_sec": 0.2 if call_index == 1 else 0.5}

        # Start the cooldown at the engine's check right before call 2, so call 2 always waits for it.
        # A deadline set before the run can expire during Git setup on a busy machine, and then no wait is recorded.
        real_cooldown = self.store.get_provider_cooldown
        triggered = False

        def cooldown_before_call_two(provider: str) -> float:
            nonlocal triggered
            if len(self.invocations) == 1 and not triggered:
                triggered = True
                self.store.trigger_provider_cooldown(provider, [1], "rate limited", explicit_wait_sec=1.0)
            return real_cooldown(provider)

        self.enterContext(patch.object(self.store, "get_provider_cooldown", side_effect=cooldown_before_call_two))
        self.invoke_hook = timed_invoke
        run_id = self.engine.create_run(self.rfc, plan_path=plan_file)
        status = await self.engine.execute_run(run_id)

        self.assertEqual(status, RunStatus.PAUSED)
        self.assertEqual(len(self._events(run_id, "quota_cooldown_wait")), 1)
        self.assertEqual(len(self._events(run_id, "role_invoked")), 2)
        [reached] = self._events(run_id, "limit_reached")
        payload = json.loads(reached["payload_json"])
        self.assertEqual(payload["limit"], "max_model_minutes")
        self.assertEqual(payload["limit_value"], 0.01)
        self.assertAlmostEqual(payload["measured_value"], round(0.7 / 60.0, 4), places=4)
        self.assertEqual(payload["unit"], "minutes")

    async def test_max_reported_cost_usd_pauses_and_ignores_unreported_cost(self) -> None:
        self._write_limits(max_reported_cost_usd=1.0)

        def cost_invoke(*, call_index: int, **_: Any) -> dict[str, Any]:
            if call_index == 1:
                # Planner reports tokens only, no cost_usd -> adds $0.00.
                return {"cost_usd": None, "prompt_tokens": 5000, "completion_tokens": 2000}
            if call_index == 2:
                return {"cost_usd": 0.60}
            if call_index == 3:
                return {"cost_usd": 0.50}
            return {"cost_usd": 0.10}

        self.invoke_hook = cost_invoke
        run_id = self.engine.create_run(self.rfc)
        status = await self.engine.execute_run(run_id)

        self.assertEqual(status, RunStatus.PAUSED)
        # Call 1 (planner, unreported), Call 2 (bulk_worker, $0.60), Call 3 (micro_orchestrator, $0.50 -> $1.10)
        # Call 4 (milestone_reviewer) is blocked before dispatch.
        self.assertEqual(len(self._events(run_id, "role_invoked")), 3)
        [reached] = self._events(run_id, "limit_reached")
        payload = json.loads(reached["payload_json"])
        self.assertEqual(payload["limit"], "max_reported_cost_usd")
        self.assertEqual(payload["limit_value"], 1.0)
        self.assertAlmostEqual(payload["measured_value"], 1.1, places=6)
        self.assertEqual(payload["unit"], "usd")
        self.assertEqual(payload["usage"]["unreported_cost_invocations"], 1)

    async def test_mid_run_config_edit_and_reexecute_while_paused_do_not_bypass_limit(self) -> None:
        self._write_limits(max_invocations=1)

        def edit_config_mid_run(*, call_index: int, **_: Any) -> dict[str, Any]:
            if call_index == 1:
                # Mid-run edit to baton.toml must NOT apply until next resume.
                self._write_limits(max_invocations=10)
            return {}

        self.invoke_hook = edit_config_mid_run
        run_id = self.engine.create_run(self.rfc)

        status = await self.engine.execute_run(run_id)
        self.assertEqual(status, RunStatus.PAUSED)
        self.assertEqual(len(self._events(run_id, "role_invoked")), 1)
        self.assertEqual(len(self._events(run_id, "limits_in_force")), 1)

        # Re-calling execute_run while still PAUSED stays PAUSED without resuming or logging limits_in_force.
        status_again = await self.engine.execute_run(run_id)
        self.assertEqual(status_again, RunStatus.PAUSED)
        self.assertEqual(len(self._events(run_id, "role_invoked")), 1)
        self.assertEqual(len(self._events(run_id, "limits_in_force")), 1)
        self.assertEqual(len(self._events(run_id, "limit_reached")), 1)

    async def test_resume_after_limit_pause_grants_new_allowance_and_pauses_again(self) -> None:
        # Put four invocations on durable task/milestone boundaries. A pause inside a task intentionally
        # cleans its worktree and restarts that task, so it is not a stable fixture for repeated allowances.
        plan_file = self.fixture.root / "resume_plan.json"
        plan_file.write_text(json.dumps({
            "rfc_version": "v1",
            "complexity_tier": "S",
            "summary": "Two resumable milestones",
            "milestones": [
                {
                    "id": milestone_id,
                    "title": f"Milestone {index}",
                    "reviewer_role": "milestone_reviewer",
                    "gate_commands": [],
                    "tasks": [{
                        "id": task_id,
                        "title": f"Task {index}",
                        "tier": "routine",
                        "assignee_role": "bulk_worker",
                        "reviewer_role": None,
                        "depends_on": [],
                        "allowed_paths": ["out/**"],
                    }],
                }
                for index, (milestone_id, task_id) in enumerate((("M1", "T1"), ("M2", "T2")), start=1)
            ],
        }), encoding="utf-8")
        self._write_limits(max_invocations=1)
        run_id = self.engine.create_run(self.rfc, plan_path=plan_file)
        self.assertEqual(await self.engine.execute_run(run_id), RunStatus.PAUSED)
        self.assertEqual(len(self._events(run_id, "role_invoked")), 1)

        # First resume grants the M1 review and pauses before the M2 worker.
        self.assertEqual(await self.engine.resume_run(run_id), RunStatus.PAUSED)
        self.assertEqual(len(self._events(run_id, "role_invoked")), 2)
        self.assertEqual(len(self._events(run_id, "limit_reached")), 2)
        in_force = self._events(run_id, "limits_in_force")
        self.assertEqual(len(in_force), 2)
        self.assertEqual(json.loads(in_force[1]["payload_json"])["reason"], "resume")
        self.assertEqual(len(self._events(run_id, "human_attention_required")), 2)

        # Resume twice more (via store.resume_run + execute_run) for the M2 worker and review.
        self.store.resume_run(run_id)
        self.assertEqual(await self.engine.execute_run(run_id), RunStatus.PAUSED)
        self.assertEqual(len(self._events(run_id, "role_invoked")), 3)

        self.store.resume_run(run_id)
        self.assertEqual(await self.engine.execute_run(run_id), RunStatus.READY_FOR_FINAL_GATE)
        self.assertEqual(len(self._events(run_id, "role_invoked")), 4)

    async def test_resume_applies_changed_limit_or_removed_limit(self) -> None:
        # Part A: changed limit applies on resume.
        self._write_limits(max_invocations=1)
        run_a = self.engine.create_run(self.rfc)
        self.assertEqual(await self.engine.execute_run(run_a), RunStatus.PAUSED)
        self.assertEqual(len(self._events(run_a, "role_invoked")), 1)

        self._write_limits(max_invocations=2)
        self.assertEqual(await self.engine.resume_run(run_a), RunStatus.PAUSED)
        # 1 before resume + 2 after resume = 3 invocations; blocked before #4.
        self.assertEqual(len(self._events(run_a, "role_invoked")), 3)
        self.assertEqual(len(self._events(run_a, "limit_reached")), 2)
        self.store.update_run_status(run_a, RunStatus.COMPLETED)

        # Part B: removed limit logs zeros and finishes without pausing.
        self.invocations.clear()
        self._write_limits(max_invocations=1)
        run_b = self.engine.create_run(self.rfc)
        self.assertEqual(await self.engine.execute_run(run_b), RunStatus.PAUSED)
        self.assertEqual(len(self._events(run_b, "role_invoked")), 1)

        self._write_limits()  # remove [limits] section completely
        self.assertEqual(await self.engine.resume_run(run_b), RunStatus.READY_FOR_FINAL_GATE)
        self.assertEqual(len(self._events(run_b, "role_invoked")), 4)
        in_force = self._events(run_b, "limits_in_force")
        self.assertEqual(len(in_force), 2)
        self.assertEqual(json.loads(in_force[1]["payload_json"]), {
            "max_invocations": 0,
            "max_model_minutes": 0.0,
            "max_reported_cost_usd": 0.0,
            "reason": "resume",
        })
        self.assertEqual(len(self._events(run_b, "limit_reached")), 1)

    async def test_breaker_holds_for_both_guided_studio_and_cli_runs(self) -> None:
        self._write_limits(max_invocations=1)

        # Guided Studio launch (with guided_launch_selection)
        studio_run = self.engine.create_run(self.rfc, mode="overnight")
        self.store.log_event(
            studio_run,
            "guided_launch_selection",
            payload={"lineup": {"roles": {}, "model_overrides": {}, "size": "small"}, "lean_flow": False},
        )
        self.assertEqual(await self.engine.execute_run(studio_run), RunStatus.PAUSED)
        self.assertEqual(len(self._events(studio_run, "role_invoked")), 1)
        self.assertEqual(len(self._events(studio_run, "limit_reached")), 1)
        self.store.update_run_status(studio_run, RunStatus.COMPLETED)

        # CLI-style launch (via store.create_run)
        self.invocations.clear()
        cli_run = self.store.create_run(self.repo, self.rfc, mode="overnight")
        self.assertEqual(await self.engine.execute_run(cli_run), RunStatus.PAUSED)
        self.assertEqual(len(self._events(cli_run, "role_invoked")), 1)
        self.assertEqual(len(self._events(cli_run, "limit_reached")), 1)


class TestLimitAttentionInboxBriefing(unittest.TestCase):
    """Contract tests for report telemetry attention, derive_inbox, and derive_briefing."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = Path(self.tmp.name).resolve()
        self.rfc = self.repo / ".baton" / "00_RFC.md"
        self.rfc.parent.mkdir(parents=True, exist_ok=True)
        self.rfc.write_text("# Attention & Briefing RFC\n", encoding="utf-8")
        self.store = StateStore(self.repo / ".baton" / "state.sqlite")

    def _create_run(self, run_id: str) -> str:
        self.store.create_run(self.repo, self.rfc, run_id=run_id)
        plan = PlanDAG(
            rfc_version="v1",
            complexity_tier="S",
            milestones=[
                MilestoneSpec(
                    id="M1",
                    title="Milestone 1",
                    tasks=[TaskSpec(id="T1", title="Task 1", description="Do work")],
                )
            ],
        )
        self.store.register_plan(run_id, plan)
        return run_id

    def _log_limit_pause(self, run_id: str) -> None:
        self.store.log_event(run_id, "limits_in_force", payload={
            "max_invocations": 2, "max_model_minutes": 0.0, "max_reported_cost_usd": 0.0, "reason": "start",
        })
        for idx in (1, 2):
            self.store.log_event(run_id, "role_invoked", actor="bulk_worker:m", task_id="T1")
            self.store.log_event(run_id, "role_completed", actor="bulk_worker:m", task_id="T1", payload={
                "role": "bulk_worker", "provider": "fake", "model": "m",
                "duration_sec": 3.0, "cost_usd": 0.1,
            })
        usage = {
            "invocations": 2,
            "model_duration_sec": 6.0,
            "model_minutes": 0.1,
            "reported_cost_usd": 0.2,
            "unreported_cost_invocations": 0,
        }
        limit_meta = {
            "limit": "max_invocations",
            "limit_value": 2,
            "measured_value": 2,
            "unit": "invocations",
            "limits": {"max_invocations": 2, "max_model_minutes": 0.0, "max_reported_cost_usd": 0.0},
            "usage": usage,
            "baseline_event_id": 0,
        }
        msg = "Run limit reached: max_invocations (2 of 2 invocations)"
        self.store.log_event(run_id, "limit_reached", message=msg, payload=limit_meta)
        self.store.update_run_status(run_id, RunStatus.PAUSED, summary=msg)
        self.store.log_event(
            run_id,
            "human_attention_required",
            message=msg,
            payload={
                "category": "paused",
                "severity": "warning",
                "title": "Run limit reached",
                "message": msg,
                "action_hint": "Resume the run in Studio to grant 2 more invocations.",
                "limit": limit_meta,
                "channels": [],
            },
        )

    def test_telemetry_attention_distinguishes_limit_pause_from_human_pause(self) -> None:
        limit_run = self._create_run("run-limit-paused")
        self._log_limit_pause(limit_run)

        limit_att = compute_run_telemetry(self.store, limit_run)["attention"]
        self.assertIsNotNone(limit_att)
        assert limit_att is not None
        self.assertEqual(limit_att["category"], "paused")
        self.assertEqual(limit_att["severity"], "warning")
        self.assertEqual(limit_att["title"], "Run limit reached")
        self.assertIn("max_invocations", limit_att["message"])
        self.assertIn("2", limit_att["message"])
        self.assertIn("limit", limit_att)
        limit_info = limit_att["limit"]
        self.assertEqual(limit_info["limit"], "max_invocations")
        self.assertEqual(limit_info["limit_value"], 2)
        self.assertEqual(limit_info["measured_value"], 2)
        self.assertEqual(limit_info["unit"], "invocations")
        self.assertIsInstance(limit_info["usage"], dict)
        self.assertIsInstance(limit_info["event_id"], int)
        self.assertGreater(limit_info["event_id"], 0)

        # AC 6: A human pause AFTER an earlier limit_reached + resume must still read as "Run paused" with no "limit".
        self.store.resume_run(limit_run)
        self.store.log_event(limit_run, "run_resumed", actor="human", message="Resumed")
        self.store.log_event(limit_run, "limits_in_force", payload={
            "max_invocations": 2, "max_model_minutes": 0.0, "max_reported_cost_usd": 0.0, "reason": "resume",
        })
        self.store.update_run_status(limit_run, RunStatus.PAUSED, summary="Paused by operator")
        self.store.log_event(limit_run, "run_paused", actor="human", message="Paused by operator")

        human_att = compute_run_telemetry(self.store, limit_run)["attention"]
        self.assertIsNotNone(human_att)
        assert human_att is not None
        self.assertEqual(human_att["category"], "paused")
        self.assertEqual(human_att["title"], "Run paused")
        self.assertNotIn("limit", human_att)

    def test_derive_inbox_includes_limit_paused_run_with_limit_metadata(self) -> None:
        limit_run = self._create_run("run-inbox-limit")
        self._log_limit_pause(limit_run)

        inbox = derive_inbox(self.store)
        [item] = inbox["items"]
        self.assertEqual(item["run_id"], limit_run)
        self.assertEqual(item["kind"], "paused")
        self.assertEqual(item["severity"], "warning")
        self.assertEqual(item["title"], "Run limit reached")
        self.assertIn("limit", item)
        self.assertEqual(item["limit"]["limit"], "max_invocations")
        self.assertEqual(item["limit"]["limit_value"], 2)
        self.assertEqual(item["limit"]["measured_value"], 2)
        self.assertEqual(item["limit"]["unit"], "invocations")

    def test_derive_briefing_counts_and_notable_for_limit_events(self) -> None:
        run_id = self._create_run("run-briefing-limit")
        cursor_id = max(e["id"] for e in self.store.get_events(run_id, limit=-1))
        self._log_limit_pause(run_id)

        briefing = derive_briefing(self.store, {"event_id": cursor_id, "at": 0.0})
        self.assertIs(briefing["has_attention"], True)
        [digest] = briefing["runs"]
        self.assertEqual(digest["run_id"], run_id)
        self.assertEqual(digest["status"], "PAUSED")
        self.assertIs(digest["has_failure"], False)

        counts = digest["counts"]
        self.assertEqual(frozenset(counts.keys()), EXPECTED_BRIEFING_COUNT_KEYS)
        self.assertEqual(sum(counts.values()), digest["event_count"])
        self.assertEqual(counts["run_paused"], 1)
        # limits_in_force (1) + role_invoked (2) + role_completed (2) + human_attention_required (1) = 6
        self.assertEqual(counts["other"], 6)

        [notable] = digest["notable"]
        self.assertEqual(notable["type"], "limit_reached")
        self.assertEqual(notable["kind"], "limit_reached")
        self.assertTrue(notable["message"])
        self.assertEqual(notable["limit"], {
            "limit": "max_invocations",
            "limit_value": 2,
            "measured_value": 2,
            "unit": "invocations",
        })


if __name__ == "__main__":
    unittest.main()
