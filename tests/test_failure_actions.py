"""Phase 11 M2: guarded retry actions, the retry note and the engine's auto-apply.

    POST /api/runs/<id>/retry  body (all optional; an empty body is the plain retry of before):
        {note, note_source: "human" | "diagnosis", diagnosis_id, idempotency_key,
         scope_extension: {task_id, add_paths}, gate_timeout_sec}
      -> 200 {run_id, status: "RUNNING", retried_tasks, daemon_pid, applied?}
      -> 200 {run_id, status, retried_tasks, applied, replayed: true} for a known idempotency_key
      -> 400 a rejected field, 409 RUN_NOT_FAILED | DIAGNOSIS_STALE | RUN_BUSY
"""

from __future__ import annotations

import asyncio
import json
import sys
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

from tests import repair_fixtures as fx
from tests.lineage_fixtures import LineageFixture
from tests.readiness_fixtures import all_ready_host
from tests.test_failure_diagnosis import LINEUP, FailedRun, FakeDiagnostician, ready_probe, verdict
from tests.test_failure_diagnosis_web import _RunServerCase
from vibebaton import diagnosis
from vibebaton.cli_runner import CLIResult
from vibebaton.diagnosis import DiagnosisError
from vibebaton.gates import GateCommandResult
from vibebaton.git_ops import _run_git
from vibebaton.schemas import MilestoneSpec, PlanDAG, RunStatus, TaskSpec

SCOPE = {"task_id": "T1", "add_paths": ["tests/test_api.py"]}


def snapshot(run: FailedRun) -> tuple[Any, ...]:
    """Everything a rejected retry must leave untouched."""
    store = run.store
    return (
        [(e["id"], e["kind"], e["payload_json"]) for e in store.get_events(run.run_id, limit=-1)],
        store.get_run(run.run_id)["status"],
        [(t["id"], t["status"], t["self_heal_count"]) for t in store.get_tasks(run.run_id)],
        [(m["id"], m["status"]) for m in store.get_milestones(run.run_id)],
    )


