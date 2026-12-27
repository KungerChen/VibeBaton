"""A review that no configured model may do: the answers a person has in Studio and on the command line.

The HTTP server, engine, SQLite and Git are real. The model CLIs are the stand-in script of test_lineage_e2e.
"""

import contextlib
import io
import json
import sys
import unittest
from unittest.mock import AsyncMock, Mock, patch

from tests import test_lineage_e2e as lineage
from tests.test_web_server import WebServerTestCase
from vibebaton import RESOURCE_ROOT, cli, cli_runner, mcp_server, review_separation
from vibebaton.config import load_config
from vibebaton.engine import OrchestrationEngine
from vibebaton.mcp_server import VibeBatonMCPServer
from vibebaton.schemas import MilestoneSpec, PlanDAG, RunStatus, TaskSpec

# One model writes the code and holds the only milestone review seat. The task reviewer keeps the rule active.
WRITER, OTHER = "claude_sub:claude-opus-5-5@high", "codex_sub:gpt-6.2-sol@high"


class ReviewOptionTests(unittest.TestCase):
    def test_a_tool_is_known_by_the_name_in_the_configuration(self) -> None:
        """Homebrew and npm make links, so the file found for "claude" can have any name."""
        option = {"provider": "claude_sub", "model": "claude-opus-5-5", "efforts": ["high"], "default_effort": "high"}
        with patch.object(cli_runner, "resolve_cli_binary", return_value="/opt/versions/2.0.14"):
            offered = review_separation.review_options(
                Mock(**{"get_events_by_kinds.return_value": []}), "run", load_config(RESOURCE_ROOT / "baton.example.toml"), [option])
        self.assertEqual(offered, [option])


class WaitingNoticeTests(unittest.TestCase):
    def test_a_character_the_output_cannot_encode_does_not_fail_the_command(self) -> None:
        store = Mock(**{
            "waiting_decision_payloads.return_value": {"D1": {"prompt": "\u2713 done"}},
            "list_open_decisions.return_value": [
                {"decision_id": "D1", "task_id": None, "milestone_id": "M1", "decision_kind": "general"}],
        })
        with contextlib.redirect_stdout(io.TextIOWrapper(io.BytesIO(), encoding="gbk")) as out:
            cli._print_open_decisions(store, "run")
            out.flush()
        self.assertIn(b"? done", out.buffer.getvalue())

    def test_a_stop_without_another_reviewer_names_the_way_out(self) -> None:
        """v1.4.0 named no node, so a new reviewer can only be chosen once the check has run again."""
        for milestone, task, said, unsaid in ((None, None, "Choose redo first", "already reviewed"),
                                              ("M1", None, "Choose another fix model", "redo first"),
                                              ("M1", "T1", "already reviewed", "fix model")):
            store = Mock(**{
                "waiting_decision_payloads.return_value": {"D1": {
                    "reason": "review_separation_unsatisfiable", "options": ["reassign_reviewer", "redo", "abort"]}},
                "list_open_decisions.return_value": [
                    {"decision_id": "D1", "task_id": task, "milestone_id": milestone, "decision_kind": "general"}],
            })
            with self.subTest(milestone=milestone, task=task), contextlib.redirect_stdout(io.StringIO()) as out:
                cli._print_open_decisions(store, "run")
                self.assertIn(said, out.getvalue())
                self.assertNotIn(unsaid, out.getvalue())


