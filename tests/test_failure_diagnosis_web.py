"""HTTP contract of failure diagnosis (Phase 11 M1).

    GET  /api/runs/<id>/diagnosis[?diagnosis_id=]  -> 200 {run_id, facts, signals, diagnoses, current_id,
                                                      selected_id, report_markdown, chat, skipped}
    POST /api/runs/<id>/diagnosis                  -> 202 {run_id, diagnosis_id, status: "running", target,
                                                      heterogeneous}; 400 bad body or model; 404 unknown run;
                                                      409 RUN_NOT_FAILED | DIAGNOSIS_IN_PROGRESS |
                                                      RUN_LIMIT_REACHED | NO_READ_ONLY_TARGET
    POST /api/runs/<id>/diagnosis/chat             -> 200 {reply, turn, responding_model, facts_at};
                                                      409 DIAGNOSIS_STALE | RUN_LIMIT_REACHED; 404; 502
    GET/PUT /api/config/diagnosis                  -> 200 {auto_on_failure, auto_apply, config_path}
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
import time
import tomllib
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request

from tests.lineage_fixtures import LineageFixture
from tests.loopback_http import open_loopback_request
from tests.readiness_fixtures import all_ready_host
from tests.timing_diagnostics import Timeline
from tests.test_failure_diagnosis import EngineCliFake, FailedRun, FakeDiagnostician, ready_probe
from vibebaton import credentials, diagnosis, web_diagnosis
from vibebaton.db import StateStore
from vibebaton.report import compute_run_limit_state
from vibebaton.schemas import RunStatus
from vibebaton.web_server import create_server

CONFIG_TOML = """\
# Diagnosis API fixture
[daemon]
prevent_sleep_windows = false

[notifications]
enabled = false

[pricing]
auto_sync = false

[providers.codex_sub]
command = ["codex", "exec", "--json", "--model", "{model_name}", "-s", "workspace-write", "-o", "{output_file}", "-"]

[providers.agy_sub]
command = ["agy", "--model", "{model_name}", "--effort", "{effort}", "--dangerously-skip-permissions"]

[roles.brainstorm_and_final_gate]
provider = "host_native"
model = "gemini-4-neon-high"

[roles.tactical_planner]
provider = "codex_sub"
model = "gpt-6.2-sol@high"

[roles.milestone_reviewer]
provider = "agy_sub"
model = "gemini-4-carbon@medium"

[roles.critical_executor]
provider = "codex_sub"
model = "gpt-6.2-sol@max"
"""
ROLES_KEYS = {"config_path", "providers", "roles", "role_defaults", "role_providers", "budget_profile", "model_catalog",
              "limits", "policies", "workspace"}


def agy_reply(text: str) -> str:
    return json.dumps({"event": "result", "result": {"status": "SUCCESS", "response": text}}) + "\n"


class _ServerCase(unittest.TestCase):
    def start_server(self, repo: Path, **options: Any) -> None:
        config_path = repo / ".baton" / "baton.toml"
        config_path.parent.mkdir(parents=True, exist_ok=True)
        config_path.write_text(CONFIG_TOML, encoding="utf-8")
        self.config_path = config_path
        self.enterContext(patch.dict(os.environ))
        for key in credentials.SUPPORTED_KEYS:
            os.environ.pop(key, None)
        credentials_dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.server = create_server(
            repo, port=0, config_path=config_path, credentials_path=credentials_dir / "credentials.json",
            provider_probe=ready_probe, **options,
        )
        thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(thread.join, timeout=5)
        self.addCleanup(self.server.shutdown)
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"

    def request(self, method: str, path: str, body: Any = None, *, timeout: float = 60) -> tuple[int, dict[str, Any]]:
        data = None if body is None else json.dumps(body).encode("utf-8")
        request = Request(self.base + path, data=data, method=method,
                          headers={"Content-Type": "application/json"} if data is not None else {})
        try:
            with open_loopback_request(request, timeout=timeout) as response:
                return response.status, json.loads(response.read())
        except HTTPError as exc:
            return exc.code, json.loads(exc.read())


class _RunServerCase(_ServerCase):
    """A server over a FailedRun's repository and state store, with a fake diagnostician."""

    def setup_run(self, **options: Any) -> None:
        self.run = FailedRun(self, **options)
        self.start_server(self.run.repo)
        self.server.store = self.run.store
        self.fake = FakeDiagnostician()
        self.enterContext(patch("vibebaton.cli_runner.run_provider_cli", new=self.fake))

    @property
    def path(self) -> str:
        return f"/api/runs/{self.run.run_id}/diagnosis"

    def wait(self, diagnosis_id: str) -> dict[str, Any]:
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            status, body = self.request("GET", self.path)
            self.assertEqual(status, 200, body)
            entry = next(e for e in body["diagnoses"] if e["diagnosis_id"] == diagnosis_id)
            if entry["status"] != "running":
                return body
            time.sleep(0.1)
        self.fail(f"{diagnosis_id} did not finish")

    def diagnose(self, **body: Any) -> dict[str, Any]:
        status, started = self.request("POST", self.path, {"locale": "en", **body})
        self.assertEqual(status, 202, started)
        return self.wait(started["diagnosis_id"])