class RetryTransactionTests(unittest.TestCase):
    """Acceptance 7 (d), (f) and 8 at the store: one transaction validates, records and reopens."""

    def test_plain_retry_records_exactly_what_it_did_before(self) -> None:
        run = FailedRun(self)

        retried = run.store.retry_failed_run(run.run_id)

        self.assertEqual(retried, ["T1"])
        self.assertIsNone(retried.applied)
        [event] = [e for e in run.store.get_events(run.run_id, limit=-1) if e["kind"] == "failure_retried"]
        self.assertEqual((event["actor"], event["task_id"], event["payload_json"]),
                         ("human", None, '{"task_ids": ["T1"], "milestone_ids": ["M1"]}'))
        self.assertEqual(event["message"], "Retrying failed run (T1)")
        self.assertEqual(run.store.get_run(run.run_id)["status"], RunStatus.PAUSED.value)

    def test_scope_extension_with_a_diagnosis_note_is_recorded_once(self) -> None:
        run = FailedRun(self)
        run.diagnose(FakeDiagnostician())

        retried = run.store.retry_failed_run(
            run.run_id, scope_extension=SCOPE, diagnosis_id="diagnosis_1", note="Update the pinned key set only.",
            note_source="diagnosis", idempotency_key="key-1",
        )

        self.assertEqual(retried, ["T1"])
        [scope_event] = [e for e in run.store.get_events(run.run_id, limit=-1) if e["kind"] == "task_scope_extended"]
        self.assertEqual((scope_event["actor"], scope_event["task_id"]), ("human", "T1"))
        self.assertEqual(json.loads(scope_event["payload_json"]), {
            "task_id": "T1", "added_paths": ["tests/test_api.py"], "previous_allowed_paths": ["src/api.py"],
            "effective_allowed_paths": ["src/api.py", "tests/test_api.py"], "diagnosis_id": "diagnosis_1",
            "failure_epoch": 0, "actor": "human", "source": "human",
        })
        self.assertEqual(retried.applied, {"scope_extension_event_id": scope_event["id"], "gate_timeout_event_id": None,
                                           "note": "Update the pinned key set only."})
        self.assertEqual(run.payloads("failure_retried"), [{
            "task_ids": ["T1"], "milestone_ids": ["M1"], "note": "Update the pinned key set only.", "note_source": "diagnosis",
            "diagnosis_id": "diagnosis_1", "idempotency_key": "key-1", "source": "human", "applied": retried.applied,
        }])
        self.assertNotIn("gate_timeout_extended", run.kinds())

        # (f) The same key replays the first result, even though the run is no longer FAILED.
        before = snapshot(run)
        replayed = run.store.retry_failed_run(run.run_id, scope_extension=SCOPE, idempotency_key="key-1")
        self.assertTrue(replayed.replayed)
        self.assertEqual((replayed, replayed.applied), (["T1"], retried.applied))
        self.assertEqual(snapshot(run), before)

    def test_a_note_without_a_source_is_the_owners(self) -> None:
        run = FailedRun(self)

        retried = run.store.retry_failed_run(run.run_id, note="  Keep the old keys working.  ")

        self.assertEqual(retried.applied, {"scope_extension_event_id": None, "gate_timeout_event_id": None,
                                           "note": "Keep the old keys working."})
        [payload] = run.payloads("failure_retried")
        self.assertEqual((payload["note_source"], payload["source"], payload["diagnosis_id"]), ("human", "human", None))

    def test_gate_timeout_after_a_timed_out_gate(self) -> None:
        run = FailedRun(self, exit_codes=(1, 124), out_of_scope=())

        retried = run.store.retry_failed_run(run.run_id, gate_timeout_sec=3600)

        [event] = [e for e in run.store.get_events(run.run_id, limit=-1) if e["kind"] == "gate_timeout_extended"]
        self.assertEqual(json.loads(event["payload_json"]), {
            "timeout_sec": 3600, "previous_timeout_sec": 1800, "task_ids": ["T1"], "diagnosis_id": None,
            "actor": "human", "source": "human",
        })
        self.assertEqual(retried.applied["gate_timeout_event_id"], event["id"])
        self.assertEqual(diagnosis.effective_gate_timeout(run.store.get_events(run.run_id, limit=-1)), 3600)

    def test_rejected_options_write_nothing(self) -> None:
        """Acceptance 8: every rejection leaves events, statuses and budgets as they were."""
        run = FailedRun(self)
        run.diagnose(FakeDiagnostician())
        cases: list[tuple[str, dict[str, Any]]] = [
            ("invalid_path", {"scope_extension": {"task_id": "T1", "add_paths": ["**"]}}),
            ("invalid_path", {"scope_extension": {"task_id": "T1", "add_paths": ["../x.py"]}}),
            ("invalid_path", {"scope_extension": {"task_id": "T1", "add_paths": ["/etc/passwd"]}}),
            ("invalid_path", {"scope_extension": {"task_id": "T1", "add_paths": ["C:/x.py"]}}),
            ("invalid_path", {"scope_extension": {"task_id": "T1", "add_paths": ["tests\\test_api.py"]}}),
            ("invalid_path", {"scope_extension": {"task_id": "T1", "add_paths": ["tests/"]}}),
            ("protected_path", {"scope_extension": {"task_id": "T1", "add_paths": [".baton/state.sqlite"]}}),
            ("protected_path", {"scope_extension": {"task_id": "T1", "add_paths": [".git/config"]}}),
            ("unknown_path", {"scope_extension": {"task_id": "T1", "add_paths": ["tests/untracked.py"]}}),
            ("already_allowed", {"scope_extension": {"task_id": "T1", "add_paths": ["src/api.py"]}}),
            ("invalid_add_paths", {"scope_extension": {"task_id": "T1", "add_paths": [f"f{i}.py" for i in range(11)]}}),
            ("invalid_add_paths", {"scope_extension": {"task_id": "T1", "add_paths": []}}),
            ("unknown_task", {"scope_extension": {"task_id": "T9", "add_paths": ["tests/test_api.py"]}}),
            ("invalid_scope_extension", {"scope_extension": {"task_id": "T1"}}),
            ("invalid_scope_extension", {"scope_extension": ["tests/test_api.py"]}),
            ("not_timed_out", {"gate_timeout_sec": 3600}),
            ("invalid_note", {"note": "x" * 4001}),
            ("invalid_note", {"note": 42}),
            ("invalid_note_source", {"note": "n", "note_source": "owner"}),
            ("invalid_note_source", {"note": "n", "note_source": "diagnosis"}),
            ("unknown_diagnosis", {"diagnosis_id": "diagnosis_9"}),
            ("invalid_idempotency_key", {"idempotency_key": "k" * 129}),
            ("invalid_idempotency_key", {"idempotency_key": "has space"}),
        ]
        before = snapshot(run)
        for code, options in cases:
            with self.subTest(code=code, options=options), self.assertRaises(DiagnosisError) as caught:
                run.store.retry_failed_run(run.run_id, **options)
            self.assertEqual(caught.exception.code, code)
            self.assertEqual(snapshot(run), before)

    def test_unrestricted_task_and_bounded_timeout(self) -> None:
        run = FailedRun(self, exit_codes=(1, 124))
        spec = json.loads(run.store.get_task(run.run_id, "T1")["spec_json"])
        run.store.update_task(run.run_id, "T1", spec_json=json.dumps({**spec, "allowed_paths": []}))
        before = snapshot(run)
        for code, options in (("unrestricted_task", {"scope_extension": SCOPE}),
                              ("invalid_gate_timeout", {"gate_timeout_sec": 7201}),
                              ("invalid_gate_timeout", {"gate_timeout_sec": 1800}),
                              ("invalid_gate_timeout", {"gate_timeout_sec": "3600"})):
            with self.subTest(code=code), self.assertRaises(DiagnosisError) as caught:
                run.store.retry_failed_run(run.run_id, **options)
            self.assertEqual(caught.exception.code, code)
            self.assertEqual(snapshot(run), before)

    def test_a_diagnosis_of_an_earlier_failure_is_stale(self) -> None:
        run = FailedRun(self)
        run.diagnose(FakeDiagnostician())
        run.store.log_event(run.run_id, "failure_retried", actor="human", payload={"task_ids": ["T1"]})
        before = snapshot(run)

        with self.assertRaises(DiagnosisError) as caught:
            run.store.retry_failed_run(run.run_id, diagnosis_id="diagnosis_1", scope_extension=SCOPE)

        self.assertEqual(caught.exception.code, "diagnosis_stale")
        self.assertEqual(snapshot(run), before)

    def test_existing_refusals_come_before_validation(self) -> None:
        run = FailedRun(self)
        run.store.retry_failed_run(run.run_id)
        with self.assertRaisesRegex(ValueError, "not FAILED"):
            run.store.retry_failed_run(run.run_id, scope_extension={"task_id": "T1", "add_paths": ["**"]})


