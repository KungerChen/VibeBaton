"""Loopback HTTP coverage for the Studio assistant card lifecycle."""

from __future__ import annotations

import http.client
import json
import tempfile
import threading
import unittest
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlencode

from tests.assistant_fixtures import WORKSPACE_FAST_MODEL, WORKSPACE_RUN_IDS, make_workspace_pair, snapshot_side_effects
from tests.loopback_http import LoopbackHTTPConnection
from tests.readiness_fixtures import all_ready_host
from tests.timing_diagnostics import Timeline
from vibebaton import credentials, diagnosis, guided_session, web_assistant, web_server
from vibebaton.assistant_actions import ACTIONS, ActionContext, Card, propose
from vibebaton.assistant_memory import LogRecord, MemoryStore
from vibebaton.config import BatonConfig, HotReloadConfig
from vibebaton.credentials import ProbeResult
from vibebaton.db import StateStore
from vibebaton.engine import OrchestrationEngine
from vibebaton.schemas import RunStatus


def _ready_provider(config: BatonConfig, /, **kwargs: object) -> ProbeResult:
    return {"ok": True, "provider": "codex_sub", "detail": "Fixture provider is ready",
            "latency_ms": 0.0, "install_hint": ""}


def _bound_route(path: str, workspace: dict[str, object]) -> str:
    return f"{path}?{urlencode({'expected_workspace': json.dumps(workspace)})}"