class DiagnosisApiTests(_RunServerCase):
    def setUp(self) -> None:
        self.setup_run()

    def test_manual_diagnosis_keeps_its_store_if_workspace_switches_before_worker_runs(self) -> None:
        target = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        target_store = StateStore(target / ".baton" / "state.sqlite", workspace=target)
        run_id = self.run.run_id
        target_store.create_run(target, target / "README.md", run_id=run_id)
        target_store.update_run_status(run_id, RunStatus.FAILED)
        before = target_store.get_events(run_id, limit=-1)
        source = {"path": str(self.server.repo_path), "generation": self.server.workspace_generation}
        query = urlencode({"expected_workspace": json.dumps(source)})
        worker_ready, worker_release, worker_done = threading.Event(), threading.Event(), threading.Event()
        finish = web_diagnosis._finish_in_background
        timing = Timeline()
        worker = None
        released = False

        def delayed_finish(*args: Any) -> None:
            nonlocal worker, released
            worker = threading.current_thread()
            timing.mark("diagnosis ready")
            worker_ready.set()
            try:
                released = worker_release.wait(10)
                if released:
                    timing.mark("diagnosis writing source")
                    finish(*args)
            finally:
                timing.mark("diagnosis leaving")
                worker_done.set()

        with (timing.diagnose(self.run.store, run_id),
              patch.object(web_diagnosis, "_finish_in_background", side_effect=delayed_finish)):
            try:
                status, started = self.request("POST", f"{self.path}?{query}", {"locale": "en"})
                self.assertEqual(status, 202, started)
                self.assertTrue(worker_ready.wait(5), "Diagnosis worker did not start")
                status, switched = self.request("POST", "/api/workspace/select", {"path": str(target)})
                self.assertEqual(status, 200, switched)
            finally:
                timing.mark("release after workspace request")
                worker_release.set()
                if worker is not None:
                    worker.join(5)
            self.assertTrue(worker_done.is_set(), "Diagnosis worker did not finish")
            self.assertFalse(worker.is_alive(), "Diagnosis thread did not exit")
            self.assertTrue(released, "Diagnosis release exceeded 10s")

        source_diagnoses = diagnosis.list_diagnoses(self.run.store, run_id)
        self.assertEqual([(item["diagnosis_id"], item["status"]) for item in source_diagnoses],
                         [(started["diagnosis_id"], "completed")])
        self.assertEqual(target_store.get_events(run_id, limit=-1), before)

    def test_manual_diagnosis_runs_in_the_background(self) -> None:
        status, started = self.request("POST", self.path, {
            "locale": "zh", "expression_style": {"tone": "friendly", "clarity": "plain", "structure": "compact"},
        })

        self.assertEqual(status, 202, started)
        self.assertEqual(started, {"run_id": self.run.run_id, "diagnosis_id": "diagnosis_1", "status": "running",
                                   "target": "agy_sub:gemini-4-carbon@medium", "heterogeneous": True})
        body = self.wait("diagnosis_1")
        [entry] = body["diagnoses"]
        self.assertEqual(entry["status"], "completed")
        self.assertEqual(entry["trigger"], "manual")
        self.assertEqual(entry["category"], "deterministic")
        self.assertEqual(entry["root_cause"], "A pinned test outside allowed_paths.")
        self.assertEqual(entry["recommended_action"]["add_paths"], ["tests/test_api.py"])
        self.assertFalse(entry["superseded"])
        self.assertEqual((body["current_id"], body["selected_id"]), ("diagnosis_1", "diagnosis_1"))
        self.assertIn("pins the old key set", body["report_markdown"])
        self.assertEqual(body["chat"], [])
        self.assertIsNone(body["skipped"])
        self.assertEqual(body["facts"]["failed_tasks"][0]["attempts"], 3)
        self.assertEqual(body["signals"]["out_of_scope_tests"], ["tests/test_api.py"])
        self.assertIn("Simplified Chinese", self.fake.calls[0]["prompt"])
        self.assertIn("Friendly: warm", self.fake.calls[0]["prompt"])

        status, artifact = self.request("GET", f"/api/runs/{self.run.run_id}/artifacts/diagnosis_1")
        self.assertEqual(status, 200, artifact)
        self.assertIn("Failure diagnosis", artifact["prompt"]["text"])

        status, missing = self.request("GET", self.path + "?diagnosis_id=../../etc")
        self.assertEqual((status, missing["code"]), (404, "UNKNOWN_DIAGNOSIS"))

    def test_overview_keys_match_the_studio_contract(self) -> None:
        # web/src/api/diagnosis.ts (RunDiagnosisResponse, RunDiagnosisEntry, DiagnosisFacts) reads exactly these keys.
        body = self.diagnose()

        self.assertEqual(set(body), {"run_id", "facts", "signals", "diagnoses", "current_id", "selected_id",
                                     "report_markdown", "chat", "skipped"})
        self.assertEqual(set(body["diagnoses"][0]), {
            "diagnosis_id", "trigger", "status", "category", "root_cause", "recommended_action", "heterogeneous",
            "reason", "target", "failure_epoch", "created_at", "completed_at", "superseded",
        })
        self.assertEqual(set(body["diagnoses"][0]["recommended_action"]),
                         {"kind", "task_id", "add_paths", "gate_timeout_sec", "note"})
        facts = body["facts"]
        self.assertEqual(set(facts), {"run", "milestones", "tasks", "failed_tasks", "limit_state", "gate_timeout_sec",
                                      "failure_epoch"})
        self.assertEqual(facts["gate_timeout_sec"], 1800)
        self.assertEqual(set(facts["run"]), {"run_id", "status", "mode", "summary", "created_at", "finished_at",
                                             "has_guided_session"})
        task = facts["failed_tasks"][0]
        self.assertEqual(set(task), {"task_id", "milestone_id", "title", "role", "allowed_paths", "verify_cmd",
                                     "attempts", "executions", "gate_receipts", "exec_errors", "last_error",
                                     "out_of_scope_tests"})
        self.assertEqual(set(task["gate_receipts"][0]), {"event_id", "command", "exit_code", "duration_sec",
                                                         "output_tail", "created_at"})
        self.assertEqual(set(body["signals"]), {"timed_out", "timed_out_targets", "exec_error", "out_of_scope_tests",
                                                "repeated_gate_failure", "milestone_review_rejected",
                                                "remediation_stalled"})

    def test_rediagnosis_with_another_model(self) -> None:
        self.diagnose()

        body = self.diagnose(model="codex_sub:gpt-6.2-sol@low")

        self.assertEqual([e["target"] for e in body["diagnoses"]],
                         ["agy_sub:gemini-4-carbon@medium", "codex_sub:gpt-6.2-sol@low"])
        self.assertFalse(body["diagnoses"][1]["heterogeneous"])
        self.assertEqual(body["current_id"], "diagnosis_2")

    def test_bad_requests_write_nothing(self) -> None:
        before = self.run.kinds()
        for body in (
            {}, {"locale": "fr"},
            {"locale": "en", "expression_style": {"tone": "loud", "clarity": "plain", "structure": "bullets"}},
            {"locale": "en", "expression_style": {"tone": "direct"}},
            {"locale": "en", "model": "missing_sub:gpt"},
            {"locale": "en", "model": ""},
        ):
            with self.subTest(body=body):
                status, reply = self.request("POST", self.path, body)
                self.assertEqual(status, 400, reply)
        self.assertEqual(self.run.kinds(), before)
        self.assertEqual(self.fake.calls, [])
        status, _ = self.request("POST", "/api/runs/run-missing/diagnosis", {"locale": "en"})
        self.assertEqual(status, 404)

    def test_only_failed_runs_without_a_running_diagnosis(self) -> None:
        self.run.store.log_event(self.run.run_id, "failure_diagnosis_started", payload={
            "diagnosis_id": "diagnosis_1", "trigger": "auto", "target": "agy_sub:x", "failure_epoch": 0,
        })
        status, body = self.request("POST", self.path, {"locale": "en"})
        self.assertEqual((status, body["code"]), (409, "DIAGNOSIS_IN_PROGRESS"))

        self.run.store.update_run_status(self.run.run_id, RunStatus.PAUSED)
        status, body = self.request("POST", self.path, {"locale": "en"})
        self.assertEqual((status, body["code"]), (409, "RUN_NOT_FAILED"))

    def test_read_only_violation_shows_no_verdict(self) -> None:
        """Acceptance 2 over HTTP: no category, action or report after a write."""
        self.fake.write = lambda workdir: (workdir / "notes.md").write_text("x", encoding="utf-8")

        body = self.diagnose()

        [entry] = body["diagnoses"]
        self.assertEqual((entry["status"], entry["reason"]), ("failed", "read_only_violation"))
        self.assertIsNone(entry["category"])
        self.assertIsNone(entry["root_cause"])
        self.assertIsNone(entry["recommended_action"])
        self.assertIsNone(body["report_markdown"])
        self.assertFalse((self.run.run_dir / "out" / "diagnosis_1.json").exists())

    def test_archive_preserves_inflight_diagnosis_and_chat_but_refuses_new_calls(self) -> None:
        store, rid = self.run.store, self.run.run_id
        other = self.run.fixture.open_db()
        self.fake.write = lambda _: other.archive_run(rid)
        report = self.diagnose()
        self.assertEqual(report["diagnoses"][0]["status"], "completed")
        self.assertTrue(report["report_markdown"])
        events = store.get_events(rid, limit=-1)
        self.assertEqual([e["kind"] for e in events[-3:]], ["run_archived", "role_completed", diagnosis.COMPLETED])
        self.assertEqual(json.loads(events[-2]["payload_json"])["cost_usd"], 0.02)
        chat = {"diagnosis_id": "diagnosis_1", "message": "Why?", "locale": "en"}
        self.fake.reply = agy_reply("Pinned test")
        for route, payload in (("/chat", chat), ("", {"locale": "en"})):
            status, body = self.request("POST", self.path + route, payload)
            self.assertEqual((status, body.get("code")), (409, "RUN_STALE"), body)
        self.assertEqual(store.get_events(rid, limit=-1), events)
        self.assertFalse((self.run.run_dir / "prompts" / "diagnosis_1_chat_1.md").exists())
        self.assertEqual(len(self.fake.calls), 1)

        other.unarchive_run(rid)
        self.assertEqual(self.request("POST", self.path + "/chat", chat)[0], 200)
        self.assertIsNotNone(store.get_run(rid)["archived_at"])
        self.assertEqual(self.request("GET", self.path)[1]["chat"][-1]["content"], "Pinned test")
        self.assertEqual([e["kind"] for e in store.get_events(rid, limit=-1)[-3:]],
                         ["run_archived", "role_completed", diagnosis.CHAT_TURN])

    def test_chat_turns_and_staleness(self) -> None:
        self.diagnose()
        self.fake.reply = agy_reply("The pinned test needs the new key.")

        status, turn = self.request("POST", self.path + "/chat", {
            "diagnosis_id": "diagnosis_1", "message": "Which file?", "locale": "en",
        })

        self.assertEqual(status, 200, turn)
        self.assertEqual((turn["turn"], turn["reply"]), (1, "The pinned test needs the new key."))
        self.assertEqual(turn["responding_model"], "agy_sub:gemini-4-carbon@medium")
        self.assertIsInstance(turn["facts_at"], float)
        self.assertFalse(self.fake.calls[-1]["workdir"].resolve().is_relative_to(self.run.repo))
        _, body = self.request("GET", self.path)
        self.assertEqual([(t["role"], t["content"]) for t in body["chat"]],
                         [("user", "Which file?"), ("assistant", "The pinned test needs the new key.")])
        status, artifact = self.request("GET", f"/api/runs/{self.run.run_id}/artifacts/diagnosis_1_chat_1")
        self.assertEqual(status, 200, artifact)

        for bad in ({"diagnosis_id": "diagnosis_1", "message": " ", "locale": "en"},
                    {"diagnosis_id": "diagnosis_1", "message": "x" * 4001, "locale": "en"},
                    {"message": "Why?", "locale": "en"}):
            with self.subTest(body=bad):
                self.assertEqual(self.request("POST", self.path + "/chat", bad)[0], 400)
        status, body = self.request("POST", self.path + "/chat",
                                    {"diagnosis_id": "diagnosis_9", "message": "Why?", "locale": "en"})
        self.assertEqual((status, body["code"]), (404, "UNKNOWN_DIAGNOSIS"))

        self.run.store.log_event(self.run.run_id, "failure_retried", actor="human", payload={"task_ids": ["T1"]})
        status, body = self.request("POST", self.path + "/chat",
                                    {"diagnosis_id": "diagnosis_1", "message": "And now?", "locale": "en"})
        self.assertEqual((status, body["code"]), (409, "DIAGNOSIS_STALE"))
        _, body = self.request("GET", self.path)
        self.assertTrue(body["diagnoses"][0]["superseded"])
        self.assertEqual(len(body["chat"]), 2)


