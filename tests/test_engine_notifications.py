"""Golden integration tests for engine attention events and report telemetry."""

from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import threading
import unittest
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from contextlib import asynccontextmanager, contextmanager, nullcontext
from pathlib import Path
from typing import Any
from unittest.mock import patch

from tests import repair_fixtures as fx
from tests.test_core import _init_temp_git_repo
from tests.timing_diagnostics import Timeline
from vibebaton.cli_runner import CLIResult
from vibebaton.config import HotReloadConfig, NotificationSettings, ProviderConfig
from vibebaton.db import StateStore
from vibebaton.engine import OrchestrationEngine
from vibebaton.git_ops import MergeConflictError
from vibebaton.notifier import AttentionEvent, AttentionNotifier, NotificationResult
from vibebaton.report import compute_run_telemetry
from vibebaton.schemas import PlanDAG, RunStatus, VerdictKind


class RecordingNotifier(AttentionNotifier):
    def __init__(self, *, raise_on_notify: bool = False) -> None:
        super().__init__()
        self.calls: list[tuple[str, str | None, str | None]] = []
        self.events: list[AttentionEvent] = []
        self.thread_ids: list[int] = []
        self.raise_on_notify = raise_on_notify

    def notify(self, event: AttentionEvent, settings: NotificationSettings) -> NotificationResult:
        self.events.append(event)
        self.calls.append((event.category, event.milestone_id, event.task_id))
        self.thread_ids.append(threading.get_ident())
        if self.raise_on_notify:
            raise RuntimeError("Stub notification delivery failed")
        return NotificationResult(True, None, [{"channel": "recording", "ok": True, "detail": "recorded"}])


_Runner = Callable[..., Awaitable[CLIResult]]