class RetryEndpointTests(_RunServerCase):
    """The HTTP shape of the extended /retry (acceptance 7 (d), (f) and 8)."""

    def setUp(self) -> None:
        self.setup_run()
        self.spawned: list[str] = []
        self.server.daemon_spawner = lambda _repo, _config, run_id: self.spawned.append(run_id) or 4242

    @property
    def retry_path(self) -> str:
        return f"/api/runs/{self.run.run_id}/retry"

    def test_a_confirmed_scope_extension(self) -> None:
        self.run.diagnose(self.fake)
        body = {"scope_extension": SCOPE, "diagnosis_id": "diagnosis_1", "idempotency_key": "6f1c-key",
                "note": "Update the pinned key set only.", "note_source": "diagnosis"}

        status, response = self.request("POST", self.retry_path, body)

        self.assertEqual(status, 200, response)
        scope_id = next(e["id"] for e in self.run.store.get_events(self.run.run_id, limit=-1)
                        if e["kind"] == "task_scope_extended")
        self.assertEqual(response, {
            "run_id": self.run.run_id, "status": "RUNNING", "retried_tasks": ["T1"], "daemon_pid": 4242,
            "applied": {"scope_extension_event_id": scope_id, "gate_timeout_event_id": None,
                        "note": "Update the pinned key set only."},
        })
        self.assertEqual(self.spawned, [self.run.run_id])

        status, replay = self.request("POST", self.retry_path, body)
        self.assertEqual(status, 200, replay)
        self.assertEqual(replay, {"run_id": self.run.run_id, "status": "RUNNING", "retried_tasks": ["T1"],
                                  "applied": response["applied"], "replayed": True})
        self.assertEqual(self.spawned, [self.run.run_id])
        self.assertEqual(self.run.kinds().count("failure_retried"), 1)
        self.assertEqual(self.run.kinds().count("task_scope_extended"), 1)

    def test_rejections_and_staleness(self) -> None:
        self.run.diagnose(self.fake)
        before = snapshot(self.run)
        for body in ({"scope_extension": {"task_id": "T1", "add_paths": ["**"]}},
                     {"gate_timeout_sec": 3600}, {"bogus": 1}, {"note": "x" * 4001}):
            with self.subTest(body=body):
                status, response = self.request("POST", self.retry_path, body)
                self.assertEqual(status, 400, response)
                self.assertEqual(snapshot(self.run), before)

        self.run.store.log_event(self.run.run_id, "failure_retried", actor="human", payload={"task_ids": []})
        before = snapshot(self.run)
        status, response = self.request("POST", self.retry_path, {"diagnosis_id": "diagnosis_1", "scope_extension": SCOPE})
        self.assertEqual((status, response.get("code")), (409, "DIAGNOSIS_STALE"))
        self.assertEqual(snapshot(self.run), before)
        self.assertEqual(self.spawned, [])

    def test_an_empty_body_is_the_plain_retry(self) -> None:
        status, response = self.request("POST", self.retry_path, {})

        self.assertEqual(status, 200, response)
        self.assertEqual(response, {"run_id": self.run.run_id, "status": "RUNNING", "retried_tasks": ["T1"],
                                    "daemon_pid": 4242})
        self.assertEqual(self.run.payloads("failure_retried"), [{"task_ids": ["T1"], "milestone_ids": ["M1"]}])



# ----------------------------------------------------------------------
# The 26e68a fixture, run by the real engine with a real gate
# ----------------------------------------------------------------------

VERIFY_PINNED = f'"{sys.executable}" -m unittest tests.test_api tests.test_policies'
OLD_KEYS = "['config_path', 'roles']"
NEW_KEYS = "['config_path', 'roles', 'policies']"
PINNED_TEST = (
    "import unittest\n\nfrom api import KEYS\n\n\nclass ApiTests(unittest.TestCase):\n"
    "    def test_keys(self):\n        self.assertEqual(KEYS, {keys})\n"
)
POLICIES_TEST = (
    "import unittest\n\nfrom api import KEYS\n\n\nclass PolicyTests(unittest.TestCase):\n"
    "    def test_policies(self):\n        self.assertIn('policies', KEYS)\n"
)
SCOPE_NOTE = "Update the pinned key set in tests/test_api.py to include policies."
FORBIDDEN = ("APPROVED", "human project owner explicitly approved", "Authoritative Human Project Owner Decision")