class DiagnosisLimitApiTests(_RunServerCase):
    """Acceptance 5 over HTTP: the diagnosis takes the last invocation, then everything is refused."""

    def setUp(self) -> None:
        self.setup_run(max_invocations=4)

    def test_limit_reached_refuses_manual_diagnosis_and_chat(self) -> None:
        self.diagnose()
        self.assertEqual(len(self.fake.calls), 1)
        state = compute_run_limit_state(self.run.store.get_events(self.run.run_id, limit=-1))
        self.assertEqual(state["usage"]["invocations"], 4)

        status, body = self.request("POST", f"/api/runs/{self.run.run_id}/diagnosis", {"locale": "en"})
        self.assertEqual((status, body["code"]), (409, "RUN_LIMIT_REACHED"))
        status, body = self.request("POST", f"/api/runs/{self.run.run_id}/diagnosis/chat",
                                    {"diagnosis_id": "diagnosis_1", "message": "Why?", "locale": "en"})
        self.assertEqual((status, body["code"]), (409, "RUN_LIMIT_REACHED"))

        self.assertEqual(len(self.fake.calls), 1)
        self.assertEqual([p["reason"] for p in self.run.payloads("failure_diagnosis_skipped")],
                         ["limit_reached", "limit_reached"])
        self.assertNotIn("limit_reached", self.run.kinds())
        _, overview = self.request("GET", f"/api/runs/{self.run.run_id}/diagnosis")
        self.assertEqual(overview["facts"]["limit_state"]["reached"]["limit"], "max_invocations")
        self.assertEqual(overview["skipped"]["reason"], "limit_reached")


