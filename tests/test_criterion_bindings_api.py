"""HTTP contract of the confirmed criterion-binding flow.

    POST /api/guided/propose-bindings            -> 200 proposal (never a launch blocker)
    POST /api/runs/start + criterion_bindings    -> those exact bindings in guided_launch_selection
    POST /api/runs/<id>/criterion-bindings/confirm
                                                  -> 200 recorded criterion_binding_confirmed event;
                                                     400 for an unknown criterion or command;
                                                     404 unknown run; 409 RUN_SUPERSEDED
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from unittest.mock import patch

# The editable install may point to the main checkout, not this worktree.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from tests.test_guided_api import GuidedApiTestCase, _git
from tests.test_workflow_recommend import example_scan
from vibebaton.evidence import ARTIFACT_MAX_BYTES, acceptance_criteria
from vibebaton.schemas import CriterionBinding, MilestoneSpec, PlanDAG, RunStatus, TaskSpec

CHECK = "python -m unittest discover -s tests"
COMPILE = "python -m compileall -q src"
PLAN_GATE = "python tools/plan_gate.py"
TASK_VERIFY = "python tools/task_verify.py"

RFC = (
    "# Criterion bindings\n\n## Goals\n\nAdd a greeting.\n\n"
    "## Verification & Acceptance Criteria\n\n"
    "1. The greeting command passes.\n"
    "2. The greeting file is mentioned.\n"
    "3. A person reads the result.\n\n"
    "```bash\n"
    f"{CHECK}\n{COMPILE}\n"
    "```\n"
)
CRITERIA = {row["index"]: row["text"] for row in acceptance_criteria(RFC)}


class CriterionBindingsApiTests(GuidedApiTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.enterContext(patch("vibebaton.cli_registry.scan_host_clis", return_value=example_scan(("codex",))))

    def lineup(self) -> dict:
        roles = {name: "codex_sub" for name in self.server.loader.current.roles}
        return {"roles": roles,
                "model_overrides": {name: "codex_sub:gpt-6.2-sol@high" for name in roles}}

    def launch(self, *, bindings: list[dict] | None = None, request_id: str = "bindings-launch") -> str:
        payload: dict = {"rfc_markdown": RFC, "lineup": self.lineup(), "launch_request_id": request_id}
        if bindings is not None:
            payload["criterion_bindings"] = bindings
        status, body = self._post("/api/runs/start", payload)
        self.assertEqual(status, 201, body)
        return body["run_id"]

    def binding(self, index: int, commands: list[str], *, source: str = "human_confirmed",
                text: str | None = None) -> dict:
        return {"criterion_index": index, "criterion_text": text or CRITERIA[index],
                "gate_commands": list(commands), "source": source}

    def events(self, run_id: str, kind: str) -> list[dict]:
        return [event for event in self.store.get_events(run_id, limit=-1) if event["kind"] == kind]

    def selections(self, run_id: str) -> list[dict]:
        return [json.loads(event["payload_json"]) for event in self.events(run_id, "guided_launch_selection")]

    def test_propose_bindings_returns_200_with_empty_bindings_when_no_provider_is_ready(self) -> None:
        self.provider_probe.side_effect = None
        self.provider_probe.return_value = {
            "ok": False, "provider": "", "detail": "CLI unavailable", "latency_ms": 0.25,
            "install_hint": "Check PATH",
        }
        status, body = self._post("/api/guided/propose-bindings", {"rfc_markdown": RFC})
        self.assertEqual(status, 200, body)
        self.assertEqual(set(body), {"criteria", "commands", "bindings", "status", "model", "error"})
        self.assertEqual([row["index"] for row in body["criteria"]], [1, 2, 3])
        self.assertEqual(body["commands"], [CHECK, COMPILE])
        self.assertEqual(body["bindings"], [])
        self.assertEqual(body["status"], "unavailable")
        self.assertIsNone(body["model"])

    def test_start_records_exactly_the_sent_bindings_in_guided_launch_selection_as_confirmed(self) -> None:
        sent = [self.binding(1, [CHECK]), self.binding(2, [COMPILE], source="human_edited")]
        run_id = self.launch(bindings=sent)
        selections = self.selections(run_id)
        self.assertEqual(len(selections), 1, selections)
        stored = {row["criterion_index"]: row for row in selections[0]["criterion_bindings"]}
        self.assertEqual(set(stored), {1, 2})
        for row in sent:
            saved = stored[row["criterion_index"]]
            self.assertEqual(saved["criterion_id"], f"AC-{row['criterion_index']}")
            self.assertEqual(saved["criterion_text"], row["criterion_text"])
            self.assertEqual(saved["gate_commands"], row["gate_commands"])
            self.assertEqual(saved["source"], row["source"])
            self.assertIs(saved["confirmed"], True)

    def test_start_rejects_a_command_that_is_not_an_rfc_verification_command_and_creates_no_run(self) -> None:
        status, body = self._post("/api/runs/start", {
            "rfc_markdown": RFC, "lineup": self.lineup(),
            "criterion_bindings": [self.binding(1, ["rm -rf /"])],
        })
        self.assert_error((status, body), 400)
        self.assertIn("not a verification command", body["error"])
        self.assertEqual(self._get("/api/runs")[1]["runs"], [])
        self.assertEqual(self.spawn_calls, [])

    def test_start_rejects_bindings_without_a_lineup_and_malformed_rows(self) -> None:
        valid = self.binding(1, [CHECK])
        status, body = self._post("/api/runs/start", {
            "rfc_markdown": RFC, "criterion_bindings": [valid],
        })
        self.assert_error((status, body), 400)

        bad_rows = [
            {**valid, "criterion_index": 0},
            {**valid, "criterion_index": True},
            {**valid, "criterion_index": "1"},
            {**valid, "criterion_text": ""},
            {**valid, "criterion_text": "   "},
            {**valid, "gate_commands": []},
            {**valid, "gate_commands": "check"},
            {**valid, "gate_commands": [""]},
            {**valid, "source": "model_proposed"},
            [valid, valid],
            [{**valid, "criterion_index": index, "criterion_text": f"Criterion {index}"}
             for index in range(1, 202)],
        ]
        for row in bad_rows:
            bindings = row if isinstance(row, list) else [row]
            with self.subTest(bindings=bindings[:2]):
                status, body = self._post("/api/runs/start", {
                    "rfc_markdown": RFC, "lineup": self.lineup(), "criterion_bindings": bindings,
                })
                self.assert_error((status, body), 400)
        self.assertEqual(self._get("/api/runs")[1]["runs"], [])
        self.assertEqual(self.spawn_calls, [])

    def test_start_without_bindings_still_launches(self) -> None:
        run_id = self.launch()
        selections = self.selections(run_id)
        self.assertEqual(len(selections), 1, selections)
        self.assertNotIn("criterion_bindings", selections[0])

    def test_confirm_records_the_event_and_the_evidence_row_becomes_bound(self) -> None:
        run_id = self.launch()
        status, body = self._post(f"/api/runs/{run_id}/criterion-bindings/confirm",
                                  {"criterion_index": 1, "criterion_text": CRITERIA[1],
                                   "gate_commands": [CHECK]})
        self.assertEqual(status, 200, body)
        self.assertIs(body["ok"], True)
        self.assertEqual(body["run_id"], run_id)
        saved = body["binding"]
        self.assertEqual((saved["criterion_id"], saved["criterion_index"], saved["criterion_text"]),
                         ("AC-1", 1, CRITERIA[1]))
        self.assertEqual(saved["gate_commands"], [CHECK])
        self.assertIs(saved["confirmed"], True)

        confirmed = self.events(run_id, "criterion_binding_confirmed")
        self.assertEqual(len(confirmed), 1, confirmed)
        self.assertEqual(json.loads(confirmed[0]["payload_json"]), saved)

        self.store.log_event(run_id, "gate_receipt", milestone_id="M1", payload={
            "scope": "milestone", "target_id": "M1", "command": CHECK, "exit_code": 0, "passed": True,
            "duration_sec": 1.5, "output_tail": "OK",
        })
        status, evidence = self._get(f"/api/runs/{run_id}/evidence")
        self.assertEqual(status, 200, evidence)
        row = evidence["criteria"][0]
        self.assertEqual((row["state"], row["result"], row["source"]), ("receipt", "passed", "binding"))
        self.assertEqual(row["binding"]["gate_commands"], [CHECK])
        self.assertEqual(row["binding"]["via"], "event")
        self.assertEqual(row["missing_commands"], [])

    def test_confirm_accepts_a_plan_gate_command_and_rejects_any_other_command(self) -> None:
        run_id = self.launch()
        unlisted = "python tools/unlisted.py"
        plan = PlanDAG(rfc_version="v1.0", complexity_tier="S", milestones=[MilestoneSpec(
            id="M1", title="Milestone", gate_commands=[PLAN_GATE], tasks=[
                TaskSpec(id="T1", title="Task", description="Do it", verify_cmd=TASK_VERIFY),
            ],
        )], criterion_bindings=[
            CriterionBinding("AC-1", 1, CRITERIA[1], [CHECK, unlisted, PLAN_GATE], "model_proposed"),
            CriterionBinding("AC-2", 2, CRITERIA[2], [TASK_VERIFY], "model_proposed"),
            CriterionBinding("AC-3", 3, CRITERIA[3], [unlisted], "model_proposed"),
        ])
        plan_path = self.repo / ".baton" / "runs" / run_id / "01_PLAN.dag.json"
        plan_path.write_text(json.dumps(plan.to_dict()), encoding="utf-8")
        self.store.register_plan(run_id, plan)
        self.store.update_run_status(run_id, RunStatus.PENDING, plan_path=str(plan_path))

        status, table = self._get(f"/api/runs/{run_id}/evidence")
        self.assertEqual(status, 200, table)
        self.assertEqual([row["proposal"] for row in table["criteria"]], [
            {"gate_commands": [CHECK, PLAN_GATE], "source": "model_proposed"},
            {"gate_commands": [TASK_VERIFY], "source": "model_proposed"},
            None,
        ])
        for row in table["criteria"][:2]:
            status, body = self._post(f"/api/runs/{run_id}/criterion-bindings/confirm", {
                "criterion_index": row["index"], "criterion_text": row["text"],
                "gate_commands": row["proposal"]["gate_commands"],
            })
            self.assertEqual(status, 200, body)

        status, body = self._post(f"/api/runs/{run_id}/criterion-bindings/confirm",
                                  {"criterion_index": 3, "criterion_text": CRITERIA[3],
                                   "gate_commands": ["rm -rf /"]})
        self.assert_error((status, body), 400)
        self.assertEqual(len(self.events(run_id, "criterion_binding_confirmed")), 2)

    def test_oversized_rfc_snapshot_is_unavailable_for_evidence_and_confirmation(self) -> None:
        run_id = self.launch()
        snapshot = Path(self.store.get_run(run_id)["rfc_snapshot_path"])
        snapshot.write_bytes(RFC.encode("utf-8").ljust(ARTIFACT_MAX_BYTES, b" "))
        status, body = self._get(f"/api/runs/{run_id}/evidence")
        self.assertEqual(status, 200, body)
        self.assertIs(body["rfc_available"], True)

        with snapshot.open("ab") as handle:
            handle.write(b" ")
        with self.subTest(endpoint="evidence"):
            status, body = self._get(f"/api/runs/{run_id}/evidence")
            self.assertEqual(status, 200, body)
            self.assertIs(body["rfc_available"], False)
            self.assertEqual(body["criteria"], [])
        with self.subTest(endpoint="confirm"):
            response = self._post(f"/api/runs/{run_id}/criterion-bindings/confirm", {
                "criterion_index": 1, "criterion_text": CRITERIA[1], "gate_commands": [CHECK],
            })
            self.assert_error(response, 400)
            self.assertEqual(self.events(run_id, "criterion_binding_confirmed"), [])

    def test_confirm_rejects_a_criterion_that_is_not_in_the_run_snapshot(self) -> None:
        run_id = self.launch()
        for index, text in ((99, "Unknown criterion."), (1, "A different wording.")):
            status, body = self._post(f"/api/runs/{run_id}/criterion-bindings/confirm", {
                "criterion_index": index, "criterion_text": text, "gate_commands": [CHECK],
            })
            self.assert_error((status, body), 400)
        self.assertEqual(self.events(run_id, "criterion_binding_confirmed"), [])

    def test_confirm_rechecks_archive_before_writing_and_allows_restore(self) -> None:
        run_id = self.launch()
        self.store.update_run_status(run_id, RunStatus.PAUSED)
        path = f"/api/runs/{run_id}/criterion-bindings/confirm"
        payload = {"criterion_index": 1, "criterion_text": CRITERIA[1], "gate_commands": [CHECK]}

        def archive_during_validation(*_args):
            # A second store can archive the run while the server reads its plan.
            self.store.archive_run(run_id)

        with patch("vibebaton.web_server._read_run_plan", side_effect=archive_during_validation):
            status, body = self._post(path, payload)
        self.assertEqual((status, body.get("code")), (409, "RUN_STALE"))
        self.assertEqual(self._post(path, payload)[0], 409)
        self.assertEqual(self.events(run_id, "criterion_binding_confirmed"), [])
        status, evidence = self._get(f"/api/runs/{run_id}/evidence")
        self.assertEqual((status, evidence["criteria"][0]["text"]), (200, CRITERIA[1]))
        self.store.unarchive_run(run_id)
        self.assertEqual(self._post(path, payload)[0], 200)
        self.assertEqual(len(self.events(run_id, "criterion_binding_confirmed")), 1)

    def test_confirm_is_refused_with_409_run_superseded(self) -> None:
        run_id = self.launch()
        self.store.update_run_status(run_id, RunStatus.SUPERSEDED)
        status, body = self._post(f"/api/runs/{run_id}/criterion-bindings/confirm", {
            "criterion_index": 1, "criterion_text": CRITERIA[1], "gate_commands": [CHECK],
        })
        self.assertEqual(status, 409, body)
        self.assertEqual(body.get("code"), "RUN_SUPERSEDED")

    def test_confirm_unknown_run_is_404(self) -> None:
        status, body = self._post("/api/runs/run-missing/criterion-bindings/confirm", {
            "criterion_index": 1, "criterion_text": CRITERIA[1], "gate_commands": [CHECK],
        })
        self.assert_error((status, body), 404)

    def test_request_changes_records_child_bindings_and_rejects_invalid_bindings(self) -> None:
        run_id = self.launch(bindings=[self.binding(1, [CHECK])])
        self.store.set_run_result_sha(run_id, _git(self.repo, "rev-parse", "main"))
        self.store.update_run_status(run_id, RunStatus.PAUSED)
        command = "python tools/revised_check.py"
        note = ("Adjust the greeting.\n\nRevised blueprint:\n\n## Verification & Acceptance Criteria\n\n"
                f"1. The revised check passes.\n\n```bash\n{command}\n```")
        binding = self.binding(1, [command], source="human_edited", text="The revised check passes.")
        endpoint = f"/api/runs/{run_id}/request-changes"
        runs_dir = self.repo / ".baton" / "runs"
        existing_dirs = set(runs_dir.iterdir())
        for invalid, error in (
            ([{**binding, "gate_commands": ["python tools/unlisted.py"]}], "not a verification command"),
            ([{**binding, "criterion_index": 0}], "criterion_index"),
            (None, "must be a list"),
        ):
            status, body = self._post(endpoint, {"note": note, "criterion_bindings": invalid})
            self.assert_error((status, body), 400)
            self.assertIn(error, body["error"])
            self.assertEqual([run["id"] for run in self._get("/api/runs")[1]["runs"]], [run_id])
            self.assertEqual(set(runs_dir.iterdir()), existing_dirs)
            self.assertEqual(self.events(run_id, "revision_requested"), [])

        status, body = self._post(endpoint, {"note": note, "criterion_bindings": [binding]})
        self.assertEqual(status, 200, body)
        selections = self.selections(body["revision_run_id"])
        self.assertEqual(len(selections), 1, selections)
        self.assertEqual(selections[0].get("criterion_bindings"), [
            {**binding, "criterion_id": "AC-1", "confirmed": True},
        ])

    def test_revision_child_does_not_inherit_the_parent_bindings(self) -> None:
        run_id = self.launch(bindings=[self.binding(1, [CHECK])], request_id="bindings-revision")
        self.store.set_run_result_sha(run_id, _git(self.repo, "rev-parse", "main"))
        self.store.update_run_status(run_id, RunStatus.PAUSED)
        status, body = self._post(f"/api/runs/{run_id}/request-changes", {"note": "Adjust the greeting."})
        self.assertEqual(status, 200, body)
        child_id = body["revision_run_id"]
        selections = self.selections(child_id)
        self.assertTrue(selections, "a managed revision records its launch selection")
        for selection in selections:
            self.assertNotIn("criterion_bindings", selection)


if __name__ == "__main__":
    import unittest

    unittest.main()