def pinned_plan(verify_cmd: str = VERIFY_PINNED) -> PlanDAG:
    task = TaskSpec(
        "T1", "Add the policies key", assignee_role="critical_executor", reviewer_role=None,
        escalate_role="critical_executor", verify_cmd=verify_cmd, max_self_heal=0,
        allowed_paths=["src/api.py", "tests/test_policies.py"],
    )
    return PlanDAG("v1", "S", [MilestoneSpec("M1", "API", tasks=[task])])


class PinnedKeysCli:
    """Replaces engine.run_provider_cli for every role of the 26e68a story.

    The worker adds the key; it updates the pinned test only when its prompt's whitelist lists
    that file (and ``stubborn`` keeps it from ever doing so). The diagnostician returns ``reply``.
    """

    def __init__(self, reply: str = "") -> None:
        self.reply = reply or verdict(action={
            "kind": "retry_with_scope", "task_id": "T1", "add_paths": ["tests/test_api.py"], "note": SCOPE_NOTE,
        })
        self.stubborn = False
        self.prompts: list[str] = []
        self.roles: list[str] = []

    async def __call__(self, provider: Any, **kwargs: Any) -> CLIResult:
        role = kwargs["extra_env"]["VIBEBATON_ROLE"]
        self.roles.append(role)
        workdir = Path(kwargs["workdir"])
        text = "done"
        if role == diagnosis.ROLE:
            text = self.reply
        elif role == "milestone_reviewer":
            text = fx.pass_review(kwargs["prompt"], "OK")
        elif role == "critical_executor":
            prompt = kwargs["prompt"]
            self.prompts.append(prompt)
            (workdir / "src" / "api.py").write_text(f"KEYS = {NEW_KEYS}\n", encoding="utf-8")
            if "- `tests/test_api.py`" in prompt and not self.stubborn:
                (workdir / "tests" / "test_api.py").write_text(PINNED_TEST.format(keys=NEW_KEYS), encoding="utf-8")
        return CLIResult("ok", 0, text, "", 0.1, list(provider.command))


class PinnedKeysCase(unittest.TestCase):
    """A repository whose pinned test is outside the task's allowed_paths, run through the CLI."""

    def setUp(self) -> None:
        fixture = self.enterContext(LineageFixture())
        fixture.add_commit(".gitignore", ".baton/\n__pycache__/\n", "Ignore runtime files")
        fixture.add_commit("src/api.py", f"KEYS = {OLD_KEYS}\n", "API")
        fixture.add_commit("tests/__init__.py", "", "Tests package")
        fixture.add_commit("tests/test_api.py", PINNED_TEST.format(keys=OLD_KEYS), "Pin the keys")
        fixture.add_commit("tests/test_policies.py", POLICIES_TEST, "Require policies")
        self.repo = fixture.repo.resolve()
        baton = self.repo / ".baton"
        baton.mkdir()
        (baton / "00_RFC.md").write_text("# Add the policies key\n\n## Verification & Acceptance Criteria\n1. The API keys include policies.\n", encoding="utf-8")
        self.plan_path = baton / "plan.json"
        self.write_plan(pinned_plan())
        self.config_path = baton / "config.json"
        self.write_config()
        self.cli = PinnedKeysCli()
        self.enterContext(patch("vibebaton.engine.run_provider_cli", new=self.cli))
        self.enterContext(patch("vibebaton.credentials.probe_role_or_provider", new=ready_probe))
        self.enterContext(patch("vibebaton.engine.pricing.trigger_background_pricing_sync"))

    def write_plan(self, plan: PlanDAG) -> None:
        self.plan_path.write_text(json.dumps(plan.to_dict()), encoding="utf-8")

    def write_config(self, approval_gates: list[str] | None = None, **diagnosis_table: bool) -> None:
        # The original 26e68a data is also used to test legacy diagnostics. Only these new
        # executions need command templates that can carry the selected effort.
        providers = {name: {**item, "command": list(item["command"])}
                     for name, item in LINEUP["providers"].items()}
        providers["codex_sub"]["command"][5:5] = ["-c", 'model_reasoning_effort="{effort}"']
        config = {**LINEUP, "providers": providers, "notifications": {"enabled": False}, "pricing": {"auto_sync": False}}
        if diagnosis_table:
            config["diagnosis"] = diagnosis_table
        if approval_gates is not None:
            config["policies"] = {"require_human_approval_at": approval_gates}
        self.config_path.write_text(json.dumps(config), encoding="utf-8")

    @property
    def store(self) -> Any:
        from vibebaton.db import StateStore

        return StateStore(self.repo / ".baton" / "state.sqlite")

    def engine(self) -> Any:
        from vibebaton.config import HotReloadConfig
        from vibebaton.engine import OrchestrationEngine

        return OrchestrationEngine(self.repo, HotReloadConfig(self.config_path), self.store)

    def cli_run(self) -> tuple[int, str]:
        from vibebaton import cli

        with all_ready_host():
            code = cli.main([
                "run", "--repo", str(self.repo), "--config", str(self.config_path), "--rfc", ".baton/00_RFC.md",
                "--plan", ".baton/plan.json", "--override", "critical_executor=codex_sub:gpt-6.2-sol@max",
            ])
        return code, self.store.get_latest_run()["id"]

    def events(self, run_id: str, kind: str) -> list[dict[str, Any]]:
        return [e for e in self.store.get_events(run_id, limit=-1) if e["kind"] == kind]

    def payloads(self, run_id: str, kind: str) -> list[dict[str, Any]]:
        return [json.loads(e["payload_json"] or "{}") for e in self.events(run_id, kind)]

    def after_retry(self, run_id: str, kind: str) -> list[dict[str, Any]]:
        retried = max(e["id"] for e in self.events(run_id, "failure_retried"))
        return [e for e in self.events(run_id, kind) if e["id"] > retried]

    def plan_bytes(self, run_id: str) -> bytes:
        return Path(self.store.get_run(run_id)["plan_path"]).read_bytes()