class DiagnosisConfigApiTests(_ServerCase):
    def setUp(self) -> None:
        self.repo = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.start_server(self.repo)

    def test_defaults_then_write_and_reload(self) -> None:
        status, body = self.request("GET", "/api/config/diagnosis")
        self.assertEqual(status, 200)
        self.assertEqual({k: body[k] for k in ("auto_on_failure", "auto_apply", "model")},
                         {"auto_on_failure": True, "auto_apply": False, "model": None})
        self.assertIsInstance(body["available_models"], list)
        self.assertTrue(all(entry["provider"] in ("codex_sub", "agy_sub") for entry in body["available_models"]))
        self.assertIn("agy_sub:gemini-4-carbon@medium", [entry["spec"] for entry in body["available_models"]])

        status, body = self.request("PUT", "/api/config/diagnosis", {"auto_on_failure": False, "auto_apply": True})

        self.assertEqual(status, 200, body)
        self.assertEqual((body["auto_on_failure"], body["auto_apply"], body["model"]), (False, True, None))
        text = self.config_path.read_text(encoding="utf-8")
        self.assertTrue(text.startswith("# Diagnosis API fixture\n"))
        self.assertEqual(tomllib.loads(text)["diagnosis"], {"auto_on_failure": False, "auto_apply": True})
        self.assertEqual(self.server.loader.current.diagnosis.auto_apply, True)
        _, body = self.request("GET", "/api/config/diagnosis")
        self.assertEqual((body["auto_on_failure"], body["auto_apply"], body["model"]), (False, True, None))

        status, body = self.request("PUT", "/api/config/diagnosis",
                                    {"auto_on_failure": True, "auto_apply": False, "model": "agy_sub:gemini-4-carbon@medium"})
        self.assertEqual(status, 200, body)
        self.assertEqual(body["model"], "agy_sub:gemini-4-carbon@medium")
        self.assertEqual(self.server.loader.current.diagnosis.model, "agy_sub:gemini-4-carbon@medium")
        self.assertEqual(tomllib.loads(self.config_path.read_text(encoding="utf-8"))["diagnosis"],
                         {"auto_on_failure": True, "auto_apply": False, "model": "agy_sub:gemini-4-carbon@medium"})

        # Omitting model preserves the already-configured diagnosis model.
        status, body = self.request("PUT", "/api/config/diagnosis", {"auto_on_failure": False, "auto_apply": False})
        self.assertEqual(status, 200, body)
        self.assertEqual(body["model"], "agy_sub:gemini-4-carbon@medium")

        # Sending model: null clears it back to automatic order and removes the TOML key.
        status, body = self.request("PUT", "/api/config/diagnosis",
                                    {"auto_on_failure": True, "auto_apply": False, "model": None})
        self.assertEqual(status, 200, body)
        self.assertIsNone(body["model"])
        self.assertIsNone(self.server.loader.current.diagnosis.model)
        self.assertEqual(tomllib.loads(self.config_path.read_text(encoding="utf-8"))["diagnosis"],
                         {"auto_on_failure": True, "auto_apply": False})

    def test_put_refuses_a_workspace_switched_after_the_page_loaded(self) -> None:
        status, body = self.request("GET", "/api/config/diagnosis")
        self.assertEqual(status, 200)
        stale = body["workspace"]
        self.assertEqual(stale, {"path": str(self.repo), "generation": 1})
        self.server.workspace_generation += 1  # another tab switched the workspace
        before = self.config_path.read_bytes()

        status, body = self.request("PUT", "/api/config/diagnosis",
                                    {"auto_on_failure": True, "auto_apply": True, "expected_workspace": stale})

        self.assertEqual((status, body.get("code")), (409, "WORKSPACE_CHANGED"), body)
        self.assertEqual(self.config_path.read_bytes(), before)
        current = self.request("GET", "/api/config/diagnosis")[1]["workspace"]
        status, body = self.request("PUT", "/api/config/diagnosis",
                                    {"auto_on_failure": True, "auto_apply": True, "expected_workspace": current})
        self.assertEqual(status, 200, body)
        self.assertEqual(self.server.loader.current.diagnosis.auto_apply, True)

    def test_invalid_payloads_leave_the_file_alone(self) -> None:
        before = self.config_path.read_bytes()
        for body in ({}, {"auto_on_failure": True}, {"auto_on_failure": "true", "auto_apply": False},
                     {"auto_on_failure": True, "auto_apply": 0},
                     {"auto_on_failure": True, "auto_apply": False, "auto_retry": True},
                     {"auto_on_failure": True, "auto_apply": False, "model": 123},
                     {"auto_on_failure": True, "auto_apply": False, "model": "no-colon"},
                     {"auto_on_failure": True, "auto_apply": False, "model": "unknown_provider:m"},
                     {"auto_on_failure": True, "auto_apply": False, "model": "agy_sub:"}):
            with self.subTest(body=body):
                self.assertEqual(self.request("PUT", "/api/config/diagnosis", body)[0], 400)
        self.assertEqual(self.config_path.read_bytes(), before)

    def test_non_read_only_model_is_rejected_and_not_listed(self) -> None:
        with self.config_path.open("a", encoding="utf-8") as fh:
            fh.write('\n[providers.worker]\ncommand = ["python", "agent.py"]\n')
        self.server.loader.reload(force=True)
        status, body = self.request("GET", "/api/config/diagnosis")
        self.assertEqual(status, 200)
        self.assertFalse(any(entry["provider"] == "worker" for entry in body["available_models"]))

        before = self.config_path.read_bytes()
        status, body = self.request("PUT", "/api/config/diagnosis",
                                    {"auto_on_failure": True, "auto_apply": False, "model": "worker:m"})
        self.assertEqual(status, 400)
        self.assertEqual(self.config_path.read_bytes(), before)

    def test_roles_payload_keeps_its_keys(self) -> None:
        self.request("PUT", "/api/config/diagnosis", {"auto_on_failure": False, "auto_apply": False})

        status, body = self.request("GET", "/api/config/roles")

        self.assertEqual(status, 200)
        self.assertEqual(set(body), ROLES_KEYS)


