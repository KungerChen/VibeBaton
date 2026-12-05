"""Phase 11 M2: guarded retry actions, the retry note and the engine's auto-apply.

    POST /api/runs/<id>/retry  body (all optional; an empty body is the plain retry of before):
        {note, note_source: "human" | "diagnosis", diagnosis_id, idempotency_key,
         scope_extension: {task_id, add_paths}, gate_timeout_sec}
      -> 200 {run_id, status: "RUNNING", retried_tasks, daemon_pid, applied?}
      -> 200 {run_id, status, retried_tasks, applied, replayed: true} for a known idempotency_key
      -> 400 a rejected field, 409 RUN_NOT_FAILED | DIAGNOSIS_STALE | RUN_BUSY
"""

from __future__ import annotations

import json
import unittest
from typing import Any

from tests.test_failure_diagnosis import FailedRun, FakeDiagnostician
from tests.test_failure_diagnosis_web import _RunServerCase
from vibebaton import diagnosis
from vibebaton.diagnosis import DiagnosisError
from vibebaton.schemas import RunStatus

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
        self.assertEqual((event["actor"], event["task_id"], event["payload_json"]), ("human", None, '{"task_ids": ["T1"]}'))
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
            "task_ids": ["T1"], "note": "Update the pinned key set only.", "note_source": "diagnosis",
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
        self.assertEqual(self.run.payloads("failure_retried"), [{"task_ids": ["T1"]}])


if __name__ == "__main__":
    unittest.main()