class PinnedKeysScopeRetryTests(PinnedKeysCase):
    def test_26e68a_fails_is_diagnosed_and_passes_after_a_confirmed_scope_extension(self) -> None:
        """Acceptance 7 (a)-(f) and 10 (diagnosis wording)."""
        code, run_id = self.cli_run()

        # (a) The pinned test fails the gate outside allowed_paths until the run FAILS.
        self.assertEqual((code, self.store.get_run(run_id)["status"]), (1, "FAILED"))
        caught = self.payloads(run_id, "mechanical_gate_caught")
        self.assertEqual(caught[-1]["out_of_scope_tests"], ["tests/test_api.py"])
        plan_before = self.plan_bytes(run_id)
        # (b) The automatic diagnosis is deterministic and proposes a validated scope extension.
        [completed] = self.payloads(run_id, "failure_diagnosis_completed")
        self.assertEqual(completed["category"], "deterministic")
        self.assertEqual(completed["recommended_action"], {
            "kind": "retry_with_scope", "task_id": "T1", "add_paths": ["tests/test_api.py"],
            "gate_timeout_sec": None, "note": SCOPE_NOTE,
        })
        self.assertEqual(self.events(run_id, "failure_auto_apply_skipped"), [])  # auto_apply is off

        # (d) The owner confirms: the same request the Studio sends.
        action = completed["recommended_action"]
        retried = self.store.retry_failed_run(
            run_id, diagnosis_id=completed["diagnosis_id"], idempotency_key="confirm-1", note=action["note"],
            note_source="diagnosis", scope_extension={"task_id": "T1", "add_paths": action["add_paths"]},
        )
        [scope_event] = self.events(run_id, "task_scope_extended")
        self.assertEqual(scope_event["actor"], "human")
        self.assertEqual(json.loads(scope_event["payload_json"])["effective_allowed_paths"],
                         ["src/api.py", "tests/test_policies.py", "tests/test_api.py"])
        [retry_payload] = self.payloads(run_id, "failure_retried")
        self.assertEqual(retry_payload["diagnosis_id"], completed["diagnosis_id"])

        status = asyncio.run(self.engine().resume_run(run_id))

        # (e) The extended whitelist lets the worker update the pinned test; a fresh gate passes.
        self.assertEqual(status, RunStatus.READY_FOR_FINAL_GATE)
        self.assertEqual(self.store.get_task(run_id, "T1")["status"], "PASSED")
        self.assertEqual(self.after_retry(run_id, "whitelist_violation"), [])
        receipts = [json.loads(e["payload_json"]) for e in self.after_retry(run_id, "gate_receipt")
                    if json.loads(e["payload_json"])["scope"] == "task"]
        self.assertEqual([(r["command"], r["exit_code"]) for r in receipts], [(VERIFY_PINNED, 0)])
        milestone_branch = self.store.get_milestones(run_id)[0]["branch_name"]
        shown = _run_git(self.repo, ["show", f"{milestone_branch}:tests/test_api.py"]).stdout
        self.assertIn(NEW_KEYS, shown)
        self.assertEqual(self.plan_bytes(run_id), plan_before)

        # Acceptance 10: the retry prompt carries the note, attributed to the forwarded diagnosis.
        first, retry_prompt = self.cli.prompts[0], self.cli.prompts[-1]
        self.assertNotIn("## Retry Note", first)
        self.assertNotIn("- `tests/test_api.py`", first)
        self.assertIn("- `tests/test_api.py`", retry_prompt)
        self.assertIn(
            "## Retry Note\nA failure diagnosis by agy_sub:gemini-4-carbon@medium, forwarded by the project owner "
            f"when retrying.\n\n{SCOPE_NOTE}\n\nA retry added `tests/test_api.py` to this task's allowed_paths. "
            f"{diagnosis.SCOPE_RULE}",
            retry_prompt,
        )
        for prompt in self.cli.prompts:
            for phrase in FORBIDDEN:
                self.assertNotIn(phrase, prompt)

        # (f) Replaying the confirmation changes nothing.
        kinds = [e["kind"] for e in self.store.get_events(run_id, limit=-1)]
        replay = self.store.retry_failed_run(run_id, diagnosis_id=completed["diagnosis_id"], idempotency_key="confirm-1",
                                             scope_extension={"task_id": "T1", "add_paths": action["add_paths"]})
        self.assertTrue(replay.replayed)
        self.assertEqual(replay.applied, retried.applied)
        self.assertEqual([e["kind"] for e in self.store.get_events(run_id, limit=-1)], kinds)


