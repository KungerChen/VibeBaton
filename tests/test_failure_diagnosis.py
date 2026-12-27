"""Phase 11 M1: read-only failure diagnosis core, facts and signals."""

from __future__ import annotations

import asyncio
import json
import os
import stat
import subprocess
import sys
import unittest
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest.mock import patch

from tests import repair_fixtures as fx
from tests.lineage_fixtures import LineageFixture
from tests.readiness_fixtures import all_ready_host
from vibebaton import diagnosis
from vibebaton.cli_runner import CLIResult
from vibebaton.config import BatonConfig, DiagnosisSettings, parse_config_dict
from vibebaton.db import run_directory
from vibebaton.diagnosis import (
    DiagnosisError,
    DiagnosisSkipped,
    failure_facts,
    failure_signals,
    pick_diagnosis_target,
    validate_gate_timeout,
    validate_scope_extension,
)
from vibebaton.evidence import ARTIFACT_MAX_BYTES, receipt_payload
from vibebaton.panel_isolation import IsolatedTree, prepare_isolated_worktree, read_only_cli_flags, reset_and_remove
from vibebaton.report import compute_run_limit_state
from vibebaton.schemas import MilestoneSpec, PlanDAG, RunStatus, TaskSpec, TaskStatus


class InterruptedInvocationTests(unittest.TestCase):
    def test_resume_uses_latest_invocation_for_the_same_milestone(self) -> None:
        def call(index, milestone, key=None):
            return {"id": index, "created_at": index, "actor": "worker:mock", "task_id": "T1",
                    "milestone_id": milestone, "kind": "role_invoked" if key else "role_completed",
                    "payload_json": json.dumps({"artifact_key": key} if key else {"status": "ok"})}

        events = [call(1, "M1", "interrupted"), call(2, "M1", "retry"),
                  call(3, "M2", "other"), call(4, "M1"), call(5, "M2")]
        self.assertEqual([c["artifact_key"] for c in diagnosis._model_calls(events)], ["retry", "other"])

    def test_last_outputs_reads_tail_of_oversized_failed_task_artifact(self) -> None:
        run = FailedRun(self)
        facts = failure_facts(run.store, run.run_id)
        prefix = "PREFIX_START_MARKER\n"
        middle = "\nMIDDLE_198KB_MARKER\n"
        tail = "\nFINAL_TASK_FAILURE_MARKER"
        payload = (
            prefix
            + ("P" * (ARTIFACT_MAX_BYTES - 2000))
            + middle
            + ("M" * 40_000)
            + tail
        )
        self.assertGreater(len(payload.encode("utf-8")), ARTIFACT_MAX_BYTES)
        (run.run_dir / "out" / "T1_exec_3.json").write_bytes(payload.encode("utf-8"))

        outputs = diagnosis._last_outputs(run.run_dir, facts)

        self.assertEqual(set(outputs), {"T1"})
        self.assertIn("FINAL_TASK_FAILURE_MARKER", outputs["T1"])
        self.assertNotIn("MIDDLE_198KB_MARKER", outputs["T1"])
        self.assertNotIn("PREFIX_START_MARKER", outputs["T1"])
        self.assertEqual(outputs["T1"], payload.strip()[-3000:])


VERIFY = "python -m unittest tests.test_api"
EXECUTOR = "critical_executor:gpt-6.2-sol@max"
# The lineup of run-20261204-181955-26e68a, reduced to the roles the target choice reads.
LINEUP: dict[str, Any] = {
    "daemon": {"prevent_sleep_windows": False},
    "providers": {
        "codex_sub": {"command": [
            # A version 1 run only dispatches a target whose effort the template can carry.
            "codex", "exec", "--json", "--model", "{model_name}", "-c", 'model_reasoning_effort="{effort}"',
            "-s", "workspace-write", "-o", "{output_file}", "-",
        ]},
        "agy_sub": {"command": ["agy", "--model", "{model_name}", "--effort", "{effort}", "--dangerously-skip-permissions"]},
    },
    "roles": {
        "brainstorm_and_final_gate": {"provider": "host_native", "model": "gemini-4-neon-high"},
        "tactical_planner": {"provider": "codex_sub", "model": "gpt-6.2-sol@high"},
        "milestone_reviewer": {"provider": "agy_sub", "model": "gemini-4-carbon@medium"},
        "critical_executor": {"provider": "codex_sub", "model": "gpt-6.2-sol@max"},
    },
}


def always_ready(_name: str) -> bool:
    return True


def verdict(category: str = "deterministic", action: dict[str, Any] | None = None, *,
            narrative: str = "## Why it failed\n\n- `tests/test_api.py` pins the old key set.") -> str:
    if action is None:
        action = {"kind": "retry_with_scope", "task_id": "T1", "add_paths": ["tests/test_api.py"],
                  "note": "Update the pinned key set only."}
    block = json.dumps({"category": category, "root_cause": "A pinned test outside allowed_paths.",
                        "evidence": ["tests/test_api.py:3"], "recommended_action": action})
    return f"{narrative}\n\n```json\n{block}\n```\n"


class FakeDiagnostician:
    """Stands in for cli_runner.run_provider_cli and records every launch."""

    def __init__(self, reply: str = "", *, write: Callable[[Path], None] | None = None, status: str = "ok") -> None:
        self.reply = reply or verdict()
        self.write = write
        self.status = status
        self.calls: list[dict[str, Any]] = []

    async def __call__(self, provider: Any, *, model: str, prompt: str, workdir: Path, prompt_file: Path,
                       output_file: Path, **kwargs: Any) -> CLIResult:
        workdir = Path(workdir)
        self.calls.append({
            "command": list(provider.command), "prompt_via": provider.prompt_via,
            "workdir": workdir, "prompt": prompt, "model": model,
            "saw_pinned_test": (workdir / "tests" / "test_api.py").is_file(),
        })
        prompt_file.parent.mkdir(parents=True, exist_ok=True)
        prompt_file.write_text(prompt, encoding="utf-8")
        if self.write is not None:
            self.write(workdir)
        return CLIResult(self.status, 0 if self.status == "ok" else 1, self.reply, "", 2.5,
                         list(provider.command), cost_usd=0.02)


