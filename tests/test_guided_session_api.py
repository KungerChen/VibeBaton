"""Guided HTTP golden path: persisted drafts, preflight and lineage launches.

These tests use the real session store, recommendation and Git-backed run API;
the local CLI scan and model runner are deterministic fakes. No daemon is run.
"""

from __future__ import annotations

import io
import json
import os
import re
import subprocess
import sys
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from copy import deepcopy
from itertools import product
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.request import Request

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from tests import repair_fixtures as fx
from tests.test_guided_api import GuidedApiTestCase, _git
from tests.test_workflow_recommend import example_scan
from vibebaton import brainstorm, guided_session, web_server
from vibebaton.config import HotReloadConfig
from vibebaton.engine import OrchestrationEngine
from vibebaton.rfc_checker import extract_verification_commands, with_request
from vibebaton.schemas import RunStatus
from vibebaton.workflow_recommend import SHIPPED_ROLE_SPECS, build_readiness_snapshot, recommend_workflow


class TestGuidedSessionApi(GuidedApiTestCase):
    RFC = """# Health endpoint

## Goals
- Provide a health endpoint.

## Constraints
- Use the existing HTTP server.

## Non-Goals
- No authentication changes.

## Architecture & Deliverables
- Add the endpoint.

## Verification & Acceptance Criteria
- Run `python -m unittest`.
"""
    # The same blueprint with a check the milestone gate can run as written.
    LEAN_RFC = RFC.replace("- Run `python -m unittest`.\n", "1. The tests pass.\n\n```bash\npython -m unittest\n```\n")
    MESSAGE = [{"role": "user", "content": "Add a health endpoint."}]

    def setUp(self) -> None:
        super().setUp()
        self.scan = example_scan(("agy", "gemini", "claude", "codex", "dsh"), http_key=True)
        self.enterContext(patch("vibebaton.cli_registry.scan_host_clis", side_effect=lambda *a, **kw: self.scan))
        self.enterContext(patch.dict(os.environ, {name: "" for name in brainstorm.OFFLINE_ENV_VARS}))

    def test_session_limit_rejects_partial_update_and_protects_existing_oversize_file(self) -> None:
        status, _ = self.put_session({"brainstorm": {"has_online_draft": True, "latest_rfc_draft": "x" * 1100000}})
        self.assertEqual(status, 200)
        path = self.repo / ".baton/guided/session.json"
        saved = path.read_bytes()
        self.assertEqual(self.put_session({"brainstorm": {
            "messages": [{"role": "user", "content": "y" * 1000000}]}})[0], 400)
        self.assertEqual(path.read_bytes(), saved)
        oversized = saved + b" " * 1100000
        path.write_bytes(oversized)
        self.assertEqual(self.put_session({"open_drawer": None})[0], 500)
        self.assertEqual(path.read_bytes(), oversized)
        self.assertEqual(self._post("/api/guided/session/reset", {})[0], 200)
        reset_doc = guided_session.load_session(self.repo)
        self.assertGreaterEqual(reset_doc["revision"], 1)
        self.assertEqual(reset_doc, {**guided_session.default_session(), "revision": reset_doc["revision"]})

    def put_session(self, update: object, **guards: object) -> tuple[int, dict]:
        status, _, body = self.send_json("/api/guided/session", {**guards, "session": update}, method="PUT")
        return status, body

    def launch_request(self, key: str, title: str) -> dict:
        return {
            "launch_request_id": key, "rfc_markdown": self.RFC.replace("Health endpoint", title),
            "mode": "overnight", "lineup": self.lineup(), "preset": None,
        }

    def get_session(self) -> dict:
        return self._ok(self.get("/api/guided/session"))["session"]

    def chat(self, rfc: str, size: str | None = None, **payload: object) -> dict:
        """A finished turn: the model writes this blueprint and, when given, its size."""
        guide = {"question": "", "options": [], "checklist": [], **({"size": size} if size else {})}
        reply = "Ready.\n```guide\n" + json.dumps(guide) + "\n```\n````rfc\n" + rfc + "````\n"
        with patch.object(brainstorm, "_provider_dispatch",
                          return_value=lambda _: ("codex_sub", "gpt-6.2-astra@high", reply)):
            status, body = self._post("/api/brainstorm/chat", {"messages": self.MESSAGE, **payload})
        self.assertEqual(status, 200, body)
        return body

    def lineup(self) -> dict:
        snapshot = build_readiness_snapshot(self.repo, self.server.loader.current, self.credentials_path)
        selection = recommend_workflow("medium", snapshot).lineup
        self.assertIsNotNone(selection)
        return selection

    def recommend(self, rfc: str, **payload: object) -> dict:
        status, body = self._post("/api/guided/recommend", {"rfc_markdown": rfc, **payload})
        self.assertEqual(status, 200, body)
        self.assertEqual(body["readiness"], web_server.check_rfc_readiness(rfc))
        return body["recommendation"]

    def set_role(self, role: str, spec: str) -> dict:
        provider, _, model = spec.partition(":")
        status, _, body = self.send_json(f"/api/config/roles/{role}", {"provider": provider, "model": model}, method="PUT")
        self.assertEqual(status, 200, body)
        return body["role"]

    def launch(self, key: str = "request-1", **payload: object) -> str:
        status, body = self._post("/api/runs/start", {
            "rfc_markdown": self.RFC, "mode": "overnight", "lineup": self.lineup(),
            "launch_request_id": key, **payload,
        })
        self.assertEqual(status, 201, body)
        return body["run_id"]

    def revise(self, run_id: str, note: str, route: str = "request-changes", **action: str) -> str:
        status, body = self._post(f"/api/runs/{run_id}/{route}", {"note": note, **action})
        self.assertEqual(status, 200, body)
        return body["revision_run_id"]

    def settle(self, run_id: str) -> str:
        branch = f"refs/heads/baton/runs/{run_id}"
        payload = f"feature for {run_id}\n".encode("utf-8")
        stream = (
            f"commit {branch}\n"
            "mark :1\n"
            "committer VibeBaton Test <test@vibebaton.invalid> 1700000000 +0000\n"
            "data 7\nfeature\n"
            f"from {branch}^0\n"
            "M 100644 inline feature.txt\n"
            f"data {len(payload)}\n"
        ).encode("utf-8") + payload + b"\nget-mark :1\n"
        result = subprocess.run(
            ["git", "fast-import", "--quiet"], cwd=self.repo, input=stream, capture_output=True, check=True,
        )
        sha = result.stdout.decode("utf-8").strip()
        self.store.set_run_result_sha(run_id, sha)
        # The delivery is committed by hand rather than by the engine, so this is a legacy-contract run.
        fx.legacy_sample(self.store, run_id)
        self.store.update_run_status(run_id, RunStatus.READY_FOR_FINAL_GATE)
        return run_id

    def test_session_partial_update_restart_reset_and_workspace_scope(self) -> None:
        status, body = self.put_session({
            "active_stage": "blueprint", "brainstorm": {"latest_rfc_draft": self.RFC},
            "workflow": {"mode": "overnight", "preset": "starter_2tier"},
            "future_field": {"keep": True},
        })
        self.assertEqual(status, 200, body)
        status, body = self.put_session({"workflow": {"lineup": self.lineup()}})
        self.assertEqual(status, 200, body)
        before = body["session"]
        self.assertEqual(before["brainstorm"]["latest_rfc_draft"], self.RFC)
        self.assertEqual(before["workflow"]["mode"], "overnight")
        self.assertEqual(self.put_session({"brainstorm": []})[0], 400)
        self.assertEqual(self.get_session(), before)
        run_id = self.launch()
        before = self.get_session()
        self.assertEqual(before["active_run_id"], run_id)
        self.server.shutdown()
        self.base = self.start_server(self._create_server())  # fresh server, same workspace
        self.assertEqual(self.get_session(), before)
        other = self.repo / "other"
        other.mkdir()
        status, body = self._post("/api/workspace/select", {"path": str(other)})
        self.assertEqual(status, 200, body)
        self.assertIsNone(self.get_session()["active_run_id"])
        self._post("/api/guided/session/reset", {})
        status, body = self._post("/api/workspace/select", {"path": str(self.repo)})
        self.assertEqual(status, 200, body)
        self.assertEqual(self.get_session(), before)
        status, body = self._post("/api/guided/session/reset", {})
        self.assertEqual(status, 200, body)
        self.assertEqual(body["session"]["active_stage"], "setup")
        self.assertIsNone(body["session"]["active_run_id"])
        self.assertIsNotNone(self.store.get_run(run_id))

    def test_stale_blueprint_cannot_use_another_workspace_or_remember_its_team(self) -> None:
        source = self._get("/api/guided/session")[1]["workspace"]
        other = self.repo / "other"
        other.mkdir()
        self.assertEqual(self._post("/api/workspace/select", {"path": str(other)})[0], 200)
        with patch.object(web_server.rfc_format, "format_rfc", return_value={}) as fmt, \
                patch.object(brainstorm, "propose_criterion_bindings", return_value={}) as bindings:
            for route, payload in (("guided/recommend", {"rfc_markdown": self.RFC}),
                                   ("guided/propose-bindings", {"rfc_markdown": self.RFC}),
                                   ("rfc/format", {"markdown": self.RFC}), ("lineup-profiles/last-used", self.lineup())):
                with self.subTest(route=route):
                    status, body = self._post("/api/" + route, {**payload, "expected_workspace": source})
                    self.assertEqual((status, body.get("code")), (409, "WORKSPACE_CHANGED"))
            fmt.assert_not_called()
            bindings.assert_not_called()

    def test_panel_missing_synthesizer_credentials_creates_nothing(self) -> None:
        # A panel the user wrote is used as written, so its unready synthesizer still refuses the launch.
        # (The shipped members are no longer used as written; see the next test.)
        text = self.config_path.read_text(encoding="utf-8")
        self.assertEqual(text.count('perspective = "UX & Copy"'), 1)
        self.config_path.write_text(text.replace('perspective = "UX & Copy"', 'perspective = "UX and Copy"'),
                                    encoding="utf-8")
        self.server.loader.reload(force=True)
        claude = next(item for item in self.scan["drivers"] if item["id"] == "claude")
        claude["status"] = "installed_unauthenticated"
        status, body = self._post("/api/runs/start", {"mode": "panel", "rfc_markdown": self.RFC})
        self.assertEqual(status, 409, body)
        self.assertIn("synthesizer_credentials_missing", body["codes"])
        self.assertEqual(body["fallback"]["mode"], "overnight")
        self.assertEqual((self.store.list_runs(), self.spawn_calls), ([], []))
        self.assertFalse((self.repo / ".baton" / "ui_rfcs").exists())
        self.assertIsNone(self.get_session()["active_run_id"])

    def test_shipped_panel_with_an_unready_synthesizer_picks_ready_models_instead(self) -> None:
        claude = next(item for item in self.scan["drivers"] if item["id"] == "claude")
        claude["status"] = "installed_unauthenticated"
        status, body = self._post("/api/runs/start", {
            "mode": "panel", "rfc_markdown": self.RFC,
            "model_overrides": {"tactical_planner": "codex_sub:gpt-6.2-sol@high"},
        })
        self.assertEqual(status, 201, body)
        panel = self.selections(body["run_id"])[0]["panel"]
        self.assertEqual(panel["source"], "auto")
        used = {panel["synthesizer_provider"], *(m["provider"] for m in panel["members"])}
        self.assertNotIn("claude_sub", used)
        self.assertEqual(len(panel["members"]), 3)

    def test_ready_panel_still_requires_a_ready_tactical_planner(self) -> None:
        claude = next(item for item in self.scan["drivers"] if item["id"] == "claude")
        claude["status"] = "installed_unauthenticated"
        status, body = self._post("/api/runs/start", {"mode": "panel", "rfc_markdown": self.RFC})
        self.assertEqual(status, 409, body)
        self.assertEqual(body["code"], "LAUNCH_PREFLIGHT")
        self.assertEqual(body["codes"], ["role_provider_not_ready"])
        self.assertEqual(body["not_ready"], [{
            "role": "tactical_planner", "provider": "claude_sub", "reason": "not_authenticated",
            "login_cmd": "claude auth login", "api_key_env": None,
        }])
        self.assertEqual((self.store.list_runs(), self.spawn_calls), ([], []))

    def _planned_specialists(self) -> list[dict]:
        snapshot = build_readiness_snapshot(self.repo, self.server.loader.current, self.credentials_path)
        return [dict(member) for member in snapshot.panel_members]

    def test_a_panel_launch_records_the_specialists_the_user_chose(self) -> None:
        planned = self._planned_specialists()
        self.assertEqual(len(planned), 3)
        # The second specialist takes the first one's tool and model; the third stays as planned.
        chosen = [planned[0], {**planned[1], "provider": planned[0]["provider"], "model": planned[0]["model"]}, planned[2]]
        status, body = self._post("/api/runs/start", {"mode": "panel", "rfc_markdown": self.RFC, "panelists": chosen})
        self.assertEqual(status, 201, body)
        panel = self.selections(body["run_id"])[-1]["panel"]
        self.assertEqual(panel["source"], "custom")
        self.assertEqual([(m["id"], m["provider"], m["model"]) for m in panel["members"]],
                         [(m["id"], m["provider"], m["model"]) for m in chosen])
        self.assertEqual([m["perspective"] for m in panel["members"]], [m["perspective"] for m in planned])
        # A revision keeps them.
        self.settle(body["run_id"])
        self.assertEqual(self.selections(self.revise(body["run_id"], "Make it shorter."))[-1]["panel"], panel)

    def test_specialists_that_are_all_one_model_or_cannot_run_create_nothing(self) -> None:
        planned = self._planned_specialists()
        same = [{**member, "provider": planned[0]["provider"], "model": planned[0]["model"]} for member in planned]
        unknown = [planned[0], planned[1], {**planned[2], "model": "no-such-model"}]
        for chosen, code in ((same, "panel_custom_same_model"), (unknown, "panel_custom_unavailable")):
            status, body = self._post("/api/runs/start", {"mode": "panel", "rfc_markdown": self.RFC, "panelists": chosen})
            self.assertEqual(status, 409, body)
            self.assertEqual(body["codes"], [code])
            # The panel itself can still run, so no other arrangement is suggested.
            self.assertNotIn("fallback", body)
        for payload in ({"mode": "panel", "panelists": planned[:2]}, {"mode": "panel", "panelists": "ux_copy"},
                        {"mode": "overnight", "panelists": planned}):
            status, body = self._post("/api/runs/start", {"rfc_markdown": self.RFC, **payload})
            self.assertEqual(status, 400, body)
        self.assertEqual((self.store.list_runs(), self.spawn_calls), ([], []))
        self.assertFalse((self.repo / ".baton" / "ui_rfcs").exists())

    def test_custom_cli_panel_uses_a_real_local_provider_probe(self) -> None:
        config_path = self.repo / ".baton" / "custom-config.json"
        config_path.write_text(json.dumps({
            "providers": {"local_cli": {"type": "cli", "command": [sys.executable]}},
            "roles": {"bulk_worker": {"provider": "local_cli", "model": "local-model"}},
            "panel": {"enabled": True, "synthesizer_provider": "local_cli", "synthesizer_model": "local-model",
                      "members": [{"id": "review", "perspective": "Review", "provider": "local_cli",
                                   "model": "local-model"}]},
        }), encoding="utf-8")
        server = web_server.create_server(self.repo, port=0, config_path=config_path,
                                          daemon_spawner=self.fake_spawner, credentials_path=self.credentials_path)
        self.base = self.start_server(server)
        status, body = self._post("/api/runs/start", {"mode": "panel", "rfc_markdown": self.RFC})
        self.assertEqual(status, 201, body)
        self.assertEqual(self.store.get_run(body["run_id"])["mode"], "panel")
        self.assertEqual(len(self.spawn_calls), 1)

    def test_known_cli_provider_cannot_bypass_registry_auth_with_another_binary(self) -> None:
        config = self.server.loader.current
        config.providers["claude_sub"].command = [sys.executable]
        snapshot = build_readiness_snapshot(self.repo, config, self.credentials_path)
        claude = next(provider for provider in snapshot.providers if provider.provider_id == "claude_sub")
        self.assertFalse(claude.provider_ready)
        self.assertFalse(claude.credential_ready)

    def test_online_draft_recommendation_and_failure_survive_restart(self) -> None:
        prompts: list[str] = []
        guide = {"question": "", "options": [], "checklist": [], "size": "LaRGe"}

        def runner(prompt: str) -> tuple[str, str, str]:
            prompts.append(prompt)
            return "codex_sub", "gpt-6.2-astra@xhigh", (
                "Ready.\n```guide\n" + json.dumps(guide) + "\n```\n````rfc\n" + self.LEAN_RFC + "````\n"
            )

        with patch.object(brainstorm, "_provider_dispatch", return_value=runner):
            status, body = self._post("/api/brainstorm/chat", {
                "messages": self.MESSAGE, "requested_l0_model": "codex_sub:gpt-6.2-astra@xhigh",
                "revision_context": {"prior_rfc": self.RFC, "requested_changes": "Add a check."},
                "failure_context": "The old check failed.",
            })
        self.assertEqual(status, 200, body)
        self.assertEqual(body["responding_model"], "gpt-6.2-astra@xhigh")
        self.assertEqual(body["guide"]["size"], "large")
        self.assertTrue(body["blueprint"]["ready_to_launch"])
        self.assertEqual(body["recommendation"]["mode"], "panel")
        self.assertIn("The old check failed.", prompts[0])
        original = body["rfc_markdown"]
        self.assertTrue(self.get_session()["brainstorm"]["has_online_draft"])
        saved = self.get_session()
        for refused in ({"has_online_draft": False}, {"latest_rfc_draft": ""}):
            self.assertEqual(self.put_session({"brainstorm": refused})[0], 400)
        self.assertEqual(self.get_session(), saved)
        self.server.shutdown()
        self.base = self.start_server(self._create_server())
        with patch.object(brainstorm, "_provider_dispatch", return_value=lambda _: (_ for _ in ()).throw(RuntimeError("offline"))):
            status, failed = self._post("/api/brainstorm/chat", {"messages": self.MESSAGE})
        self.assertEqual(status, 200, failed)
        self.assertTrue(failed["retryable"])
        self.assertEqual(failed["rfc_markdown"], original)
        self.assertEqual(self.get_session()["brainstorm"]["latest_rfc_draft"], original)
        status, offline = self._post("/api/brainstorm/chat", {"messages": self.MESSAGE, "offline": True})
        self.assertEqual(status, 200, offline)
        self.assertTrue(offline["retryable"])
        self.assertEqual(offline["rfc_markdown"], original)

    def test_restart_clears_only_the_visible_conversation_in_its_workspace(self) -> None:
        route = "/api/guided/session/reset/brainstorm"
        source = self._get("/api/guided/session")[1]["workspace"]
        request = {"expected_workspace": source, "active_run_id": None}
        draft = {"messages": self.MESSAGE, "latest_rfc_draft": self.RFC, "has_online_draft": True,
                 "guided_carried_draft_token": "rfc:1234567890abcdef",
                 "guided_pasted_rfc": "# Also pasted", "guided_input": "unsent", "selected_l0_model": "codex_sub:model"}
        kept = {"guided_input": "hidden", "guided_carried_draft_token": "rfc:abcdef1234567890"}
        status, body = self.put_session({"active_stage": "blueprint", "brainstorm": draft,
                                         "workflow": {"lineup": self.lineup()}, "kept_draft": kept})
        self.assertEqual(status, 200, body)
        before = body["session"]
        self.assertEqual(before["kept_draft"], kept)
        self.assertEqual(before["brainstorm"]["guided_carried_draft_token"], draft["guided_carried_draft_token"])
        self.assertEqual(self._post(route, request)[0], 400)
        request["brainstorm"] = before["brainstorm"]
        self.assertEqual(self.put_session({"brainstorm": {"has_online_draft": False}})[0], 400)
        self.assertEqual(self._post(route, {**request, "active_run_id": "other"})[0], 409)
        self.assertEqual(self._post(route, {**request, "expected_workspace": {**source, "generation": 99}})[0], 409)
        self.assertEqual(self.get_session(), before)
        self.assertEqual(self._post(route, request)[0], 200)
        after = self.get_session()
        for key in ("workflow", "active_stage", "kept_draft"):
            self.assertEqual(after[key], before[key])
        self.assertEqual(after["brainstorm"]["selected_l0_model"], draft["selected_l0_model"])
        self.assertNotIn("guided_carried_draft_token", after["brainstorm"])
        for key in ("messages", "latest_rfc_draft", "has_online_draft", "guided_pasted_rfc", "guided_input"):
            self.assertFalse(after["brainstorm"].get(key))
        self.assertEqual(self.put_session({"brainstorm": {"guided_input": "new"}})[0], 200)
        self.assertEqual(self._post(route, request)[0], 409)
        self.assertEqual(self.put_session({"active_stage": "build", "active_run_id": "running"})[0], 200)
        running = {**request, "active_run_id": "running", "brainstorm": self.get_session()["brainstorm"]}
        self.assertEqual(self._post(route, running)[0], 409)
        self.assertEqual(self.put_session({"active_stage": "blueprint"})[0], 200)
        with patch.object(self.server.store, "get_run", return_value={"status": "RUNNING"}) as read:
            self.assertEqual(self._post(route, running)[0], 409)
            read.assert_called_once_with("running", recover_stale=False)
        self.assertEqual(self.get_session()["brainstorm"]["guided_input"], "new")

    def test_recommendation_estimates_size_and_starts_from_the_setup_team(self) -> None:
        setup_team = self.lineup()
        setup_team.pop("size", None)
        handed = {**setup_team, "ready": True, "source": "cli", "notes_en": "", "notes_zh": ""}
        self.assertEqual(self.put_session({"workflow": {"guided_selected_lineup": json.dumps(handed)}})[0], 200)
        # Only README/.gitignore so far: an empty project is at least medium; the setup team is reused.
        first = self.chat(self.LEAN_RFC)["recommendation"]
        self.assertEqual(first["explanation_codes"][:2], ["size_estimated", "medium_relay"])
        self.assertEqual(first["size"], "medium")
        self.assertEqual(first["lineup"]["model_overrides"], setup_team["model_overrides"])
        self.assertIsNone(first["preset"])

        # One goal and one area in an existing project is small: a lean team, not the setup team.
        (self.repo / "app.py").write_text("print('hi')\n", encoding="utf-8")
        small = self.chat(self.LEAN_RFC)["recommendation"]
        self.assertEqual(small["explanation_codes"][:2], ["size_estimated", "small_eco"])
        self.assertNotEqual(small["lineup"]["model_overrides"], setup_team["model_overrides"])

        # A team the user edited by hand is kept whatever the size.
        handed["customized"] = True
        self.assertEqual(self.put_session({"workflow": {"guided_selected_lineup": json.dumps(handed)}})[0], 200)
        kept = self.chat(self.LEAN_RFC)["recommendation"]
        self.assertEqual(kept["explanation_codes"][:2], ["size_estimated", "custom_lineup_kept"])
        self.assertEqual(kept["lineup"]["model_overrides"], setup_team["model_overrides"])

    def test_invalid_added_fields_and_lineups_do_not_create_runs(self) -> None:
        for extra in (
            {"requested_l0_model": "unknown:bad"},
            {"revision_context": "bad"},
            {"failure_context": "failed without a revision"},
            {"previous_lineup": []},
        ):
            with self.subTest(extra=extra):
                status, body = self._post("/api/brainstorm/chat", {"messages": self.MESSAGE, **extra})
                self.assertEqual(status, 400, body)
        selection = self.lineup()
        role = next(iter(selection["roles"]))
        selection["model_overrides"][role] = "unknown:model"
        status, body = self._post("/api/runs/start", {"rfc_markdown": self.RFC, "lineup": selection})
        self.assertEqual(status, 400, body)
        self.assertEqual((self.store.list_runs(), self.spawn_calls), ([], []))

    def test_readiness_failure_preserves_a_completed_online_turn(self) -> None:
        reply = "codex_sub", "gpt-6.2-sol@high", f"Ready.\n````rfc\n{self.LEAN_RFC}````\n"
        with patch.object(brainstorm, "_provider_dispatch", return_value=lambda _: reply), \
             patch("vibebaton.cli_registry.scan_host_clis", side_effect=OSError("scan failed")):
            status, body = self._post("/api/brainstorm/chat", {"messages": self.MESSAGE})
        self.assertEqual(status, 500, body)
        self.assertEqual(body["code"], "READINESS_UNAVAILABLE")
        session = self.get_session()
        self.assertTrue(session["brainstorm"]["has_online_draft"])
        self.assertEqual(session["brainstorm"]["latest_rfc_draft"], self.LEAN_RFC)

    def _interleave_chat(self, edit: Callable[[], tuple[int, dict]], *, readiness: bool = False,
                         fail: bool = False, paste: bool = False, conflict: str | None = None,
                         then: Callable[[], tuple[int, dict]] | None = None) -> dict:
        """Write from a second client during the model call or the readiness scan, and ``then`` while the team is computed."""
        entered, release = threading.Event(), threading.Event()
        edits: list[tuple[int, dict]] = []
        original = web_server._CanvasRequestHandler._readiness

        def block() -> None:
            entered.set()
            if not release.wait(10):
                raise RuntimeError("test did not release the in-flight request")

        def runner(_: str) -> tuple[str, str, str]:
            if not readiness:
                block()
            if fail:
                raise RuntimeError("model failed")
            return "codex_sub", "new-model", f"Ready.\n````rfc\n{self.LEAN_RFC if readiness else self.RFC}````\n"

        def scan(handler, repo=None, config=None):
            block()
            return original(handler, repo, config)

        def compute(*args, **kwargs):
            if then and len(edits) == 1:
                edits.append(then())
            return recommend_workflow(*args, **kwargs)

        with (
            patch.object(web_server, "recommend_workflow", compute) if then else nullcontext(),
            patch.object(brainstorm, "_provider_dispatch", return_value=runner),
            patch.object(web_server._CanvasRequestHandler, "_readiness", scan) if readiness else nullcontext(),
            ThreadPoolExecutor(max_workers=2) as pool,
        ):
            turn = pool.submit(self._post, *(("/api/guided/recommend", {"rfc_markdown": self.LEAN_RFC}) if paste else
                                             ("/api/brainstorm/chat", {"messages": self.MESSAGE})))
            try:
                self.assertTrue(entered.wait(5), "readiness scan did not start" if readiness else "model dispatch did not start")
                edits.append(pool.submit(edit).result(timeout=5))
            finally:
                release.set()
            status, body = turn.result(timeout=5)
        self.assertEqual([result for result, _ in edits], [200, 200] if then else [200], edits)
        newer = edits[-1][1]["session"]
        if conflict is None:
            self.assertEqual(status, 200, body)
        else:
            self.assertEqual((status, body.get("code")), (409, conflict))
            self.assertEqual(self.get_session(), newer)
        return newer

    def test_session_remains_accessible_during_live_turn(self) -> None:
        initial = "# Existing online draft\n"
        self.assertEqual(self.put_session({"brainstorm": {
            "latest_rfc_draft": initial, "has_online_draft": True, "selected_l0_model": "codex_sub:old-model",
        }})[0], 200)

        def edit():
            self.assertEqual(self.get_session()["brainstorm"]["latest_rfc_draft"], initial)
            return self.put_session({
                "active_stage": "build", "active_run_id": "new-run",
                "workflow": {"mode": "overnight", "preset": "starter_2tier"},
                "brainstorm": {"selected_l0_model": "codex_sub:new-selection"},
            })

        self._interleave_chat(edit)
        saved = self.get_session()
        self.assertEqual(saved["workflow"]["preset"], "starter_2tier")
        self.assertEqual((saved["active_stage"], saved["active_run_id"]), ("build", "new-run"))
        self.assertEqual(saved["brainstorm"]["selected_l0_model"], "codex_sub:new-selection")
        self.assertEqual(saved["brainstorm"]["latest_rfc_draft"], self.RFC)
        self.assertTrue(saved["brainstorm"]["has_online_draft"])

    def test_session_remains_accessible_during_readiness_scan(self) -> None:
        def edit():
            self.assertEqual(self.get_session()["brainstorm"]["latest_rfc_draft"], self.LEAN_RFC)
            return self.put_session({"workflow": {"preset": "starter_2tier"}})

        self._interleave_chat(edit, readiness=True)
        self.assertEqual(self.get_session()["workflow"]["preset"], "starter_2tier")

    def test_new_online_draft_wins_over_an_in_flight_turn(self) -> None:
        def edit():
            return self.put_session({"brainstorm": {
                "latest_rfc_draft": "# Newer online draft\n", "has_online_draft": True,
                "messages": [{"role": "assistant", "content": "Newer conversation"}],
            }})

        for successful in (False, True):
            with self.subTest(successful=successful):
                self._post("/api/guided/session/reset", {})
                self._interleave_chat(edit, fail=not successful, conflict="BRAINSTORM_SESSION_CHANGED")

    def test_changes_during_readiness_scan_invalidate_the_old_response(self) -> None:
        def edit():
            self.assertEqual(self.get_session()["brainstorm"]["latest_rfc_draft"], self.LEAN_RFC)
            if reset:
                return self._post("/api/guided/session/reset", {})
            return self.put_session({"brainstorm": {"latest_rfc_draft": "# Edited while scanning\n"}})

        for reset in (False, True):
            with self.subTest(reset=reset):
                self._post("/api/guided/session/reset", {})
                self._interleave_chat(edit, readiness=True, conflict="BRAINSTORM_SESSION_CHANGED")

    def _choose_in_settings(self, model: str) -> tuple[str, str, str]:
        role, own = "micro_orchestrator", self.lineup()["model_overrides"]["micro_orchestrator"]
        self.set_role(role, f"claude_sub:{model}")
        return role, f"claude_sub:{model}", own

    def test_recording_what_the_settings_replaced_is_not_an_edit(self) -> None:
        role, first, own = self._choose_in_settings("claude-opus-5-5@high")
        revision = self.put_session({"active_stage": "blueprint"})[1]["session"]["revision"]
        paste = ("/api/guided/recommend", {"rfc_markdown": self.LEAN_RFC})
        self.assertEqual(self._post(*paste)[0], 200)
        saved = self.get_session()
        self.assertEqual((saved["revision"], saved["workflow"]["guided_settings_roles"]), (revision, {role: {first: own}}))
        with patch.object(guided_session, "save_session", side_effect=AssertionError("Nothing new to record")):
            self.assertEqual(self._post(*paste)[0], 200)
        second = self._choose_in_settings("claude-opus-5-5@low")[1]
        self.assertEqual(self.chat(self.LEAN_RFC)["session_revision"], revision + 1)
        saved = self.get_session()
        self.assertEqual(saved["revision"], revision + 1)
        self.assertEqual(saved["workflow"]["guided_settings_roles"][role].keys(), {first, second})
        for expected, status in ((revision, 409), (revision + 1, 200)):
            self.assertEqual(self.put_session({"active_stage": "setup"}, expected_revision=expected)[0], status)

    def test_a_late_recommendation_leaves_a_reset_or_reopened_workspace_alone(self) -> None:
        other = self.repo / "other"
        other.mkdir()

        def reopen() -> tuple[int, dict]:
            for path in (other, self.repo):
                self.assertEqual(self._post("/api/workspace/select", {"path": str(path)})[0], 200)
            return 200, {"session": self.get_session()}

        self._choose_in_settings("claude-opus-5-5@high")
        for edit, code in ((lambda: self._post("/api/guided/session/reset", {}), "BRAINSTORM_SESSION_CHANGED"),
                           (reopen, "WORKSPACE_CHANGED")):
            for paste in (True, False):
                with self.subTest(code=code, paste=paste):
                    self._interleave_chat(edit, conflict=code, readiness=True, paste=paste)

    def test_a_late_recommendation_adds_its_source_but_never_replaces_a_newer_one(self) -> None:
        team = self.lineup()
        role, spec, own = self._choose_in_settings("claude-opus-5-5@high")
        others = {role: {"claude_sub:other": "codex_sub:kept"}, "bulk_worker": {"claude_sub:other": "codex_sub:kept"}}
        newest = {role: {spec: "codex_sub:gpt-6.2-sol@medium"}}
        for paste, resize in product((True, False), repeat=2):
            if resize:
                self.assertEqual(self.put_session({"workflow": {"lineup": team}})[0], 200)
            # The first late request has nothing to replace; the next one read what it recorded.
            for added, kept in ((others, own), (newest, newest[role][spec])):
                with self.subTest(paste=paste, kept=kept, resize=resize):
                    update = {"guided_settings_roles": added}
                    if resize:  # Saving the displayed project size does not replace the team.
                        update["lineup"] = {"size": "large" if added is others else "small"}
                    newer = self._interleave_chat(lambda: self.put_session({"workflow": update}), readiness=True, paste=paste)
                    newer["workflow"]["guided_settings_roles"] = {**others, role: {**others[role], spec: kept}}
                    self.assertEqual(self.get_session(), newer)
            self._post("/api/guided/session/reset", {})

    def _hand_over(self, model: str, **update: object) -> tuple[int, dict]:
        """Setup hands over a team with this model in the role that ``_choose_in_settings`` sets."""
        team = self.lineup()
        team["roles"]["micro_orchestrator"], team["model_overrides"]["micro_orchestrator"] = "codex_sub", model
        return self.put_session({**update, "workflow": {"guided_selected_lineup": json.dumps({**team, "notes_en": str(update)})}})

    def test_a_source_is_recorded_only_if_its_team_stood_all_along(self) -> None:
        role, spec, _ = self._choose_in_settings("claude-opus-5-5@high")
        high, medium = "codex_sub:gpt-6.2-sol@high", "codex_sub:gpt-6.2-sol@medium"
        for paste in (True, False):
            # Changed before the team is read, after it, and only while it was read.
            for scanning, computing in ((medium, medium), (high, medium), (medium, high)):
                with self.subTest(paste=paste, scanning=scanning, computing=computing):
                    self._post("/api/guided/session/reset", {})
                    self._hand_over(high)
                    saved = self._interleave_chat(
                        lambda: self._hand_over(scanning), readiness=True, paste=paste,
                        then=lambda: self._hand_over(computing), conflict="BRAINSTORM_SESSION_CHANGED")
                    self.assertNotIn("guided_settings_roles", saved["workflow"])
                    self.assertEqual(saved["brainstorm"]["latest_rfc_draft"], "" if paste else self.LEAN_RFC)
                    # Other edits, and new notes on the same team, are no reason to refuse the retry.
                    newer = self._interleave_chat(
                        lambda: self._hand_over(computing, brainstorm={"guided_input": "unsent"}), readiness=True, paste=paste)
                    newer["workflow"]["guided_settings_roles"] = {role: {spec: computing}}
                    self.assertEqual(self.get_session(), newer)

    def test_an_older_request_that_finishes_first_does_not_block_the_right_source(self) -> None:
        role, spec, _ = self._choose_in_settings("claude-opus-5-5@high")
        for paste in (True, False):
            computing, release = threading.Event(), threading.Event()

            def compute(*args, **kwargs):
                computing.set()
                self.assertTrue(release.wait(10))
                return recommend_workflow(*args, **kwargs)

            def finish_older() -> tuple[int, dict]:
                release.set()
                self.assertEqual(older.result(timeout=5)[0], 409)
                return 200, {"session": self.get_session()}

            with self.subTest(paste=paste), patch.object(web_server, "recommend_workflow", compute), \
                    ThreadPoolExecutor(max_workers=1) as pool:
                self._post("/api/guided/session/reset", {})
                self._hand_over("codex_sub:gpt-6.2-sol@high")
                older = pool.submit(self._post, "/api/guided/recommend", {"rfc_markdown": self.LEAN_RFC})
                self.assertTrue(computing.wait(5))
                self._hand_over("codex_sub:gpt-6.2-sol@medium")
                self._interleave_chat(finish_older, readiness=True, paste=paste)
                self.assertEqual(self.get_session()["workflow"]["guided_settings_roles"],
                                 {role: {spec: "codex_sub:gpt-6.2-sol@medium"}})

    def test_reset_cancels_in_flight_turn_even_for_an_empty_session(self) -> None:
        def restart():
            loaded = self._get("/api/guided/session")[1]
            return self._post("/api/guided/session/reset/brainstorm", {
                "expected_workspace": loaded["workspace"], "active_run_id": None,
                "brainstorm": loaded["session"]["brainstorm"],
            })

        for edit in (lambda: self._post("/api/guided/session/reset", {}), restart):
            with self.subTest(scope=edit.__name__):
                self._interleave_chat(edit, conflict="BRAINSTORM_SESSION_CHANGED")

    def test_explicit_legacy_l0_override_takes_precedence_over_saved_selection(self) -> None:
        seen: list[dict | None] = []

        def dispatch(_cfg: object, overrides: dict | None) -> object:
            seen.append(overrides)
            return lambda _: ("codex_sub", "gpt-6.2-sol@high", f"Ready.\n````rfc\n{self.RFC}````\n")

        with patch.object(brainstorm, "_provider_dispatch", side_effect=dispatch):
            status, body = self._post("/api/brainstorm/chat", {
                "messages": self.MESSAGE, "requested_l0_model": "codex_sub:gpt-6.2-astra@xhigh",
            })
            self.assertEqual(status, 200, body)
            status, body = self._post("/api/brainstorm/chat", {
                "messages": self.MESSAGE,
                "model_overrides": {"brainstorm_and_final_gate": "codex_sub:gpt-6.2-sol@high"},
            })
        self.assertEqual(status, 200, body)
        self.assertEqual(seen[-1]["brainstorm_and_final_gate"], "codex_sub:gpt-6.2-sol@high")
        self.assertEqual(self.get_session()["brainstorm"]["selected_l0_model"], "codex_sub:gpt-6.2-sol@high")

    def _race(self, method: str, route: str, requests: list[tuple[str, dict]]) -> list[tuple[int, dict]]:
        def send(item: tuple[str, dict]) -> tuple[int, dict]:
            base, payload = item
            request = Request(base + route, data=json.dumps(payload).encode(), method=method,
                              headers={"Content-Type": "application/json"})
            status, _, body = self._request(request)
            return status, body

        with ThreadPoolExecutor(max_workers=len(requests)) as pool:
            return list(pool.map(send, requests))

    def test_concurrent_partial_updates_merge_across_servers(self) -> None:
        other = self.start_server(self._create_server())
        results = self._race("PUT", "/api/guided/session", [
            (self.base, {"session": {"brainstorm": {"latest_rfc_draft": self.RFC}}}),
            (other, {"session": {"workflow": {"preset": "starter_2tier"}}}),
        ])
        self.assertTrue(all(status == 200 for status, _ in results), results)
        session = self.get_session()
        self.assertEqual(session["brainstorm"]["latest_rfc_draft"], self.RFC)
        self.assertEqual(session["workflow"]["preset"], "starter_2tier")

    def test_lineup_map_updates_preserve_other_roles_and_allow_removal(self) -> None:
        status, body = self.put_session({"workflow": {"lineup": {
            "roles": {"first": "codex_sub", "second": "claude_sub"},
            "model_overrides": {"first": "codex_sub:model"},
        }}})
        self.assertEqual(status, 200, body)
        status, body = self.put_session({"workflow": {"lineup": {"roles": {"second": "dsh_opencode"}}}})
        self.assertEqual(status, 200, body)
        self.assertEqual(body["session"]["workflow"]["lineup"]["roles"],
                         {"first": "codex_sub", "second": "dsh_opencode"})
        status, body = self.put_session({"workflow": {"lineup": {
            "roles": {"first": None}, "model_overrides": {},
        }}})
        self.assertEqual(status, 200, body)
        self.assertEqual(body["session"]["workflow"]["lineup"], {
            "roles": {"second": "dsh_opencode"}, "model_overrides": {},
        })

    def test_ready_l0_models_and_auto_selection(self) -> None:
        status, body = self._get("/api/guided/l0-models")
        self.assertEqual(status, 200, body)
        self.assertTrue(body["models"])
        self.assertIn(body["auto_selected"], [model["spec"] for model in body["models"]])
        claude = next(item for item in self.scan["drivers"] if item["id"] == "claude")
        claude["status"] = "installed_unauthenticated"
        status, body = self._get("/api/guided/l0-models")
        self.assertEqual(status, 200, body)
        self.assertTrue(all(model["provider"] != "claude_sub" for model in body["models"]))

    def test_small_team_keeps_the_l0_model_the_user_picked(self) -> None:
        body = self.chat(self.LEAN_RFC, "small", requested_l0_model="codex_sub:gpt-6.2-astra@high")
        lineup = body["recommendation"]["lineup"]
        self.assertEqual(body["recommendation"]["reason_code"], "small_eco")
        self.assertEqual(lineup["model_overrides"]["brainstorm_and_final_gate"], "codex_sub:gpt-6.2-astra@high")
        # Without a pick, L0 shares the planning model with L1.
        self.put_session({"brainstorm": {"selected_l0_model": None}})
        overrides = self.chat(self.LEAN_RFC, "small")["recommendation"]["lineup"]["model_overrides"]
        self.assertEqual(overrides["brainstorm_and_final_gate"], overrides["tactical_planner"])

    def _disconnect(self, request: str, status: int = 200, traces: int = 0, *, body: bool = False) -> None:
        sock = Mock()
        sock.makefile.return_value = io.BytesIO(f"{request} HTTP/1.0\r\nHost: localhost\r\n\r\n".encode())
        header_error = ConnectionResetError if status == 200 else ConnectionAbortedError
        sock.sendall.side_effect = [None, BrokenPipeError] if body else [header_error]
        with patch.object(web_server.traceback, "print_exc") as report:
            handler = web_server._CanvasRequestHandler(sock, ("127.0.0.1", 1), self.server)
        self.assertTrue(handler.close_connection)
        self.assertEqual(report.call_count, traces)
        self.assertEqual(sock.sendall.call_count, 2 if body else 1)
        self.assertEqual(int(sock.sendall.call_args_list[0].args[0].split()[1]), status)

    def test_closed_project_checks(self) -> None:
        for route in ("guided/session", "workspace/info", "workspace/worktree-presets", "cli-registry"):
            self._disconnect("GET /api/" + route)
        with patch.object(web_server, "_run_cli_registry_scan", return_value=(200, {})):
            self._disconnect("POST /api/cli-registry/scan")
        for exc, status in ((web_server._BadRequest, 400), (web_server._SessionIOError, 500), (RuntimeError, 500)):
            with patch.object(web_server, "_load_guided_session", side_effect=exc("failed")):
                self._disconnect("GET /api/guided/session", status, int(exc is RuntimeError))
        self._disconnect("GET /api/health", traces=1)

    def test_saved_teams_with_impossible_efforts_are_corrected_once(self) -> None:
        path = self.credentials_path.parent / "lineup_profiles.json"
        path.write_text(json.dumps({"profiles": [], "last_used": {
            "roles": {"bulk_worker": "dsh_opencode", "brainstorm_and_final_gate": "codex_sub"},
            "model_overrides": {"bulk_worker": "dsh_opencode:deepseek-v4.1-flash@medium",
                                "brainstorm_and_final_gate": "codex_sub:gpt-6.2-astra@high"},
        }}), encoding="utf-8")
        self._disconnect("GET /api/lineup-profiles", body=True)
        body = self._ok(self.get("/api/lineup-profiles"))
        self.assertEqual(body["last_used"]["model_overrides"]["bulk_worker"], "dsh_opencode:deepseek-v4.1-flash@low")
        self.assertEqual(body["last_used"]["model_overrides"]["brainstorm_and_final_gate"], "codex_sub:gpt-6.2-astra@high")
        self.assertEqual(body["corrections"], [{
            "where": "last_used", "role": "bulk_worker", "before": "dsh_opencode:deepseek-v4.1-flash@medium",
            "after": "dsh_opencode:deepseek-v4.1-flash@low", "reason": "effort_adjusted",
        }])
        self._disconnect("GET /api/lineup-profiles")
        self.assertEqual(self._get("/api/lineup-profiles")[1]["corrections"], [])  # saved: shown once
        # A new save cannot reintroduce the impossible effort.
        saved = self._ok(self.send_json("/api/lineup-profiles/last-used", {
            "roles": {"bulk_worker": "dsh_opencode"}, "model_overrides": {"bulk_worker": "dsh_opencode:deepseek-v4.1-flash@medium"},
        }))
        self.assertEqual(saved["last_used"]["model_overrides"]["bulk_worker"], "dsh_opencode:deepseek-v4.1-flash@low")

    def test_launch_refuses_an_effort_the_tool_does_not_offer_and_suggests_one(self) -> None:
        lineup = self.lineup()
        lineup["roles"]["bulk_worker"] = "dsh_opencode"
        lineup["model_overrides"]["bulk_worker"] = "dsh_opencode:deepseek-v4.1-flash@medium"
        status, body = self._post("/api/runs/start", {
            "rfc_markdown": self.RFC, "mode": "overnight", "lineup": lineup, "launch_request_id": "bad-effort",
        })
        self.assertEqual(status, 409, body)
        self.assertEqual(body["code"], "LAUNCH_PREFLIGHT")
        self.assertIn("effort_not_allowed", body["codes"])
        # The suggestion follows the same rule: nearest legal level, tie -> lower.
        self.assertEqual(body["effort_changes"][0]["after"], "dsh_opencode:deepseek-v4.1-flash@low")
        self.assertEqual(body["suggested_lineup"]["model_overrides"]["bulk_worker"], "dsh_opencode:deepseek-v4.1-flash@low")
        self.assertEqual(self.store.list_runs(limit=5), [])

    def test_guided_launch_hands_the_project_size_to_the_planner(self) -> None:
        run_id = self.launch("sized", lineup={**self.lineup(), "size": "small"})
        engine = OrchestrationEngine(self.repo, HotReloadConfig(self.server.loader.path), self.store)
        self.assertEqual(engine._guided_project_size(run_id), "small")

    def selections(self, run_id: str) -> list[dict]:
        return [json.loads(event["payload_json"]) for event in self.store.get_events(run_id, limit=-1)
                if event["kind"] == "guided_launch_selection"]

    def test_launch_records_the_per_run_lean_flow_choice(self) -> None:
        lineup = {**self.lineup(), "size": "small"}
        for extra in ({"lineup": lineup, "lean_flow": "off"}, {"lineup": lineup, "lean_flow": None},
                      {"lineup": lineup, "lean_flow": 0}, {"lean_flow": True}):
            with self.subTest(extra=extra):
                status, body = self._post("/api/runs/start", {"rfc_markdown": self.LEAN_RFC, **extra})
                self.assertEqual(status, 400, body)
        self.assertEqual((self.store.list_runs(), self.spawn_calls), ([], []))

        run_id = self.launch("lean-off", rfc_markdown=self.LEAN_RFC, lineup=lineup, preset="starter_2tier",
                             lean_flow=False, approval_policy="final_gate_only")
        (selection,) = self.selections(run_id)
        self.assertIs(selection["lean_flow"], False)
        self.assertEqual(selection["preset"], "starter_2tier")
        self.assertEqual(selection["approval_policy"], {"gates": ["final_merge"], "preset": "final_gate_only"})
        self.assertEqual(selection["lineup"]["size"], "small")
        self.assertNotIn("lean_flow", selection["lineup"])
        engine = OrchestrationEngine(self.repo, HotReloadConfig(self.server.loader.path), self.store)
        self.assertIs(engine._guided_launch_selection(run_id)["lean_flow"], False)
        # A replay of the same request returns the same run and records nothing new, whatever it says.
        status, replay = self._post("/api/runs/start", {
            "launch_request_id": "lean-off", "lean_flow": True, "approval_policy": "step_by_step",
        })
        self.assertEqual((status, replay["run_id"], replay["reused"]), (200, run_id, True))
        self.assertEqual(self.selections(run_id), [selection])
        self.assertEqual(len(self.spawn_calls), 1)

        self.store.update_run_status(run_id, RunStatus.FAILED)
        status, body = self._post("/api/runs/start", {
            "rfc_markdown": self.LEAN_RFC, "lineup": lineup, "preset": "starter_2tier",
        })
        self.assertEqual(status, 201, body)
        (default_selection,) = self.selections(body["run_id"])
        # Without a confirmation the server saves the fixed-effort repair baseline it rebuilt itself.
        baseline = default_selection.get("repair_snapshot")
        self.assertEqual(default_selection, {
            "subscription_only": False,
            "lineup": selection["lineup"], "preset": "starter_2tier",
            "approval_policy": {"gates": ["milestone_amendment", "final_merge"], "preset": "smart_guard"},
            "allow_repair_effort_step_up": False, "repair_snapshot": baseline,
        })
        self.assertIsInstance(baseline, dict)
        self.assertIs(baseline["allow_repair_effort_step_up"], False)
        self.assertEqual(baseline["workspace"], selection["repair_snapshot"]["workspace"])

    def test_revision_child_inherits_the_lean_flow_choice(self) -> None:
        lineup = {**self.lineup(), "size": "small"}
        for key, extra in (("lean-off", {"lean_flow": False}), ("lean-default", {})):
            with self.subTest(**extra):
                parent = self.settle(self.launch(key, rfc_markdown=self.LEAN_RFC, lineup=lineup, **extra))
                child = self.revise(parent, "Fix it", "finalize", action="revise")
                # The child keeps the parent's choices but not its repair confirmation (RFC section 3).
                (parent_selection,) = self.selections(parent)
                self.assertIs(parent_selection["allow_repair_effort_step_up"], False)
                self.assertIn("repair_snapshot", parent_selection)
                inherited = {k: v for k, v in parent_selection.items()
                             if k not in ("allow_repair_effort_step_up", "repair_snapshot")}
                self.assertEqual(self.selections(child), [inherited])
                self.store.update_run_status(child, RunStatus.FAILED)  # free the repository for the next case

    def test_recommendation_reports_the_flow_the_launch_will_use(self) -> None:
        lean = self.chat(self.LEAN_RFC, "small")["recommendation"]
        self.assertEqual((lean["flow"], lean["flow_reason"]), ("lean", "small_rfc_has_verification"))
        self.assertEqual((lean["reason_code"], lean["size"]), ("small_eco", "small"))  # existing fields stay
        with patch.object(web_server._CanvasRequestHandler, "_readiness",
                          side_effect=AssertionError("Unexpected readiness scan")) as scan:
            prose = self.chat(self.RFC, "small")
        self.assertFalse(prose["blueprint"]["ready_to_launch"])
        self.assertNotIn("recommendation", prose)
        scan.assert_not_called()
        for size in ("medium", "large"):
            with self.subTest(size=size):
                other = self.chat(self.LEAN_RFC, size)["recommendation"]
                self.assertEqual((other["flow"], other["flow_reason"]), ("full", "size_not_small"))

    def test_pasted_rfc_gets_the_same_recommendation_as_the_chat(self) -> None:
        (self.repo / "app.py").write_text("print('hi')\n", encoding="utf-8")  # an existing project
        lean = self.recommend(self.LEAN_RFC)
        self.assertEqual(lean["explanation_codes"][:2], ["size_estimated", "small_eco"])
        self.assertEqual((lean["flow"], lean["flow_reason"]), ("lean", "small_rfc_has_verification"))
        self.assertEqual(lean, self.chat(self.LEAN_RFC)["recommendation"])
        prose = self.recommend(self.RFC)  # the check is only named in prose
        self.assertEqual((prose["flow"], prose["flow_reason"]), ("full", "no_verification_command"))
        large = self.LEAN_RFC.replace("- Provide a health endpoint.\n", "".join(f"- Goal {n}.\n" for n in range(6)))
        bigger = self.recommend(large)
        self.assertEqual((bigger["size"], bigger["flow"], bigger["flow_reason"]), ("large", "full", "size_not_small"))
        self.assertEqual(bigger, self.chat(large)["recommendation"])
        # The L0 pick and a hand-edited team go through the same path as the chat.
        self.put_session({"brainstorm": {"selected_l0_model": "codex_sub:gpt-6.2-astra@high"}})
        picked = self.recommend(self.LEAN_RFC)["lineup"]["model_overrides"]["brainstorm_and_final_gate"]
        self.assertEqual(picked, "codex_sub:gpt-6.2-astra@high")
        custom = {**self.lineup(), "customized": True}
        self.put_session({"workflow": {"lineup": custom}})
        kept = self.recommend(self.LEAN_RFC)
        self.assertEqual(kept["reason_code"], "custom_lineup_kept")
        self.assertEqual(kept["lineup"]["model_overrides"], custom["model_overrides"])

    def test_pasted_rfc_recommendation_needs_text_and_changes_nothing(self) -> None:
        before = self.get_session()
        for payload in ({}, {"rfc_markdown": "   "}, {"rfc_markdown": 42}, {"rfc_markdown": None},
                        {"rfc_markdown": self.RFC, "size": "unknown"}):
            with self.subTest(payload=payload):
                status, body = self._post("/api/guided/recommend", payload)
                self.assertEqual(status, 400, body)
        self.recommend(self.RFC)
        self.assertEqual(self.get_session(), before)
        self.assertEqual((self.store.list_runs(), self.spawn_calls), ([], []))
        with patch("vibebaton.cli_registry.scan_host_clis", side_effect=OSError("scan failed")):
            status, body = self._post("/api/guided/recommend", {"rfc_markdown": self.RFC})
        self.assertEqual((status, body["code"]), (500, "READINESS_UNAVAILABLE"))

    def test_refresh_starts_from_the_setup_team_and_uses_the_chat_size(self) -> None:
        (self.repo / "app.py").write_text("print('hi')\n", encoding="utf-8")
        setup = self.lineup()
        setup.pop("size", None)
        saved = {**setup, "model_overrides": dict(setup["model_overrides"])}
        role = "tactical_planner"
        saved["model_overrides"][role] = f"{saved['roles'][role]}:local-planner"
        saved["budget"] = "balanced"
        status, _ = self.put_session({"workflow": {
            "lineup": saved, "guided_selected_lineup": json.dumps(setup),
        }})
        self.assertEqual(status, 200)

        recommendation = self.recommend(self.LEAN_RFC, size="medium")
        self.assertEqual((recommendation["size"], recommendation["flow"]), ("medium", "full"))
        self.assertEqual(recommendation["explanation_codes"][0], "size_from_model")
        self.assertEqual(recommendation["lineup"], {**setup, "size": "medium"})

        def refreshed(size: str) -> dict:
            return self.recommend(self.LEAN_RFC, size=size, keep_team=True)["lineup"]

        # A page that shows the team already keeps it, whatever the size is by now and whatever other tools do.
        saved = recommendation["lineup"]
        self.put_session({"workflow": {"lineup": saved}})
        for tools in (("agy", "claude", "codex", "dsh"), ("agy", "claude", "codex", "dsh", "opencode")):
            self.scan = example_scan(tools)
            for size in ("small", "medium", "large"):
                self.assertEqual(refreshed(size), {**saved, "size": size})
        self.put_session({"active_stage": "build"})  # a phone revised an older run, and this is its team now
        self.assertEqual(refreshed("medium")["model_overrides"], setup["model_overrides"])
        self.put_session({"active_stage": "blueprint"})
        self.scan = example_scan(("agy", "claude", "dsh"))
        for size in ("medium", "small"):
            stand_in = refreshed(size)
            self.assertNotIn("codex_sub", stand_in["roles"].values())
            self.put_session({"workflow": {"lineup": stand_in}})  # the page saves the team it shows
        self.scan = example_scan(tools)
        self.assertEqual(refreshed("medium")["model_overrides"], setup["model_overrides"])  # its tool is back
        self.put_session({"workflow": {"lineup": {**saved, "remembered": None}}})
        self.send_json("/api/config/budget", {"budget_profile": "eco"}, method="PUT")
        self.assertEqual(refreshed("medium")["budget"], "eco")

    def test_a_role_chosen_in_settings_counts_here_and_until_it_is_put_back(self) -> None:
        """设置里的选择只在推荐时盖上去：改回来就恢复，也不会跟着「上次的阵容」去别的项目。"""
        role, model = "micro_orchestrator", "claude-opus-5-5@high"
        setup = self.lineup()
        default = self.server.loader.current.roles[role]
        for remembered in (False, True):
            with self.subTest(remembered=remembered):
                before = {**deepcopy(setup), "customized": remembered}
                if remembered:
                    before["model_overrides"]["bulk_worker"] = "claude_sub:claude-opus-5-5@low"
                    before["roles"]["bulk_worker"] = "claude_sub"
                self.put_session({"workflow": {"guided_selected_lineup": json.dumps(before), "lineup": {"customized": False}}})
                shown = []
                for chosen in (f"claude_sub:{model}", f"{default.provider}:{default.model}"):
                    self.set_role(role, chosen)
                    shown.append(self.recommend(self.RFC, size="medium", keep_team=True)["lineup"])
                    self.put_session({"workflow": {"lineup": shown[-1]}})  # the page saves the team it shows
                    again = self.recommend(self.RFC, size="small", keep_team=True)
                    self.assertEqual(again["lineup"]["model_overrides"], shown[-1]["model_overrides"])
                self.assertEqual(shown[0]["model_overrides"], before["model_overrides"] | {role: f"claude_sub:{model}"})
                self.assertEqual(shown[1]["model_overrides"], before["model_overrides"])
                launched = {key: shown[0][key] for key in ("roles", "model_overrides")}
                body = self._ok(self.send_json("/api/lineup-profiles/last-used", launched))
                self.assertEqual(body["last_used"]["model_overrides"], before["model_overrides"])
                self.assertEqual(body["last_used"]["roles"], before["roles"])

    def test_a_reviewer_that_made_way_for_the_settings_is_not_remembered(self) -> None:
        """设置里的写代码模型把推荐的评审换掉了，这个评审也只属于本项目。"""
        plain = self.recommend(self.RFC, size="medium")["lineup"]
        self.set_role("critical_executor", plain["model_overrides"]["milestone_reviewer"])
        shown = self.recommend(self.RFC, size="medium")["lineup"]
        self.assertNotEqual(shown["model_overrides"]["milestone_reviewer"], plain["model_overrides"]["milestone_reviewer"])
        shown["model_overrides"]["bulk_worker"] = "codex_sub:gpt-6.2-sol@low"  # changed by hand on the launch card
        shown["roles"]["bulk_worker"] = "codex_sub"
        launched = {key: shown[key] for key in ("roles", "model_overrides")}
        _, body = self._post("/api/lineup-profiles/last-used", launched)
        self.assertEqual(body["last_used"]["model_overrides"],
                         plain["model_overrides"] | {"bulk_worker": "codex_sub:gpt-6.2-sol@low"})
        # The same model with Fast in the settings: launched without it, it is still theirs.
        self.put_session({"workflow": {"guided_settings_roles": {
            "bulk_worker": {"codex_sub:gpt-6.2-sol@low+fast": plain["model_overrides"]["bulk_worker"]}}}})
        _, body = self._post("/api/lineup-profiles/last-used", launched)
        self.assertEqual(body["last_used"]["model_overrides"], plain["model_overrides"])

    def test_a_role_goes_back_to_its_default_as_it_was_shipped(self) -> None:
        """界面只能选具体型号和档位，写不出模板里的原文；按原文存回去，才重新跟着推荐走。旧项目没有新渠道，就用旧模板的原文。"""
        text = self.config_path.read_text(encoding="utf-8")
        older = re.sub(r"(?ms)^\[providers\.(opencode_cli|agy_sub|gemini_sub)\]$.*?(?=^\[)", "", text)  # as v1.2.0 had it
        for new, old in (('"opencode_cli"', '"dsh_opencode"'), ('"agy_sub"', '"host_native"'),
                         ('"gemini-4-carbon@medium"', '"gemini-4-neon-high"'), ('"gpt-6.2-sol@high"', '"gpt-6.2-astra@xhigh"')):
            older = older.replace(f"= {new}", f"= {old}")
        for config, kept in ((text, ()), (older, ("brainstorm_and_final_gate", "bulk_worker"))):
            self.config_path.write_text(config, encoding="utf-8")
            self.server.loader.reload(force=True)
            body = self._get("/api/config/roles")[1]
            self.assertEqual(body["role_defaults"], {  # nothing was changed yet, so there is nothing to put back
                name: f"{role['provider']}:{role['model']}" for name, role in body["roles"].items()})
            for role, specs in SHIPPED_ROLE_SPECS.items():
                with self.subTest(role, older=bool(kept)):
                    self.set_role(role, "claude_sub:claude-opus-5-5@low")
                    default = self._get("/api/config/roles")[1]["role_defaults"][role]
                    self.assertEqual(default, specs[role in kept])
                    saved = self.set_role(role, default)
                    self.assertEqual(f"{saved['provider']}:{saved['model']}", default)

    def test_the_architect_chosen_in_settings_is_the_automatic_pick(self) -> None:
        role, spec = "brainstorm_and_final_gate", "claude_sub:claude-opus-5-5@high"
        self.put_session({"brainstorm": {"selected_l0_model": self._get("/api/guided/l0-models")[1]["auto_selected"]}})
        self.set_role(role, spec)
        self.assertEqual(self._get("/api/guided/l0-models")[1]["auto_selected"], spec)
        recommendation = self.recommend(self.RFC, size="small")
        self.assertEqual(recommendation["lineup"]["model_overrides"][role], spec)
        self.assertIn("project_roles_kept", recommendation["explanation_codes"])
        # A revision runs its parent's team, so nothing there may say that the settings count.
        self.put_session({"active_run_id": "run-1", "brainstorm": {"replan_contexts": {"run-1": "{}"}}})
        self.assertNotIn("project_roles_kept", self.recommend(self.RFC, size="small")["explanation_codes"])

    def test_fast_lane_choices_are_kept_in_the_session(self) -> None:
        status, body = self.put_session({
            "brainstorm": {"guided_entry": "paste", "guided_pasted_rfc": self.RFC},
            "workflow": {"guided_lean_flow": False},
        })
        self.assertEqual(status, 200, body)
        self.server.shutdown()
        self.base = self.start_server(self._create_server())
        session = self.get_session()
        self.assertEqual((session["brainstorm"]["guided_entry"], session["brainstorm"]["guided_pasted_rfc"]),
                         ("paste", self.RFC))
        self.assertIs(session["workflow"]["guided_lean_flow"], False)

    def test_duplicate_key_recovers_one_run_and_one_session_across_servers(self) -> None:
        other = self.start_server(self._create_server())
        payload = {"rfc_markdown": self.RFC, "launch_request_id": "same-key", "lineup": self.lineup()}
        replies = self._race("POST", "/api/runs/start", [(other, payload), (self.base, payload)] * 2)
        self.assertTrue(all(status in (200, 201) for status, _ in replies), replies)
        run_ids = {body["run_id"] for _, body in replies}
        self.assertEqual(len(run_ids), 1)
        self.assertEqual(len(self.store.list_runs()), 1)
        self.assertEqual(len(self.spawn_calls), 1)
        session = self.get_session()
        self.assertEqual(session["active_run_id"], run_ids.pop())
        self.assertEqual(session["workflow"]["launch_request_id"], "same-key")

    def test_session_write_failure_returns_run_id_and_retry_restores_session(self) -> None:
        payload = {"rfc_markdown": self.RFC, "launch_request_id": "recover-session", "lineup": self.lineup()}
        with patch.object(guided_session, "save_session", side_effect=OSError("storage unavailable")):
            status, failed = self._post("/api/runs/start", payload)
        self.assertEqual(status, 500, failed)
        self.assertEqual(failed["code"], "SESSION_IO_ERROR")
        self.assertIsNotNone(self.store.get_run(failed["run_id"]))
        self.assertEqual(len(self.spawn_calls), 1)
        status, replay = self._post("/api/runs/start", {"launch_request_id": "recover-session"})
        self.assertEqual((status, replay["run_id"]), (200, failed["run_id"]))
        self.assertEqual(self.get_session()["active_run_id"], failed["run_id"])
        self.assertEqual(len(self.spawn_calls), 1)
        self.store.update_run_status(failed["run_id"], RunStatus.COMPLETED)
        self._post("/api/guided/session/reset", {})
        for patch_data in ({"workflow": {"launch_request_id": "next"}},
                           {"workflow": {"launch_request_id": None}, "brainstorm": {"guided_input": "new draft"}}):
            self.assertEqual(self.put_session({"active_stage": "blueprint", **patch_data})[0], 200)
            current = self.get_session()
            status, replay = self._post("/api/runs/start", {"launch_request_id": "recover-session"})
            self.assertEqual((status, replay["run_id"], self.get_session()), (200, failed["run_id"], current))

    def test_words_that_an_older_version_left_out_of_the_editor_still_count(self) -> None:
        """v1.4.0 退回时没把意见写进编辑器。升级后直接启动，原样的规范要带上这句意见。"""
        run_id = self.launch()
        for words, in_editor in (("Red.", False), ("Blue.", True)):
            with self.subTest(in_editor=in_editor):
                self.settle(run_id)
                spec = Path(self.store.get_run(run_id)["rfc_snapshot_path"])
                self.put_session({"brainstorm": {"guided_revision": json.dumps(
                    {"run_id": run_id, "requested_changes": words, **({"in_editor": True} if in_editor else {})})}})
                run_id = self.revise(run_id, f"{words}\n\nRevised blueprint:\n\n{spec.read_text(encoding='utf-8')}")
                text = Path(self.store.get_run(run_id)["rfc_snapshot_path"]).read_text(encoding="utf-8")
                self.assertEqual(f"> {words}" in text, not in_editor)

    def test_line_notes_changed_in_the_chat_box_do_not_override_the_revised_blueprint(self) -> None:
        """退回蓝图后用户在对话框里把行批注改掉了，启动时不能再把旧批注拼回子运行规范末尾。"""
        compiled = (Path(__file__).parent / "fixtures/signoff_annotations/compiled.md").read_text(encoding="utf-8").strip()
        rewritten = self.RFC.replace("# Health endpoint", "# Health endpoint, quiet")
        run_id = self.launch()
        for label, entry, content, kept in (
            ("changed in chat", "chat", "Do not greet anybody by name.", False),
            ("one changed", "chat", compiled.replace("Keep this helper", "Move this helper"), True),
            ("kept in chat", "chat", f"Fix.\n\n{compiled}", True),
            ("rfc editor", "paste", "Earlier turn.", True),
        ):
            with self.subTest(label=label):
                self.settle(run_id)
                self.put_session({"brainstorm": {
                    "guided_entry": entry,
                    "messages": [{"role": "user", "content": content}, {"role": "assistant", "content": compiled}],
                    "guided_revision": json.dumps({
                        "run_id": run_id, "requested_changes": "Fix.", "line_annotations": compiled, "in_editor": True,
                    }),
                }})
                run_id = self.revise(run_id, f"Fix.\n\n{compiled}\n\nRevised blueprint:\n\n{rewritten}")
                text = Path(self.store.get_run(run_id)["rfc_snapshot_path"]).read_text(encoding="utf-8")
                self.assertEqual("## Line annotations" in text, kept)
                if label == "one changed":
                    self.assertNotIn("Keep this helper", text)
                    self.assertEqual(text.count("### Note on "), 4)

    def test_replan_restores_only_real_escaped_annotations_without_changing_the_launch_event(self) -> None:
        text = "See Revised blueprint: here.\nRevised blueprint:\n\n## Example"
        notes = f"## Line annotations\n\n### Note on x.py:1 (new)\n\n```text\n{text}\n```"
        request = "Mention ## Line annotations in the docs.\n```md"
        run_id = self.launch()
        for legacy in (False, True):
            self.settle(run_id)
            saved = {"run_id": run_id, "requested_changes": request, "line_annotations": notes, "in_editor": True}
            status, _ = self.put_session({"brainstorm": {
                "guided_revision": json.dumps(saved), "guided_entry": "chat",
                "messages": [{"role": "user", "content": request + "\n\n" + notes}],
            }})
            self.assertEqual(status, 200)
            marker = "Revised blueprint:"
            wire = notes.replace(marker, marker + " ") if legacy else notes.replace(marker + "\n", marker + " \n")
            note = f"{request}\n\n{wire}\n\n{marker}\n\n{self.LEAN_RFC}"
            status, body = self._post(f"/api/runs/{run_id}/request-changes", {"note": note})
            self.assertEqual(status, 200, body)
            self.assertIn(notes, Path(body["revisions_path"]).read_text(encoding="utf-8"))
            self.assertIn(note, [event["message"] for event in self.store.get_events(run_id, limit=-1)])
            run_id = body["revision_run_id"]
            spec = Path(self.store.get_run(run_id)["rfc_snapshot_path"]).read_text(encoding="utf-8")
            self.assertEqual(spec, with_request(self.LEAN_RFC, notes))
            self.assertEqual(extract_verification_commands(spec), extract_verification_commands(self.LEAN_RFC))

    def test_revision_revalidates_parent_lineup_and_rollback_updates_stage(self) -> None:
        first = self.launch()
        selected = self.get_session()["workflow"]["lineup"]
        self.settle(first)
        self.scan = example_scan(())
        status, body = self._post(f"/api/runs/{first}/finalize", {"action": "revise", "note": "Fix it"})
        self.assertEqual(status, 409, body)
        self.assertIn("lineup_unavailable", body["codes"])
        self.assertEqual(len(self.store.list_runs()), 1)
        self.assertEqual(len(self.spawn_calls), 1)
        self.scan = example_scan(("agy", "gemini", "claude", "codex", "dsh"), http_key=True)
        child = self.revise(first, "Fix it", "finalize", action="revise")
        self.assertEqual(self.get_session()["active_run_id"], child)
        self.assertEqual(self.get_session()["workflow"]["lineup"], selected)
        self.assertEqual(json.loads(self.store.get_run(child)["model_overrides_json"]), selected["model_overrides"])
        self.settle(child)
        status, body = self._post(f"/api/runs/{child}/rollback", {"mode": "revert_revision"})
        self.assertEqual(status, 200, body)
        self.assertEqual(self.get_session()["active_stage"], "signoff")

    def test_a_revision_runs_the_team_taken_for_it(self) -> None:
        """修订时从工作流实验室换了阵容，就按卡片上的跑：套餐锁照样管着，评审规则按新阵容重新核对。"""
        plain = self.lineup()
        parent = self._post("/api/runs/start", {"rfc_markdown": self.RFC, "lineup": plain, "subscription_only": True})[1]["run_id"]
        self.settle(parent)
        for role, spec, expected in (("milestone_reviewer", "gemini_http:gemini-4-neon@high", (409, "LAUNCH_PREFLIGHT", 1)),  # metered
                                     ("bulk_worker", "opencode_cli:deepseek-v4.1-flash@max", (409, "LAUNCH_PREFLIGHT", 1)),  # signed out
                                     ("critical_executor", "claude_sub:claude-opus-5-5@high", (200, None, 2))):
            team = {"roles": plain["roles"] | {role: spec.partition(":")[0]}, "model_overrides": plain["model_overrides"] | {role: spec}}
            status, body = self._post(f"/api/runs/{parent}/request-changes", {"note": "Fix it", "lineup": team})
            self.assertEqual((status, body.get("code"), len(self.store.list_runs())), expected, body)
        child = body["revision_run_id"]
        for models in (json.loads(self.store.get_run(child)["model_overrides_json"]), self.get_session()["workflow"]["lineup"]["model_overrides"]):
            self.assertEqual(models, team["model_overrides"])
        before, after = (self.store.load_review_separation_snapshot(run_id) for run_id in (parent, child))
        self.assertEqual((after[0], after[1].exec_models - before[1].exec_models), (before[0], {"claude-opus-5-5"}))

    def test_a_replan_starts_from_all_the_run_was_held_to(self) -> None:
        """只写在意见或批注里的要求没有经过草稿，退回蓝图时也要还给用户。"""
        def asked(note: str) -> str:  # quoted, so that nothing in it reads as the spec's own
            return "\n\n# Requested changes\n" + "".join("\n" + f"> {line}".rstrip() for line in note.splitlines())

        blueprint = self.RFC.replace("# Health endpoint", "# Health endpoint, shorter")
        lines = "## Line annotations\n\n### Note on app.py:3 (new)\n\n```text\nRename this.\n```"
        checks = "**Tests**\n1. Log it.\n\n```bash\ngit log -1\n```"
        compiled = (Path(__file__).parent / "fixtures/signoff_annotations/compiled.md").read_text(encoding="utf-8").strip()
        rewritten = f"Shorter.\n\nRevised blueprint:\n\n{blueprint}"
        replaced = blueprint.rstrip() + asked("Blue.") + "\n"
        for name, entry, notes, expected in (
            ("asked for on the phone", "chat", ["Red."], self.RFC.rstrip() + asked("Red.") + "\n"),
            ("a note with a check of its own", "chat", [checks], self.RFC.rstrip() + asked(checks) + "\n"),
            ("rewritten by the model", "chat", [rewritten], blueprint),
            ("notes on lines", "chat", [f"{rewritten}\n\n{lines}"], f"{blueprint}\n\n{lines}\n"),
            ("notes on lines, sent before the blueprint", "chat", [f"Shorter.\n\n{compiled}\n\nRevised blueprint:\n\n{blueprint}"],
             blueprint.rstrip() + asked(compiled) + "\n"),
            ("asked for after a rewrite", "chat", [rewritten, "Red.", "Blue."],
             blueprint.rstrip() + asked("Red.") + asked("Blue.") + "\n"),
            ("pasted", "paste", ["Red.", rewritten, "Blue."], replaced),
            ("run by v1.4.0", "chat", [rewritten, "Blue."], replaced),
            ("run by v1.4.0, pasted, so no model wrote the note in", "paste", [rewritten, "Blue."],
             blueprint.rstrip() + asked("Shorter.") + asked("Blue.") + "\n"),
            ("the same words twice", "paste", ["Red.", f"Red.\n\nRevised blueprint:\n\n{self.RFC.rstrip()}{asked('Red.')}\n\n{checks}"],
             self.RFC.rstrip() + asked("Red.") + f"\n\n{checks}\n"),
            ("a note that only looks like a blueprint", "chat", ["Shorter. Revised blueprint:", "Red."],
             self.RFC.rstrip() + asked("Shorter. Revised blueprint:") + asked("Red.") + "\n"),
        ):
            with self.subTest(name):
                self._post("/api/guided/session/reset", {})
                run_id = self.launch(name)
                for note in notes:
                    self.settle(run_id)
                    before, run_id = run_id, self.revise(run_id, note, "finalize", action="revise")
                    if name.startswith("run by v1.4.0"):  # it put the spec before, the note and the blueprint into one text
                        old, new = (Path(self.store.get_run(item)["rfc_snapshot_path"]) for item in (before, run_id))
                        new.write_text(f"{old.read_text(encoding='utf-8').rstrip()}\n\n## Requested changes\n\n{note}\n", encoding="utf-8")
                self.settle(run_id)
                revision = {"run_id": run_id, "prior_rfc": self.RFC, "requested_changes": "Next."}  # saved by the page
                self.put_session({"brainstorm": {
                    "latest_rfc_draft": self.RFC, "guided_pasted_rfc": self.RFC, "guided_entry": entry,
                    "guided_revision": json.dumps(revision)}})
                self._post(f"/api/runs/{run_id}/stop-and-replan", {})
                draft = self.get_session()["brainstorm"]
                self.assertEqual(draft["latest_rfc_draft"], expected)
                # The model of the chat gets the words from the box, and an editor has to show them.
                self.assertEqual(draft["guided_input"], "Next.")
                self.assertEqual(draft["guided_pasted_rfc"], expected.rstrip() + asked("Next.") + "\n")
                self.assertEqual(json.loads(draft["guided_revision"]), {**revision, "prior_rfc": expected, "in_editor": True})
                own = ["git log -1"] if name == "the same words twice" else []  # there the blueprint itself names it
                held = Path(self.store.get_run(run_id)["rfc_snapshot_path"]).read_text(encoding="utf-8")
                self.assertEqual([extract_verification_commands(text) for text in (expected, held)], [own, own])
                self.put_session({"brainstorm": {"latest_rfc_draft": "# Rewritten since\n"}})
                self._post(f"/api/runs/{run_id}/stop-and-replan", {})  # sent again after a lost reply
                self.assertEqual(self.get_session()["brainstorm"]["latest_rfc_draft"], "# Rewritten since\n")
                if name.startswith("run by v1.4.0"):
                    continue  # the text it ran with is not this one
                same = expected + "\n"  # the page matches its saved reply to the exact text
                self.put_session({"active_stage": "signoff", "brainstorm": {"latest_rfc_draft": same, "guided_pasted_rfc": same}})
                self._post(f"/api/runs/{run_id}/stop-and-replan", {})
                self.assertEqual(self.get_session()["brainstorm"]["latest_rfc_draft"], same)

    def test_corrupt_parent_overrides_reject_revision_without_starting_child(self) -> None:
        status, body = self._post("/api/runs/start", {"rfc_markdown": self.RFC})
        self.assertEqual(status, 201, body)
        run_id = body["run_id"]
        self.settle(run_id)
        with self.store._connect() as conn:
            conn.execute("UPDATE runs SET model_overrides_json = ? WHERE id = ?", ("{broken", run_id))
        status, body = self._post(f"/api/runs/{run_id}/finalize", {"action": "revise", "note": "Fix it"})
        self.assertEqual((status, body["code"]), (409, "RUN_STALE"))
        self.assertEqual(len(self.store.list_runs()), 1)
        self.assertEqual(len(self.spawn_calls), 1)

    def test_stop_and_replan_returns_session_to_blueprint(self) -> None:
        run_id = self.launch()
        self.settle(run_id)
        status, body = self._post(f"/api/runs/{run_id}/stop-and-replan", {})
        self.assertEqual(status, 200, body)
        session = self.get_session()
        self.assertEqual(session["active_stage"], "blueprint")
        self.assertEqual(session["active_run_id"], run_id)
        self.assertEqual(session["brainstorm"]["latest_rfc_draft"].strip(), self.RFC.strip())
        status, replay = self._post("/api/runs/start", {"launch_request_id": "request-1"})
        self.assertEqual((status, replay["run_id"]), (200, run_id))
        self.assertEqual(self.get_session(), session)
        self.assertEqual(len(self.spawn_calls), 1)

    def test_a_plan_that_was_never_started_survives_the_revision_of_another_run(self) -> None:
        """手机让旧运行返修时，电脑上还没发车的下一份计划要留着，开始新会话就能接着写。"""
        plan = self.RFC.replace("Health endpoint", "Payment page")
        for name, written, sent_back in (
            ("chat", {"latest_rfc_draft": plan, "has_online_draft": True, "messages": self.MESSAGE}, True),
            ("editor", {"guided_entry": "paste", "guided_pasted_rfc": plan}, False),
            ("not sent yet", {"guided_input": "Next, a payment page."}, True),
            ("same title", {"guided_input": "Health endpoint"}, True),
            ("same plan", {"latest_rfc_draft": self.RFC, "guided_input": "New requirement"}, False),
        ):
            with self.subTest(name):
                first = self.settle(self.launch(name))
                self.put_session({"brainstorm": {"latest_rfc_draft": self.RFC}})  # as the page starts it
                self._post("/api/guided/session/reset", {})
                after_first_reset = self.get_session()
                self.assertEqual(after_first_reset, {**guided_session.default_session(), "revision": after_first_reset["revision"]})
                self.put_session({"active_stage": "blueprint", "brainstorm": written})
                _, body = self._post(f"/api/runs/{first}/finalize", {"action": "revise", "note": "Red."})
                child = body["revision_run_id"]
                self.settle(child)
                if sent_back:
                    written["guided_revision"] = json.dumps({"run_id": child, "prior_rfc": plan, "requested_changes": "Blue."})
                    self.put_session({"brainstorm": written})
                    self._post(f"/api/runs/{child}/stop-and-replan", {})
                    draft = self.get_session()["brainstorm"]
                    held = Path(self.store.get_run(child)["rfc_snapshot_path"]).read_text(encoding="utf-8")
                    self.assertEqual((draft["latest_rfc_draft"], draft["guided_input"], draft["messages"]), (held, "Blue.", []))
                else:
                    self.store.update_run_status(child, RunStatus.COMPLETED)
                self._post("/api/guided/session/reset", {})
                self.assertEqual(self.get_session()["brainstorm"], {**guided_session.default_session()["brainstorm"], **written})
                self._post("/api/guided/session/reset", {})
                after_final_reset = self.get_session()
                self.assertEqual(after_final_reset, {**guided_session.default_session(), "revision": after_final_reset["revision"]})

    def test_going_back_keeps_a_draft_that_ran_as_it_is(self) -> None:
        """规范里写着和附言一样的标记，或者旧的粘贴内容还留着，退回时都以跑过的规范为准。"""
        example = "\n## Notes\n\n```text\n\n## Requested changes\n\nwords\n\nRevised blueprint:\n\n# New\n```\n"
        run_id = self.settle(self.launch(rfc_markdown=self.RFC + example))
        self.put_session({"brainstorm": {"latest_rfc_draft": self.RFC + example, "guided_pasted_rfc": "# My first notes"}})
        self._post(f"/api/runs/{run_id}/stop-and-replan", {})
        draft = self.get_session()["brainstorm"]
        self.assertEqual((draft["latest_rfc_draft"], draft["guided_pasted_rfc"]), (self.RFC + example,) * 2)

    def test_going_back_reads_the_spec_of_the_run_when_the_one_before_it_is_gone(self) -> None:
        first = self.settle(self.launch("first"))
        _, body = self._post(f"/api/runs/{first}/finalize", {"action": "revise", "note": "Red."})
        self.settle(body["revision_run_id"])
        held = Path(self.store.get_run(body["revision_run_id"])["rfc_snapshot_path"]).read_text(encoding="utf-8")
        for name in ("rfc_snapshot_path", "rfc_path"):
            Path(self.store.get_run(first)[name]).unlink(missing_ok=True)
        self._post(f"/api/runs/{body['revision_run_id']}/stop-and-replan", {})
        self.assertEqual(self.get_session()["brainstorm"]["latest_rfc_draft"], held)

    def test_conditional_put_rejects_stale_revision_and_preserves_other_window_draft(self) -> None:
        request_a = self.launch_request("key-window-a", "Health endpoint - Window A")
        draft_a = request_a["rfc_markdown"]
        draft_b = self.RFC.replace("Health endpoint", "Health endpoint - Window B")
        status, snap = self._get("/api/guided/session")
        self.assertEqual(status, 200)
        rev0 = snap["session"]["revision"]
        guards = {"expected_workspace": snap["workspace"], "expected_revision": rev0}

        # Window B saves Draft B at expected_revision=rev0 -> rev0 + 1.
        s_b, body_b = self.put_session({"brainstorm": {"guided_entry": "paste", "guided_pasted_rfc": draft_b}}, **guards)
        self.assertEqual(s_b, 200)
        rev1 = body_b["session"]["revision"]
        self.assertEqual(rev1, rev0 + 1)

        # Window A tries atomic launch-freeze with stale expected_revision=rev0 -> 409 SESSION_CONFLICT.
        s_a, body_a = self.put_session({
            "brainstorm": {"latest_rfc_draft": draft_a, "guided_pasted_rfc": draft_a},
            "workflow": {"launch_request_id": "key-window-a", "guided_pending_launch": json.dumps(request_a)},
        }, **guards)
        self.assertEqual(s_a, 409)
        self.assertEqual(body_a["code"], "SESSION_CONFLICT")
        self.assertEqual(body_a["current_revision"], rev1)
        self.assertEqual(body_a["session"]["brainstorm"]["guided_pasted_rfc"], draft_b)
        # Disk still holds Window B's draft and has no clobbered pending launch.
        current = self.get_session()
        self.assertEqual(current["revision"], rev1)
        self.assertEqual(current["brainstorm"]["guided_pasted_rfc"], draft_b)
        self.assertIsNone(current["workflow"].get("guided_pending_launch"))

    def test_slow_path_resolution_does_not_block_another_project(self) -> None:
        entered, release = threading.Event(), threading.Event()
        original = Path.resolve
        project = self.repo.parent / "slow-project"
        alias = self.repo / ".." / project.name

        def resolve(path: Path, *args: object, **kwargs: object) -> Path:
            if path is alias:
                entered.set()
                release.wait(10)
            return original(path, *args, **kwargs)

        with patch.object(Path, "resolve", resolve), ThreadPoolExecutor(max_workers=2) as pool:
            pending = pool.submit(web_server._session_lock, alias)
            try:
                self.assertTrue(entered.wait(5))
                pool.submit(self.get_session).result(timeout=5)
            finally:
                release.set()
            # Both spellings of one directory still share a lock.
            self.assertIs(pending.result(timeout=5), web_server._session_lock(project))

    def test_slow_conflict_response_holds_no_lock_and_keeps_its_snapshot(self) -> None:
        saved = self.put_session({"brainstorm": {"guided_pasted_rfc": "first"}})[1]["session"]
        entered, release = threading.Event(), threading.Event()
        original = web_server._CanvasRequestHandler._send_json

        def send(handler, status, *args, **kwargs):
            if status == 409:
                entered.set()
                release.wait(10)
            return original(handler, status, *args, **kwargs)

        with (
            patch.object(web_server._CanvasRequestHandler, "_send_json", send),
            ThreadPoolExecutor(max_workers=2) as pool,
        ):
            stale = pool.submit(self.put_session, {"brainstorm": {"guided_pasted_rfc": "stale"}}, expected_revision=0)
            try:
                self.assertTrue(entered.wait(5))
                self.assertEqual(pool.submit(self.get_session).result(timeout=5), saved)
                # A later write must not leak into the conflict that was already decided.
                self.assertEqual(self.put_session({"brainstorm": {"guided_pasted_rfc": "later"}})[0], 200)
            finally:
                release.set()
            status, body = stale.result(timeout=5)
        self.assertEqual((status, body["code"], body["current_revision"]), (409, "SESSION_CONFLICT", saved["revision"]))
        self.assertEqual(body["session"], saved)

    def test_dual_window_launch_freeze_rejects_second_writer_even_without_expected_revision(self) -> None:
        request_a = self.launch_request("key-A", "Health endpoint - Window A")
        request_b = self.launch_request("key-B", "Health endpoint - Window B")
        ws = self._get("/api/guided/session")[1]["workspace"]

        s_b, body_b = self.put_session(
            {"workflow": {"launch_request_id": "key-B", "guided_pending_launch": json.dumps(request_b)}},
            expected_workspace=ws, expected_revision=0,
        )
        self.assertEqual(s_b, 200)
        rev1 = body_b["session"]["revision"]

        # Even a legacy caller omitting expected_revision cannot overwrite a different pending launch.
        s_a, body_a = self.put_session(
            {"workflow": {"guided_pending_launch": json.dumps(request_a)}}, expected_workspace=ws,
        )
        self.assertEqual(s_a, 409)
        self.assertEqual(body_a["code"], "SESSION_CONFLICT")
        self.assertEqual(body_a["current_revision"], rev1)
        self.assertEqual(json.loads(self.get_session()["workflow"]["guided_pending_launch"])["launch_request_id"], "key-B")

        # Window B's idempotent replay of POST /api/runs/start succeeds even after revision advances.
        with patch.object(self.server.RequestHandlerClass, "_spawn_run_daemon", return_value=4242):
            s1, r1 = self._post("/api/runs/start", {"expected_workspace": ws, **request_b})
            self.assertEqual(s1, 201, r1)
            self.assertGreater(r1["session_revision"], rev1)
            s2, r2 = self._post("/api/runs/start", {"expected_workspace": ws, **request_b})
            self.assertEqual(s2, 200, r2)
            self.assertTrue(r2["reused"])
            self.assertEqual(r2["run_id"], r1["run_id"])

    def test_invalid_expected_revision_returns_400(self) -> None:
        for bad in (-1, True, "0"):
            self.assertEqual(self.put_session({"active_stage": "blueprint"}, expected_revision=bad)[0], 400)

    def test_deeply_nested_json_strings_do_not_crash_json_helpers(self) -> None:
        with patch.object(web_server.json, "loads", side_effect=RecursionError("too deep")):
            self.assertEqual(web_server._json_object('{"a":1}'), {})
            self.assertIsNone(web_server._setup_lineup({"workflow": {"guided_selected_lineup": '{"roles":{}}'}}))

    def test_malformed_workflow_returns_400(self) -> None:
        for bad in (None, [], "bad", 123, {"lineup": None}):
            with self.subTest(workflow=bad):
                self.assertEqual(self.put_session({"workflow": bad})[0], 400)

    def test_brainstorm_confirm_enforces_expected_workspace(self) -> None:
        ws = self._get("/api/guided/session")[1]["workspace"]
        stale = {**ws, "generation": ws["generation"] + 99}
        status, body = self._post("/api/brainstorm/confirm", {"rfc_markdown": self.RFC, "expected_workspace": stale})
        self.assertEqual(status, 409, body)
        self.assertEqual(body.get("code"), "WORKSPACE_CHANGED")

        status_ok, body_ok = self._post("/api/brainstorm/confirm", {"rfc_markdown": self.RFC, "expected_workspace": ws})
        self.assertEqual(status_ok, 200, body_ok)


if __name__ == "__main__":
    import unittest
    unittest.main()