class GateTimeoutRetryTests(PinnedKeysCase):
    def test_a_confirmed_timeout_reaches_the_gate(self) -> None:
        """Acceptance 9 (M2 part): after a 124 gate, the confirmed timeout is what run_gate_suite gets."""
        self.write_plan(pinned_plan(verify_cmd="slow-suite"))
        self.cli.reply = verdict("transient", {"kind": "retry_with_gate_timeout", "task_id": "T1",
                                               "gate_timeout_sec": 3600, "note": ""})
        timeouts: list[int] = []

        async def gate(command: str, workdir: Path, timeout_sec: int = 1800,
                       live_log: Path | None = None) -> GateCommandResult:
            self.assertEqual(command, "slow-suite")
            self.assertIsNotNone(live_log)
            timeouts.append(timeout_sec)
            exit_code = 124 if len(timeouts) == 1 else 0
            return GateCommandResult(command, exit_code == 0, exit_code, "", "", 1.0)

        # Keep the real suite's start callback and candidate-bound receipts.
        with patch("vibebaton.gates.run_gate_command", new=gate):
            code, run_id = self.cli_run()
            self.assertEqual((code, timeouts), (1, [1800]))
            [completed] = self.payloads(run_id, "failure_diagnosis_completed")
            self.assertEqual(completed["recommended_action"]["gate_timeout_sec"], 3600)
            retried = self.store.retry_failed_run(run_id, diagnosis_id=completed["diagnosis_id"], gate_timeout_sec=3600)
            status = asyncio.run(self.engine().resume_run(run_id))

        self.assertEqual(status, RunStatus.READY_FOR_FINAL_GATE)
        self.assertEqual(timeouts, [1800, 3600])
        [event] = self.events(run_id, "gate_timeout_extended")
        self.assertEqual(retried.applied["gate_timeout_event_id"], event["id"])
        self.assertNotIn("## Retry Note", self.cli.prompts[-1])  # no note, no scope change


class RetryNoteWordingTests(unittest.TestCase):
    """Acceptance 10: each source has its own wording, and none sounds like an approval."""

    def prompt(self, run: FailedRun) -> str:
        from vibebaton.engine import OrchestrationEngine

        spec = TaskSpec("T1", "Add the policies key", allowed_paths=["src/api.py"])
        overlay = diagnosis.task_overlay(run.store.get_events(run.run_id, limit=-1), "T1", spec.allowed_paths)
        return OrchestrationEngine._build_task_prompt(object.__new__(OrchestrationEngine), spec, run.repo, "",
                                                      overlay=overlay)

    def test_the_owners_note(self) -> None:
        run = FailedRun(self)
        run.store.retry_failed_run(run.run_id, note="Keep the old key order.")

        prompt = self.prompt(run)

        self.assertIn("## Retry Note\nThe project owner added this note when retrying after a failure.\n\n"
                      "Keep the old key order.", prompt)
        self.assertNotIn("allowed_paths. Update", prompt)
        for phrase in FORBIDDEN:
            self.assertNotIn(phrase, prompt)

    def test_a_forwarded_diagnosis_note(self) -> None:
        run = FailedRun(self)
        run.diagnose(FakeDiagnostician())
        run.store.retry_failed_run(run.run_id, note="Pin the new key.", note_source="diagnosis",
                                   diagnosis_id="diagnosis_1")

        self.assertIn("## Retry Note\nA failure diagnosis by agy_sub:gemini-4-carbon@medium, forwarded by the "
                      "project owner when retrying.\n\nPin the new key.", self.prompt(run))

    def test_the_engines_auto_apply_note(self) -> None:
        run = FailedRun(self)
        run.diagnose(FakeDiagnostician())
        run.store.retry_failed_run(run.run_id, note="Pin the new key.", note_source="diagnosis",
                                   diagnosis_id="diagnosis_1", actor="engine", source="auto_apply",
                                   setting=diagnosis.AUTO_APPLY_SETTING)

        prompt = self.prompt(run)

        self.assertIn("## Retry Note\nA failure diagnosis by agy_sub:gemini-4-carbon@medium, forwarded by the "
                      "engine under the project setting `diagnosis.auto_apply`.\n\nPin the new key.", prompt)
        for phrase in (*FORBIDDEN, "human project owner", "approved"):
            self.assertNotIn(phrase, prompt)

    def test_no_note_and_no_scope_change_means_no_section(self) -> None:
        run = FailedRun(self)
        run.store.retry_failed_run(run.run_id)

        self.assertNotIn("## Retry Note", self.prompt(run))

    def test_a_later_plain_retry_drops_the_note(self) -> None:
        run = FailedRun(self)
        run.store.retry_failed_run(run.run_id, note="Only once.")
        run.store.update_run_status(run.run_id, RunStatus.FAILED)
        run.store.update_task(run.run_id, "T1", status="FAILED")
        run.store.retry_failed_run(run.run_id)

        self.assertNotIn("## Retry Note", self.prompt(run))