class FailedRun:
    """A FAILED run in a temporary repository, recorded like the 26e68a task failure."""

    def __init__(
        self, case: unittest.TestCase, *, config: dict[str, Any] | None = None,
        exit_codes: tuple[int, ...] = (1, 1, 1), out_of_scope: tuple[str, ...] = ("tests/test_api.py",),
        exec_error: bool = False, max_invocations: int = 0, rfc: str = "# Add the policies key\n",
        overrides: dict[str, str] | None = None,
    ) -> None:
        self.fixture = case.enterContext(LineageFixture())
        self.fixture.add_commit(".gitignore", ".baton/\n*.log\n", "Ignore runtime files")
        self.repo = self.fixture.repo.resolve()
        self.cfg: BatonConfig = parse_config_dict(config or LINEUP)
        self.store = self.fixture.open_db()
        rfc_path = self.fixture.root / "rfc.md"
        rfc_path.write_text(rfc, encoding="utf-8")
        # The 26e68a failure happened on a legacy run, and its history is written here directly.
        self.run_id = fx.legacy_sample(self.store, self.store.create_run(self.repo, rfc_path, model_overrides=overrides))
        task = TaskSpec(
            "T1", "Add the policies key", assignee_role="critical_executor", reviewer_role=None,
            escalate_role="critical_executor", verify_cmd=VERIFY, allowed_paths=["src/api.py"],
        )
        self.store.register_plan(self.run_id, PlanDAG("v1", "M", [MilestoneSpec("M1", "API", tasks=[task])]))
        self.branch = self.store.get_milestones(self.run_id)[0]["branch_name"]
        self.fixture.git("checkout", "-b", self.branch)
        self.fixture.add_commit("src/api.py", "KEYS = ['config_path', 'roles']\n", "API")
        self.fixture.add_commit("tests/test_api.py", "assert KEYS == ['config_path', 'roles']\n", "Pin the keys")
        self.fixture.git("checkout", "main")
        if max_invocations:
            self.store.log_event(self.run_id, "limits_in_force", payload={
                "max_invocations": max_invocations, "max_model_minutes": 0.0, "max_reported_cost_usd": 0.0,
                "reason": "start",
            })
        out_dir = run_directory(self.repo, self.run_id) / "out"
        out_dir.mkdir(parents=True, exist_ok=True)
        for attempt, exit_code in enumerate(exit_codes, 1):
            key = f"T1_exec_{attempt}"
            self.store.log_event(self.run_id, "role_invoked", actor=EXECUTOR, task_id="T1", milestone_id="M1",
                                 payload={"artifact_key": key})
            (out_dir / f"{key}.json").write_text(f"Attempt {attempt}: kept the old keys.", encoding="utf-8")
            self.store.log_event(self.run_id, "role_completed", actor=EXECUTOR, task_id="T1", milestone_id="M1",
                                 payload={"role": "critical_executor", "provider": "codex_sub",
                                          "model": "gpt-6.2-sol@max", "duration_sec": 1043.5,
                                          "status": "error" if exec_error else "ok", "exit_code": 0,
                                          "cost_usd": 1.25})
            if exec_error:
                self.store.log_event(self.run_id, "task_exec_error", actor="codex_sub:gpt-6.2-sol@max",
                                     task_id="T1", message="CLI execution failed (error): connection reset")
                continue
            self.store.log_event(self.run_id, "gate_receipt", task_id="T1", milestone_id="M1",
                                 payload=receipt_payload("task", "T1", {
                                     "command": VERIFY, "exit_code": exit_code, "stdout": "",
                                     "stderr": "FAIL: test_keys (tests.test_api.T.test_keys)",
                                     "duration_sec": 12.5,
                                 }))
            payload: dict[str, Any] = {"command": VERIFY}
            if out_of_scope:
                payload["out_of_scope_tests"] = list(out_of_scope)
            self.store.log_event(self.run_id, "mechanical_gate_caught", task_id="T1", milestone_id="M1",
                                 payload=payload)
        self.store.update_task(self.run_id, "T1", status=TaskStatus.FAILED, attempts=len(exit_codes),
                               last_error="Mechanical verification gate FAILED")
        self.store.update_milestone(self.run_id, "M1", TaskStatus.FAILED)
        self.store.update_run_status(self.run_id, RunStatus.FAILED, summary="Milestone M1 failed.")

    @property
    def run_dir(self) -> Path:
        return run_directory(self.repo, self.run_id)

    def kinds(self) -> list[str]:
        return [event["kind"] for event in self.store.get_events(self.run_id, limit=-1)]

    def payloads(self, kind: str) -> list[dict[str, Any]]:
        return [json.loads(e["payload_json"] or "{}") for e in self.store.get_events(self.run_id, limit=-1)
                if e["kind"] == kind]

    def status_porcelain(self) -> bytes:
        return subprocess.run(["git", "status", "--porcelain"], cwd=self.repo, capture_output=True,
                              check=True).stdout

    def diagnose(self, fake: FakeDiagnostician, **options: Any) -> dict[str, Any] | None:
        options.setdefault("trigger", "manual")
        options.setdefault("target", None)
        options.setdefault("locale", "en")
        options.setdefault("expression_style", None)
        with patch("vibebaton.cli_runner.run_provider_cli", fake):
            return asyncio.run(diagnosis.run_failure_diagnosis(
                self.store, self.cfg, self.repo, self.run_id, provider_ready=always_ready, **options,
            ))


class DiagnosisSettingsTests(unittest.TestCase):
    def test_missing_table_means_defaults(self) -> None:
        cfg = parse_config_dict({})

        self.assertEqual(cfg.diagnosis, DiagnosisSettings(auto_on_failure=True, auto_apply=False))

    def test_table_overrides_each_switch(self) -> None:
        cfg = parse_config_dict({"diagnosis": {"auto_on_failure": False, "auto_apply": True}})

        self.assertEqual(cfg.diagnosis, DiagnosisSettings(auto_on_failure=False, auto_apply=True))

    def test_non_boolean_values_and_bad_shapes_are_rejected(self) -> None:
        for raw in (
            {"diagnosis": {"auto_on_failure": "yes"}},
            {"diagnosis": {"auto_apply": 1}},
            {"diagnosis": {"auto_retry": True}},
            {"diagnosis": True},
        ):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                parse_config_dict(raw)


class IsolationStartPointTests(unittest.TestCase):
    def setUp(self) -> None:
        self.fixture = self.enterContext(LineageFixture())
        self.fixture.git("checkout", "-b", "milestone/m1")
        self.fixture.add_commit("tests/test_api.py", "pinned\n", "Milestone work")
        self.fixture.git("checkout", "main")

    def _tree(self, **options: str) -> IsolatedTree:
        tree = prepare_isolated_worktree(self.fixture.repo, "run-sp", "diagnosis", "d1", **options)
        self.assertIsInstance(tree, IsolatedTree)
        self.addCleanup(reset_and_remove, tree)
        return tree

    def test_default_start_point_stays_head(self) -> None:
        tree = self._tree()

        self.assertFalse((tree.path / "tests" / "test_api.py").exists())

    def test_start_point_checks_out_the_named_branch(self) -> None:
        tree = self._tree(start_point="milestone/m1")

        self.assertEqual((tree.path / "tests" / "test_api.py").read_text(encoding="utf-8"), "pinned\n")
        self.assertEqual(self.fixture.git("rev-parse", "--abbrev-ref", "HEAD"), "main")


class FactsAndSignalsTests(unittest.TestCase):
    def test_retry_during_projection_cannot_mix_two_failure_epochs(self) -> None:
        run = FailedRun(self)
        self.assertIsNotNone(run.diagnose(FakeDiagnostician()))
        writer = run.fixture.open_db()
        calls = diagnosis._model_calls

        def retry(events):
            writer.retry_failed_run(run.run_id, resume_message="Retry while reading")
            writer.update_run_status(run.run_id, RunStatus.FAILED, "Second failure")
            writer.log_event(run.run_id, diagnosis.STARTED, payload={
                "diagnosis_id": "diagnosis_2", "trigger": "auto", "failure_epoch": 1,
            })
            return calls(events)

        def overview():
            return diagnosis.diagnosis_overview(run.store, run.repo, run.run_id)

        before = overview()
        with patch.object(diagnosis, "_model_calls", retry):
            during = overview()
        after = overview()
        self.assertEqual((after["facts"]["failure_epoch"], after["current_id"]), (1, "diagnosis_2"))
        self.assertEqual(during, before)

    def test_facts_come_from_the_run_record(self) -> None:
        run = FailedRun(self)

        facts = failure_facts(run.store, run.run_id)

        self.assertEqual(facts["run"]["status"], "FAILED")
        self.assertEqual(facts["run"]["summary"], "Milestone M1 failed.")
        self.assertFalse(facts["run"]["has_guided_session"])
        self.assertEqual(facts["failure_epoch"], 0)
        [task] = facts["failed_tasks"]
        self.assertEqual(task["allowed_paths"], ["src/api.py"])
        self.assertEqual(task["verify_cmd"], VERIFY)
        self.assertEqual(task["attempts"], 3)
        self.assertEqual([c["model"] for c in task["executions"]], ["codex_sub:gpt-6.2-sol@max"] * 3)
        self.assertEqual([c["artifact_key"] for c in task["executions"]], ["T1_exec_1", "T1_exec_2", "T1_exec_3"])
        self.assertEqual([c["duration_sec"] for c in task["executions"]], [1043.5] * 3)
        self.assertEqual([r["exit_code"] for r in task["gate_receipts"]], [1, 1, 1])
        self.assertEqual(task["out_of_scope_tests"], ["tests/test_api.py"])
        self.assertEqual(facts["limit_state"]["usage"]["invocations"], 3)

    def test_signals_for_a_pinned_out_of_scope_test(self) -> None:
        signals = failure_signals(failure_facts(*self._run()))

        self.assertEqual(signals, {
            "timed_out": False, "timed_out_targets": [], "exec_error": False,
            "out_of_scope_tests": ["tests/test_api.py"], "repeated_gate_failure": True,
            "milestone_review_rejected": [], "remediation_stalled": [],
        })

    def test_signals_for_a_timeout_and_an_exec_error(self) -> None:
        timed_out = failure_signals(failure_facts(*self._run(exit_codes=(1, 124), out_of_scope=())))
        exec_error = failure_signals(failure_facts(*self._run(exec_error=True, out_of_scope=())))

        self.assertTrue(timed_out["timed_out"])
        self.assertEqual(timed_out["timed_out_targets"], ["T1"])
        self.assertFalse(timed_out["repeated_gate_failure"])
        self.assertTrue(exec_error["exec_error"])
        self.assertFalse(exec_error["repeated_gate_failure"])

    def test_a_retry_starts_a_new_failure_epoch(self) -> None:
        store, run_id = self._run()
        store.log_event(run_id, "failure_retried", actor="human", payload={"task_ids": ["T1"]})

        facts = failure_facts(store, run_id)

        self.assertEqual(facts["failure_epoch"], 1)
        self.assertEqual(facts["failed_tasks"][0]["gate_receipts"], [])

    def _run(self, **options: Any) -> tuple[Any, str]:
        run = FailedRun(self, **options)
        return run.store, run.run_id


class TargetChoiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.repo = Path(self.enterContext(LineageFixture()).repo)

    def test_26e68a_lineup_avoids_the_failed_executor(self) -> None:
        target = pick_diagnosis_target(parse_config_dict(LINEUP), self.repo, "codex_sub:gpt-6.2-sol@max",
                                       provider_ready=always_ready)

        self.assertEqual(target, {"provider": "agy_sub", "model": "gemini-4-carbon@medium",
                                  "spec": "agy_sub:gemini-4-carbon@medium", "heterogeneous": True})

    def test_only_the_failed_model_left_is_used_but_marked(self) -> None:
        config = {**LINEUP, "providers": {"codex_sub": LINEUP["providers"]["codex_sub"]},
                  "roles": {"critical_executor": LINEUP["roles"]["critical_executor"]}}

        target = pick_diagnosis_target(parse_config_dict(config), self.repo, ["codex_sub:gpt-6.2-sol@high"],
                                       provider_ready=always_ready)

        self.assertEqual(target["spec"], "codex_sub:gpt-6.2-sol@max")
        self.assertFalse(target["heterogeneous"])

    def test_unready_and_write_only_providers_are_skipped(self) -> None:
        config = {**LINEUP, "providers": {**LINEUP["providers"], "worker": {"command": ["python", "agent.py"]}},
                  "roles": {"brainstorm_and_final_gate": {"provider": "worker", "model": "m"},
                            "milestone_reviewer": LINEUP["roles"]["milestone_reviewer"]}}

        target = pick_diagnosis_target(parse_config_dict(config), self.repo, "codex_sub:x",
                                       provider_ready=lambda name: name != "agy_sub")

        self.assertIsNone(target)

    def test_guided_l0_selection_comes_first(self) -> None:
        session = self.repo / ".baton" / "guided" / "session.json"
        session.parent.mkdir(parents=True)
        session.write_text(json.dumps({"brainstorm": {"selected_l0_model": "codex_sub:gpt-6.2-astra@xhigh"}}),
                           encoding="utf-8")

        target = pick_diagnosis_target(parse_config_dict(LINEUP), self.repo, "codex_sub:gpt-6.2-sol@max",
                                       provider_ready=always_ready)

        self.assertEqual(target["spec"], "codex_sub:gpt-6.2-astra@xhigh")

    def test_explicit_choice_is_validated(self) -> None:
        cfg = parse_config_dict({**LINEUP, "providers": {**LINEUP["providers"], "worker": {"command": ["python"]}}})
        for requested, code in (("missing_sub:model", "invalid_model"), ("agy_sub:", "invalid_model"),
                                ("no-separator", "invalid_model"), ("worker:m", "not_read_only")):
            with self.subTest(requested=requested), self.assertRaises(DiagnosisError) as caught:
                pick_diagnosis_target(cfg, self.repo, "codex_sub:gpt-6.2-sol@max", requested)
            self.assertEqual(caught.exception.code, code)

        target = pick_diagnosis_target(cfg, self.repo, "codex_sub:gpt-6.2-sol@max", "codex_sub:gpt-6.2-sol@low")
        self.assertFalse(target["heterogeneous"])

    def test_configured_diagnosis_model_overrides_default_order_and_allows_same_model(self) -> None:
        session = self.repo / ".baton" / "guided" / "session.json"
        session.parent.mkdir(parents=True)
        session.write_text(json.dumps({"brainstorm": {"selected_l0_model": "agy_sub:gemini-4-carbon@medium"}}),
                           encoding="utf-8")
        cfg = parse_config_dict({**LINEUP, "diagnosis": {"model": "codex_sub:gpt-6.2-sol@max"}})

        target = pick_diagnosis_target(cfg, self.repo, "codex_sub:gpt-6.2-sol@max", provider_ready=always_ready)

        self.assertEqual(target, {
            "provider": "codex_sub",
            "model": "gpt-6.2-sol@max",
            "spec": "codex_sub:gpt-6.2-sol@max",
            "heterogeneous": False,
        })

    def test_configured_diagnosis_model_falls_back_to_default_order_when_unavailable(self) -> None:
        cfg_unready = parse_config_dict({**LINEUP, "diagnosis": {"model": "codex_sub:gpt-6.2-sol@max"}})
        target_unready = pick_diagnosis_target(
            cfg_unready, self.repo, "codex_sub:gpt-6.2-sol@max",
            provider_ready=lambda name: name != "codex_sub",
        )
        self.assertEqual(target_unready["spec"], "agy_sub:gemini-4-carbon@medium")
        self.assertTrue(target_unready["heterogeneous"])

        cfg_write_only = parse_config_dict({
            **LINEUP,
            "providers": {**LINEUP["providers"], "worker": {"command": ["python", "agent.py"]}},
            "diagnosis": {"model": "worker:m"},
        })
        target_write_only = pick_diagnosis_target(
            cfg_write_only, self.repo, "codex_sub:gpt-6.2-sol@max", provider_ready=always_ready,
        )
        self.assertEqual(target_write_only["spec"], "agy_sub:gemini-4-carbon@medium")

        cfg_missing = parse_config_dict({**LINEUP, "diagnosis": {"model": "removed_sub:m"}})
        target_missing = pick_diagnosis_target(
            cfg_missing, self.repo, "codex_sub:gpt-6.2-sol@max", provider_ready=always_ready,
        )
        self.assertEqual(target_missing["spec"], "agy_sub:gemini-4-carbon@medium")

    def test_explicit_requested_model_overrides_configured_diagnosis_model(self) -> None:
        cfg = parse_config_dict({**LINEUP, "diagnosis": {"model": "codex_sub:gpt-6.2-sol@max"}})
        target = pick_diagnosis_target(
            cfg, self.repo, "codex_sub:gpt-6.2-sol@max", "agy_sub:gemini-4-carbon@medium",
            provider_ready=always_ready,
        )
        self.assertEqual(target["spec"], "agy_sub:gemini-4-carbon@medium")

    def test_parse_diagnosis_config_validates_model_field(self) -> None:
        cfg_set = parse_config_dict({**LINEUP, "diagnosis": {"model": "  agy_sub:gemini-4-carbon@medium  "}})
        self.assertEqual(cfg_set.diagnosis.model, "agy_sub:gemini-4-carbon@medium")

        cfg_blank = parse_config_dict({**LINEUP, "diagnosis": {"model": "   "}})
        self.assertIsNone(cfg_blank.diagnosis.model)

        for bad in (123, True, ["agy_sub:m"]):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                parse_config_dict({**LINEUP, "diagnosis": {"model": bad}})