class BlockedReviewTests(lineage.LineageEngineCase):
    def setUp(self) -> None:
        super().setUp()
        command = json.dumps([sys.executable, str(self.repo / ".baton" / "model_stub.py"), "--model", "{model}"])
        seats = {"tactical_planner": OTHER, "critical_executor": WRITER, "milestone_reviewer": WRITER,
                 "micro_orchestrator": OTHER}
        self.config_path.write_text(
            '[daemon]\nbase_branch = "main"\ndev_branch = "dev"\nprevent_sleep_windows = false\n'
            '[notifications]\nenabled = false\n[pricing]\nauto_sync = false\n'
            '[policies]\nreview_separation = "default"\nsubscription_only = true\n'
            '[providers.opencode_cli]\ncommand = ["opencode", "run", "--model", "{opencode_model}"]\n'
            + "".join(f'[providers.{name}]\ncommand = {command}\nprompt_via = "stdin"\n'
                      for name in ("claude_sub", "codex_sub"))
            + "".join("[roles.{}]\nprovider = \"{}\"\nmodel = \"{}\"\n".format(role, *spec.split(":"))
                      for role, spec in seats.items()), encoding="utf-8")
        self.server.loader.reload(force=True)

    def stop(self, stage: str = "review"):
        """Launch and wait for the block: before the first task, or at the milestone review of the finished work."""
        with contextlib.ExitStack() as stack:
            if stage == "review":  # The plan did not foresee who writes last, as when a fallback takes over.
                stack.enter_context(patch.object(OrchestrationEngine, "_check_plan_separation", AsyncMock()))
            rid = self.launch(stage)
            self.wait_for_run(rid, RunStatus.WAITING_HUMAN)
        return rid, self.card(rid)

    def card(self, rid: str):
        card, = self._get(f"/api/runs/{rid}")[1]["open_decisions"]
        return card

    def reviewers(self, rid: str):
        return [f"{call['provider']}:{call['model']}" for event in self.store.get_events(rid, limit=-1)
                if event["kind"] == "role_invoked"
                and (call := json.loads(event["payload_json"])).get("role") == "milestone_reviewer"]

    def test_a_reviewer_must_be_chosen_and_must_not_be_the_writer(self) -> None:
        for stage, options in (("plan", ["reassign_reviewer", "redo", "abort"]),
                               ("review", ["reassign_reviewer", "waive_once", "redo", "abort"])):
            with self.subTest(stage=stage):
                rid, card = self.stop(stage)
                self.assertEqual((card["milestone_id"], card["options"], card["blocked_reviewers"]),
                                 ("M1", options, ["claude-opus-5-5"]))
                body = dict(decision="reassign_reviewer", decision_id=card["decision_id"])
                # The engine never starts a review with OpenCode's command, and the run has no pay-as-you-go budget.
                for chosen in ({}, *({"review_model": model} for model in (
                        WRITER, "claude_sub:no-such-model@high", "opencode_cli:deepseek-v4.1-flash@max",
                        "opencode_http:deepseek-v4.1-flash@max"))):
                    status, reply = self._post(f"/api/runs/{rid}/resolve", {**body, **chosen})
                    self.assertEqual(status, 400, reply)
                offered = self._get(f"/api/runs/{rid}/node-models")[1]["options"]["review"]
                self.assertEqual({option["provider"] for option in offered}, {"claude_sub", "codex_sub"})
                self.assertEqual(self.card(rid), card)
                status, reply = self._post(f"/api/runs/{rid}/resolve", {**body, "review_model": OTHER})
                self.assertEqual(status, 200, reply)
                self.wait_for_run(rid)
                self.assertEqual(self.reviewers(rid), [OTHER])
                self.store.update_run_status(rid, RunStatus.COMPLETED)  # frees the repository for the next stage

    def run_cli(self, *args: str, typed: str | type[EOFError] | None = None):
        out = io.StringIO()
        with (patch.object(cli, "_spawn_detached_daemon", side_effect=self.fake_spawner),
              patch.object(sys, "stdin", **{"isatty.return_value": typed is not None}),
              patch("builtins.input", side_effect=[typed]),
              contextlib.redirect_stdout(out), contextlib.redirect_stderr(out)):
            code = cli.main([args[0], "--repo", str(self.repo), "--config", str(self.config_path), *args[1:]])
        return code, out.getvalue()

    def test_command_line_says_why_it_waits_and_offers_the_same_choices(self) -> None:
        rid, card = self.stop()
        code, shown = self.run_cli("status", "--run-id", rid)
        for text in ("M1", "claude-opus-5-5", card["decision_id"], *card["options"]):
            self.assertIn(text, shown)
        answer = ("resolve", "--run-id", rid, "--decision-id", card["decision_id"], "--decision")
        for refused in ((*answer, "approve"), (*answer, "reject"), ("resolve", "--run-id", rid, "--decision", "approve")):
            code, shown = self.run_cli(*refused)
            self.assertEqual(code, 1)
            self.assertIn("waive_once", shown)
        for chosen in ((), ("--review-model", WRITER)):
            code, shown = self.run_cli(*answer, "reassign_reviewer", *chosen)
            self.assertEqual(code, 1)
            self.assertIn("codex_sub:gpt-6.2-sol", shown)
            self.assertNotIn("claude_sub:claude-opus-5-5,", shown)
            self.assertNotIn("opencode", shown)
        self.assertEqual(self.card(rid), card)
        code, shown = self.run_cli(*answer, "reassign_reviewer", "--review-model", OTHER, "--resume")
        self.assertEqual(code, 0, shown)
        self.wait_for_run(rid)
        self.assertEqual(self.reviewers(rid), [OTHER])

    def test_only_a_person_at_the_terminal_waives_outside_studio(self) -> None:
        rid, card = self.stop()
        answer = ("resolve", "--run-id", rid, "--decision-id", card["decision_id"], "--decision", "waive_once", "--resume")
        for typed in (None, "no", EOFError):  # NUL claims to be a terminal on Windows
            code, shown = self.run_cli(*answer, typed=typed)
            self.assertEqual(code, 1)
            self.assertIn("Nothing was recorded", shown)
        with self.assertRaisesRegex(ValueError, "Only an explicit human decision"):  # an AI host may send any value
            VibeBatonMCPServer(self.repo, self.config_path).dispatch_tool(
                "baton_resolve", {"run_id": rid, "decision": "waive_once", "decision_id": card["decision_id"]})
        self.assertEqual(self.card(rid), card)
        code, shown = self.run_cli(*answer, typed="yes")
        self.assertEqual(code, 0, shown)
        self.wait_for_run(rid)
        self.assertEqual(self.reviewers(rid), [WRITER])

    def test_command_line_redoes_or_aborts(self) -> None:
        rid, card = self.stop()
        code, shown = self.run_cli("resolve", "--run-id", rid, "--decision", "redo", "--resume")
        self.assertEqual(code, 0, shown)
        self.wait_for_run(rid, RunStatus.WAITING_HUMAN)
        self.assertNotEqual(self.card(rid)["decision_id"], card["decision_id"])
        code, shown = self.run_cli("resolve", "--run-id", rid, "--decision", "abort")
        self.assertEqual(code, 0, shown)
        self.assertEqual(self.store.get_run(rid)["status"], RunStatus.FAILED)