# ----------------------------------------------------------------------
# Acceptance 11: the engine applies a proposal on its own, inside the guards
# ----------------------------------------------------------------------


class AutoApplyEngineTests(PinnedKeysCase):
    def setUp(self) -> None:
        super().setUp()
        self.write_config(auto_on_failure=True, auto_apply=True)

    def test_scope_is_extended_and_the_run_continues_to_the_final_gate(self) -> None:
        """(a) and (e): engine-signed events and prompt, and still no merge without the owner."""
        main_before = _run_git(self.repo, ["rev-parse", "main"]).stdout

        config = json.loads(self.config_path.read_text(encoding="utf-8"))
        config["notifications"].update(enabled=True, on_ready_for_final_gate=False)
        self.config_path.write_text(json.dumps(config), encoding="utf-8")
        with patch("vibebaton.notifier.AttentionNotifier.notify") as send:
            code, run_id = self.cli_run()
        send.assert_not_called()
        self.assertEqual([p["category"] for p in self.payloads(run_id, "human_attention_required")],
                         ["failed", "ready_for_final_gate"])

        self.assertEqual(code, 0)
        run = self.store.get_run(run_id)
        self.assertEqual(run["status"], "READY_FOR_FINAL_GATE")
        self.assertEqual(_run_git(self.repo, ["rev-parse", "main"]).stdout, main_before)
        [scope_event] = self.events(run_id, "task_scope_extended")
        [retry_event] = self.events(run_id, "failure_retried")
        signature = {"actor": "engine", "source": "auto_apply", "setting": "diagnosis.auto_apply",
                     "diagnosis_id": "diagnosis_1"}
        for event in (scope_event, retry_event):
            payload = json.loads(event["payload_json"])
            self.assertEqual(event["actor"], "engine")
            self.assertEqual({key: payload.get(key, event["actor"]) for key in signature}, signature)
        retry_payload = json.loads(retry_event["payload_json"])
        self.assertEqual(retry_payload["idempotency_key"], f"auto:{run_id}:0")
        self.assertEqual(retry_payload["note_source"], "diagnosis")
        self.assertEqual(self.events(run_id, "failure_auto_apply_skipped"), [])
        self.assertIn("forwarded by the engine under the project setting `diagnosis.auto_apply`.",
                      self.cli.prompts[-1])
        for prompt in self.cli.prompts:
            for phrase in (*FORBIDDEN, "human project owner", "approved"):
                self.assertNotIn(phrase, prompt)
        self.assertEqual(self.cli.roles.count(diagnosis.ROLE), 1)

    def test_a_repeat_failure_after_auto_apply_is_only_diagnosed(self) -> None:
        """(b): the second failure of the same task gets a diagnosis and stops for a human."""
        self.cli.stubborn = True

        code, run_id = self.cli_run()

        self.assertEqual((code, self.store.get_run(run_id)["status"]), (1, "FAILED"))
        autos = [p for p in self.payloads(run_id, "failure_diagnosis_started") if p["trigger"] == "auto"]
        self.assertEqual([p["failure_epoch"] for p in autos], [0, 1])
        self.assertEqual(len(self.events(run_id, "failure_retried")), 1)
        self.assertEqual(self.payloads(run_id, "failure_auto_apply_skipped"),
                         [{"diagnosis_id": "diagnosis_2", "reason": "repeat_after_auto_apply"}])

    def test_the_failure_after_an_auto_apply_retry_still_alerts_the_owner(self) -> None:
        self.cli.stubborn = True

        code, run_id = self.cli_run()

        self.assertEqual((code, self.store.get_run(run_id)["status"]), (1, "FAILED"))
        failed = [p for p in self.payloads(run_id, "human_attention_required") if p["category"] == "failed"]
        self.assertEqual(len(failed), 2)

    def test_a_broken_auto_apply_never_reaches_the_caller(self) -> None:
        with patch("vibebaton.db.StateStore.retry_failed_run", side_effect=RuntimeError("boom")), \
                self.assertLogs("vibebaton.engine", level="ERROR"):
            code, run_id = self.cli_run()

        self.assertEqual((code, self.store.get_run(run_id)["status"]), (1, "FAILED"))

    def test_a_policy_that_asks_for_scope_approval_keeps_the_extension_for_a_person(self) -> None:
        """Phase 10 hand-off: with task_scope_amendment in the run's gates, scope is never widened automatically."""
        self.write_config(["task_scope_amendment", "final_merge"], auto_on_failure=True, auto_apply=True)

        code, run_id = self.cli_run()

        self.assertEqual((code, self.store.get_run(run_id)["status"]), (1, "FAILED"))
        self.assertEqual(self.payloads(run_id, "failure_auto_apply_skipped"),
                         [{"diagnosis_id": "diagnosis_1", "reason": "approval_policy_requires_confirmation"}])
        self.assertEqual(self.events(run_id, "task_scope_extended"), [])

    def test_switched_off_means_no_auto_apply_events(self) -> None:
        self.write_config(auto_on_failure=True, auto_apply=False)

        code, run_id = self.cli_run()

        self.assertEqual(code, 1)
        self.assertEqual([k for k in (e["kind"] for e in self.store.get_events(run_id, limit=-1))
                          if k in ("failure_retried", "task_scope_extended", "failure_auto_apply_skipped")], [])