class ValidatorTests(unittest.TestCase):
    ALLOWED = ["src/api.py"]
    TRACKED = {"src/api.py", "tests/test_api.py", "README.md", ".baton/baton.toml"}

    def scope(self, add_paths: object, *, allowed: list[str] | None = None, failing: tuple[str, ...] = ()) -> list[str]:
        return validate_scope_extension(add_paths, allowed_paths=self.ALLOWED if allowed is None else allowed,
                                        tracked_paths=self.TRACKED, out_of_scope_tests=failing)

    def test_tracked_files_and_failing_tests_are_accepted(self) -> None:
        self.assertEqual(self.scope(["tests/test_api.py", "tests/test_api.py"]), ["tests/test_api.py"])
        self.assertEqual(self.scope(["tests/test_new.py"], failing=("tests/test_new.py",)), ["tests/test_new.py"])

    def test_unsafe_or_unknown_paths_are_rejected(self) -> None:
        cases = {
            "invalid_path": [["**"], ["tests/*.py"], ["../x"], ["/etc/passwd"], ["C:/x.py"], ["tests\\a.py"],
                             ["tests/"], ["./README.md"], [" README.md"]],
            "protected_path": [[".baton/state.sqlite"], [".baton/baton.toml"], [".git/config"]],
            "unknown_path": [["tests/untracked.py"]],
            "already_allowed": [["src/api.py"]],
            "invalid_add_paths": [[], [f"f{i}.py" for i in range(11)], "README.md"],
        }
        for code, inputs in cases.items():
            for add_paths in inputs:
                with self.subTest(add_paths=add_paths), self.assertRaises(DiagnosisError) as caught:
                    self.scope(add_paths)
                self.assertEqual(caught.exception.code, code)

    def test_a_task_without_allowed_paths_cannot_be_extended(self) -> None:
        with self.assertRaises(DiagnosisError) as caught:
            self.scope(["README.md"], allowed=[])
        self.assertEqual(caught.exception.code, "unrestricted_task")

    def test_gate_timeout_needs_a_timed_out_receipt_and_a_bounded_value(self) -> None:
        self.assertEqual(validate_gate_timeout(3600, latest_exit_code=124), 3600)
        self.assertEqual(validate_gate_timeout(7200, latest_exit_code=124), 7200)
        for value, exit_code, code in ((3600, 1, "not_timed_out"), (3600, None, "not_timed_out"),
                                       (7201, 124, "invalid_gate_timeout"), (1800, 124, "invalid_gate_timeout"),
                                       (True, 124, "invalid_gate_timeout"), (3600.0, 124, "invalid_gate_timeout")):
            with self.subTest(value=value, exit_code=exit_code), self.assertRaises(DiagnosisError) as caught:
                validate_gate_timeout(value, latest_exit_code=exit_code)
            self.assertEqual(caught.exception.code, code)


