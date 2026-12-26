"""CLI and MCP resume/approve wait for an executor that is still leaving the run."""

from __future__ import annotations

import io
import json
import sqlite3
import tempfile
import threading
import unittest
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from tests.readiness_fixtures import all_ready_host
from vibebaton import cli, mcp_server, review_separation, web_server
from vibebaton.db import ActiveRunError, DecisionConflictError, StateStore
from vibebaton.mcp_server import VibeBatonMCPServer
from vibebaton.schemas import RunStatus


class TestCliMcpExecutorWait(unittest.TestCase):
    def setUp(self) -> None:
        self.repo = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        rfc = self.repo / "00_RFC.md"
        rfc.write_text("# RFC\n", encoding="utf-8")
        self.store = StateStore(self.repo / ".baton" / "state.sqlite")
        self.run_id = self.store.create_run(self.repo, rfc)
        self.token = self.store.claim_run_execution(self.run_id)
        self.seen: list[bool] = []
        self.mcp = VibeBatonMCPServer(default_repo=self.repo)
        for source in (cli, mcp_server):
            self.enterContext(patch.object(source, "_spawn_detached_daemon", side_effect=self._spawn))

    def _spawn(self, *args: object) -> int:
        """Record at spawn time whether the old executor still held the run."""
        self.seen.append(self.store.has_run_executor(self.run_id))
        return 4242

    def _release_later(self) -> None:
        timer = threading.Timer(0.4, self.store.release_run_execution, (self.run_id, self.token))
        timer.start()
        self.addCleanup(timer.cancel)

    def _status(self) -> str:
        return self.store.get_run(self.run_id)["status"]

    def _cli_resolve(self, *extra: str, resume: bool = True, decision: str = "approve") -> int:
        return cli.main(["resolve", "--repo", str(self.repo), "--run-id", self.run_id,
                         "--decision", decision, *(["--resume"] if resume else []), *extra])

    def _open(self, reason=None) -> str:
        return self.store.open_decision(self.run_id, "general", None, None, None, prompt="Review", reason=reason)

    def _event_count(self, kind: str) -> int:
        return sum(e["kind"] == kind for e in self.store.get_events(self.run_id, limit=-1))

    def _allow_launch(self) -> None:
        self.store.release_run_execution(self.run_id, self.token)

    def _mcp_approve(self, **options: str):
        return self.mcp.dispatch_tool("baton_resolve", {"run_id": self.run_id, "decision": "approve", **options})

    def _mcp_resume(self):
        return self.mcp.dispatch_tool("baton_control", {"run_id": self.run_id, "action": "resume"})

    def _web_resume(self):
        server = SimpleNamespace(store=self.store, repo_path=self.repo, daemon_spawner=self._spawn,
                                 loader=SimpleNamespace(path=self.repo / "baton.toml"),
                                 _ensure_no_local_background_approval=lambda run: None)
        return web_server._post_run_control_locked(server, self.run_id, {"action": "resume"})[1]

    def test_cli_deferred_approval_starts_once_without_another_answer(self) -> None:
        self._allow_launch()
        for i, named in enumerate((False, True), start=1):
            key = self._open()
            options = ["--decision-id", key] if named else []
            self.assertEqual(self._cli_resolve(*options, resume=False), 0)
            self.assertEqual(len(self.seen), i - 1)
            self.store.log_event(self.run_id, "limit_warning")
            self.assertEqual(self._cli_resolve(), 0)
            self.assertEqual(self._cli_resolve(), 1)
            self.assertEqual(len(self.seen), i)
            self.assertEqual(self._event_count("human_decision"), i)

    def test_cli_explicit_resume_of_a_pause_is_not_an_approval(self) -> None:
        self._allow_launch()
        self.store.pause_run(self.run_id, manual_request="Pause")
        self.assertEqual(self._cli_resolve(), 0)
        self.assertEqual(self._cli_resolve(), 1)
        self.assertEqual(self.seen, [False])
        self.assertEqual(self._event_count("human_decision"), 0)
        self.assertEqual(self._event_count("run_resumed"), 1)

    def test_delayed_continuation_leaves_the_next_approval_for_its_caller(self) -> None:
        self._allow_launch()
        self._open()
        self.assertEqual(self._cli_resolve(resume=False), 0)
        launch = StateStore.launch_after_resolution

        def answer_next(store, *args, **kwargs):
            self._advance_run("approval")
            return launch(store, *args, **kwargs)

        with patch.object(StateStore, "launch_after_resolution", answer_next):
            self.assertEqual(self._cli_resolve(), 1)
        self.assertFalse(self.seen)
        self.assertEqual(self._cli_resolve(), 0)
        self.assertEqual(self.seen, [False])
        self.assertEqual(self._event_count("human_decision"), 2)

    def test_mcp_approval_replay_does_not_spawn_twice(self) -> None:
        self._allow_launch()
        self._open()
        self.assertEqual(self._mcp_approve()["resumed_daemon_pid"], 4242)
        with self.assertRaises(ValueError):
            self._mcp_approve()
        self.assertEqual(self.seen, [False])
        self.assertEqual(self._event_count("human_decision"), 1)

    def test_review_choice_replay_does_not_need_a_current_card(self) -> None:
        self._allow_launch()
        for n, choice in enumerate(("redo", "abort"), 1):
            original = self._open(review_separation.ERROR_UNSATISFIABLE)
            resolve = partial(self._cli_resolve, "--idempotency-key", choice, decision=choice)
            self.assertEqual(resolve(resume=False), 0)
            with patch("sys.stdout", new_callable=io.StringIO) as shown:
                self.assertEqual(resolve(), 0)
                self.assertEqual(resolve(), 0)
            self.assertIn(original, shown.getvalue())
            self.assertEqual(self.seen, [False])
            self.assertEqual(self._event_count("human_decision"), n)
        self.assertEqual(self._status(), "FAILED")

    def test_review_choice_replay_cannot_take_a_new_approval(self) -> None:
        self._allow_launch()
        original = self._open(review_separation.ERROR_UNSATISFIABLE)
        redo = partial(self._cli_resolve, "--idempotency-key", "again", decision="redo")
        self.assertEqual(redo(resume=False), 0)
        later = self._open()

        answer = StateStore.resolve_decision

        def approve_later(store, run, *args, **kwargs):
            answer(store, run, "approve", decision_id=later)
            return answer(store, run, *args, **kwargs)

        with (patch("sys.stdout", new_callable=io.StringIO) as shown,
              patch.object(StateStore, "resolve_decision", approve_later)):
            self.assertEqual(redo(), 0)
        self.assertFalse(self.seen)
        self.assertIn(original, shown.getvalue())
        self.assertNotIn(later, shown.getvalue())
        self.assertEqual(self._cli_resolve(), 0)
        self.assertEqual(self.seen, [False])
        self.assertEqual(self._event_count("human_decision"), 2)

    def test_old_receipt_without_an_identity_only_replays(self) -> None:
        self._allow_launch()
        args = dict(decision_id=self._open(), idempotency_key="old")
        first = self.store.resolve_decision(self.run_id, "approve", **args)
        with self.store._write_transaction() as conn:
            conn.execute("UPDATE run_resolve_idempotency SET response_json=?", (json.dumps(first),))
        self.assertEqual(self.store.resolve_decision(self.run_id, "approve", **args), first)
        self.assertIsNone(self._mcp_approve(**args)["resumed_daemon_pid"])
        self.assertFalse(self.seen)
        self.assertEqual(self._cli_resolve(), 0)
        self.assertEqual(self.seen, [False])
        self.assertEqual(self._event_count("human_decision"), 1)

    def test_keyed_legacy_wait_replays_a_card_settled_during_handoff(self) -> None:
        self._allow_launch()
        self.store.update_run_status(self.run_id, RunStatus.WAITING_HUMAN)
        answer = StateStore.record_human_decision

        def settle_card(store, *args, **kwargs):
            self._mcp_approve(decision_id=self._open(), idempotency_key="same")
            return answer(store, *args, **kwargs)

        with patch.object(StateStore, "record_human_decision", settle_card):
            self.assertEqual(self._cli_resolve("--idempotency-key", "same"), 0)
        self.assertEqual(self.seen, [False])
        self.assertEqual(self._event_count("human_decision"), 1)

    def _during_executor_exit(self, advance):
        token = self.store.claim_run_execution(self.run_id)
        active = StateStore.has_run_executor

        def release(store, run):
            locked = active(store, run)
            if locked:
                advance()
                self.store.release_run_execution(run, token)
            return locked

        return patch.object(StateStore, "has_run_executor", release)

    @staticmethod
    def _during_schema_retry(advance):
        class RetryOnce(sqlite3.Connection):
            def executescript(self, script):
                nonlocal advance
                if advance is not None:
                    action, advance = advance, None
                    action()
                    busy = sqlite3.OperationalError("database is locked")
                    busy.sqlite_errorcode = sqlite3.SQLITE_BUSY
                    raise busy
                return super().executescript(script)

        return patch.object(sqlite3, "connect", partial(sqlite3.connect, factory=RetryOnce))

    def test_cli_approval_during_open_is_not_a_new_manual_resume(self) -> None:
        self._allow_launch()
        for paused in (False, True):
            with self.subTest(paused=paused):
                self._open()
                if paused:
                    self.store.pause_run(self.run_id, manual_request="Pause")
                before = len(self.seen)
                answer = partial(self.store.record_human_decision, self.run_id, "approve", preserve_pause=True)
                with self._during_schema_retry(answer):
                    self.assertEqual(self._cli_resolve(), 1)
                self.assertEqual(len(self.seen), before)
                self.assertEqual(self._status(), "PAUSED" if paused else "RUNNING")
                self.assertEqual(self._cli_resolve(), 0)
                self.assertEqual(len(self.seen), before + 1)

    def test_implicit_approval_cannot_follow_a_replaced_question_during_handoff(self) -> None:
        self._allow_launch()

        def replace_question():
            self.store.resolve_decision(self.run_id, "approve", decision_id=old)
            self._open()

        for during in (self._during_executor_exit, self._during_schema_retry):
            for source in ("cli", "mcp"):
                with self.subTest(source=source, during=during.__name__):
                    old = self._open()
                    count = self._event_count("human_decision")
                    with during(replace_question):
                        if source == "cli":
                            self.assertEqual(self._cli_resolve(), 1)
                        else:
                            with self.assertRaises(DecisionConflictError):
                                self._mcp_approve()
                    self.assertEqual(self._event_count("human_decision"), count + 1)
                    self.assertFalse(self.seen)
                    current, = self.store.list_open_decisions(self.run_id)
                    self.assertNotEqual(current["decision_id"], old)
                    self.assertEqual(self._cli_resolve("--decision-id", current["decision_id"], resume=False), 0)

    def test_implicit_answers_check_the_policy_when_recorded(self) -> None:
        self._allow_launch()
        for version, legacy in enumerate((False, True)):
            with self.subTest(legacy=legacy):
                if legacy:
                    during = self._during_schema_retry
                    self.store.update_run_status(self.run_id, RunStatus.WAITING_HUMAN)
                else:
                    during = self._during_executor_exit
                    self._open()
                switch = partial(self.store.append_policy_baseline, self.run_id, ["final_merge"], version, None)
                with during(switch):
                    self.assertEqual(self._cli_resolve("--expected-policy-version", str(version)), 1)
                with self.assertRaises(DecisionConflictError) as conflict:
                    self._mcp_approve(expected_policy_version=version)
                self.assertEqual(conflict.exception.latest_state, self.store.get_decision_state(self.run_id))
                self.assertEqual(self._status(), "WAITING_HUMAN")
                self.assertEqual(self._event_count("human_decision"), version)
                self.assertEqual(len(self.seen), version)
                self.assertEqual(self._mcp_approve(expected_policy_version=version + 1)["resumed_daemon_pid"], 4242)
                self.assertEqual(self._event_count("human_decision"), version + 1)

    def test_cli_continuation_between_mcp_approval_and_keyed_launch_starts_once(self) -> None:
        self._allow_launch()
        args = dict(decision_id=self._open(), idempotency_key="continue-once")
        approve = StateStore.resolve_decision

        def answer_then_continue(store, *a, **kw):
            result = approve(store, *a, **kw)
            self.assertEqual(self._cli_resolve(), 0)
            return result

        with patch.object(StateStore, "resolve_decision", answer_then_continue):
            first = self._mcp_approve(**args)
        self.assertEqual(self._mcp_approve(**args), first)
        self.assertEqual(self.seen, [False])
        self.assertEqual(self._event_count("human_decision"), 1)
        self.assertEqual(self._event_count("daemon_spawned"), 1)

    def _advance_run(self, action: str) -> None:
        if action == "approval":
            self.assertEqual(self._cli_resolve("--decision-id", self._open(), resume=False), 0)
        else:
            self.store.pause_run(self.run_id, manual_request="Pause")
            if action == "resume":
                self.assertEqual(self._mcp_resume()["status"], "RESUMED")

    def test_old_key_cannot_take_a_later_approval_or_manual_resume(self) -> None:
        self._allow_launch()
        for action in ("resume", "approval"):
            with self.subTest(action=action):
                key = self._open()
                self.assertEqual(self._cli_resolve("--decision-id", key, "--idempotency-key", action,
                                                   resume=False), 0)
                self.assertEqual(self._cli_resolve(), 0)
                self._advance_run(action)
                before = len(self.seen)
                self._mcp_approve(decision_id=key, idempotency_key=action)
                self.assertEqual(len(self.seen), before)
                if action == "approval":
                    self.assertEqual(self._cli_resolve(), 0)
                    self.assertEqual(len(self.seen), before + 1)

    def test_legacy_approval_never_overrides_a_pause_before_launch(self) -> None:
        self._allow_launch()
        answer = StateStore.record_human_decision

        def advance_after_answer(store, *args, **kwargs):
            result = answer(store, *args, **kwargs)
            self._advance_run(action)
            return result

        for source in ("cli", "mcp"):
            for action in ("already-paused", "pause", "resume", "approval"):
                with self.subTest(source=source, action=action):
                    self._open()
                    early = action == "already-paused"
                    if early:
                        self.store.pause_run(self.run_id, manual_request="Pause before approval")
                    before = len(self.seen)
                    count = self._event_count("human_decision")
                    with patch.object(StateStore, "record_human_decision", answer if early else advance_after_answer):
                        if source == "cli":
                            self.assertEqual(self._cli_resolve(), 0)
                        else:
                            self.assertIsNone(self._mcp_approve()["resumed_daemon_pid"])
                    self.assertFalse(self.store.list_open_decisions(self.run_id))
                    self.assertEqual(self._event_count("human_decision"), count + 1 + (action == "approval"))
                    self.assertEqual(len(self.seen), before + (action == "resume"))
                    if action in ("already-paused", "pause"):
                        self.assertEqual(self._status(), "PAUSED")
                        self.store.resume_run(self.run_id)
                    elif action == "approval":
                        self.assertEqual(self._cli_resolve(), 0)
                        self.assertEqual(len(self.seen), before + 1)

    def test_mcp_resume_waits_for_the_pausing_executor_to_leave(self) -> None:
        self.store.update_run_status(self.run_id, RunStatus.PAUSED)
        self._release_later()
        result = self._mcp_resume()
        with self.assertRaises(ActiveRunError):
            self._mcp_resume()
        self.assertEqual(result["status"], "RESUMED")
        self.assertEqual(self.seen, [False])
        self.assertEqual(self._status(), "RUNNING")

    def test_mcp_manual_resume_only_launches_its_own_request(self) -> None:
        self._check_manual_resume(self._mcp_resume)

    def test_web_manual_resume_only_launches_its_own_request(self) -> None:
        self._check_manual_resume(self._web_resume)

    def test_queued_resume_cannot_consume_a_later_interruption(self) -> None:
        self._allow_launch()

        def resume_elsewhere():
            if failed:
                with (patch.object(mcp_server, "_spawn_detached_daemon", side_effect=OSError("launch")),
                      self.assertRaisesRegex(OSError, "launch")):
                    self._mcp_resume()
            else:
                self.assertEqual(self._mcp_resume()["daemon_pid"], 4242)
                token = self.store.claim_run_execution(self.run_id)
                self.store.release_run_execution(self.run_id, token, cancelled=True)

        for failed in (False, True):
            with self.subTest(failed_to_launch=failed):
                self.store.pause_run(self.run_id, manual_request="Pause once")
                before = self._event_count("run_resumed")
                launches = len(self.seen)
                with self._during_schema_retry(resume_elsewhere), self.assertRaises(ActiveRunError):
                    self._mcp_resume()
                self.assertEqual(self._status(), "PAUSED")
                self.assertEqual(self._event_count("run_resumed"), before + 1)
                self.assertEqual(len(self.seen), launches if failed else launches + 1)
                self.assertEqual(self._mcp_resume()["daemon_pid"], 4242)

    def test_resume_wait_honors_a_new_user_pause_but_not_an_exit_receipt(self) -> None:
        self._allow_launch()

        def advance():
            if action == "pause":
                self.store.pause_run(self.run_id, manual_request="Keep paused")
            elif action in ("reject", "revise"):
                self.store.resolve_decision(self.run_id, action, decision_id=self._open())
            else:
                self.store.log_event(self.run_id, "run_paused", actor="engine")
                self.store.log_event(self.run_id, "limit_warning")

        sources = (self._cli_resolve, self._mcp_resume)
        cases = [(self._during_executor_exit, source) for source in (*sources, self._web_resume)]
        cases.extend((self._during_schema_retry, source) for source in sources)
        for during, resume in cases:
            for action in ("receipt", "pause", "reject", "revise"):
                pause_again = action != "receipt"
                with self.subTest(source=resume.__name__, during=during.__name__, action=action):
                    self.store.pause_run(self.run_id)
                    before = len(self.seen)
                    with during(advance):
                        if pause_again and resume != self._cli_resolve:
                            with self.assertRaises(ActiveRunError):
                                resume()
                        elif resume == self._cli_resolve:
                            self.assertEqual(resume(), 1 if pause_again else 0)
                        else:
                            self.assertEqual(resume()["daemon_pid"], 4242)
                    self.assertFalse(self.store.has_run_executor(self.run_id))
                    self.assertEqual(self._status(), "PAUSED" if pause_again else "RUNNING")
                    self.assertEqual(len(self.seen), before if pause_again else before + 1)
                    self.assertEqual(self._event_count("run_resumed"), len(self.seen))
                    if pause_again:
                        self.assertEqual(self._cli_resolve(), 0)
                        self.assertEqual(self.seen[before:], [False])

    def _check_manual_resume(self, resume) -> None:
        self._allow_launch()
        self._advance_run("approval")
        original = StateStore.resume_run

        def advance(store, *args, **kwargs):
            event = original(store, *args, **kwargs)
            if action == "stop":
                self.store.request_run_stop(self.run_id)
            elif action == "decision":
                self._open()
            else:
                self._advance_run(action)
            return event

        for action in ("pause", "approval", "decision", "stop"):
            with self.subTest(action=action):
                self.store.pause_run(self.run_id, manual_request="Pause")
                before = len(self.seen)
                try:
                    with patch.object(StateStore, "resume_run", advance), self.assertRaises(ActiveRunError):
                        resume()
                finally:
                    if action == "decision":
                        self.assertEqual(self._status(), "WAITING_HUMAN")
                        self.assertEqual(self._cli_resolve(resume=False), 0)
                self.assertEqual(len(self.seen), before)
                self.assertEqual(self._event_count("daemon_spawn_failed"), 0)
                if action == "approval":
                    self.assertEqual(self._cli_resolve(), 0)
                    self.assertEqual(len(self.seen), before + 1)
                elif action in ("pause", "stop"):
                    self.assertEqual(self._status(), "PAUSED")
                    self.assertEqual(self.store.is_stop_requested(self.run_id), action == "stop")

    def test_manual_resume_can_reopen_legacy_waits_without_approving_them(self) -> None:
        from vibebaton.schemas import MilestoneSpec, PlanDAG, TaskSpec, TaskStatus

        self._allow_launch()
        self.store.register_plan(self.run_id, PlanDAG("v1", "M", [
            MilestoneSpec("M", "Milestone", tasks=[TaskSpec("T", "Legacy")])]))
        self.store.update_task(self.run_id, "T", status=TaskStatus.WAITING_HUMAN)
        for resume in (self._mcp_resume, self._web_resume):
            self.store.pause_run(self.run_id)
            self.assertEqual(resume()["daemon_pid"], 4242)
            self.assertEqual(self.store.get_task(self.run_id, "T")["status"], "WAITING_HUMAN")
            self.assertEqual(self._event_count("human_decision"), 0)
        self.assertEqual(self.seen, [False, False])

    def test_failed_daemon_launch_does_not_leave_an_unowned_running_or_pending_run(self) -> None:
        self._allow_launch()
        self.store.pause_run(self.run_id)
        with patch.object(mcp_server, "_spawn_detached_daemon", side_effect=OSError("fixture launch error")):
            with self.assertRaises(OSError):
                self._mcp_resume()
            self.assertEqual(self._status(), "PAUSED")
            with all_ready_host(), self.assertRaises(OSError):
                self.mcp.dispatch_tool("baton_start", {"rfc_path": "00_RFC.md"})
        latest = self.store.get_latest_run()
        self.assertEqual(latest["status"], "FAILED")
        self.assertEqual(self.store.get_events(latest["id"])[-1]["kind"], "daemon_spawn_failed")

    def test_mcp_approval_waits_for_the_executor_that_asked_to_leave(self) -> None:
        self.store.update_run_status(self.run_id, RunStatus.WAITING_HUMAN, human_prompt="Decide")
        self._release_later()
        self.assertEqual(self._mcp_approve()["resumed_daemon_pid"], 4242)
        self.assertEqual(self.seen, [False])
        self.assertEqual(self._status(), "RUNNING")

    def test_cli_approval_waits_for_the_executor_that_asked_to_leave(self) -> None:
        self.store.update_run_status(self.run_id, RunStatus.WAITING_HUMAN, human_prompt="Decide")
        self._release_later()
        self.assertEqual(self._cli_resolve(), 0)
        self.assertEqual(self.seen, [False])
        self.assertEqual(self._status(), "RUNNING")

    def test_resume_and_approval_are_refused_while_the_executor_remains(self) -> None:
        with patch.object(mcp_server, "_EXECUTOR_EXIT_WAIT_SEC", 0.2):
            self.store.update_run_status(self.run_id, RunStatus.PAUSED)
            with self.assertRaises(ActiveRunError):
                self._mcp_resume()
            self.assertEqual(self._status(), "PAUSED")
            self.store.update_run_status(self.run_id, RunStatus.WAITING_HUMAN, human_prompt="Decide")
            with self.assertRaises(ActiveRunError):
                self._mcp_approve()
            with self.assertRaises(ActiveRunError):
                self._cli_resolve()
            self.assertEqual(self._status(), "WAITING_HUMAN")
        self.assertEqual(self.seen, [])

    def test_unknown_run_controls_do_not_claim_success_or_spawn(self) -> None:
        cases = (("baton_control", {"action": "pause"}), ("baton_control", {"action": "resume"}),
                 ("baton_resolve", {"decision": "approve"}))
        for name, args in cases:
            with self.subTest(args=args), self.assertRaisesRegex(ValueError, "not found"):
                self.mcp.dispatch_tool(name, {"run_id": "missing", **args})
        self.assertEqual(self.seen, [])

    def test_other_project_run_in_shared_store_cannot_be_controlled(self) -> None:
        other = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        foreign = self.store.create_run(other, other / "input.md")
        with self.assertRaisesRegex(ValueError, "not found"):
            self.mcp.dispatch_tool("baton_control", {"action": "pause", "run_id": foreign})
        self.assertEqual(self.store.get_run(foreign)["status"], "PENDING")

    def test_mcp_prebuilt_plan_is_resolved_in_the_selected_repo(self) -> None:
        self._allow_launch()
        plan = self.repo / "scope-plan.json"
        plan.write_text("{}", encoding="utf-8")
        with all_ready_host():
            result = self.mcp.dispatch_tool("baton_start", {"rfc_path": "00_RFC.md", "plan_path": plan.name})
            self.assertEqual(Path(self.store.get_run(result["run_id"])["plan_path"]), plan)
            with self.assertRaisesRegex(ValueError, "Plan file missing"):
                self.mcp.dispatch_tool("baton_start", {"rfc_path": "00_RFC.md", "plan_path": "missing-plan.json"})
        self.assertEqual(len(self.seen), 1)


if __name__ == "__main__":
    unittest.main()