class AutoApplyGuardTests(unittest.TestCase):
    """(c), (d) and the rest of the guards, decided from the run record alone."""

    def decide(self, run: FailedRun, reply: str | None, **options: Any) -> tuple[dict[str, Any] | None, str | None]:
        result = run.diagnose(FakeDiagnostician(reply)) if reply is not None else None
        return diagnosis.auto_apply_plan(run.store, run.run_id, result, **options)

    def test_scope_paths_must_come_from_the_gate(self) -> None:
        run = FailedRun(self)
        plan, reason = self.decide(run, verdict())
        self.assertIsNone(reason)
        self.assertEqual(plan, {"note": "Update the pinned key set only.", "note_source": "diagnosis",
                                "diagnosis_id": "diagnosis_1", "idempotency_key": f"auto:{run.run_id}:0",
                                "scope_extension": {"task_id": "T1", "add_paths": ["tests/test_api.py"]}})

        tracked_only = verdict(action={"kind": "retry_with_scope", "task_id": "T1", "add_paths": ["README.md"]})
        self.assertEqual(self.decide(FailedRun(self), tracked_only), (None, "path_not_in_out_of_scope_tests"))

    def test_actions_that_are_never_automatic(self) -> None:
        cases = (
            (verdict(action={"kind": "stop_and_replan"}), "requires_confirmation"),
            (verdict("undetermined"), "undetermined"),
            (verdict(action={"kind": "none"}), "no_action"),
            (verdict(action={"kind": "retry"}), "category_mismatch"),  # a plain retry only for transient
        )
        for reply, reason in cases:
            with self.subTest(reason=reason):
                self.assertEqual(self.decide(FailedRun(self), reply), (None, reason))

    def test_transient_retry_and_timeout(self) -> None:
        plan, reason = self.decide(FailedRun(self, exec_error=True, out_of_scope=()), verdict("transient", {"kind": "retry"}))
        self.assertIsNone(reason)
        self.assertNotIn("scope_extension", plan)

        timeout = verdict("transient", {"kind": "retry_with_gate_timeout", "task_id": "T1", "gate_timeout_sec": 3600})
        plan, reason = self.decide(FailedRun(self, exit_codes=(1, 124), out_of_scope=()), timeout)
        self.assertEqual((plan["gate_timeout_sec"], reason), (3600, None))
        # A timeout proposal after a non-124 receipt never even validates.
        self.assertEqual(self.decide(FailedRun(self, exit_codes=(124, 1), out_of_scope=()), timeout), (None, "no_action"))

    def test_limits(self) -> None:
        """(d): the diagnosis used the last invocation, or there was none left for it."""
        self.assertEqual(self.decide(FailedRun(self, max_invocations=4), verdict()), (None, "limit_reached"))
        self.assertEqual(self.decide(FailedRun(self, max_invocations=3), verdict()), (None, "limit_reached"))

    def test_loops_staleness_and_missing_diagnoses(self) -> None:
        run = FailedRun(self)
        result = run.diagnose(FakeDiagnostician())
        self.assertEqual(diagnosis.auto_apply_plan(run.store, run.run_id, result, chained=True),
                         (None, "auto_apply_chain_limit"))
        self.assertEqual(diagnosis.auto_apply_plan(run.store, run.run_id, None), (None, "no_diagnosis"))
        run.store.log_event(run.run_id, "failure_retried", actor="human", payload={"task_ids": ["T1"]})
        self.assertEqual(diagnosis.auto_apply_plan(run.store, run.run_id, result), (None, "superseded"))

        repeat = FailedRun(self)
        repeat.store.log_event(repeat.run_id, "failure_retried", actor="engine",
                               payload={"task_ids": ["T1"], "source": "auto_apply"})
        self.assertEqual(self.decide(repeat, verdict()), (None, "repeat_after_auto_apply"))


if __name__ == "__main__":
    unittest.main()