class AssistantCardApiTests(unittest.TestCase):
    def setUp(self) -> None:
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.timing = Timeline()
        self.repo_a, self.repo_b = make_workspace_pair(root)
        self.run_id = WORKSPACE_RUN_IDS[0]
        self.server = self.enterContext(web_server.create_server(
            self.repo_a, port=0, credentials_path=root / "credentials.json",
            assistant_config_path=root / "assistant_config.json", provider_probe=_ready_provider,
        ))
        self.session = self.server.assistant_sessions.create()
        thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(self.server.shutdown)

    def _isolate_switch_timing(self) -> None:
        # Exercise the real locks, config reload and store swap on the non-Git path.
        # Starting Git processes inside the wait can consume the entire deadlock timeout.
        self.enterContext(patch.object(web_server, "is_git_repository", return_value=False))

    def request(
        self, method: str, path: str, body: dict[str, object] | None = None,
        *, headers: dict[str, str] | None = None,
    ) -> tuple[int, dict[str, object]]:
        request_headers = dict(headers or {})
        data = None
        if body is not None:
            request_headers["Content-Type"] = "application/json"
            data = json.dumps(body).encode("utf-8")
        route = "switch" if path == "/api/workspace/select" else method
        self.timing.mark(f"{route} request")
        with (self.timing.diagnose(self.server.store),
              closing(LoopbackHTTPConnection("127.0.0.1", self.server.server_port, timeout=10)) as client):
            client.request(method, path, data, request_headers)
            with client.getresponse() as response:
                result = json.load(response)
                self.timing.mark(f"{route} response {response.status}")
                return response.status, result

    def card_request(self, card_id: str, operation: str) -> tuple[int, dict[str, object]]:
        return self.request("POST", f"/api/assistant/cards/{card_id}/{operation}")

    def propose(
        self, action: str = "set_budget_profile", params: dict[str, object] | None = None,
    ) -> Card:
        ctx = ActionContext(self.server, self.session.session_id, "en", self.server.workspace_generation)
        return propose(action, {"profile": "eco"} if params is None else params, ctx,
                       self.server.card_registry, after_repo_read=True)

    def assert_stale(self, card: Card, reason: str) -> None:
        self.assertEqual(self.card_request(card.card_id, "confirm"), (409, {"code": "CARD_STALE", "reason": reason}))
        stored = self.server.card_registry.get(card.card_id)
        assert stored is not None
        self.assertEqual((stored.status, stored.reason), ("stale", reason))

    def test_registry_loads_every_action(self) -> None:
        self.assertEqual(set(ACTIONS), {
            "set_budget_profile", "set_project_approval_policy", "set_project_limits", "set_role_model",
            "save_memory", "pause_run", "resume_run", "set_run_approval_policy", "resolve_decision",
            "execute_recovery", "suggest_signoff_annotation", "run_role_doctor",
            "scan_cli_registry", "init_git", "switch_workspace",
        })

    def test_run_reads_bound_to_a_workspace_reject_a_same_id_in_another_project(self) -> None:
        run_path = f"/api/runs/{self.run_id}"
        rfc_b = self.repo_b / "README.md"
        StateStore(self.repo_b / ".baton" / "state.sqlite", workspace=self.repo_b).create_run(
            self.repo_b, rfc_b, run_id=self.run_id,
        )

        def guarded(path: str, generation: int) -> str:
            query = urlencode({"expected_workspace": json.dumps({"path": str(self.repo_a), "generation": generation})})
            return f"{path}?{query}"

        status, source = self.request("GET", guarded(run_path, 1))
        self.assertEqual(status, 200, source)
        self.assertEqual(source["run"]["repo_path"], str(self.repo_a))
        self.assertEqual(self.request("POST", "/api/workspace/select", {"path": str(self.repo_b)})[0], 200)
        status, destination = self.request("GET", run_path)
        self.assertEqual(status, 200, destination)
        self.assertEqual(destination["run"]["repo_path"], str(self.repo_b))

        for path in (run_path, f"{run_path}/handoffs", f"{run_path}/evidence", f"{run_path}/diagnosis",
                     f"{run_path}/case-export", "/api/runs/stream"):
            with self.subTest(path=path):
                status, result = self.request("GET", guarded(path, 1))
                self.assertEqual(status, 409, result)
                self.assertEqual(result["code"], "WORKSPACE_CHANGED")
                self.assertNotIn("run", result)
        status, wrong_path = self.request("GET", guarded(run_path, 2))
        self.assertEqual((status, wrong_path.get("code")), (409, "WORKSPACE_CHANGED"))

        self.assertEqual(self.request("POST", "/api/workspace/select", {"path": str(self.repo_a)})[0], 200)
        status, stale = self.request("GET", guarded(run_path, 1))
        self.assertEqual((status, stale.get("code")), (409, "WORKSPACE_CHANGED"))
        status, restored = self.request("GET", guarded(run_path, 3))
        self.assertEqual(status, 200, restored)
        self.assertEqual(restored["run"]["repo_path"], str(self.repo_a))

    def test_switch_rebinds_store_and_reports_the_target_git_checkout(self) -> None:
        generation = self.server.workspace_generation
        status, selected = self.request("POST", "/api/workspace/select", {"path": str(self.repo_b)})
        self.assertEqual(status, 200, selected)
        self.assertEqual(selected["path"], str(self.repo_b))
        self.assertEqual(selected["generation"], generation + 1)
        self.assertTrue(selected["is_git_repo"])
        self.assertTrue(selected["has_commits"])
        self.assertEqual(selected["branch"], "main")
        self.assertEqual(self.server.store.db_path, self.repo_b / ".baton" / "state.sqlite")

    def test_bound_run_report_allows_control_and_workspace_switch_during_response_write(self) -> None:
        self._isolate_switch_timing()
        source = self.request("GET", "/api/guided/session")[1]["workspace"]
        route = _bound_route(f"/api/runs/{self.run_id}/report", source)
        control = _bound_route(f"/api/runs/{self.run_id}/control", source)
        store_a = self.server.store
        store_b = StateStore(self.repo_b / ".baton" / "state.sqlite", workspace=self.repo_b)
        store_b.create_run(self.repo_b, self.repo_b / "README.md", run_id=self.run_id)
        store_b.update_run_status(self.run_id, RunStatus.RUNNING)
        switch = self.propose("switch_workspace", {"path": str(self.repo_b)})
        writing, release = threading.Event(), threading.Event()
        send = web_server._CanvasRequestHandler._send_json

        def delayed_send(handler: web_server._CanvasRequestHandler, status: int, payload: dict[str, object]) -> None:
            if handler.path == route and status == 200:
                self.timing.mark("report response waiting for release")
                writing.set()
                if not release.wait(10):
                    raise TimeoutError("Test did not release the report response")
            send(handler, status, payload)

        with (patch.object(web_server._CanvasRequestHandler, "_send_json", delayed_send),
              patch.object(web_server, "generate_battle_report", return_value="Report from A") as generate,
              self.timing.watch(web_assistant, "post_card_confirm"),
              self.timing.watch(web_server, "_switch_workspace_locked"),
              self.timing.watch(StateStore, "_init_schema"),
              self.timing.watch(web_server, "ensure_runtime_excluded"),
              self.timing.watch(web_server, "_workspace_info"),
              ThreadPoolExecutor(max_workers=2) as pool, self.timing.diagnose(store_a, self.run_id)):
            report = pool.submit(self.request, "GET", route)
            try:
                self.assertTrue(writing.wait(5), "Report did not reach the response writer")
                generate.assert_called_once_with(store_a, self.run_id, lang="en")
                paused = pool.submit(self.request, "POST", control, {"action": "pause"})
                status, result = paused.result(timeout=5)
                self.assertEqual((status, result.get("status")), (200, "PAUSED"), result)
                self.timing.mark("submit workspace switch")
                status, receipt = pool.submit(self.card_request, switch.card_id, "confirm").result(timeout=5)
                self.assertEqual((status, receipt.get("status")), (200, "executed"), receipt)
                self.assertFalse(report.done())
            finally:
                self.timing.mark("release report response")
                release.set()
            self.assertEqual(report.result(timeout=5), (200, {
                "run_id": self.run_id, "battle_report_markdown": "Report from A",
            }))
        self.assertEqual(store_a.get_run(self.run_id)["status"], RunStatus.PAUSED.value)
        self.assertEqual(store_b.get_run(self.run_id)["status"], RunStatus.RUNNING.value)

    def test_bound_case_export_keeps_its_store_and_configuration_during_workspace_switch(self) -> None:
        self._isolate_switch_timing()
        source = self.request("GET", "/api/guided/session")[1]["workspace"]
        route = _bound_route(f"/api/runs/{self.run_id}/case-export", source)
        store_a, config_a = self.server.store, self.server.loader.current
        exporting, release = threading.Event(), threading.Event()

        def export(store: StateStore, run_id: str, **kwargs: object) -> dict[str, object]:
            exporting.set()
            if not release.wait(10):
                raise TimeoutError("Test did not release case export")
            return {"run_id": run_id, "workspace": store.workspace, "redaction_report": {"clean": True}}

        with (patch.object(web_server.case_export, "export_sanitized_case", side_effect=export) as exporter,
              ThreadPoolExecutor(max_workers=2) as pool):
            pending = pool.submit(self.request, "GET", route)
            try:
                self.assertTrue(exporting.wait(5), "Case export did not start")
                switch = pool.submit(self.request, "POST", "/api/workspace/select", {"path": str(self.repo_b)})
                self.assertEqual(switch.result(timeout=5)[0], 200)
                self.assertFalse(pending.done())
            finally:
                release.set()
            status, result = pending.result(timeout=5)
            self.assertEqual((status, result.get("workspace")), (200, str(self.repo_a)), result)
            self.assertIs(exporter.call_args.args[0], store_a)
            self.assertIs(exporter.call_args.kwargs["config"], config_a)

    def test_run_writes_bound_to_a_workspace_reject_a_same_id_in_another_project(self) -> None:
        store_b = StateStore(self.repo_b / ".baton" / "state.sqlite", workspace=self.repo_b)
        store_b.create_run(self.repo_b, self.repo_b / "README.md", run_id=self.run_id)
        store_a = self.server.store
        query = urlencode({"expected_workspace": json.dumps({"path": str(self.repo_a), "generation": 1})})
        self.assertEqual(self.request("POST", "/api/workspace/select", {"path": str(self.repo_b)})[0], 200)

        def state(store: StateStore) -> tuple[str, int]:
            return store.get_run(self.run_id)["status"], len(store.get_events(self.run_id, limit=-1))

        before = state(store_a), state(store_b)
        with patch.object(self.server.RequestHandlerClass, "_l0_dispatch") as dispatch:
            for path, body in (
                (f"/api/runs/{self.run_id}/control", {"action": "pause"}),
                (f"/api/runs/{self.run_id}/approval-policy",
                 {"gates": ["final_merge"], "expected_policy_version": 0, "idempotency_key": "k-1"}),
                (f"/api/runs/{self.run_id}/translations", {"locale": "zh", "texts": ["hello"]}),
            ):
                with self.subTest(path=path):
                    status, result = self.request("POST", f"{path}?{query}", body)
                    self.assertEqual((status, result.get("code")), (409, "WORKSPACE_CHANGED"), result)
            dispatch.assert_not_called()
        self.assertEqual((state(store_a), state(store_b)), before)
        run_dir_b = self.repo_b / ".baton" / "runs" / self.run_id
        self.assertEqual([p.name for p in run_dir_b.glob("*translation*")], [])

    def test_stale_blueprint_start_creates_no_run_and_does_not_start_a_daemon(self) -> None:
        self.enterContext(all_ready_host())
        _, source = self.request("GET", "/api/guided/session")
        self.assertEqual(self.request("POST", "/api/workspace/select", {"path": str(self.repo_b)})[0], 200)
        self.server.store.update_run_status(WORKSPACE_RUN_IDS[1], RunStatus.COMPLETED)
        before = [snapshot_side_effects(repo) for repo in (self.repo_a, self.repo_b)]
        payload = {"launch_request_id": "start-from-a", "rfc_markdown": "# Blueprint from A"}

        with patch.object(self.server, "daemon_spawner", return_value=5711) as spawn:
            status, result = self.request("POST", _bound_route("/api/runs/start", source["workspace"]), payload)
            self.assertEqual((status, result.get("code")), (409, "WORKSPACE_CHANGED"), result)
            spawn.assert_not_called()
            self.assertEqual([snapshot_side_effects(repo) for repo in (self.repo_a, self.repo_b)], before)

            _, current = self.request("GET", "/api/guided/session")
            status, result = self.request("POST", _bound_route("/api/runs/start", current["workspace"]), payload)
            self.assertEqual(status, 201, result)
            spawn.assert_called_once_with(self.repo_b, self.repo_b / "baton.toml", result["run_id"])

    def test_stale_signoff_and_revision_leave_both_same_id_parents_untouched(self) -> None:
        run_id = "run-shared-parent"
        stores = []
        criterion, command = "The workspace check passes.", "python -m unittest"
        for repo, fixture_run in zip((self.repo_a, self.repo_b), WORKSPACE_RUN_IDS):
            rfc = repo / "revision.md"
            rfc.write_text(f"# Revision\n\n## Verification & Acceptance Criteria\n\n1. {criterion}\n\n"
                           f"```bash\n{command}\n```\n", encoding="utf-8")
            store = StateStore(repo / ".baton" / "state.sqlite", workspace=repo)
            store.update_run_status(fixture_run, RunStatus.COMPLETED)
            OrchestrationEngine(repo, HotReloadConfig(repo / "baton.toml"), store).create_run(rfc, run_id=run_id)
            store.set_run_result_sha(run_id, store.get_run(run_id)["start_sha"])
            store.update_run_status(run_id, RunStatus.PAUSED)
            stores.append(store)

        def state(store: StateStore) -> tuple[str, int, list[str]]:
            return (store.get_run(run_id)["status"], len(store.get_events(run_id, limit=-1)),
                    sorted(row["id"] for row in store.list_runs() if row["parent_run_id"] == run_id))

        _, source = self.request("GET", "/api/guided/session")
        run_path = f"/api/runs/{run_id}"
        status, evidence = self.request("GET", _bound_route(f"{run_path}/evidence", source["workspace"]))
        self.assertEqual(status, 200, evidence)
        self.assertEqual(evidence["criteria"][0]["text"], criterion)
        self.assertEqual(self.request("POST", "/api/workspace/select", {"path": str(self.repo_b)})[0], 200)
        before = [state(store) for store in stores]
        with patch.object(self.server, "daemon_spawner", return_value=5711) as spawn:
            for suffix, payload in (
                ("criterion-bindings/confirm", {"criterion_index": 1, "criterion_text": criterion,
                                                "gate_commands": [command]}),
                ("request-changes", {"note": "Revised blueprint from A"}),
            ):
                with self.subTest(suffix=suffix):
                    status, result = self.request("POST", _bound_route(f"{run_path}/{suffix}", source["workspace"]),
                                                  payload)
                    self.assertEqual((status, result.get("code")), (409, "WORKSPACE_CHANGED"), result)
            spawn.assert_not_called()
        self.assertEqual([state(store) for store in stores], before)

    def test_stale_signoff_path_and_stash_actions_never_reach_the_target_workspace(self) -> None:
        _, source = self.request("GET", "/api/guided/session")
        status, switched = self.request("POST", "/api/workspace/select", {"path": str(self.repo_b)})
        self.assertEqual(status, 200, switched)
        workspace = {"path": switched["path"], "generation": switched["generation"]}
        stash_sha = "a" * 40
        with (patch.object(self.server, "path_opener", create=True) as opener,
              patch.object(web_server, "restore_stashed_changes", return_value={"ok": True}) as restore):
            for path, payload in (
                ("/api/workspace/open", {"path": "README.md", "reveal": True}),
                ("/api/workspace/stash/restore", {"stash_sha": stash_sha}),
            ):
                with self.subTest(path=path):
                    status, result = self.request("POST", _bound_route(path, source["workspace"]), payload)
                    self.assertEqual((status, result.get("code")), (409, "WORKSPACE_CHANGED"), result)
            opener.assert_not_called()
            restore.assert_not_called()

            status, result = self.request("POST", _bound_route("/api/workspace/open", workspace),
                                          {"path": "README.md", "reveal": True})
            self.assertEqual(status, 200, result)
            opener.assert_called_once_with(self.repo_b / "README.md", reveal=True)
            status, result = self.request("POST", _bound_route("/api/workspace/stash/restore", workspace),
                                          {"stash_sha": stash_sha})
            self.assertEqual(status, 200, result)
            restore.assert_called_once_with(self.repo_b, stash_sha)

    def test_bound_diagnosis_followup_allows_control_and_workspace_switch_while_waiting_for_model(self) -> None:
        self._isolate_switch_timing()
        # An unscoped store can return runs whose recorded checkout differs from the selected workspace.
        store_a = StateStore(self.server.store.db_path)
        self.server.store = store_a
        run_repo = self.repo_a / "run-checkout"
        run_id = store_a.create_run(run_repo, self.repo_a / "README.md")
        diagnosis_id = "diagnosis_1"
        store_a.update_run_status(run_id, RunStatus.FAILED)
        diagnosis_details = {"diagnosis_id": diagnosis_id, "failure_epoch": 0}
        store_a.log_event(run_id, diagnosis.STARTED, payload=diagnosis_details)
        store_a.log_event(run_id, diagnosis.COMPLETED, payload=diagnosis_details)
        directory = run_repo / ".baton" / "runs" / run_id / "diagnosis" / diagnosis_id
        directory.mkdir(parents=True)
        (directory / "report.md").write_text("Source report", encoding="utf-8")
        (directory / "result.json").write_text(json.dumps({"target": "codex_sub:fixture"}), encoding="utf-8")
        other_run_id = store_a.create_run(self.repo_a, self.repo_a / "README.md")
        store_a.update_run_status(other_run_id, RunStatus.RUNNING)
        store_b = StateStore(self.repo_b / ".baton" / "state.sqlite", workspace=self.repo_b)
        store_b.create_run(self.repo_b, self.repo_b / "README.md", run_id=run_id)
        before_b = store_b.get_events(run_id, limit=-1)
        _, source = self.request("GET", "/api/guided/session")
        route = _bound_route(f"/api/runs/{run_id}/diagnosis/chat", source["workspace"])
        turn = {"diagnosis_id": diagnosis_id, "locale": "en", "message": "Which file?"}
        waiting_for_model, finish_answer = threading.Event(), threading.Event()

        def answer(config: BatonConfig, **kwargs: object) -> tuple[str, str]:
            waiting_for_model.set()
            if not finish_answer.wait(20):
                raise TimeoutError("Test did not release the model")
            return "fixture", "The source project needs a new test."

        with (patch("vibebaton.rfc_format.dispatch_read_only", side_effect=answer) as dispatch,
              ThreadPoolExecutor(max_workers=2) as pool, self.timing.diagnose(store_a, run_id)):
            pending = pool.submit(self.request, "POST", route, turn)
            try:
                self.assertTrue(waiting_for_model.wait(5), "Diagnosis did not reach the model")
                control = _bound_route(f"/api/runs/{other_run_id}/control", source["workspace"])
                paused = pool.submit(self.request, "POST", control, {"action": "pause"})
                pause_status, pause = paused.result(timeout=5)
                self.assertEqual((pause_status, pause.get("status")), (200, "PAUSED"), pause)
                switched = pool.submit(self.request, "POST", "/api/workspace/select", {"path": str(self.repo_b)})
                self.assertEqual(switched.result(timeout=5)[0], 200)
                self.assertFalse(pending.done())
            finally:
                finish_answer.set()
            status, result = pending.result(timeout=5)
            self.assertEqual((status, result.get("reply")), (200, "The source project needs a new test."), result)
            status, stale = self.request("POST", route, turn)
            self.assertEqual((status, stale.get("code")), (409, "WORKSPACE_CHANGED"), stale)
            dispatch.assert_called_once()
        self.assertEqual([item["content"] for item in diagnosis.read_chat(run_repo, run_id, diagnosis_id)],
                         [turn["message"], result["reply"]])
        self.assertEqual(sum(event["kind"] == diagnosis.CHAT_TURN for event in store_a.get_events(run_id, limit=-1)), 1)
        self.assertEqual(store_b.get_events(run_id, limit=-1), before_b)
        self.assertEqual(diagnosis.read_chat(self.repo_a, run_id, diagnosis_id), [])
        self.assertEqual(diagnosis.read_chat(self.repo_b, run_id, diagnosis_id), [])

    def _same_id_failed_runs(self) -> tuple[StateStore, StateStore]:
        store_a = self.server.store
        store_b = StateStore(self.repo_b / ".baton" / "state.sqlite", workspace=self.repo_b)
        store_b.create_run(self.repo_b, self.repo_b / "README.md", run_id=self.run_id)
        for store in (store_a, store_b):
            store.update_run_status(self.run_id, RunStatus.FAILED)
        return store_a, store_b

    def test_bound_manual_diagnosis_rejects_a_switch_before_capturing_the_store(self) -> None:
        self._isolate_switch_timing()
        store_a, store_b = self._same_id_failed_runs()
        before_a, before_b = (store.get_events(self.run_id, limit=-1) for store in (store_a, store_b))
        workspace = {"path": str(self.repo_a), "generation": self.server.workspace_generation}
        route = _bound_route(f"/api/runs/{self.run_id}/diagnosis", workspace)
        entered, release = threading.Event(), threading.Event()
        handler_class = self.server.RequestHandlerClass
        post_diagnosis = handler_class._post_run_diagnosis

        def delay_handler(handler: web_server._CanvasRequestHandler, run_id: str) -> None:
            entered.set()
            if not release.wait(10):
                raise TimeoutError("Test did not release the diagnosis request")
            post_diagnosis(handler, run_id)

        with (patch.object(handler_class, "_post_run_diagnosis", delay_handler),
              patch("vibebaton.web_diagnosis._finish_in_background") as finish,
              ThreadPoolExecutor(max_workers=1) as pool):
            pending = pool.submit(self.request, "POST", route, {"locale": "en"})
            try:
                self.assertTrue(entered.wait(5), "Diagnosis did not reach its handler")
                status, switched = self.request("POST", "/api/workspace/select", {"path": str(self.repo_b)})
                self.assertEqual((status, switched.get("path")), (200, str(self.repo_b)), switched)
            finally:
                release.set()
            status, stale = pending.result(timeout=5)
            self.assertEqual((status, stale.get("code")), (409, "WORKSPACE_CHANGED"), stale)
            finish.assert_not_called()
        self.assertEqual(store_a.get_events(self.run_id, limit=-1), before_a)
        self.assertEqual(store_b.get_events(self.run_id, limit=-1), before_b)

    def test_bound_manual_diagnosis_keeps_its_store_during_a_provider_probe(self) -> None:
        self._isolate_switch_timing()
        store_a, store_b = self._same_id_failed_runs()
        before_b = store_b.get_events(self.run_id, limit=-1)
        other_run_id = store_a.create_run(self.repo_a, self.repo_a / "README.md")
        store_a.update_run_status(other_run_id, RunStatus.RUNNING)
        workspace = {"path": str(self.repo_a), "generation": self.server.workspace_generation}
        route = _bound_route(f"/api/runs/{self.run_id}/diagnosis", workspace)
        control = _bound_route(f"/api/runs/{other_run_id}/control", workspace)
        probing, release = threading.Event(), threading.Event()

        def delay_probe(config: BatonConfig, /, **kwargs: object) -> ProbeResult:
            probing.set()
            if not release.wait(15):
                raise TimeoutError("Test did not release the provider probe")
            return _ready_provider(config, **kwargs)

        with (patch.object(self.server, "provider_probe", side_effect=delay_probe),
              patch("vibebaton.web_diagnosis._finish_in_background"),
              ThreadPoolExecutor(max_workers=2) as pool):
            pending = pool.submit(self.request, "POST", route, {"locale": "en"})
            try:
                self.assertTrue(probing.wait(5), "Diagnosis did not reach the provider probe")
                status, paused = pool.submit(self.request, "POST", control, {"action": "pause"}).result(timeout=5)
                self.assertEqual((status, paused.get("status")), (200, "PAUSED"), paused)
                switched = pool.submit(self.request, "POST", "/api/workspace/select", {"path": str(self.repo_b)})
                self.assertEqual(switched.result(timeout=5)[0], 200)
                self.assertFalse(pending.done())
            finally:
                release.set()
            status, started = pending.result(timeout=5)
            self.assertEqual((status, started.get("status")), (202, "running"), started)
        self.assertEqual([entry["diagnosis_id"] for entry in diagnosis.list_diagnoses(store_a, self.run_id)],
                         [started["diagnosis_id"]])
        self.assertEqual(store_b.get_events(self.run_id, limit=-1), before_b)

    def test_bound_run_stream_closes_when_the_workspace_switches(self) -> None:
        expected = {"path": str(self.repo_a), "generation": 1}
        query = urlencode({"expected_workspace": json.dumps(expected)})
        with closing(http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)) as client:
            client.request("GET", f"/api/runs/stream?{query}")
            with client.getresponse() as response:
                self.assertEqual(response.status, 200)
                self.assertEqual(response.readline().strip(), b"event: snapshot")
                snapshot = json.loads(response.readline().removeprefix(b"data: "))
                self.assertEqual(snapshot["run"]["repo_path"], str(self.repo_a))
                self.assertEqual(response.readline(), b"\n")

                status, result = self.request("POST", "/api/workspace/select", {"path": str(self.repo_b)})
                self.assertEqual(status, 200, result)
                self.assertEqual(response.read(), b"")

    def test_run_reads_reject_invalid_workspace_guards(self) -> None:
        for query in (
            "expected_workspace=",
            "expected_workspace=null",
            "expected_workspace=%7B%7D",
            "expected_workspace=A&expected_workspace=B",
            urlencode({"expected_workspace": json.dumps({"path": str(self.repo_a), "generation": True})}),
        ):
            with self.subTest(query=query):
                status, result = self.request("GET", f"/api/runs/{self.run_id}?{query}")
                self.assertEqual(status, 400, result)

    def test_confirm_executes_under_card_launch_config_lock_order_then_replays(self) -> None:
        card = self.propose()
        card_lock = self.server.card_registry.lock_for(card.card_id)
        assert card_lock is not None
        launch_lock, config_lock = self.server._launch_lock, self.server.config_lock

        @contextmanager
        def launch_guard() -> Iterator[None]:
            self.assertTrue(card_lock.locked())
            self.assertFalse(config_lock.locked())
            with launch_lock:
                yield

        @contextmanager
        def config_guard() -> Iterator[None]:
            self.assertTrue(card_lock.locked())
            self.assertTrue(launch_lock.locked())
            with config_lock:
                yield

        with (patch.object(self.server, "_launch_lock", launch_guard()),
              patch.object(self.server, "config_lock", config_guard()),
              patch.object(web_server, "_put_config_budget_locked", wraps=web_server._put_config_budget_locked) as write):
            status, result = self.card_request(card.card_id, "confirm")
            self.assertEqual(status, 200, result)
            receipt = result["receipt"]
            self.assertEqual(result, {"status": "executed", "receipt": receipt})
            self.assertEqual(self.card_request(card.card_id, "confirm"), (200, {**result, "replayed": True}))
            write.assert_called_once_with(self.server, {"budget_profile": "eco"})

        self.assertEqual(self.server.loader.current.policies.budget_profile, "eco")

    def test_dismissed_and_unknown_cards(self) -> None:
        for operation in ("confirm", "refresh", "dismiss"):
            with self.subTest(operation=operation):
                self.assertEqual(self.card_request("missing", operation), (404, {"error": "Assistant card not found"}))
        card = self.propose()
        for _ in range(2):
            self.assertEqual(self.card_request(card.card_id, "dismiss"), (200, {"status": "dismissed"}))
        with patch.object(web_server, "_put_config_budget_locked") as write:
            self.assertEqual(self.card_request(card.card_id, "confirm"), (409, {"code": "CARD_DISMISSED"}))
            write.assert_not_called()
        [dismissed] = MemoryStore(self.repo_a).read_session(card.session_id)
        self.assertEqual((dismissed["role"], dismissed["card"]["status"]), ("card", "dismissed"))

    def test_card_log_uses_only_the_memory_lock_and_redacts_the_preview(self) -> None:
        secret = "fixture-literal-secret-in-card-preview"
        credentials.save_credentials({"VIBEBATON_ASSISTANT_API_KEY": secret}, self.server.credentials_path)
        confirmed = self.propose()
        dismissed = self.propose("save_memory", {"content": f"Remember {secret}"})
        locks = [self.server.card_registry.lock_for(card.card_id) for card in (confirmed, dismissed)]
        write = MemoryStore._write_records

        def check_locks(store: MemoryStore, path: Path, records: list[LogRecord]) -> None:
            self.assertTrue(store._lock.locked())
            self.assertFalse(self.server._launch_lock.locked())
            self.assertFalse(self.server.config_lock.locked())
            self.assertTrue(all(lock is not None and not lock.locked() for lock in locks))
            write(store, path, records)

        with patch.object(MemoryStore, "_write_records", check_locks):
            self.assertEqual(self.card_request(confirmed.card_id, "confirm")[0], 200)
            self.assertEqual(self.card_request(dismissed.card_id, "dismiss"), (200, {"status": "dismissed"}))
        [applied, cancelled] = MemoryStore(self.repo_a).read_session(self.session.session_id)
        self.assertEqual(applied["card"]["status"], "executed")
        self.assertEqual(cancelled["card"]["status"], "dismissed")
        self.assertNotIn(secret, json.dumps(cancelled))
        self.assertIn("Remember [REDACTED]", json.dumps(cancelled["card"]["rows"]))

    def test_temporary_cards_have_no_lifecycle_log(self) -> None:
        session = self.server.assistant_sessions.create(mode="temporary")
        ctx = ActionContext(self.server, session.session_id, "en", self.server.workspace_generation, session.mode)
        card = propose("set_budget_profile", {"profile": "eco"}, ctx, self.server.card_registry, after_repo_read=False)
        self.assertEqual(self.request("POST", "/api/workspace/select", {"path": str(self.repo_b)})[0], 200)
        self.assertEqual(self.card_request(card.card_id, "confirm")[1]["code"], "CARD_STALE")
        self.assertEqual(self.card_request(card.card_id, "refresh")[1]["code"], "CARD_STALE")
        self.assertEqual(self.request("POST", "/api/workspace/select", {"path": str(self.repo_a)})[0], 200)
        status, refreshed = self.card_request(card.card_id, "refresh")
        self.assertEqual(status, 200, refreshed)
        self.assertEqual(self.card_request(str(refreshed["card_id"]), "dismiss")[0], 200)
        self.assertEqual(MemoryStore(self.repo_a).read_session(session.session_id), [])
        self.assertEqual(MemoryStore(self.repo_b).read_session(session.session_id), [])

    def test_cancel_then_replay_keeps_the_original_switch_receipt_and_reports_the_current_workspace(self) -> None:
        card = self.propose("switch_workspace", {"path": str(self.repo_b)})
        status, executed = self.card_request(card.card_id, "confirm")
        self.assertEqual(status, 200, executed)
        self.assertEqual(executed["receipt"]["path"], str(self.repo_b))
        self.assertEqual(self.card_request(card.card_id, "dismiss"), (200, {"status": "executed"}))
        status, returned = self.request("POST", "/api/workspace/select", {"path": str(self.repo_a)})
        self.assertEqual(status, 200, returned)

        with patch.object(web_server, "_switch_workspace_locked") as switch:
            self.assertEqual(self.card_request(card.card_id, "confirm"), (200, {
                **executed, "replayed": True,
                "workspace": {"path": str(self.repo_a), "generation": 3},
            }))
            switch.assert_not_called()

    def test_project_configuration_receipts_report_the_applied_values(self) -> None:
        approvals = self.propose("set_project_approval_policy", {"preset": "smart_guard"})
        limits = self.propose("set_project_limits", {"max_invocations": None, "max_model_minutes": 30})
        model = self.propose("set_role_model", {"role": "L0", "model": f"{WORKSPACE_FAST_MODEL}+fast@high"})

        for card, fields in (
            (approvals, {"policies": {"approval_policy": {"gates": ["milestone_amendment", "final_merge"], "preset": "smart_guard"}}}),
            (limits, {"limits": {"max_invocations": 0, "max_model_minutes": 30.0, "max_reported_cost_usd": 5.0}}),
            (model, {"role_name": "L0", "role": {"provider": "codex_sub", "model": f"{WORKSPACE_FAST_MODEL}+fast@high", "fallback": []}}),
        ):
            with self.subTest(action=card.action):
                status, result = self.card_request(card.card_id, "confirm")
                self.assertEqual(status, 200, result)
                self.assertEqual(result["status"], "executed")
                self.assertEqual({key: result["receipt"][key] for key in fields}, fields)

    def test_model_discovery_labels_the_workspace_used_for_providers_and_readiness(self) -> None:
        for repo, host in ((self.repo_a, "alpha.example"), (self.repo_b, "beta.example")):
            with (repo / "baton.toml").open("a", encoding="utf-8") as config:
                config.write(f'\n[providers.shared]\ntype = "http"\nbase_url = "https://{host}/v1"\napi_key_env = ""\n')

        with patch.object(web_assistant, "build_readiness_snapshot", side_effect=RuntimeError("No local probe")) as readiness:
            for generation, repo, host in ((1, self.repo_a, "alpha.example"), (2, self.repo_b, "beta.example")):
                status, models = self.request("GET", "/api/assistant/models")
                self.assertEqual(status, 200, models)
                self.assertEqual(models["workspace"], {"path": str(repo), "generation": generation})
                self.assertEqual([item["base_url"] for item in models["providers"] if item["name"] == "shared"],
                                 [f"https://{host}/v1"])
                self.assertEqual(readiness.call_args.args[0], repo)
                if generation == 1:
                    status, switched = self.request("POST", "/api/workspace/select", {"path": str(self.repo_b)})
                    self.assertEqual(status, 200, switched)

    def test_stale_revision_recovery_does_not_repoint_the_target_session(self) -> None:
        target = guided_session.default_session()
        target.update(active_run_id=WORKSPACE_RUN_IDS[1], active_stage="signoff",
                      open_human_gate={"run_id": WORKSPACE_RUN_IDS[1], "task_id": None},
                      open_drawer={"run_id": WORKSPACE_RUN_IDS[1], "task_id": "inspect"})
        guided_session.save_session(self.repo_b, target)
        route = "/api/guided/session"
        _, source = self.request("GET", route)
        status, switched = self.request("POST", "/api/workspace/select", {"path": str(self.repo_b)})
        self.assertEqual(status, 200, switched)
        _, before = self.request("GET", route)

        status, conflict = self.request("PUT", route, {
            "expected_workspace": source["workspace"],
            "session": {"active_run_id": WORKSPACE_RUN_IDS[0], "active_stage": "build",
                        "open_human_gate": None, "open_drawer": None},
        })

        self.assertEqual(status, 409, conflict)
        self.assertEqual(conflict["code"], "WORKSPACE_CHANGED")
        self.assertEqual(self.request("GET", route), (200, before))

    def test_budget_edit_stales_card_and_refresh_previews_the_current_budget(self) -> None:
        card = self.propose()
        self.assertEqual(card.rows[0]["before"], "balanced")
        status, result = self.request("PUT", "/api/config/budget", {"budget_profile": "max_quality"})
        self.assertEqual(status, 200, result)
        before_refresh = snapshot_side_effects(self.repo_a)
        self.assert_stale(card, "state_changed")
        status, refreshed = self.card_request(card.card_id, "refresh")
        self.assertEqual(status, 200, refreshed)
        new_id = refreshed["card_id"]
        assert isinstance(new_id, str)
        self.assertNotEqual(new_id, card.card_id)
        self.assertEqual(refreshed["rows"], [{"label": "Budget profile", "before": "max_quality", "after": "eco"}])
        self.assertEqual(refreshed["status"], "pending")
        self.assertIs(refreshed["after_repo_read"], True)
        self.assert_stale(card, "state_changed")
        self.assertEqual(snapshot_side_effects(self.repo_a), before_refresh)
        status, result = self.card_request(new_id, "confirm")
        self.assertEqual(status, 200, result)
        self.assertEqual(result["status"], "executed")
        self.assertEqual(self.server.loader.current.policies.budget_profile, "eco")

    def test_guided_draft_flush_is_bound_to_its_source_workspace(self) -> None:
        source_session = guided_session.default_session()
        source_session["brainstorm"]["latest_rfc_draft"] = "Source draft"
        guided_session.save_session(self.repo_a, source_session)
        target_session = guided_session.default_session()
        target_session["brainstorm"]["latest_rfc_draft"] = "Target draft"
        guided_session.save_session(self.repo_b, target_session)
        session_route = "/api/guided/session"
        status, source = self.request("GET", session_route)
        self.assertEqual(status, 200, source)
        self.assertEqual(source["workspace"], {"path": str(self.repo_a), "generation": 1})
        draft = {"brainstorm": {"latest_rfc_draft": "Source edit"}}
        status, saved = self.request("PUT", session_route, {"session": draft, "expected_workspace": source["workspace"]})
        self.assertEqual(status, 200, saved)

        card = self.propose("switch_workspace", {"path": str(self.repo_b)})
        status, receipt = self.card_request(card.card_id, "confirm")
        self.assertEqual(status, 200, receipt)
        _, target = self.request("GET", session_route)
        self.assertEqual(target["workspace"], {"path": str(self.repo_b), "generation": 2})

        for stale in (source["workspace"], {"path": str(self.repo_a), "generation": 2},
                      {"path": str(self.repo_b), "generation": 1}):
            with self.subTest(stale=stale):
                status, conflict = self.request("PUT", session_route, {"session": draft, "expected_workspace": stale})
                self.assertEqual(status, 409, conflict)
                self.assertEqual(conflict["code"], "WORKSPACE_CHANGED")
        status, invalid = self.request("PUT", session_route, {
            "session": draft, "expected_workspace": {"path": str(self.repo_b), "generation": True},
        })
        self.assertEqual(status, 400, invalid)
        self.assertEqual(guided_session.load_session(self.repo_a), saved["session"])
        self.assertEqual(guided_session.load_session(self.repo_b), target_session)

    def test_delayed_brainstorm_turn_after_a_saved_edit_keeps_the_target_draft(self) -> None:
        session_route = "/api/guided/session"
        chat_route = "/api/brainstorm/chat"
        target_session = guided_session.default_session()
        target_session["brainstorm"].update(latest_rfc_draft="# Target draft", has_online_draft=True,
                                            messages=[{"role": "user", "content": "Target question"}])
        guided_session.save_session(self.repo_b, target_session)
        status, source = self.request("GET", session_route)
        self.assertEqual(status, 200, source)
        status, saved = self.request("PUT", session_route, {
            "session": {"brainstorm": {"latest_rfc_draft": "# Source draft"}},
            "expected_workspace": source["workspace"],
        })
        self.assertEqual(status, 200, saved)

        switch = self.propose("switch_workspace", {"path": str(self.repo_b)})
        status, receipt = self.card_request(switch.card_id, "confirm")
        self.assertEqual((status, receipt.get("status")), (200, "executed"), receipt)
        current = self.request("GET", session_route)[1]["workspace"]
        self.assertEqual(current, {"path": str(self.repo_b), "generation": 2})

        messages = [{"role": "user", "content": "Source question"}]
        revision = {"revision_context": {"prior_rfc": "# Source draft", "requested_changes": "Source question"}}
        model_result = {"rfc_markdown": "# Updated draft", "reply": "Updated", "guide": {"checklist": []}}
        with patch.object(web_server, "brainstorm_turn", return_value=model_result) as turn:
            for fields in ({}, revision):
                with self.subTest(revision=bool(fields)):
                    status, conflict = self.request("POST", chat_route, {
                        **fields, "messages": messages, "expected_workspace": source["workspace"],
                    })
                    self.assertEqual((status, conflict.get("code")), (409, "WORKSPACE_CHANGED"), conflict)
            for expected, want in (({**current, "generation": 1}, 409), ({**current, "generation": True}, 400)):
                status, conflict = self.request("POST", chat_route, {"messages": messages, "expected_workspace": expected})
                self.assertEqual(status, want, conflict)
            turn.assert_not_called()
        self.assertEqual(guided_session.load_session(self.repo_a), saved["session"])
        self.assertEqual(guided_session.load_session(self.repo_b), target_session)

    def test_reset_rejects_a_stale_tab_and_preserves_both_protected_drafts(self) -> None:
        drafts = {}
        for repo in (self.repo_a, self.repo_b):
            draft = guided_session.default_session()
            draft["brainstorm"].update(latest_rfc_draft=f"# Protected draft in {repo.name}", has_online_draft=True)
            guided_session.save_session(repo, draft)
            drafts[repo] = draft

        status, source = self.request("GET", "/api/guided/session")
        self.assertEqual(status, 200, source)
        card = self.propose("switch_workspace", {"path": str(self.repo_b)})
        status, switched = self.card_request(card.card_id, "confirm")
        self.assertEqual(status, 200, switched)
        status, target = self.request("GET", "/api/guided/session")
        self.assertEqual(status, 200, target)
        self.assertEqual(target["workspace"], {"path": str(self.repo_b), "generation": 2})

        reset = "/api/guided/session/reset"
        for stale in (source["workspace"], {"path": str(self.repo_a), "generation": 2},
                      {"path": str(self.repo_b), "generation": 1}):
            with self.subTest(stale=stale):
                status, conflict = self.request("POST", reset, {"expected_workspace": stale})
                self.assertEqual(status, 409, conflict)
                self.assertEqual(conflict["code"], "WORKSPACE_CHANGED")
                for repo, draft in drafts.items():
                    self.assertEqual(guided_session.load_session(repo), draft)
        status, invalid = self.request("POST", reset, {
            "expected_workspace": {"path": str(self.repo_b), "generation": True},
        })
        self.assertEqual(status, 400, invalid)
        status, cleared = self.request("POST", reset, {"expected_workspace": target["workspace"]})
        self.assertEqual(status, 200, cleared)
        self.assertEqual(guided_session.load_session(self.repo_b), {**guided_session.default_session(), "revision": 1})
        self.assertEqual(guided_session.load_session(self.repo_a), drafts[self.repo_a])

    def test_guided_write_finishes_before_a_switch_can_reuse_the_same_path(self) -> None:
        self._isolate_switch_timing()
        for method, route in (("PUT", "/api/guided/session"), ("POST", "/api/guided/session/reset")):
            with self.subTest(method=method):
                source = self.request("GET", "/api/guided/session")[1]["workspace"]
                old_body = {"expected_workspace": source}
                if method == "PUT":
                    old_body["session"] = {"brainstorm": {"latest_rfc_draft": "# Old request", "has_online_draft": True}}
                new_draft = {"latest_rfc_draft": "# New protected draft", "has_online_draft": True}
                config_lock = self.server.config_lock
                released = threading.Event()
                deliver_response = threading.Event()

                first_request = True

                def acquire_config() -> bool:
                    self.timing.mark("waiting for config lock")
                    acquired = config_lock.acquire()
                    self.timing.mark("config lock acquired")
                    return acquired

                def release_config(*exc: object) -> None:
                    nonlocal first_request
                    first, first_request = first_request, False
                    config_lock.release()
                    self.timing.mark("config lock released")
                    if first:
                        released.set()
                        with self.timing.diagnose(self.server.store):
                            self.assertTrue(deliver_response.wait(timeout=8), "Old response held over 8s")

                with (patch.object(self.server, "config_lock") as guard, ThreadPoolExecutor(max_workers=1) as pool,
                      self.timing.diagnose(self.server.store)):
                    guard.__enter__.side_effect = acquire_config
                    guard.__exit__.side_effect = release_config
                    old_request = pool.submit(self.request, method, route, old_body)
                    try:
                        # Previous code released this lock after validation and before the write.
                        self.assertTrue(released.wait(timeout=5))
                        for repo in (self.repo_b, self.repo_a):
                            status, selected = self.request("POST", "/api/workspace/select", {"path": str(repo)})
                            self.assertEqual(status, 200, selected)
                        current = {"path": str(self.repo_a), "generation": source["generation"] + 2}
                        self.assertEqual(selected["generation"], current["generation"])
                        status, saved = self.request("PUT", "/api/guided/session", {
                            "expected_workspace": current, "session": {"brainstorm": new_draft},
                        })
                        self.assertEqual(status, 200, saved)
                    finally:
                        self.timing.mark("release old response")
                        deliver_response.set()
                    self.assertEqual(old_request.result(timeout=5)[0], 200)

                status, stale = self.request(method, route, old_body)
                self.assertEqual((status, stale["code"]), (409, "WORKSPACE_CHANGED"))
                self.assertEqual(guided_session.load_session(self.repo_a), saved["session"])

    def test_manual_limit_patch_keeps_the_assistants_change_to_a_different_limit(self) -> None:
        card = self.propose("set_project_limits", {"max_invocations": 12})
        status, receipt = self.card_request(card.card_id, "confirm")
        self.assertEqual(status, 200, receipt)

        status, result = self.request("PATCH", "/api/config/limits", {"max_model_minutes": 45})
        self.assertEqual(status, 200, result)
        expected = {"max_invocations": 12, "max_model_minutes": 45.0, "max_reported_cost_usd": 5.0}
        self.assertEqual(result["limits"], expected)
        self.assertEqual(self.request("GET", "/api/config/roles")[1]["limits"], expected)

    def test_project_settings_reject_forms_loaded_before_an_assistant_switch(self) -> None:
        status, source = self.request("GET", "/api/config/roles")
        self.assertEqual(status, 200, source)
        self.assertEqual(source["workspace"], {"path": str(self.repo_a), "generation": 1})
        config_files = (self.repo_a / "baton.toml", self.repo_b / "baton.toml")
        original = tuple(path.read_bytes() for path in config_files)

        switch = self.propose("switch_workspace", {"path": str(self.repo_b)})
        status, receipt = self.card_request(switch.card_id, "confirm")
        self.assertEqual(status, 200, receipt)
        self.assertEqual(receipt["receipt"]["path"], str(self.repo_b))
        status, target = self.request("GET", "/api/config/roles")
        self.assertEqual(status, 200, target)
        self.assertEqual(target["workspace"], {"path": str(self.repo_b), "generation": 2})

        writes = (
            ("POST", "/api/config/roles", {"policies": {"approval_policy": ["final_merge"]}}),
            ("PUT", "/api/config/budget", {"budget_profile": "eco"}),
            ("PUT", "/api/config/roles/L0", {"model": f"{WORKSPACE_FAST_MODEL}@high"}),
        )
        for method, route, changes in writes:
            for stale in (source["workspace"], {"path": str(self.repo_a), "generation": 2},
                          {"path": str(self.repo_b), "generation": 1}):
                with self.subTest(route=route, expected_workspace=stale):
                    status, conflict = self.request(method, route, {**changes, "expected_workspace": stale})
                    self.assertEqual(status, 409, conflict)
                    self.assertEqual(conflict["code"], "WORKSPACE_CHANGED")
                    self.assertEqual(tuple(path.read_bytes() for path in config_files), original)

        for method, route, changes in writes:
            with self.subTest(route=route, expected_workspace=target["workspace"]):
                status, saved = self.request(method, route, {**changes, "expected_workspace": target["workspace"]})
                self.assertEqual(status, 200, saved)
        self.assertEqual(config_files[0].read_bytes(), original[0])
        _, saved = self.request("GET", "/api/config/roles")
        self.assertEqual(saved["policies"]["approval_policy"]["gates"], ["final_merge"])
        self.assertEqual(saved["budget_profile"], "eco")
        self.assertEqual(saved["roles"]["L0"]["model"], f"{WORKSPACE_FAST_MODEL}@high")

    def test_run_status_change_stales_pause_and_resume_cards(self) -> None:
        cards = [self.propose(action, {"run_id": self.run_id}) for action in ("pause_run", "resume_run")]
        status, result = self.request("POST", f"/api/runs/{self.run_id}/control", {"action": "pause"})
        self.assertEqual(status, 200, result)
        with patch.object(web_server, "_post_run_control_locked") as control:
            for card in cards:
                with self.subTest(action=card.action):
                    self.assert_stale(card, "state_changed")
            control.assert_not_called()

    def test_parallel_and_sequential_confirms_share_one_policy_write_and_receipt(self) -> None:
        card = self.propose("set_run_approval_policy", {"run_id": self.run_id, "preset": "final_gate_only"})
        card_lock = self.server.card_registry.lock_for(card.card_id)
        assert card_lock is not None
        original_write = web_server._post_run_approval_policy_locked
        start = threading.Barrier(5)

        def confirm_concurrently() -> tuple[int, dict[str, object]]:
            start.wait(timeout=5)
            return self.card_request(card.card_id, "confirm")

        def count_write(
            server: web_server._CanvasHTTPServer, run_id: str, body: dict[str, object],
        ) -> tuple[int, dict[str, object]]:
            self.assertTrue(card_lock.locked())
            self.assertTrue(server._launch_lock.locked())
            self.assertFalse(server.config_lock.locked())
            return original_write(server, run_id, body)

        with patch.object(web_server, "_post_run_approval_policy_locked", side_effect=count_write) as write:
            with ThreadPoolExecutor(max_workers=5) as pool:
                futures = [pool.submit(confirm_concurrently) for _ in range(5)]
                results = [future.result(timeout=15) for future in futures]
            results.extend(self.card_request(card.card_id, "confirm") for _ in range(3))
            write.assert_called_once_with(self.server, self.run_id, {
                "gates": ["final_merge"], "expected_policy_version": 0, "idempotency_key": card.card_id,
            })

        self.assertEqual([status for status, _ in results], [200] * 8)
        first = [body for _, body in results if body.get("replayed") is not True]
        self.assertEqual(len(first), 1)
        self.assertEqual(first[0]["status"], "executed")
        receipt = first[0]["receipt"]
        assert isinstance(receipt, dict)
        self.assertEqual((receipt["version"], receipt["gates"]), (1, ["final_merge"]))
        replay = {**first[0], "replayed": True}
        self.assertEqual([body for _, body in results if body.get("replayed") is True], [replay] * 7)
        self.assertEqual([body for _, body in results[5:]], [replay] * 3)
        with self.server.store._connect() as conn:
            keys = conn.execute("SELECT run_id, idempotency_key FROM run_resolve_idempotency").fetchall()
        self.assertEqual([tuple(row) for row in keys], [(self.run_id, card.card_id)])
        [executed] = MemoryStore(self.repo_a).read_session(card.session_id)
        self.assertEqual((executed["role"], executed["card"]["status"]), ("card", "executed"))

    def test_failed_confirmation_replays_reason_without_a_second_call(self) -> None:
        for reason, outcome in (
            ("save_failed", {"return_value": (500, {"error": "save_failed"})}),
            ("invalid_edit", {"side_effect": web_server._BadRequest("invalid_edit")}),
        ):
            with self.subTest(reason=reason), patch.object(web_server, "_put_config_budget_locked", **outcome) as write:
                card = self.propose()
                self.assertEqual(self.card_request(card.card_id, "confirm"),
                                 (409, {"code": "CARD_FAILED", "reason": reason}))
                self.assertEqual(self.card_request(card.card_id, "confirm"),
                                 (200, {"status": "failed", "reason": reason, "replayed": True}))
                write.assert_called_once()
        records = MemoryStore(self.repo_a).read_session(self.session.session_id)
        self.assertEqual([(record["card"]["status"], record["card"]["reason"]) for record in records],
                         [("failed", "save_failed"), ("failed", "invalid_edit")])

    def test_busy_owner_cannot_confirm_but_can_retry_after_answering(self) -> None:
        card = self.propose()
        with self.session.lock:
            self.session.active = True
        with patch.object(web_server, "_put_config_budget_locked") as write:
            status, result = self.card_request(card.card_id, "confirm")
            self.assertEqual(status, 409, result)
            self.assertEqual(result["code"], "SESSION_BUSY")
            self.assertEqual(self.server.card_registry.get(card.card_id), card)
            write.assert_not_called()
        with self.session.lock:
            self.session.active = False
        self.assertEqual(self.card_request(card.card_id, "confirm")[0], 200)

    def test_confirm_rechecks_owner_after_waiting_for_launch_lock(self) -> None:
        card = self.propose()
        launch_lock = self.server._launch_lock
        waiting = threading.Event()

        @contextmanager
        def launch_guard() -> Iterator[None]:
            waiting.set()
            with launch_lock:
                yield

        with (ThreadPoolExecutor(max_workers=1) as pool,
              patch.object(self.server, "_launch_lock", launch_guard()),
              patch.object(web_server, "_put_config_budget_locked", return_value=(200, {})) as write):
            with launch_lock:
                future = pool.submit(self.card_request, card.card_id, "confirm")
                self.assertTrue(waiting.wait(5))
                with self.session.lock:
                    self.session.active = True
            status, result = future.result(timeout=10)
            self.assertEqual(status, 409, result)
            self.assertEqual(result["code"], "SESSION_BUSY")
            self.assertEqual(self.server.card_registry.get(card.card_id), card)
            write.assert_not_called()

    def test_workspace_switch_stales_confirm_and_refresh_until_returning(self) -> None:
        card = self.propose()
        before_b = snapshot_side_effects(self.repo_b)
        status, result = self.request("POST", "/api/workspace/select", {"path": str(self.repo_b)})
        self.assertEqual(status, 200, result)
        self.assert_stale(card, "workspace_changed")
        self.assertEqual(self.card_request(card.card_id, "refresh"),
                         (409, {"code": "CARD_STALE", "reason": "workspace_changed"}))
        self.assertEqual(snapshot_side_effects(self.repo_b), before_b)
        self.assertEqual(MemoryStore(self.repo_b).read_session(card.session_id), [])
        source_log = MemoryStore(self.repo_a)
        self.assertEqual([(record["card"]["status"], record["card"]["reason"])
                          for record in source_log.read_session(card.session_id)],
                         [("stale", "workspace_changed")] * 2)

        status, result = self.request("POST", "/api/workspace/select", {"path": str(self.repo_a)})
        self.assertEqual(status, 200, result)
        self.assert_stale(card, "workspace_changed")
        status, refreshed = self.card_request(card.card_id, "refresh")
        self.assertEqual(status, 200, refreshed)
        self.assertEqual(refreshed["workspace_generation"], result["generation"])
        self.assertNotEqual(refreshed["card_id"], card.card_id)
        self.assertEqual([(record["card"]["card_id"], record["card"]["status"])
                          for record in source_log.read_session(card.session_id)],
                         [(card.card_id, "stale")] * 3 + [(refreshed["card_id"], "pending")])

    def test_create_refresh_and_dismiss_leave_the_workspace_untouched(self) -> None:
        before = snapshot_side_effects(self.repo_a)
        card = self.propose("set_run_approval_policy", {"run_id": self.run_id, "preset": "final_gate_only"})
        self.assertEqual(snapshot_side_effects(self.repo_a), before)
        status, refreshed = self.card_request(card.card_id, "refresh")
        self.assertEqual(status, 200, refreshed)
        self.assert_stale(card, "state_changed")
        self.assertEqual(snapshot_side_effects(self.repo_a), before)
        new_id = refreshed["card_id"]
        assert isinstance(new_id, str)
        self.assertEqual(self.card_request(new_id, "dismiss"), (200, {"status": "dismissed"}))
        self.assertEqual(snapshot_side_effects(self.repo_a), before)

    def test_session_expiry_and_discard_reap_cards(self) -> None:
        expired = self.propose()
        with self.session.lock:
            self.session.last_active -= (self.server.assistant_sessions.idle_hours + 1) * 3600
        self.assertEqual(self.card_request(expired.card_id, "confirm")[0], 404)
        self.assertIsNone(self.server.card_registry.lock_for(expired.card_id))
        self.assertEqual(MemoryStore(self.repo_a).read_session(expired.session_id), [])

        self.session = self.server.assistant_sessions.create()
        discarded = self.propose()
        self.server.assistant_sessions.discard(self.session.session_id)
        self.assertEqual(self.card_request(discarded.card_id, "refresh")[0], 404)
        self.assertIsNone(self.server.card_registry.lock_for(discarded.card_id))

    def test_doctor_and_scan_slow_steps_release_both_server_locks(self) -> None:
        for action, params, helper in (
            ("run_role_doctor", {"role": "L0"}, "_run_doctor_role"),
            ("scan_cli_registry", {}, "_run_cli_registry_scan"),
        ):
            with self.subTest(action=action):
                card = self.propose(action, params)

                def run(prepared: object) -> tuple[int, dict[str, object]]:
                    self.assertFalse(self.server._launch_lock.locked())
                    self.assertFalse(self.server.config_lock.locked())
                    return 200, {"ok": True}

                with patch.object(web_server, helper, side_effect=run) as slow:
                    self.assertEqual(self.card_request(card.card_id, "confirm"),
                                     (200, {"status": "executed", "receipt": {"ok": True}}))
                    slow.assert_called_once()

    def test_card_routes_keep_loopback_and_same_origin_guards(self) -> None:
        card = self.propose()
        for operation in ("confirm", "refresh", "dismiss"):
            path = f"/api/assistant/cards/{card.card_id}/{operation}"
            for headers in ({"Host": "rebound.example"}, {"Origin": "https://other.example"}):
                with self.subTest(operation=operation, headers=headers):
                    status, result = self.request("POST", path, headers=headers)
                    self.assertEqual(status, 403, result)
        self.assertEqual(self.server.card_registry.get(card.card_id), card)