class WebStartAutoDiagnosisTests(_ServerCase):
    """Acceptance 3, Studio entry: a run started over HTTP is diagnosed once by its daemon."""

    def test_web_start_diagnoses_its_failure_once(self) -> None:
        from vibebaton import cli

        self.enterContext(all_ready_host())
        # 启动缓存键也会逐个查找二进制文件，与模拟扫描使用同一套路径。
        self.enterContext(patch("vibebaton.cli_registry.resolve_cli_binary", side_effect=lambda name: f"/fake/bin/{name}"))
        fixture = self.enterContext(LineageFixture())
        fixture.add_commit(".gitignore", ".baton/\n", "Ignore runtime files")
        repo = fixture.repo.resolve()

        def daemon_in_process(repo_path: Path, config_path: Path, run_id: str) -> int:
            cli.main(["daemon", "--repo", str(repo_path), "--config", str(config_path), "--run-id", run_id])
            return 4242

        self.start_server(repo, daemon_spawner=daemon_in_process)
        engine_cli = EngineCliFake()
        self.enterContext(patch("vibebaton.engine.run_provider_cli", new=engine_cli))
        self.enterContext(patch("vibebaton.credentials.probe_role_or_provider", new=ready_probe))
        self.enterContext(patch("vibebaton.engine.pricing.trigger_background_pricing_sync"))
        rfc = "# Add the policies key\n\n## Goals\n\nAdd it.\n"

        status, body = self.request("POST", "/api/runs/start", {
            "rfc_markdown": rfc, "launch_request_id": "diagnosis-web-1",
            "model_overrides": {"critical_executor": "codex_sub:gpt-6.2-sol@max"},
        }, timeout=300)

        self.assertIn(status, (200, 201), body)
        store = StateStore(repo / ".baton" / "state.sqlite")
        run_id = body["run_id"]
        self.assertEqual(store.get_run(run_id)["status"], "FAILED")
        starts = [json.loads(e["payload_json"]) for e in store.get_events(run_id, limit=-1)
                  if e["kind"] == "failure_diagnosis_started"]
        self.assertEqual([s["trigger"] for s in starts], ["auto"])
        self.assertEqual(engine_cli.roles.count("failure_diagnostician"), 1)


if __name__ == "__main__":
    unittest.main()