@contextmanager
def _make_engine(
    tmp_path: Path,
    runner: _Runner,
    notifier_fakes: AttentionNotifier,
    *,
    notifications: dict[str, Any] | None = None,
    worker_provider: str | None = None,
) -> Iterator[OrchestrationEngine]:
    """Run the real engine and SQLite store with a stub CLI and an injected notifier."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_temp_git_repo(repo)
    roles = ("tactical_planner", "bulk_worker", "critical_executor", "micro_orchestrator", "milestone_reviewer")
    notification_settings: dict[str, Any] = {"desktop_toast": False, "terminal_bell": False}
    notification_settings.update(notifications or {})
    providers: dict[str, Any] = {"stub": {"command": ["stub-agent", "--model", "{model}"]}}
    role_providers = {role: "stub" for role in roles}
    if worker_provider is not None:
        providers[worker_provider] = {"command": ["stub-agent", "--model", "{model}"]}
        role_providers["bulk_worker"] = worker_provider
        role_providers["critical_executor"] = worker_provider
    config_path = tmp_path / "baton.json"
    config_path.write_text(json.dumps({
        "daemon": {"prevent_sleep_windows": False},
        "notifications": notification_settings,
        "providers": providers,
        "roles": {role: {"provider": role_providers[role], "model": "stub-model"} for role in roles},
    }), encoding="utf-8")
    store = StateStore(tmp_path / "state.sqlite")
    with patch("vibebaton.engine.run_provider_cli", side_effect=runner):
        yield OrchestrationEngine(repo, HotReloadConfig(config_path), store, notifier=notifier_fakes)


def _pipeline_runner(task_verdict: VerdictKind = VerdictKind.PASS) -> _Runner:
    async def run(
        provider: ProviderConfig, *, workdir: Path, extra_env: dict[str, str], **kwargs: Any,
    ) -> CLIResult:
        role = extra_env["VIBEBATON_ROLE"]
        if role == "tactical_planner":
            stdout = json.dumps({"milestones": [{
                "id": "M1",
                "title": "Implement feature",
                "tasks": [{"id": "T1", "title": "Add feature", "allowed_paths": ["src/feature.py"]}],
            }]})
        elif role == "bulk_worker":
            (workdir / "src" / "feature.py").write_text("FEATURE_ENABLED = True\n", encoding="utf-8")
            stdout = "Feature implemented."
        elif role == "micro_orchestrator":
            summary = "Approve the revised feature scope." if task_verdict == VerdictKind.PLAN_AMENDMENT else "Pass."
            stdout = (fx.pass_review(kwargs["prompt"], summary) if task_verdict == VerdictKind.PASS and
                      '"candidate_id"' in kwargs["prompt"] else
                      json.dumps({"verdict": task_verdict.value, "summary": summary}))
        elif role == "milestone_reviewer":
            stdout = (fx.pass_review(kwargs["prompt"], "Milestone passed.") if '"candidate_id"' in kwargs["prompt"]
                      else json.dumps({"verdict": "PASS", "summary": "Milestone passed."}))
        else:
            raise AssertionError(f"Unexpected role {role}")
        return CLIResult(status="ok", exit_code=0, stdout=stdout, stderr="", duration_sec=0, command=[])

    return run


def _cli_result(stdout: str = "", *, status: str = "ok", exit_code: int = 0, stderr: str = "") -> CLIResult:
    return CLIResult(status=status, exit_code=exit_code, stdout=stdout, stderr=stderr, duration_sec=0, command=[])


def _with_role_result(base: _Runner, role_name: str, make_result: Callable[[], CLIResult]) -> _Runner:
    async def run(
        provider: ProviderConfig, *, workdir: Path, extra_env: dict[str, str], **kwargs: Any,
    ) -> CLIResult:
        if extra_env["VIBEBATON_ROLE"] == role_name:
            return make_result()
        return await base(provider, workdir=workdir, extra_env=extra_env, **kwargs)

    return run


def _with_role_hook(base: _Runner, role_name: str, callback: Callable[[], None]) -> _Runner:
    async def run(
        provider: ProviderConfig, *, workdir: Path, extra_env: dict[str, str], **kwargs: Any,
    ) -> CLIResult:
        result = await base(provider, workdir=workdir, extra_env=extra_env, **kwargs)
        if extra_env["VIBEBATON_ROLE"] == role_name:
            callback()
        return result

    return run


@contextmanager
def _worker_cooldown(engine: OrchestrationEngine, run_id: str, seconds: float) -> Iterator[None]:
    # Routing also queries availability. Start the simulated wait at dispatch, not at preview.
    original_slot = engine._provider_slot
    original_cooldown = engine.store.get_provider_cooldown

    def remaining(name: str) -> float:
        if name != "stub-worker":
            return original_cooldown(name)
        events = engine.store.get_events(run_id, limit=-1)
        return 0.0 if any(e["kind"] == "quota_cooldown_wait" for e in events) else seconds

    @asynccontextmanager
    async def slot(provider: ProviderConfig) -> AsyncIterator[None]:
        async with original_slot(provider):
            if provider.name == "stub-worker":
                with patch.object(engine.store, "get_provider_cooldown", remaining):
                    yield
            else:
                yield

    with patch.object(engine, "_provider_slot", slot):
        yield


def _plan_runner(plan: dict[str, Any]) -> _Runner:
    return _with_role_result(
        _pipeline_runner(), "tactical_planner", lambda: _cli_result(json.dumps(plan)),
    )


def _milestone_verdict_runner(verdict: str, summary: str) -> _Runner:
    return _with_role_result(
        _pipeline_runner(),
        "milestone_reviewer",
        lambda: _cli_result(json.dumps({"verdict": verdict, "summary": summary})),
    )


def _attention_events(store: StateStore, run_id: str) -> list[dict[str, Any]]:
    return [event for event in store.get_events(run_id, limit=-1) if event["kind"] == "human_attention_required"]


def _events_with_category(store: StateStore, run_id: str, category: str) -> list[dict[str, Any]]:
    return [
        event for event in _attention_events(store, run_id)
        if json.loads(event["payload_json"])["category"] == category
    ]


class TestEngineNotifications(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.tmp_path = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.rfc_path = self.tmp_path / "rfc.md"

    async def test_failed_delivery_after_diagnosis(self) -> None:
        notifier = RecordingNotifier()
        runner = _with_role_result(_pipeline_runner(), "tactical_planner", lambda: _cli_result("{}"))
        engine = self.enterContext(_make_engine(self.tmp_path, runner, notifier))
        for title, fault in (("RFC file missing", TimeoutError()), ("Run failed", RuntimeError()),
                             ("Planning failed", None)):
            with self.subTest(title=title):
                if title != "RFC file missing":
                    self.rfc_path.write_text("# RFC", encoding="utf-8")
                run_id = engine.store.create_run(engine.repo_path, self.rfc_path)
                error = (patch.object(engine, "_ensure_plan", side_effect=RuntimeError("unexpected"))
                         if title == "Run failed" else nullcontext())
                observed = []

                async def diagnose(*args, **kwargs):
                    observed.append((len(_attention_events(engine.store, run_id)), len(notifier.events),
                                     engine.store.has_run_executor(run_id)))
                    if fault:
                        raise fault
                    return {"recommended_action": {"kind": "stop_and_replan"}}

                with error, patch("vibebaton.engine.diagnosis.auto_diagnose_failed_run", diagnose):
                    self.assertEqual(await engine.execute_run(run_id), RunStatus.FAILED)
                self.assertEqual(observed, [(1, 0, False)])
                [event] = notifier.events
                notifier.events.clear()
                self.assertEqual(event.title, title)
                self.assertEqual(event.deep_link, f"#/run/{run_id}/build")
                if fault:
                    self.assertNotIn("诊断建议：", event.action_hint)
                else:
                    self.assertIn("诊断建议：stop_and_replan", event.action_hint)
                [receipt] = [e for e in engine.store.get_events(run_id, limit=-1) if e["kind"] == "attention_delivery"]
                self.assertTrue(json.loads(receipt["payload_json"])["channels"][0]["ok"])

    async def test_missing_rfc_logs_one_failed_attention_when_notifier_raises(self) -> None:
        notifier = RecordingNotifier(raise_on_notify=True)
        engine = self.enterContext(_make_engine(self.tmp_path, _pipeline_runner(), notifier))
        run_id = engine.store.create_run(engine.repo_path, self.rfc_path)

        with self.assertLogs("vibebaton.engine", level="WARNING"):
            self.assertEqual(await engine.execute_run(run_id), RunStatus.FAILED)
        self.assertEqual(await engine.execute_run(run_id), RunStatus.FAILED)

        [event] = _attention_events(engine.store, run_id)
        payload = json.loads(event["payload_json"])
        self.assertEqual(
            (payload["category"], payload["severity"], payload["title"]), ("failed", "error", "RFC file missing"),
        )
        self.assertEqual(payload["channels"], [])
        self.assertEqual(notifier.calls, [("failed", None, None)])
        [dispatch_thread] = notifier.thread_ids
        self.assertNotEqual(dispatch_thread, threading.get_ident())

    async def test_task_plan_amendment_persists_scoped_waiting_human_attention(self) -> None:
        notifier = RecordingNotifier()
        runner = _pipeline_runner(VerdictKind.PLAN_AMENDMENT)
        engine = self.enterContext(_make_engine(self.tmp_path, runner, notifier))
        self.rfc_path.write_text("# RFC\nAdd the feature.\n\n## Verification & Acceptance Criteria\n1. Add src/feature.py.\n", encoding="utf-8")
        # This notification checks a pre-contract PLAN_AMENDMENT with the original decision payload.
        run_id = engine.store.create_run(engine.repo_path, self.rfc_path)
        fx.legacy_sample(engine.store, run_id)

        self.assertEqual(await engine.execute_run(run_id), RunStatus.WAITING_HUMAN)

        [event] = _attention_events(engine.store, run_id)
        self.assertEqual((event["milestone_id"], event["task_id"]), ("M1", "T1"))
        self.assertEqual(notifier.calls, [("waiting_human", "M1", "T1")])
        payload = json.loads(event["payload_json"])
        self.assertEqual(payload["channels"], [{"channel": "recording", "ok": True, "detail": "recorded"}])
        run = engine.store.get_run(run_id)
        self.assertEqual(payload["message"], run["human_prompt"])
        self.assertEqual(compute_run_telemetry(engine.store, run_id)["attention"], {
            "category": "waiting_human",
            "severity": "warning",
            "title": payload["title"],
            "message": run["human_prompt"],
            "action_hint": payload["action_hint"],
            "milestone_id": "M1",
            "task_id": "T1",
            "created_at": event["created_at"],
        })

    async def test_completed_run_clears_final_gate_attention(self) -> None:
        notifier = RecordingNotifier()
        engine = self.enterContext(_make_engine(self.tmp_path, _pipeline_runner(), notifier))
        self.rfc_path.write_text("# RFC\nAdd the feature.\n\n## Verification & Acceptance Criteria\n1. Add src/feature.py.\n", encoding="utf-8")
        run_id = engine.store.create_run(engine.repo_path, self.rfc_path)

        self.assertEqual(await engine.execute_run(run_id), RunStatus.READY_FOR_FINAL_GATE)
        self.assertEqual(await engine.execute_run(run_id), RunStatus.READY_FOR_FINAL_GATE)

        [event] = _attention_events(engine.store, run_id)
        self.assertEqual((event["milestone_id"], event["task_id"]), (None, None))
        payload = json.loads(event["payload_json"])
        self.assertEqual((payload["category"], payload["severity"]), ("ready_for_final_gate", "info"))
        self.assertEqual(payload["channels"], [{"channel": "recording", "ok": True, "detail": "recorded"}])
        self.assertEqual(compute_run_telemetry(engine.store, run_id)["attention"]["category"], "ready_for_final_gate")
        self.assertEqual(notifier.calls, [("ready_for_final_gate", None, None)])

        engine.store.update_run_status(run_id, RunStatus.COMPLETED)
        self.assertIsNone(compute_run_telemetry(engine.store, run_id)["attention"])

    async def test_milestone_plan_amendment_emits_milestone_scoped_waiting_human(self) -> None:
        notifier = RecordingNotifier()
        runner = _milestone_verdict_runner("PLAN_AMENDMENT", "Revise the milestone scope.")
        engine = self.enterContext(_make_engine(self.tmp_path, runner, notifier))
        self.rfc_path.write_text("# RFC\nAdd the feature.\n\n## Verification & Acceptance Criteria\n1. Add src/feature.py.\n", encoding="utf-8")
        # This notification checks a pre-contract PLAN_AMENDMENT with the original decision payload.
        run_id = engine.store.create_run(engine.repo_path, self.rfc_path)
        fx.legacy_sample(engine.store, run_id)

        self.assertEqual(await engine.execute_run(run_id), RunStatus.WAITING_HUMAN)

        [event] = _attention_events(engine.store, run_id)
        self.assertEqual((event["milestone_id"], event["task_id"]), ("M1", None))
        payload = json.loads(event["payload_json"])
        self.assertEqual((payload["category"], payload["severity"]), ("waiting_human", "warning"))
        run = engine.store.get_run(run_id)
        self.assertEqual(payload["message"], run["human_prompt"])
        self.assertIn("Milestone M1 reviewer requested PLAN_AMENDMENT", payload["message"])
        self.assertEqual(notifier.calls, [("waiting_human", "M1", None)])
        attention = compute_run_telemetry(engine.store, run_id)["attention"]
        self.assertEqual(
            (attention["category"], attention["milestone_id"], attention["task_id"]),
            ("waiting_human", "M1", None),
        )

    async def test_task_merge_conflict_exhaustion_emits_one_waiting_human(self) -> None:
        notifier = RecordingNotifier()
        engine = self.enterContext(_make_engine(self.tmp_path, _pipeline_runner(), notifier))
        self.rfc_path.write_text("# RFC\nAdd the feature.\n\n## Verification & Acceptance Criteria\n1. Add src/feature.py.\n", encoding="utf-8")
        run_id = engine.store.create_run(engine.repo_path, self.rfc_path)
        conflict = MergeConflictError(
            "baton/branch", "milestone/branch", ["src/feature.py"], reason="resolution attempts exhausted",
        )

        # A v1 task only enters the resolver after the candidate merge detects a conflict.
        with (
            patch("vibebaton.engine.prepare_candidate_merge", side_effect=conflict),
            patch("vibebaton.engine.merge_branch_with_resolver", side_effect=conflict) as resolver,
        ):
            self.assertEqual(await engine.execute_run(run_id), RunStatus.WAITING_HUMAN)
        resolver.assert_called_once()

        [event] = _attention_events(engine.store, run_id)
        self.assertEqual((event["milestone_id"], event["task_id"]), ("M1", "T1"))
        payload = json.loads(event["payload_json"])
        self.assertEqual(payload["category"], "waiting_human")
        self.assertIn("Merge conflict", payload["message"])
        self.assertEqual(notifier.calls, [("waiting_human", "M1", "T1")])
        conflict_events = [
            record for record in engine.store.get_events(run_id, limit=-1)
            if record["kind"] == "merge_conflict_failed"
        ]
        [conflict_event] = conflict_events
        self.assertEqual(
            json.loads(conflict_event["payload_json"])["reason"], "resolution attempts exhausted",
        )

    async def test_external_pause_mid_run_emits_one_paused_attention(self) -> None:
        notifier = RecordingNotifier()
        engine_ref: dict[str, Any] = {}

        def pause_run() -> None:
            engine_ref["engine"].store.update_run_status(engine_ref["run_id"], RunStatus.PAUSED)

        runner = _with_role_hook(_pipeline_runner(), "tactical_planner", pause_run)
        engine = self.enterContext(_make_engine(self.tmp_path, runner, notifier))
        self.rfc_path.write_text("# RFC\nAdd the feature.\n\n## Verification & Acceptance Criteria\n1. Add src/feature.py.\n", encoding="utf-8")
        run_id = engine.store.create_run(engine.repo_path, self.rfc_path)
        engine_ref["engine"] = engine
        engine_ref["run_id"] = run_id

        self.assertEqual(await engine.execute_run(run_id), RunStatus.PAUSED)
        self.assertEqual(await engine.execute_run(run_id), RunStatus.PAUSED)

        [event] = _attention_events(engine.store, run_id)
        self.assertEqual((event["milestone_id"], event["task_id"]), (None, None))
        payload = json.loads(event["payload_json"])
        self.assertEqual(
            (payload["category"], payload["severity"], payload["title"]), ("paused", "warning", "Run paused"),
        )
        self.assertEqual(notifier.calls, [("paused", None, None)])
        self.assertEqual(compute_run_telemetry(engine.store, run_id)["attention"]["category"], "paused")

    async def test_milestone_failure_emits_one_failed_attention(self) -> None:
        notifier = RecordingNotifier()
        base = _pipeline_runner()

        async def run(
            provider: ProviderConfig, *, workdir: Path, extra_env: dict[str, str], **kwargs: Any,
        ) -> CLIResult:
            if extra_env["VIBEBATON_ROLE"] in ("bulk_worker", "critical_executor"):
                return _cli_result(status="error", exit_code=1, stderr="simulated worker failure")
            return await base(provider, workdir=workdir, extra_env=extra_env, **kwargs)

        engine = self.enterContext(_make_engine(self.tmp_path, run, notifier))
        self.rfc_path.write_text("# RFC\nAdd the feature.\n\n## Verification & Acceptance Criteria\n1. Add src/feature.py.\n", encoding="utf-8")
        run_id = engine.store.create_run(engine.repo_path, self.rfc_path)

        original = notifier.notify
        def retry(event, settings):
            self.assertEqual(compute_run_telemetry(engine.store, run_id)["attention"]["category"], "failed")
            engine.store.retry_failed_run(run_id)
            return original(event, settings)

        async def diagnose(*args, **kwargs):
            order.append((len(_attention_events(engine.store, run_id)), len(notifier.calls)))

        order = []
        with patch.object(notifier, "notify", retry), patch("vibebaton.engine.diagnosis.auto_diagnose_failed_run", diagnose):
            self.assertEqual(await engine.execute_run(run_id), RunStatus.FAILED)
        self.assertEqual(order, [(1, 0)])
        [event] = _attention_events(engine.store, run_id)
        self.assertEqual((event["milestone_id"], event["task_id"]), ("M1", None))
        payload = json.loads(event["payload_json"])
        self.assertEqual(
            (payload["category"], payload["severity"], payload["title"]), ("failed", "error", "Milestone failed"),
        )
        self.assertEqual(notifier.calls, [("failed", "M1", None)])
        self.assertEqual(engine.store.get_run(run_id)["status"], RunStatus.PAUSED)

    async def test_dag_deadlock_emits_one_failed_attention(self) -> None:
        notifier = RecordingNotifier()
        plan = {
            "milestones": [{
                "id": "M1",
                "title": "Deadlocked milestone",
                "tasks": [
                    {"id": "T1", "title": "First", "allowed_paths": ["src/a.py"], "depends_on": ["T2"]},
                    {"id": "T2", "title": "Second", "allowed_paths": ["src/b.py"], "depends_on": ["T1"]},
                ],
            }],
        }
        engine = self.enterContext(_make_engine(self.tmp_path, _plan_runner(plan), notifier))
        self.rfc_path.write_text("# RFC\nAdd the feature.\n\n## Verification & Acceptance Criteria\n1. Add src/feature.py.\n", encoding="utf-8")
        run_id = engine.store.create_run(engine.repo_path, self.rfc_path)

        with patch.object(PlanDAG, "validate_graph", return_value=None):
            self.assertEqual(await engine.execute_run(run_id), RunStatus.FAILED)

        [event] = _attention_events(engine.store, run_id)
        self.assertEqual((event["milestone_id"], event["task_id"]), ("M1", None))
        payload = json.loads(event["payload_json"])
        self.assertEqual(
            (payload["category"], payload["severity"], payload["title"]),
            ("failed", "error", "Milestone DAG deadlock"),
        )
        self.assertEqual(notifier.calls, [("failed", "M1", None)])
        event_kinds = [record["kind"] for record in engine.store.get_events(run_id, limit=-1)]
        self.assertIn("dag_deadlock", event_kinds)
        self.assertEqual(compute_run_telemetry(engine.store, run_id)["attention"]["category"], "failed")

    async def test_short_cooldown_below_threshold_emits_no_long_cooldown_attention(self) -> None:
        notifier = RecordingNotifier()
        engine = self.enterContext(_make_engine(
            self.tmp_path,
            _pipeline_runner(),
            notifier,
            notifications={"on_long_cooldown_sec": 1},
            worker_provider="stub-worker",
        ))
        self.rfc_path.write_text("# RFC\nAdd the feature.\n\n## Verification & Acceptance Criteria\n1. Add src/feature.py.\n", encoding="utf-8")
        run_id = engine.store.create_run(engine.repo_path, self.rfc_path)

        with _worker_cooldown(engine, run_id, 0.5):
            self.assertEqual(await engine.execute_run(run_id), RunStatus.READY_FOR_FINAL_GATE)

        self.assertEqual(_events_with_category(engine.store, run_id, "long_cooldown"), [])
        self.assertEqual([call for call in notifier.calls if call[0] == "long_cooldown"], [])
        event_kinds = [record["kind"] for record in engine.store.get_events(run_id, limit=-1)]
        self.assertIn("quota_cooldown_wait", event_kinds)

    async def test_cooldown_at_threshold_emits_one_long_cooldown_attention_with_task_id(self) -> None:
        notifier = RecordingNotifier()
        engine = self.enterContext(_make_engine(
            self.tmp_path,
            _pipeline_runner(),
            notifier,
            notifications={"on_long_cooldown_sec": 1},
            worker_provider="stub-worker",
        ))
        self.rfc_path.write_text("# RFC\nAdd the feature.\n\n## Verification & Acceptance Criteria\n1. Add src/feature.py.\n", encoding="utf-8")
        run_id = engine.store.create_run(engine.repo_path, self.rfc_path)

        with _worker_cooldown(engine, run_id, 1.0):
            self.assertEqual(await engine.execute_run(run_id), RunStatus.READY_FOR_FINAL_GATE)

        [event] = _events_with_category(engine.store, run_id, "long_cooldown")
        self.assertEqual((event["milestone_id"], event["task_id"]), ("M1", "T1"))
        payload = json.loads(event["payload_json"])
        self.assertEqual((payload["category"], payload["severity"]), ("long_cooldown", "warning"))
        self.assertEqual(
            [call for call in notifier.calls if call[0] == "long_cooldown"],
            [("long_cooldown", "M1", "T1")],
        )

    async def test_zero_cooldown_threshold_never_emits_long_cooldown_attention(self) -> None:
        notifier = RecordingNotifier()
        engine = self.enterContext(_make_engine(
            self.tmp_path,
            _pipeline_runner(),
            notifier,
            notifications={"on_long_cooldown_sec": 0},
            worker_provider="stub-worker",
        ))
        self.rfc_path.write_text("# RFC\nAdd the feature.\n\n## Verification & Acceptance Criteria\n1. Add src/feature.py.\n", encoding="utf-8")
        run_id = engine.store.create_run(engine.repo_path, self.rfc_path)

        with _worker_cooldown(engine, run_id, 0.5):
            self.assertEqual(await engine.execute_run(run_id), RunStatus.READY_FOR_FINAL_GATE)

        self.assertEqual(_events_with_category(engine.store, run_id, "long_cooldown"), [])
        self.assertEqual([call for call in notifier.calls if call[0] == "long_cooldown"], [])
        event_kinds = [record["kind"] for record in engine.store.get_events(run_id, limit=-1)]
        self.assertIn("quota_cooldown_wait", event_kinds)

    async def test_notifier_failure_does_not_change_status_or_hang(self) -> None:
        timing = Timeline()
        notifier = RecordingNotifier(raise_on_notify=True)
        engine = self.enterContext(_make_engine(self.tmp_path, _pipeline_runner(), notifier))
        self.rfc_path.write_text("# RFC\nAdd the feature.\n\n## Verification & Acceptance Criteria\n1. Add src/feature.py.\n", encoding="utf-8")
        run_id = engine.store.create_run(engine.repo_path, self.rfc_path)
        timing.mark("repository and run created")

        emit = engine._emit_attention

        async def bounded_attention(*args: Any, **kwargs: Any) -> None:
            await asyncio.wait_for(emit(*args, **kwargs), timeout=30)

        # Real Git work precedes the notification. Watch for stalling separately from delivery.
        with (timing.diagnose(engine.store, run_id), timing.engine_steps(), timing.watch(notifier, "notify"),
              patch.object(engine, "_emit_attention", bounded_attention),
              self.assertLogs("vibebaton.engine", level="WARNING")):
            async with asyncio.timeout(300), asyncio.TaskGroup() as group:
                running = group.create_task(engine.execute_run(run_id))
                latest = engine.store.get_events(run_id, limit=1)
                while not running.done():
                    await asyncio.wait([running], timeout=30)
                    if not running.done():
                        current = engine.store.get_events(run_id, limit=1)
                        self.assertNotEqual(current, latest, "No engine progress for 30 seconds")
                        latest = current
            status = running.result()

        self.assertEqual(status, RunStatus.READY_FOR_FINAL_GATE)
        run = engine.store.get_run(run_id)
        self.assertEqual(run["status"], RunStatus.READY_FOR_FINAL_GATE.value)
        [event] = _attention_events(engine.store, run_id)
        payload = json.loads(event["payload_json"])
        self.assertEqual(payload["category"], "ready_for_final_gate")
        self.assertEqual(payload["channels"], [])
        self.assertEqual(notifier.calls, [("ready_for_final_gate", None, None)])

    async def test_disabled_notifications_still_log_attention_without_notifier(self) -> None:
        notifier = RecordingNotifier()
        engine = self.enterContext(_make_engine(
            self.tmp_path, _pipeline_runner(), notifier, notifications={"enabled": False},
        ))
        run_id = engine.store.create_run(engine.repo_path, self.rfc_path)

        self.assertEqual(await engine.execute_run(run_id), RunStatus.FAILED)

        [event] = _attention_events(engine.store, run_id)
        payload = json.loads(event["payload_json"])
        self.assertEqual(
            (payload["category"], payload["title"]), ("failed", "RFC file missing"),
        )
        self.assertEqual(payload["channels"], [])
        self.assertEqual(notifier.calls, [])

    async def test_legacy_waiting_human_run_synthesizes_attention_from_human_prompt(self) -> None:
        notifier = RecordingNotifier()
        engine = self.enterContext(_make_engine(self.tmp_path, _pipeline_runner(), notifier))
        run_id = engine.store.create_run(engine.repo_path, self.rfc_path)
        engine.store.update_run_status(
            run_id, RunStatus.WAITING_HUMAN, human_prompt="Approve the revised plan scope.",
        )
        self.assertEqual(_attention_events(engine.store, run_id), [])

        attention = compute_run_telemetry(engine.store, run_id)["attention"]
        self.assertEqual(attention["category"], "waiting_human")
        self.assertEqual(attention["message"], "Approve the revised plan scope.")
        self.assertEqual((attention["milestone_id"], attention["task_id"]), (None, None))

        engine.store.update_run_status(run_id, RunStatus.COMPLETED)
        self.assertIsNone(compute_run_telemetry(engine.store, run_id)["attention"])

    async def test_resumed_and_reblocked_run_emits_second_waiting_human(self) -> None:
        notifier = RecordingNotifier()
        runner = _pipeline_runner(VerdictKind.PLAN_AMENDMENT)
        engine = self.enterContext(_make_engine(self.tmp_path, runner, notifier))
        self.rfc_path.write_text("# RFC\nAdd the feature.\n\n## Verification & Acceptance Criteria\n1. Add src/feature.py.\n", encoding="utf-8")
        # This notification checks a pre-contract PLAN_AMENDMENT with the original decision payload.
        run_id = engine.store.create_run(engine.repo_path, self.rfc_path)
        fx.legacy_sample(engine.store, run_id)

        self.assertEqual(await engine.execute_run(run_id), RunStatus.WAITING_HUMAN)
        self.assertEqual(len(_attention_events(engine.store, run_id)), 1)

        engine.store.record_human_decision(run_id, "approve", "Approved the revised scope.")
        self.assertEqual(await engine.execute_run(run_id), RunStatus.WAITING_HUMAN)

        events = _attention_events(engine.store, run_id)
        self.assertEqual(len(events), 2)
        self.assertEqual(
            [(event["milestone_id"], event["task_id"]) for event in events],
            [("M1", "T1"), ("M1", "T1")],
        )
        self.assertEqual(
            notifier.calls,
            [("waiting_human", "M1", "T1"), ("waiting_human", "M1", "T1")],
        )

    async def test_human_approval_injects_scope_decision_into_worker_and_reviewer_prompts(self) -> None:
        notifier = RecordingNotifier()
        worker_prompts: list[str] = []
        reviewer_prompts: list[str] = []

        async def scope_aware_runner(
            provider: ProviderConfig, *, prompt: str, workdir: Path, extra_env: dict[str, str], **kwargs: Any,
        ) -> CLIResult:
            role = extra_env["VIBEBATON_ROLE"]
            if role == "tactical_planner":
                stdout = json.dumps({"milestones": [{
                    "id": "M1",
                    "title": "OOXML Cases",
                    "gate_commands": [f'"{sys.executable}" -m json.tool tests/cases/ooxml_sample.json'],
                    "tasks": [{"id": "M1-T05", "title": "OOXML 编解码用例批量编写", "allowed_paths": ["tests/cases/ooxml_*.json"]}],
                }]})
            elif role == "bulk_worker":
                worker_prompts.append(prompt)
                case_file = workdir / "tests" / "cases" / "ooxml_sample.json"
                case_file.parent.mkdir(parents=True, exist_ok=True)
                case_file.write_text("{}\n", encoding="utf-8")
                stdout = "Cases written."
            elif role == "micro_orchestrator":
                reviewer_prompts.append(prompt)
                if "Authoritative Human Project Owner Decision" in prompt:
                    stdout = json.dumps({"verdict": "PASS", "summary": "Approved within allowed_paths."})
                else:
                    stdout = json.dumps({
                        "verdict": "PLAN_AMENDMENT",
                        "summary": "14 cases passed, but workbook-level assertions exceed JSON schema.",
                        "escalate_reason": "任务白名单仅允许新增 ooxml_*.json。完成计划要求的工作簿级覆盖需要授权修改测试适配器。",
                    })
            elif role == "milestone_reviewer":
                stdout = json.dumps({"verdict": "PASS", "summary": "Milestone passed."})
            else:
                raise AssertionError(f"Unexpected role {role}")
            return CLIResult(status="ok", exit_code=0, stdout=stdout, stderr="", duration_sec=0, command=[])

        engine = self.enterContext(_make_engine(self.tmp_path, scope_aware_runner, notifier))
        self.rfc_path.write_text("# RFC\nAdd cases.\n", encoding="utf-8")
        # This notification checks a pre-contract PLAN_AMENDMENT with the original decision payload.
        run_id = engine.store.create_run(engine.repo_path, self.rfc_path)
        fx.legacy_sample(engine.store, run_id)

        self.assertEqual(await engine.execute_run(run_id), RunStatus.WAITING_HUMAN)
        run = engine.store.get_run(run_id)
        self.assertNotIn("Task(s) [", run["human_prompt"])
        self.assertIn("M1-T05（OOXML 编解码用例批量编写）", run["human_prompt"])
        self.assertEqual(len(reviewer_prompts), 2)
        self.assertIn("tests/cases/ooxml_*.json", reviewer_prompts[0])
        self.assertIn("project approval policy", reviewer_prompts[1])
        self.assertNotIn("human project owner", reviewer_prompts[1].casefold())

        engine.store.record_human_decision(run_id, "approve", "按当前文件范围放行，适配器改动留给集成任务。", task_id="M1-T05")
        self.assertEqual(await engine.execute_run(run_id), RunStatus.READY_FOR_FINAL_GATE)
        self.assertIn("Authoritative Human Project Owner Decision", worker_prompts[1])
        self.assertIn("按当前文件范围放行，适配器改动留给集成任务。", worker_prompts[1])
        self.assertEqual(len(reviewer_prompts), 3)
        self.assertIn("Authoritative Human Project Owner Decision", reviewer_prompts[2])
        self.assertIn("按当前文件范围放行，适配器改动留给集成任务。", reviewer_prompts[2])