class LegacyResolveGuardTests(WebServerTestCase):
    """Legacy resolve selectors (MCP, HTTP, CLI without decision_id) must enforce review separation."""

    def _seed_waiting_run(self, *, reason: str | None) -> tuple[str, str]:
        store = self.server.store
        rid = store.create_run(self.repo, self.repo / "00_RFC.md")
        store.register_plan(rid, PlanDAG("v1", "M", [MilestoneSpec("M1", "Milestone", tasks=[TaskSpec("M1-T1", "Task")])]))
        store.update_run_status(rid, RunStatus.RUNNING)
        details = {"options": list(review_separation.OPTIONS), "model": "claude-opus-5-5"} if reason else None
        did = store.open_decision(rid, "general", "M1", None, None, prompt="Blocked review", reason=reason, details=details)
        self.assertEqual(store.get_run(rid)["status"], RunStatus.WAITING_HUMAN.value)
        return rid, did

    def _assert_untouched(self, rid: str, did: str) -> None:
        store = self.server.store
        self.assertEqual(store.get_run(rid)["status"], RunStatus.WAITING_HUMAN.value)
        self.assertEqual([d["decision_id"] for d in store.list_open_decisions(rid)], [did])
        self.assertFalse(any(e["kind"] == "human_decision" for e in store.get_events(rid, limit=-1)))

    def test_mcp_rejects_unsatisfiable_general_decision(self) -> None:
        mcp = VibeBatonMCPServer(self.repo, self.config_path)
        for decision in ("approve", "reject"):
            with self.subTest(decision=decision):
                rid, did = self._seed_waiting_run(reason=review_separation.ERROR_UNSATISFIABLE)
                with patch.object(mcp_server, "_spawn_detached_daemon", return_value=4242) as mcp_spawn:
                    with self.assertRaisesRegex(ValueError, "No model meets the review separation rule"):
                        mcp.dispatch_tool("baton_resolve", {"run_id": rid, "decision": decision})
                    mcp_spawn.assert_not_called()
                self._assert_untouched(rid, did)
                self.server.store.update_run_status(rid, RunStatus.FAILED)

    def test_legacy_http_and_cli_reject_unsatisfiable_general_decision(self) -> None:
        for decision in ("approve", "reject"):
            with self.subTest(entry="http_legacy", decision=decision):
                rid, did = self._seed_waiting_run(reason=review_separation.ERROR_UNSATISFIABLE)
                status, _, body = self.send_json(f"/api/runs/{rid}/resolve", {"decision": decision})
                self.assertEqual(status, 409, body)
                self.assertEqual(body.get("code"), "RUN_STATE_CONFLICT")
                self.assertIn("No model meets the review separation rule", body.get("error", ""))
                self.assertFalse(self.spawn_calls)
                self._assert_untouched(rid, did)
                self.server.store.update_run_status(rid, RunStatus.FAILED)

        with self.subTest(entry="cli", decision="reject"):
            rid, did = self._seed_waiting_run(reason=review_separation.ERROR_UNSATISFIABLE)
            out = io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
                code = cli.main(["resolve", "--repo", str(self.repo), "--config", str(self.config_path),
                                 "--run-id", rid, "--decision", "reject"])
            self.assertEqual(code, 1, out.getvalue())
            self.assertIn("No model meets the review separation rule", out.getvalue())
            self._assert_untouched(rid, did)

    def test_normal_general_decision_still_resolves_via_mcp_and_legacy_http(self) -> None:
        rid1, _ = self._seed_waiting_run(reason=None)
        mcp = VibeBatonMCPServer(self.repo, self.config_path)
        with patch.object(mcp_server, "_spawn_detached_daemon", return_value=4242) as mcp_spawn:
            reply = mcp.dispatch_tool("baton_resolve", {"run_id": rid1, "decision": "approve"})
        self.assertEqual(reply["resumed_daemon_pid"], 4242)
        mcp_spawn.assert_called_once()
        self.assertEqual(self.server.store.get_run(rid1)["status"], RunStatus.RUNNING.value)
        self.assertEqual(self.server.store.list_open_decisions(rid1), [])
        self.server.store.update_run_status(rid1, RunStatus.COMPLETED)

        rid2, _ = self._seed_waiting_run(reason=None)
        status, _, body = self.send_json(f"/api/runs/{rid2}/resolve", {"decision": "approve"})
        self.assertEqual(status, 200, body)
        self.assertEqual(self.server.store.get_run(rid2)["status"], RunStatus.RUNNING.value)
        self.assertEqual(self.server.store.list_open_decisions(rid2), [])
