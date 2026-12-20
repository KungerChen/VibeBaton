"""Tests for Phase 34c: explicit local_desktop, deadlock-free resolve_decision & execute_recovery cards."""

from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from vibebaton import assistant_actions, assistant_tools, web_assistant, web_recovery, web_server
from vibebaton.assistant_actions import (
    ActionContext,
    ActionError,
    confirm_card,
    dismiss_card,
    propose,
    refresh_card,
)
from vibebaton.assistant_actions_run import EXECUTE_RECOVERY_ACTION, RESOLVE_DECISION_ACTION, RESUME_ACTION
from vibebaton.schemas import MilestoneSpec, PlanDAG, RunStatus, TaskSpec


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True, encoding="utf-8",
    ).stdout.strip()


class ControlledCardsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.repo = self.directory / "repo"
        self.repo.mkdir()
        _git(self.repo, "init", "-b", "main")
        _git(self.repo, "config", "user.name", "Tester")
        _git(self.repo, "config", "user.email", "tester@example.invalid")
        (self.repo / ".gitignore").write_text(".baton/\n", encoding="utf-8")
        (self.repo / "baton.toml").write_text("", encoding="utf-8")
        self.rfc = self.repo / "00_RFC.md"
        self.rfc.write_text("# RFC\n", encoding="utf-8")
        _git(self.repo, "add", ".gitignore", "baton.toml", "00_RFC.md")
        _git(self.repo, "commit", "-m", "init")
        self.start_sha = _git(self.repo, "rev-parse", "HEAD")

        self.server = web_server.create_server(self.repo, port=0)
        self.server.daemon_spawner = lambda *_args, **_kwargs: 4242
        self.addCleanup(self.server.server_close)
        self.session = self.server.assistant_sessions.create()
        self.ctx = ActionContext(
            self.server, self.session.session_id, "en", self.server.workspace_generation, "project",
        )

    def _create_run(self, run_id: str, status: RunStatus) -> None:
        store = self.server.store
        with store._connect() as conn:
            conn.execute(
                "UPDATE runs SET status = ? WHERE status NOT IN ('COMPLETED', 'SUPERSEDED', 'FAILED')",
                (RunStatus.COMPLETED.value,),
            )
        store.create_run(self.repo, self.rfc, mode="overnight", run_id=run_id)
        store.register_plan(
            run_id,
            PlanDAG(
                rfc_version="v1.0",
                complexity_tier="S",
                milestones=[
                    MilestoneSpec(
                        id="M1",
                        title="M1",
                        gate_commands=["pytest -q"],
                        tasks=[TaskSpec(id="T1", title="T1", allowed_paths=["a.py"], verify_cmd="pytest -q")],
                    )
                ],
            ),
        )
        _git(self.repo, "branch", f"baton/runs/{run_id}", self.start_sha)
        with store._connect() as conn:
            conn.execute(
                "UPDATE runs SET start_sha = ?, status = ? WHERE id = ?",
                (self.start_sha, status.value, run_id),
            )

    def test_ac01_local_desktop_keyword_is_required_without_default(self) -> None:
        reg, sessions = self.server.card_registry, self.server.assistant_sessions
        for fn, args in (
            (confirm_card, (self.server, reg, sessions, "card-x")),
            (refresh_card, (self.server, reg, sessions, "card-x")),
            (dismiss_card, (reg, sessions, "card-x")),
            (web_assistant.post_card_confirm, (self.server, "card-x")),
            (web_assistant.post_card_refresh, (self.server, "card-x")),
            (web_assistant.post_card_dismiss, (self.server, "card-x")),
        ):
            with self.subTest(fn=fn.__name__), self.assertRaises(TypeError):
                fn(*args)  # type: ignore[call-arg]

    def test_ac02_ac03_resolve_decision_card_remote_stale_and_finalize_exclusion(self) -> None:
        self._create_run("run-final", RunStatus.READY_FOR_FINAL_GATE)
        with self.assertRaises(ActionError) as exc:
            propose(
                RESOLVE_DECISION_ACTION,
                {"run_id": "run-final", "decision_id": "any", "decision": "approve"},
                self.ctx, self.server.card_registry, after_repo_read=True,
            )
        self.assertEqual(exc.exception.reason, "final_gate_excluded")

        # Direct call to _resolve_decision_locked also strictly excludes READY_FOR_FINAL_GATE.
        with self.server._launch_lock, self.server.config_lock:
            status, body = web_server._resolve_decision_locked(
                self.server, "run-final", "approve",
                decision_id="any", expected_policy_version=0, idempotency_key="k-final",
            )
        self.assertEqual((status, body["code"]), (409, "FINAL_GATE_EXCLUDED"))

        self._create_run("run-dec", RunStatus.RUNNING)
        decision_id = self.server.store.open_decision(
            "run-dec", "task_scope_amendment", "M1", "T1", None, reason="need extra path",
        )
        card = propose(
            RESOLVE_DECISION_ACTION,
            {"run_id": "run-dec", "decision_id": decision_id, "decision": "approve", "note": "approved"},
            self.ctx, self.server.card_registry, after_repo_read=True,
        )
        self.assertTrue(assistant_actions.ACTIONS[RESOLVE_DECISION_ACTION].local_desktop_only)

        # Remote confirmation/refresh/dismiss are refused with 403 LOCAL_DESKTOP_ONLY.
        for fn in (
            lambda: confirm_card(self.server, self.server.card_registry, self.server.assistant_sessions, card.card_id, local_desktop=False),
            lambda: refresh_card(self.server, self.server.card_registry, self.server.assistant_sessions, card.card_id, local_desktop=False),
            lambda: dismiss_card(self.server.card_registry, self.server.assistant_sessions, card.card_id, local_desktop=False),
        ):
            status, body = fn()
            self.assertEqual((status, body["code"]), (403, "LOCAL_DESKTOP_ONLY"))

        # Confirming on local desktop executes without deadlocking on _launch_lock / config_lock.
        with patch.object(self.server.store, "launch_after_resolution", return_value=(4242, "RUNNING", None)):
            status, body = confirm_card(
                self.server, self.server.card_registry, self.server.assistant_sessions, card.card_id, local_desktop=True,
            )
        self.assertEqual(status, 200, body)
        self.assertEqual(body["status"], "executed")
        self.assertEqual(self.server.store.list_open_decisions("run-dec"), [])

        # Policy/decision change after proposal returns stale card.
        d2 = self.server.store.open_decision(
            "run-dec", "general", "M1", None, None, reason="policy version test",
        )
        # B1: raising policy version AFTER proposing must return CARD_STALE (not CARD_FAILED).
        stale_card = propose(
            RESOLVE_DECISION_ACTION,
            {"run_id": "run-dec", "decision_id": d2, "decision": "reject"},
            self.ctx, self.server.card_registry, after_repo_read=True,
        )
        self.server.store.append_policy_baseline("run-dec", ("milestone_signoff", "final_merge"), 0, "bump-1")
        status, body = confirm_card(
            self.server, self.server.card_registry, self.server.assistant_sessions, stale_card.card_id, local_desktop=True,
        )
        self.assertEqual((status, body["code"]), (409, "CARD_STALE"))

        # B1: proposing AFTER policy version was raised binds current version (1) and executes cleanly.
        fresh_card = propose(
            RESOLVE_DECISION_ACTION,
            {"run_id": "run-dec", "decision_id": d2, "decision": "reject", "note": "after bump"},
            self.ctx, self.server.card_registry, after_repo_read=True,
        )
        self.assertEqual(fresh_card.fingerprint[1], 1)
        with patch.object(self.server.store, "launch_after_resolution", return_value=(4242, "RUNNING", None)):
            status, body = confirm_card(
                self.server, self.server.card_registry, self.server.assistant_sessions, fresh_card.card_id, local_desktop=True,
            )
        self.assertEqual(status, 200, body)
        self.assertEqual(body["status"], "executed")

        # Transitioning to READY_FOR_FINAL_GATE after proposal must return CARD_STALE.
        d3 = self.server.store.open_decision(
            "run-dec", "general", "M1", None, None, reason="before final gate",
        )
        fg_card = propose(
            RESOLVE_DECISION_ACTION,
            {"run_id": "run-dec", "decision_id": d3, "decision": "approve"},
            self.ctx, self.server.card_registry, after_repo_read=True,
        )
        with self.server.store._connect() as conn:
            conn.execute("UPDATE runs SET status = ? WHERE id = ?", (RunStatus.READY_FOR_FINAL_GATE.value, "run-dec"))
        status, body = confirm_card(
            self.server, self.server.card_registry, self.server.assistant_sessions, fg_card.card_id, local_desktop=True,
        )
        self.assertEqual((status, body["code"]), (409, "CARD_STALE"))

    def test_ac02_ac04_execute_recovery_card_rejects_extra_fields_remote_and_stale(self) -> None:
        self._create_run("run-rec", RunStatus.PAUSED)
        self.server.store.log_event("run-rec", "executor_recovered", message="interrupted")
        origin = web_recovery._Workspace.capture(self.server)
        plan_view = web_recovery._plan(origin, "run-rec").view
        self.assertTrue(plan_view["can_execute"])
        self.assertEqual(plan_view["action"], "resume")
        plan_id = plan_view["plan_id"]

        # Reject failure_round / retry_model extra fields.
        for bad_extra in ({"failure_round": 1}, {"retry_model": "codex_sub:gpt-5"}):
            with self.subTest(bad_extra=bad_extra), self.assertRaises(ActionError) as exc:
                propose(
                    EXECUTE_RECOVERY_ACTION,
                    {"run_id": "run-rec", "plan_id": plan_id, **bad_extra},
                    self.ctx, self.server.card_registry, after_repo_read=True,
                )
            self.assertEqual(exc.exception.reason, "invalid_params")

        # Tool descriptions clearly distinguish resume_run vs execute_recovery.
        resume_desc = assistant_tools.REGISTRY[f"propose_{RESUME_ACTION}"].description
        rec_desc = assistant_tools.REGISTRY[f"propose_{EXECUTE_RECOVERY_ACTION}"].description
        self.assertIn("propose_execute_recovery", resume_desc)
        self.assertIn("propose_resume_run", rec_desc)

        # Remote refusal across confirm, refresh, and dismiss.
        card = propose(
            EXECUTE_RECOVERY_ACTION,
            {"run_id": "run-rec", "plan_id": plan_id},
            self.ctx, self.server.card_registry, after_repo_read=True,
        )
        for fn in (
            lambda: confirm_card(self.server, self.server.card_registry, self.server.assistant_sessions, card.card_id, local_desktop=False),
            lambda: refresh_card(self.server, self.server.card_registry, self.server.assistant_sessions, card.card_id, local_desktop=False),
            lambda: dismiss_card(self.server.card_registry, self.server.assistant_sessions, card.card_id, local_desktop=False),
        ):
            status, body = fn()
            self.assertEqual((status, body["code"]), (403, "LOCAL_DESKTOP_ONLY"))

        # Confirm on local desktop executes cleanly without deadlock.
        with patch.object(self.server.store, "launch_after_resolution", return_value=(4242, "RUNNING", None)):
            status, body = confirm_card(
                self.server, self.server.card_registry, self.server.assistant_sessions, card.card_id, local_desktop=True,
            )
        self.assertEqual(status, 200, body)
        self.assertEqual(body["status"], "executed")

        # State change after proposal produces stale card.
        self._create_run("run-rec-stale", RunStatus.PAUSED)
        self.server.store.log_event("run-rec-stale", "executor_recovered", message="interrupted")
        stale_plan = web_recovery._plan(web_recovery._Workspace.capture(self.server), "run-rec-stale").view["plan_id"]
        stale_card = propose(
            EXECUTE_RECOVERY_ACTION,
            {"run_id": "run-rec-stale", "plan_id": stale_plan},
            self.ctx, self.server.card_registry, after_repo_read=True,
        )
        self.server.store.log_event("run-rec-stale", "run_paused", message="state shifted")
        status, body = confirm_card(
            self.server, self.server.card_registry, self.server.assistant_sessions, stale_card.card_id, local_desktop=True,
        )
        self.assertEqual((status, body["code"]), (409, "CARD_STALE"))


if __name__ == "__main__":
    unittest.main()