class ReadOnlyDiagnosisTests(unittest.TestCase):
    """Acceptance 1 and 2: the isolated read-only call and its write detection."""

    def test_diagnosis_runs_in_a_disposable_read_only_checkout(self) -> None:
        run = FailedRun(self)
        before = run.status_porcelain()
        fake = FakeDiagnostician()

        result = run.diagnose(fake)

        [call] = fake.calls
        worktrees = run.repo / ".baton" / "worktrees" / run.run_id
        self.assertTrue(call["workdir"].is_relative_to(worktrees))
        self.assertTrue(call["saw_pinned_test"], "the checkout must be the failed milestone branch")
        flags = read_only_cli_flags(run.cfg.providers["agy_sub"])
        self.assertEqual(call["command"][1:1 + len(flags)], flags)
        self.assertEqual(call["prompt_via"], "stdin")
        self.assertIn("--input-format", call["command"])
        self.assertIn("--output-format", call["command"])
        self.assertEqual(call["command"][call["command"].index("--input-format") + 1], "stream-json")
        self.assertEqual(call["command"][call["command"].index("--output-format") + 1], "stream-json")
        self.assertNotIn("-p", call["command"])
        self.assertNotIn("{prompt}", call["command"])
        self.assertNotIn("--dangerously-skip-permissions", call["command"])
        self.assertFalse(worktrees.exists())
        self.assertEqual(run.status_porcelain(), before)
        self.assertIn("Do not run code", call["prompt"])

        self.assertEqual(result["category"], "deterministic")
        self.assertEqual(result["recommended_action"], {
            "kind": "retry_with_scope", "task_id": "T1", "add_paths": ["tests/test_api.py"],
            "gate_timeout_sec": None, "note": "Update the pinned key set only.",
        })
        self.assertTrue(result["heterogeneous"])
        self.assertFalse(result["superseded"])
        directory = run.run_dir / "diagnosis" / "diagnosis_1"
        self.assertIn("pins the old key set", (directory / "report.md").read_text(encoding="utf-8"))
        saved = json.loads((directory / "result.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["target"], "agy_sub:gemini-4-carbon@medium")
        self.assertEqual(saved["facts"]["failed_tasks"][0]["task_id"], "T1")
        kinds = run.kinds()
        self.assertEqual(kinds[-4:], ["failure_diagnosis_started", "role_invoked", "role_completed",
                                      "failure_diagnosis_completed"])
        self.assertEqual(run.payloads("role_invoked")[-1], {"artifact_key": "diagnosis_1"})
        self.assertEqual(run.payloads("role_completed")[-1]["role"], "failure_diagnostician")
        self.assertTrue((run.run_dir / "out" / "diagnosis_1.json").is_file())
        self.assertEqual(run.payloads("failure_diagnosis_started")[-1], {
            "diagnosis_id": "diagnosis_1", "trigger": "manual", "target": "agy_sub:gemini-4-carbon@medium",
            "failure_epoch": 0,
        })

    def test_any_write_voids_the_diagnosis(self) -> None:
        def tracked(workdir: Path) -> None:
            path = workdir / "src" / "api.py"
            os.chmod(path, path.stat().st_mode | stat.S_IWUSR)
            path.write_text("KEYS = []\n", encoding="utf-8")

        writes = {
            "tracked": tracked,
            "new": lambda workdir: (workdir / "notes.md").write_text("x", encoding="utf-8"),
            "ignored": lambda workdir: (workdir / "debug.log").write_text("x", encoding="utf-8"),
        }
        for name, write in writes.items():
            with self.subTest(write=name):
                run = FailedRun(self)
                before = run.status_porcelain()

                result = run.diagnose(FakeDiagnostician(write=write))

                self.assertIsNone(result)
                self.assertEqual(run.payloads("failure_diagnosis_failed"),
                                 [{"diagnosis_id": "diagnosis_1", "reason": "read_only_violation"}])
                self.assertNotIn("failure_diagnosis_completed", run.kinds())
                self.assertFalse((run.run_dir / "diagnosis" / "diagnosis_1" / "report.md").exists())
                self.assertFalse((run.run_dir / "diagnosis" / "diagnosis_1" / "result.json").exists())
                self.assertFalse((run.run_dir / "out" / "diagnosis_1.json").exists())
                self.assertFalse((run.repo / ".baton" / "worktrees" / run.run_id).exists())
                self.assertEqual(run.status_porcelain(), before)
                overview = diagnosis.diagnosis_overview(run.store, run.repo, run.run_id)
                [entry] = overview["diagnoses"]
                self.assertEqual((entry["status"], entry["reason"]), ("failed", "read_only_violation"))
                self.assertIsNone(entry["category"])
                self.assertIsNone(entry["recommended_action"])
                self.assertIsNone(overview["report_markdown"])

    def test_provider_error_and_unparseable_replies(self) -> None:
        run = FailedRun(self)
        self.assertIsNone(run.diagnose(FakeDiagnostician(status="error")))
        self.assertEqual(run.payloads("failure_diagnosis_failed")[-1]["reason"], "provider_error")

        # Simulated agy denied_actions surfaced as provider error does not become undetermined.
        denied_run = FailedRun(self)
        self.assertIsNone(denied_run.diagnose(FakeDiagnostician(reply="", status="error")))
        self.assertEqual(denied_run.payloads("failure_diagnosis_failed")[-1]["reason"], "provider_error")
        self.assertNotIn("failure_diagnosis_completed", denied_run.kinds())

        result = run.diagnose(FakeDiagnostician(reply="I think the test is pinned."))
        self.assertEqual((result["category"], result["recommended_action"]), ("undetermined", None))
        self.assertEqual(result["parse_error"], "missing_json")

        self.assertIsNone(run.diagnose(FakeDiagnostician(reply="```json\nnot json\n```")))
        self.assertEqual(run.payloads("failure_diagnosis_failed")[-1]["reason"], "invalid_output")

    def test_a_crash_still_records_an_outcome(self) -> None:
        run = FailedRun(self)

        with patch("vibebaton.diagnosis._start_point", side_effect=RuntimeError("boom")), \
                self.assertLogs("vibebaton.diagnosis", level="ERROR"):
            self.assertIsNone(run.diagnose(FakeDiagnostician()))

        self.assertEqual(run.payloads("failure_diagnosis_failed"),
                         [{"diagnosis_id": "diagnosis_1", "reason": "provider_error"}])
        self.assertEqual(diagnosis.list_diagnoses(run.store, run.run_id)[0]["status"], "failed")

    def test_no_read_only_target_is_skipped_quietly(self) -> None:
        config = {"daemon": {"prevent_sleep_windows": False}, "providers": {"worker": {"command": ["python"]}},
                  "roles": {"critical_executor": {"provider": "worker", "model": "m"}}}
        run = FailedRun(self, config=config)

        self.assertIsNone(run.diagnose(FakeDiagnostician()))

        self.assertEqual(run.payloads("failure_diagnosis_skipped"),
                         [{"reason": "no_read_only_target", "failure_epoch": 0, "trigger": "manual"}])
        self.assertNotIn("failure_diagnosis_started", run.kinds())

    def test_the_team_this_run_used_is_the_last_resort(self) -> None:
        """A newcomer runs a recommended team while the example config names providers that are not set up."""
        provider = {"type": "http", "base_url": "https://example.invalid/v1"}
        config = {**LINEUP, "providers": {**LINEUP["providers"], "newcomer": provider}}
        run = FailedRun(self, config=config, overrides={
            "critical_executor": "codex_sub:gpt-6.2-sol@max", "milestone_reviewer": "newcomer:deepseek-v4-pro@high",
        })
        ready = {"newcomer"}

        start = diagnosis.start_failure_diagnosis(run.store, run.cfg, run.repo, run.run_id, trigger="manual", target=None,
                                        locale="en", provider_ready=ready.__contains__)
        self.assertEqual(start.target["spec"], "newcomer:deepseek-v4-pro@high")

        # A configured role that is ready still comes first, as before.
        target = pick_diagnosis_target(run.cfg, run.repo, "codex_sub:gpt-6.2-sol@max", provider_ready=always_ready,
                                       run_specs=["newcomer:deepseek-v4-pro@high"])
        self.assertEqual(target["spec"], "agy_sub:gemini-4-carbon@medium")


class VerdictValidationTests(unittest.TestCase):
    def test_invalid_proposals_are_dropped_with_a_reason(self) -> None:
        run = FailedRun(self)
        actions = {
            "unknown_path": {"kind": "retry_with_scope", "task_id": "T1", "add_paths": ["tests/missing.py"]},
            "unknown_task": {"kind": "retry_with_scope", "task_id": "T9", "add_paths": ["tests/test_api.py"]},
            "unknown_task_list": {"kind": "retry", "task_id": ["T1"]},
            "unknown_task_dict": {"kind": "retry", "task_id": {"T1": 1}},
            "not_timed_out": {"kind": "retry_with_gate_timeout", "task_id": "T1", "gate_timeout_sec": 3600},
            "invalid_action": {"kind": "rm -rf"},
        }
        for reason, action in actions.items():
            with self.subTest(reason=reason):
                result = run.diagnose(FakeDiagnostician(verdict(action=action)))
                self.assertIsNone(result["recommended_action"])
                self.assertEqual(result["action_rejected"], reason.removesuffix("_list").removesuffix("_dict"))
                self.assertEqual(run.payloads("failure_diagnosis_completed")[-1]["recommended_action"], None)

    def test_transient_with_an_exec_error_stays_transient(self) -> None:
        """Acceptance 9: a provider failure diagnosed as transient keeps its category."""
        run = FailedRun(self, exec_error=True, out_of_scope=())

        result = run.diagnose(FakeDiagnostician(verdict("transient", {"kind": "retry"})))

        self.assertEqual(result["category"], "transient")
        self.assertIsNone(result["category_overridden"])
        self.assertEqual(result["recommended_action"]["kind"], "retry")

    def test_transient_conflicting_with_signals_is_downgraded(self) -> None:
        """Acceptance 9: repeated identical gate failures are not transient."""
        run = FailedRun(self, out_of_scope=())

        result = run.diagnose(FakeDiagnostician(verdict("transient", {"kind": "retry"})))

        self.assertEqual(result["category"], "undetermined")
        self.assertEqual(result["model_category"], "transient")
        self.assertEqual(result["category_overridden"], "conflicts_with_signals")

    def test_gate_timeout_proposal_after_a_timeout(self) -> None:
        """Acceptance 9 (backend part): exit 124 makes a longer gate timeout a valid proposal."""
        run = FailedRun(self, exit_codes=(1, 124), out_of_scope=())
        action = {"kind": "retry_with_gate_timeout", "task_id": "T1", "gate_timeout_sec": 3600}

        result = run.diagnose(FakeDiagnostician(verdict("transient", action)))

        self.assertEqual(result["category"], "transient")
        self.assertEqual(result["recommended_action"]["gate_timeout_sec"], 3600)


class StyleAndFactsSeparationTests(unittest.TestCase):
    """Acceptance 6: the expression style only changes the narrative part of the prompt."""

    def test_two_styles_share_facts_and_verdict(self) -> None:
        run = FailedRun(self)
        first, second = FakeDiagnostician(), FakeDiagnostician()
        plain = {"tone": "direct", "clarity": "plain", "structure": "bullets"}
        technical = {"tone": "strict", "clarity": "technical", "structure": "detailed"}

        a = run.diagnose(first, expression_style=plain)
        b = run.diagnose(second, expression_style=technical)

        for key in ("category", "recommended_action", "root_cause", "signals"):
            self.assertEqual(a[key], b[key], key)
        # The second snapshot also counts the first diagnosis call itself in the run usage.
        strip = lambda facts: {k: v for k, v in facts.items() if k != "limit_state"}  # noqa: E731
        self.assertEqual(strip(a["facts"]), strip(b["facts"]))
        self.assertEqual(b["facts"]["limit_state"]["usage"]["invocations"],
                         a["facts"]["limit_state"]["usage"]["invocations"] + 1)

        def without_style(prompt: str) -> str:
            start = prompt.index("## Narrative style")
            return prompt[:start] + prompt[prompt.index("## Run facts"):]

        prompt_a, prompt_b = first.calls[0]["prompt"], second.calls[0]["prompt"]
        self.assertNotEqual(prompt_a, prompt_b)
        self.assertEqual(without_style(prompt_a), without_style(prompt_b))
        self.assertIn("Technical: precise engineering language", prompt_b)

    def test_model_text_does_not_repeat_into_facts(self) -> None:
        run = FailedRun(self)
        recorded = failure_facts(run.store, run.run_id)
        reply = verdict(narrative="It ran 99 times in 5 seconds and exited 7.")

        result = run.diagnose(FakeDiagnostician(reply))

        self.assertEqual(result["facts"], recorded)
        self.assertEqual(result["facts"]["failed_tasks"][0]["attempts"], 3)


class LimitTests(unittest.TestCase):
    """Acceptance 5: diagnosis calls count against [limits] and stop at the limit."""

    def test_diagnosis_uses_the_last_invocation_and_then_stops(self) -> None:
        run = FailedRun(self, max_invocations=4)
        fake = FakeDiagnostician()
        with patch("vibebaton.cli_runner.run_provider_cli", fake):
            result = asyncio.run(diagnosis.auto_diagnose_failed_run(
                run.store, run.cfg, run.repo, run.run_id, provider_ready=always_ready,
            ))
        self.assertIsNotNone(result)
        events = run.store.get_events(run.run_id, limit=-1)
        self.assertEqual(compute_run_limit_state(events)["usage"]["invocations"], 4)
        self.assertEqual(len(fake.calls), 1)

        later = FakeDiagnostician()
        with patch("vibebaton.cli_runner.run_provider_cli", later), self.assertRaises(DiagnosisSkipped):
            diagnosis.start_failure_diagnosis(run.store, run.cfg, run.repo, run.run_id, trigger="manual",
                                              target=None, locale="en", provider_ready=always_ready)
        with self.assertRaises(DiagnosisSkipped):
            diagnosis.run_diagnosis_chat(run.store, run.cfg, run.repo, run.run_id, "diagnosis_1", "Why?",
                                         locale="en", dispatch=self.fail)
        self.assertEqual(later.calls, [])
        self.assertEqual([p["reason"] for p in run.payloads("failure_diagnosis_skipped")],
                         ["limit_reached", "limit_reached"])
        self.assertNotIn("limit_reached", run.kinds())
        self.assertEqual(compute_run_limit_state(run.store.get_events(run.run_id, limit=-1))["usage"]["invocations"], 4)


class ChatTests(unittest.TestCase):
    def _conversation(self, run=None):
        run = run or FailedRun(self)
        self.assertIsNotNone(run.diagnose(FakeDiagnostician()))

        def ask(message, answer):
            return diagnosis.run_diagnosis_chat(
                run.store, run.cfg, run.repo, run.run_id, "diagnosis_1", message, locale="zh",
                dispatch=lambda **_: ("local", answer),
            )["turn"]

        return run, run.run_dir / "diagnosis" / "diagnosis_1" / "chat.jsonl", ask

    def test_completed_diagnosis_with_large_gate_receipts_can_still_take_questions(self):
        run = FailedRun(self)
        for _ in range(18):
            run.store.log_event(run.run_id, "gate_receipt", task_id="T1", milestone_id="M1",
                                payload=receipt_payload("task", "T1", {
                                    "command": VERIFY, "exit_code": 1, "duration_sec": 2,
                                    "stdout": "", "stderr": "项目校验记录项" * 580,
                                }))
        _, path, ask = self._conversation(run)
        self.assertGreater(path.with_name("result.json").stat().st_size, ARTIFACT_MAX_BYTES)
        self.assertEqual(ask("Which gate?", "The API tests"), 1)

    def test_invalid_or_conflicting_results_never_dispatch_and_legacy_target_still_works(self):
        run, chat, ask = self._conversation()
        path = chat.with_name("result.json")
        saved = json.loads(path.read_text(encoding="utf-8"))
        legacy = json.dumps({"target": saved["target"]}).encode()
        before = run.kinds()
        for name, data in (
            ("invalid utf8", legacy[:-1] + b', "detail":"\xe6"}'),
            ("broken json", legacy[:-1]),
            ("no model", b"{}"),
            ("another model", {"target": "codex_sub:other"}),
            ("another diagnosis", {"diagnosis_id": "diagnosis_2"}),
            ("another trigger", {"trigger": "other"}),
            ("another run", {"facts": {"run": {"run_id": "another"}}}),
            ("another failure", {"failure_epoch": 1}),
            ("another snapshot", {"facts": {"failure_epoch": 1}}),
        ):
            with self.subTest(name=name):
                path.write_bytes(data if isinstance(data, bytes) else json.dumps({**saved, **data}).encode())
                with self.assertRaises(DiagnosisError) as caught:
                    ask("Why?", "Should not run")
                self.assertEqual(caught.exception.code, "unknown_diagnosis")
        path.write_bytes(legacy.ljust(2 * 1024 * 1024 + 1))
        with self.assertRaisesRegex(DiagnosisError, "2 MiB"):
            ask("Why?", "Should not parse a valid prefix")
        self.assertEqual(run.kinds(), before)
        self.assertFalse(chat.exists())
        path.write_bytes(legacy.ljust(2 * 1024 * 1024))
        self.assertEqual(ask("Why?", "Answer"), 1)

    def test_pasted_unicode_separators_and_missing_final_newline_keep_both_turns(self):
        run, path, ask = self._conversation()
        text = ["门禁\u2028未完成？", "第一行\u2029第二行", "补充\u0085问题", "第二轮"]
        self.assertEqual(ask(*text[:2]), 1)
        path.write_bytes(path.read_bytes().rstrip(b"\r\n"))
        self.assertEqual(ask(*text[2:]), 2)
        chat = diagnosis.diagnosis_overview(run.store, run.repo, run.run_id)["chat"]
        self.assertEqual([row["content"] for row in chat], text)
        self.assertEqual((run.run_dir / "out" / "diagnosis_1_chat_1.json").read_text(encoding="utf-8"), text[1])

    def test_unfinished_chat_does_not_overwrite_previous_receipts_or_swallow_the_next_question(self):
        run, path, ask = self._conversation()
        self.assertEqual(ask("First?", "One"), 1)
        first = path.read_bytes()
        self.assertEqual(ask("Second?", "Two"), 2)
        path.write_bytes(first + b'{"role":"user","content":"\xe6')
        self.assertEqual(ask("Third?", "Three"), 3)
        self.assertEqual((run.run_dir / "out" / "diagnosis_1_chat_2.json").read_text(encoding="utf-8"), "Two")
        self.assertEqual([item["turn"] for item in run.payloads("failure_chat_turn")], [1, 2, 3])
        self.assertEqual([row["content"] for row in diagnosis.read_chat(run.repo, run.run_id, "diagnosis_1")],
                         ["First?", "One", "Third?", "Three"])

    def test_orphaned_answer_and_question_cannot_share_a_turn_across_a_complete_pair(self):
        _, path, ask = self._conversation()
        path.write_bytes(b'{"role":"assistant","content":"One"}\r\n')
        self.assertEqual(ask("Second?", "Two"), 2)
        with path.open("ab") as stream:
            stream.write(b'{"role":"user","content":"Third?"}\n{"role":"assistant"')
        self.assertEqual(ask("Fourth?", "Four"), 4)

    def test_read_chat_rejects_symlink_and_junction_redirects(self):
        run, path, _ = self._conversation()
        outside = run.repo.parent / "outside_chat"
        outside.mkdir(exist_ok=True)
        secret_file = outside / "chat.jsonl"
        secret_file.write_bytes(b'{"role":"user","content":"SECRET"}\n')

        # 1) Symlinked chat.jsonl file (when platform permits file symlinks).
        path.parent.mkdir(parents=True, exist_ok=True)
        tested = False
        try:
            path.symlink_to(secret_file)
        except (NotImplementedError, OSError):
            pass
        else:
            tested = True
            self.assertEqual(diagnosis.read_chat(run.repo, run.run_id, "diagnosis_1"), [])
            path.unlink()

        # 2) Redirected diagnosis directory (symlink or Windows directory junction).
        diag_parent = run.run_dir / "diagnosis"
        outside_diag = outside / "diag_root"
        (outside_diag / "diagnosis_1").mkdir(parents=True, exist_ok=True)
        (outside_diag / "diagnosis_1" / "chat.jsonl").write_bytes(b'{"role":"user","content":"SECRET_DIR"}\n')
        import shutil
        shutil.rmtree(diag_parent)
        try:
            diag_parent.symlink_to(outside_diag, target_is_directory=True)
        except (NotImplementedError, OSError):
            if os.name == "nt":
                import _winapi
                _winapi.CreateJunction(str(outside_diag), str(diag_parent))
                tested = True
        else:
            tested = True
        if not tested:
            self.skipTest("Symlinks and junctions are unavailable")
        self.assertEqual(diagnosis.read_chat(run.repo, run.run_id, "diagnosis_1"), [])

    def test_read_chat_bounds_oversized_file_and_drops_partial_final_line(self):
        run, path, _ = self._conversation()
        path.parent.mkdir(parents=True, exist_ok=True)
        line1 = b'{"role":"user","content":"First"}\n'
        line2 = b'{"role":"assistant","content":"Second"}\n'
        line3 = '{"role":"user","content":"Third \u4e2d\u6587 payload"}\n'.encode("utf-8")
        line4 = b'{"role":"assistant","content":"Fourth"}\n'
        path.write_bytes(line1 + line2 + line3 + line4)

        # Cap cuts right through the multibyte UTF-8 sequence in line3.
        cap = len(line1) + len(line2) + 33
        with patch.object(diagnosis, "_MAX_CHAT_BYTES", cap):
            turns = diagnosis.read_chat(run.repo, run.run_id, "diagnosis_1")
        self.assertEqual([t["content"] for t in turns], ["First", "Second"])

        # Cap smaller than the first line returns empty cleanly.
        with patch.object(diagnosis, "_MAX_CHAT_BYTES", 10):
            self.assertEqual(diagnosis.read_chat(run.repo, run.run_id, "diagnosis_1"), [])

    def test_chat_turns_are_metered_saved_and_run_outside_the_repo(self) -> None:
        run = FailedRun(self)
        run.diagnose(FakeDiagnostician())
        seen: list[dict[str, Any]] = []

        def fake_cli(provider: Any, *, workdir: Path, prompt: str, **kwargs: Any) -> Any:
            seen.append({"workdir": Path(workdir), "command": list(provider.command), "prompt": prompt})

            # agy answers in stream JSON; the final result event carries the Markdown.
            event = {"event": "result", "result": {"status": "SUCCESS", "response": f"Answer {len(seen)}"}}

            async def reply() -> CLIResult:
                return CLIResult("ok", 0, json.dumps(event) + "\n", "", 0.5, [])
            return reply()

        with patch("vibebaton.cli_runner.run_provider_cli", fake_cli):
            first = diagnosis.run_diagnosis_chat(run.store, run.cfg, run.repo, run.run_id, "diagnosis_1",
                                                 "Why did it fail?", locale="en")
            second = diagnosis.run_diagnosis_chat(run.store, run.cfg, run.repo, run.run_id, "diagnosis_1",
                                                  "Which file?", locale="zh")

        self.assertEqual((first["turn"], first["reply"]), (1, "Answer 1"))
        self.assertEqual((second["turn"], second["reply"]), (2, "Answer 2"))
        self.assertEqual(first["responding_model"], "agy_sub:gemini-4-carbon@medium")
        for call in seen:
            self.assertFalse(call["workdir"].resolve().is_relative_to(run.repo))
            self.assertIn("plan", call["command"])
        self.assertIn("Why did it fail?", seen[1]["prompt"])
        self.assertIn("Answer 1", seen[1]["prompt"])
        self.assertIn("Simplified Chinese", seen[1]["prompt"])
        self.assertEqual([t["role"] for t in diagnosis.read_chat(run.repo, run.run_id, "diagnosis_1")],
                         ["user", "assistant", "user", "assistant"])
        self.assertEqual(run.payloads("failure_chat_turn"), [
            {"diagnosis_id": "diagnosis_1", "turn": 1, "artifact_key": "diagnosis_1_chat_1"},
            {"diagnosis_id": "diagnosis_1", "turn": 2, "artifact_key": "diagnosis_1_chat_2"},
        ])
        self.assertIn({"artifact_key": "diagnosis_1_chat_2"}, run.payloads("role_invoked"))
        self.assertTrue((run.run_dir / "prompts" / "diagnosis_1_chat_2.md").is_file())
        self.assertEqual((run.run_dir / "out" / "diagnosis_1_chat_2.json").read_text(encoding="utf-8"), "Answer 2")

    def test_queued_question_cannot_pair_a_previous_report_with_a_new_failure(self) -> None:
        run, history, ask = self._conversation()
        calls = run.payloads("role_invoked")
        lock = diagnosis._chat_lock

        def after_retry(*args):
            run.store.retry_failed_run(run.run_id, resume_message="Retry while waiting for a reply")
            run.store.update_run_status(run.run_id, RunStatus.FAILED)
            return lock(*args)

        with patch.object(diagnosis, "_chat_lock", after_retry), self.assertRaises(DiagnosisError) as caught:
            ask("Why?", "obsolete answer")
        self.assertEqual(caught.exception.code, "diagnosis_stale")
        self.assertEqual(run.payloads("role_invoked"), calls)
        self.assertFalse(history.exists())
        self.assertFalse((run.run_dir / "prompts" / "diagnosis_1_chat_1.md").exists())

    def test_a_retry_makes_the_diagnosis_stale(self) -> None:
        run = FailedRun(self)
        run.diagnose(FakeDiagnostician())
        run.store.log_event(run.run_id, "failure_retried", actor="human", payload={"task_ids": ["T1"]})

        with self.assertRaises(DiagnosisError) as caught:
            diagnosis.run_diagnosis_chat(run.store, run.cfg, run.repo, run.run_id, "diagnosis_1", "Why?",
                                         locale="en", dispatch=self.fail)

        self.assertEqual(caught.exception.code, "diagnosis_stale")
        self.assertTrue(diagnosis.list_diagnoses(run.store, run.run_id)[0]["superseded"])


FAILING_GATE = f'"{sys.executable}" -c "raise SystemExit(1)"'
EXECUTOR_OVERRIDE = {"critical_executor": "codex_sub:gpt-6.2-sol@max"}


def failing_plan() -> PlanDAG:
    task = TaskSpec(
        "T1", "Add the policies key", assignee_role="critical_executor", reviewer_role=None,
        escalate_role="critical_executor", verify_cmd=FAILING_GATE, max_self_heal=0, allowed_paths=["src/api.py"],
    )
    return PlanDAG("v1", "S", [MilestoneSpec("M1", "API", tasks=[task])])


class EngineCliFake:
    """Replaces engine.run_provider_cli: workers change nothing, the diagnostician replies with a verdict."""

    def __init__(self) -> None:
        self.roles: list[str] = []
        self.diagnosis_workdirs: list[Path] = []

    async def __call__(self, provider: Any, **kwargs: Any) -> CLIResult:
        role = kwargs["extra_env"]["VIBEBATON_ROLE"]
        self.roles.append(role)
        if role == diagnosis.ROLE:
            self.diagnosis_workdirs.append(Path(kwargs["workdir"]))
            text = verdict(action={"kind": "retry"})
        elif role == "tactical_planner":
            text = json.dumps(failing_plan().to_dict())
        elif role == "milestone_reviewer":
            text = fx.pass_review(kwargs["prompt"], "OK")
        else:
            text = "done"
        return CLIResult("ok", 0, text, "", 0.1, list(provider.command))


def ready_probe(*_args: Any, provider: str | None = None, **_kwargs: Any) -> dict[str, Any]:
    return {"ok": True, "provider": provider or "", "detail": "fake", "latency_ms": 0.0, "install_hint": ""}


class AutoDiagnosisHookTests(unittest.TestCase):
    """Acceptance 3: every entry runs execute_run, which diagnoses a new failure exactly once."""

    def setUp(self) -> None:
        self.fixture = self.enterContext(LineageFixture())
        self.fixture.add_commit(".gitignore", ".baton/\n", "Ignore runtime files")
        self.repo = self.fixture.repo.resolve()
        baton = self.repo / ".baton"
        baton.mkdir()
        (baton / "00_RFC.md").write_text("# Add the policies key\n\n## Verification & Acceptance Criteria\n1. The API keys include policies.\n", encoding="utf-8")
        (baton / "plan.json").write_text(json.dumps(failing_plan().to_dict()), encoding="utf-8")
        self.config_path = baton / "config.json"
        self.write_config()
        self.cli = EngineCliFake()
        self.enterContext(patch("vibebaton.engine.run_provider_cli", new=self.cli))
        self.enterContext(patch("vibebaton.credentials.probe_role_or_provider", new=ready_probe))
        self.enterContext(patch("vibebaton.engine.pricing.trigger_background_pricing_sync"))

    def write_config(self, **diagnosis_table: bool) -> None:
        config = {**LINEUP, "notifications": {"enabled": False}, "pricing": {"auto_sync": False}}
        if diagnosis_table:
            config["diagnosis"] = diagnosis_table
        self.config_path.write_text(json.dumps(config), encoding="utf-8")

    def store(self) -> Any:
        from vibebaton.db import StateStore

        return StateStore(self.repo / ".baton" / "state.sqlite")

    def auto_starts(self, run_id: str) -> list[dict[str, Any]]:
        return [json.loads(e["payload_json"]) for e in self.store().get_events(run_id, limit=-1)
                if e["kind"] == "failure_diagnosis_started" and json.loads(e["payload_json"])["trigger"] == "auto"]

    def cli_run(self) -> tuple[int, str]:
        from vibebaton import cli

        with all_ready_host():
            code = cli.main([
                "run", "--repo", str(self.repo), "--config", str(self.config_path), "--rfc", ".baton/00_RFC.md",
                "--plan", ".baton/plan.json", "--override", "critical_executor=codex_sub:gpt-6.2-sol@max",
            ])
        return code, self.store().get_latest_run()["id"]

    def test_cli_run_diagnoses_its_failure_once(self) -> None:
        code, run_id = self.cli_run()

        self.assertEqual(code, 1)
        store = self.store()
        self.assertEqual(store.get_run(run_id)["status"], "FAILED")
        self.assertEqual(len(self.auto_starts(run_id)), 1)
        self.assertEqual(self.cli.roles.count(diagnosis.ROLE), 1)
        [workdir] = self.cli.diagnosis_workdirs
        self.assertTrue(workdir.is_relative_to(self.repo / ".baton" / "worktrees" / run_id))
        self.assertFalse((self.repo / ".baton" / "worktrees" / run_id).exists())
        kinds = [e["kind"] for e in store.get_events(run_id, limit=-1)]
        self.assertIn("failure_diagnosis_completed", kinds)
        self.assertEqual(json.loads(next(e for e in store.get_events(run_id, limit=-1)
                                         if e["kind"] == "failure_diagnosis_started")["payload_json"])["target"],
                         "agy_sub:gemini-4-carbon@medium")

        from vibebaton.config import HotReloadConfig
        from vibebaton.engine import OrchestrationEngine, RunTerminalError

        engine = OrchestrationEngine(self.repo, HotReloadConfig(self.config_path), store)
        with self.assertRaises(RunTerminalError):
            asyncio.run(engine.execute_run(run_id))
        self.assertEqual(len(self.auto_starts(run_id)), 1)
        self.assertEqual(self.cli.roles.count(diagnosis.ROLE), 1)

    def test_mcp_start_diagnoses_its_failure_once(self) -> None:
        from vibebaton import cli
        from vibebaton.mcp_server import VibeBatonMCPServer

        def daemon_in_process(repo: Path, config_path: Path, run_id: str) -> int:
            cli.main(["daemon", "--repo", str(repo), "--config", str(config_path), "--run-id", run_id])
            return 4242

        mcp = VibeBatonMCPServer(default_repo=self.repo, explicit_config=self.config_path)
        with all_ready_host(), patch("vibebaton.mcp_server._spawn_detached_daemon", new=daemon_in_process):
            started = mcp.dispatch_tool("baton_start", {
                "rfc_path": ".baton/00_RFC.md", "plan_path": ".baton/plan.json", "model_overrides": EXECUTOR_OVERRIDE,
            })

        self.assertEqual(self.store().get_run(started["run_id"])["status"], "FAILED")
        self.assertEqual(len(self.auto_starts(started["run_id"])), 1)

    def test_switched_off_means_no_diagnosis(self) -> None:
        self.write_config(auto_on_failure=False)

        code, run_id = self.cli_run()

        self.assertEqual(code, 1)
        self.assertEqual(self.auto_starts(run_id), [])
        self.assertNotIn(diagnosis.ROLE, self.cli.roles)
        skipped = [json.loads(e["payload_json"]) for e in self.store().get_events(run_id, limit=-1)
                   if e["kind"] == "failure_diagnosis_skipped"]
        self.assertEqual(skipped, [{"reason": "disabled", "failure_epoch": 0, "trigger": "auto"}])

    def test_a_broken_diagnosis_never_reaches_the_caller(self) -> None:
        with patch("vibebaton.diagnosis.auto_diagnose_failed_run", side_effect=RuntimeError("boom")), \
                self.assertLogs("vibebaton.engine", level="ERROR"):
            code, run_id = self.cli_run()

        self.assertEqual(code, 1)
        self.assertEqual(self.store().get_run(run_id)["status"], "FAILED")


class SubscriptionOnlyDiagnosisTests(unittest.TestCase):
    @staticmethod
    def _config(*, subscription_only: bool, diagnosis_model: str | None = None) -> dict[str, Any]:
        cfg: dict[str, Any] = {
            "daemon": {"prevent_sleep_windows": False},
            "policies": {"subscription_only": subscription_only},
            "providers": {
                "openai_http": {
                    "type": "http", "base_url": "https://example.invalid/v1", "api_key_env": "OPENAI_API_KEY",
                },
                "claude_sub": {"command": ["claude", "-p", "{prompt}", "--model", "{model_name}"]},
            },
            "roles": {
                "brainstorm_and_final_gate": {"provider": "openai_http", "model": "gpt-4o"},
                "milestone_reviewer": {"provider": "claude_sub", "model": "claude-sonnet-4-6"},
                "critical_executor": {"provider": "claude_sub", "model": "claude-opus-4-6"},
            },
        }
        if diagnosis_model is not None:
            cfg["diagnosis"] = {"model": diagnosis_model}
        return cfg

    def test_subscription_only_skips_metered_http_without_attribute_error(self) -> None:
        repo = Path(self.enterContext(LineageFixture()).repo)
        cfg = parse_config_dict(self._config(subscription_only=True))

        target = pick_diagnosis_target(cfg, repo, None, provider_ready=lambda _: True)

        self.assertIsNotNone(target)
        assert target is not None
        self.assertEqual(target["provider"], "claude_sub")
        self.assertEqual(target["spec"], "claude_sub:claude-sonnet-4-6")

        cfg_configured = parse_config_dict(
            self._config(subscription_only=True, diagnosis_model="openai_http:gpt-4o"),
        )
        fallback_target = pick_diagnosis_target(cfg_configured, repo, None, provider_ready=lambda _: True)
        self.assertIsNotNone(fallback_target)
        assert fallback_target is not None
        self.assertEqual(fallback_target["provider"], "claude_sub")

    def test_subscription_only_rejects_explicit_requested_metered_http(self) -> None:
        repo = Path(self.enterContext(LineageFixture()).repo)
        cfg = parse_config_dict(self._config(subscription_only=True))

        with self.assertRaises(DiagnosisError) as caught:
            pick_diagnosis_target(cfg, repo, None, requested="openai_http:gpt-4o", provider_ready=always_ready)

        self.assertEqual(caught.exception.code, "subscription_only")

    def test_run_level_subscription_only_lock_enforced_by_start_and_web(self) -> None:
        from vibebaton import web_diagnosis
        from vibebaton.web_server import _BadRequest

        run = FailedRun(self, config=self._config(subscription_only=False))
        run.store.log_event(
            run.run_id, "guided_launch_selection", payload={"subscription_only": True},
        )

        # 1) Explicit metered HTTP model in post_run_diagnosis must be rejected.
        with self.assertRaises(_BadRequest):
            web_diagnosis.post_run_diagnosis(
                run.store, run.cfg, run.run_id, {"locale": "en", "model": "openai_http:gpt-4o"},
                credentials_path=run.repo / ".baton" / "creds.yaml", provider_ready=always_ready,
                dispatch=lambda _start: None,
            )

        # 2) Auto target selection in post_run_diagnosis must skip openai_http and pick claude_sub.
        dispatched: list[diagnosis.DiagnosisStart] = []
        status, body = web_diagnosis.post_run_diagnosis(
            run.store, run.cfg, run.run_id, {"locale": "en", "model": None},
            credentials_path=run.repo / ".baton" / "creds.yaml", provider_ready=always_ready,
            dispatch=dispatched.append,
        )
        self.assertEqual(status, 202)
        self.assertEqual(body["target"], "claude_sub:claude-sonnet-4-6")
        self.assertEqual(dispatched[0].target["provider"], "claude_sub")

        # 3) Direct start_failure_diagnosis on a fresh run also respects run-level lock.
        run2 = FailedRun(self, config=self._config(subscription_only=False))
        run2.store.log_event(
            run2.run_id, "guided_launch_selection", payload={"subscription_only": True},
        )
        start = diagnosis.start_failure_diagnosis(
            run2.store, run2.cfg, run2.repo, run2.run_id,
            trigger="auto", target=None, locale="en", provider_ready=always_ready,
        )
        self.assertEqual(start.target["provider"], "claude_sub")
        self.assertEqual(start.target["spec"], "claude_sub:claude-sonnet-4-6")

    def test_controls_allow_http_when_unlocked_and_subscription_cli_when_locked(self) -> None:
        repo = Path(self.enterContext(LineageFixture()).repo)
        cfg_unlocked = parse_config_dict(self._config(subscription_only=False))

        auto_http = pick_diagnosis_target(cfg_unlocked, repo, None, provider_ready=always_ready)
        self.assertIsNotNone(auto_http)
        assert auto_http is not None
        self.assertEqual(auto_http["spec"], "openai_http:gpt-4o")

        explicit_http = pick_diagnosis_target(
            cfg_unlocked, repo, None, requested="openai_http:gpt-4o", provider_ready=always_ready,
        )
        self.assertEqual(explicit_http["spec"], "openai_http:gpt-4o")

        cfg_locked = parse_config_dict(self._config(subscription_only=True))
        explicit_sub = pick_diagnosis_target(
            cfg_locked, repo, None, requested="claude_sub:claude-sonnet-4-6", provider_ready=always_ready,
        )
        self.assertEqual(explicit_sub["spec"], "claude_sub:claude-sonnet-4-6")

        run = FailedRun(self, config=self._config(subscription_only=True))
        fake = FakeDiagnostician()
        result = run.diagnose(fake)
        self.assertIsNotNone(result)
        assert result is not None
        self.assertEqual(result["category"], "deterministic")
        self.assertEqual(run.payloads("failure_diagnosis_started")[-1]["target"], "claude_sub:claude-sonnet-4-6")


if __name__ == "__main__":
    unittest.main()
