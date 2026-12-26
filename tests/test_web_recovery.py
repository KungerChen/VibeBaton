"""统一恢复窗口的 HTTP 契约，真实 SQLite 和临时 Git 仓库。"""

import json
import threading
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock, patch
from urllib.parse import urlencode

from tests.test_failure_diagnosis import verdict
from tests.test_failure_diagnosis_web import _RunServerCase
from vibebaton import web_server
from vibebaton.db import StateStore
from vibebaton.schemas import RunStatus


class _RecoveryCase(_RunServerCase):
    exec_error = True

    def setUp(self):
        self.setup_run(exec_error=self.exec_error)
        self.spawn = self.server.daemon_spawner = Mock(return_value=4242)
        self.workspace = dict(path=str(self.run.repo), generation=1)
        self.url = self.path.replace("/diagnosis", "/recovery")
        self.fake.reply = verdict("transient", {"kind": "retry"})

    def plan(self):
        query = urlencode({"expected_workspace": json.dumps(self.workspace)})
        code, plan = self.request("GET", self.url + "?" + query)
        self.assertEqual(code, 200, plan)
        self.assertEqual(set(plan), set("plan_id run_id state action can_execute problem preserved "
                                        "next_step authorization paths evidence cost".split()))
        return plan

    def submit(self, plan, **extra):
        return self.request("POST", self.url, {"expected_workspace": self.workspace,
                                              "plan_id": plan["plan_id"], **extra})


class RecoveryTests(_RecoveryCase):
    def test_worker_start_failure_does_not_block_the_next_diagnosis(self):
        start = threading.Thread.start

        def refuse_worker(thread):
            if thread.name.startswith(("diagnosis-", "recovery-")):
                raise RuntimeError("can't start new thread")
            return start(thread)

        plan = self.plan()
        with patch.object(threading.Thread, "start", refuse_worker):
            self.assertEqual(self.submit(plan)[0], 500)
            self.assertEqual(self.request("POST", self.path, {"locale": "zh"})[0], 500)
        self.assertEqual(self.run.kinds().count("recovery_accepted"), 1)
        self.assertEqual(self.run.kinds().count("failure_diagnosis_failed"), 2)
        self.assertEqual(self.fake.calls, [])
        self.spawn.assert_not_called()
        self.assertEqual(self.request("POST", self.path, {"locale": "zh"})[0], 202)
        entries = self.wait("diagnosis_3")["diagnoses"]
        self.assertEqual([(e["status"], e["reason"]) for e in entries],
                         [("failed", "interrupted")] * 2 + [("completed", None)])

    def test_skipped_diagnosis_does_not_accept_a_recovery(self):
        plan = self.plan()
        self.assertEqual(plan["action"], "diagnose")
        with patch("vibebaton.diagnosis.pick_diagnosis_target", return_value=None):
            status, response = self.submit(plan)
        self.assertEqual((status, response.get("code")), (409, "NO_READ_ONLY_TARGET"))
        self.assertEqual(self.run.kinds().count("failure_diagnosis_skipped"), 1)
        self.assertNotIn("recovery_accepted", self.run.kinds())
        self.assertNotIn("failure_diagnosis_started", self.run.kinds())
        self.assertEqual(self.fake.calls, [])
        self.spawn.assert_not_called()

    def test_delegate_once_then_wait_for_actual_dispatch(self):
        self.assertIn("_post_run_recovery", web_server._LOCAL_DESKTOP_ONLY_HANDLERS)
        self.assertNotIn("_get_run_recovery", web_server._LOCAL_DESKTOP_ONLY_HANDLERS)
        for name in ("_get_run_recovery", "_post_run_recovery"):
            self.assertIn(name, web_server._SELF_GUARDED_WORKSPACE_HANDLERS)
        diagnosed, finish, dispatched = (threading.Event() for _ in range(3))
        self.addCleanup(finish.set)
        self.fake.write = lambda _: diagnosed.set() or self.assertTrue(finish.wait(120))
        self.spawn.side_effect = lambda *_: dispatched.set() or 4242
        before = self.run.kinds()
        plan = self.plan()
        self.assertEqual(self.run.kinds(), before)
        self.assertEqual(plan["action"], "diagnose")
        with ThreadPoolExecutor(2) as pool:
            responses = list(pool.map(self.submit, [plan, plan]))
        self.assertEqual(sorted(status for status, _ in responses), [200, 409])
        self.assertTrue(diagnosed.wait(120), self.run.kinds())
        self.assertEqual(self.run.kinds().count("recovery_accepted"), 1)
        other = self.run.repo / "other"
        other.mkdir()
        with self.server.config_lock:
            self.server.repo_path, self.server.store = other, StateStore(other / "state.sqlite")
            self.server.workspace_generation = 2
        try:
            finish.set()
            self.assertTrue(dispatched.wait(120), self.run.kinds())
            self.assertIsNone(self.server.store.get_run(self.run.run_id))
        finally:
            with self.server.config_lock:
                self.server.repo_path, self.server.store = self.run.repo, self.run.store
                self.server.workspace_generation = self.workspace["generation"] = 3
        self.assertEqual(len(self.fake.calls), 1)
        self.assertEqual(self.run.kinds().count("failure_retried"), 1)
        self.assertEqual(self.plan()["state"], "waiting")
        self.assertEqual(self.submit(plan)[0], 409)
        self.assertFalse(self.plan()["can_execute"])
        self.spawn.assert_called_once_with(self.run.repo, self.config_path, self.run.run_id)
        self.run.store.log_event(self.run.run_id, "role_invoked", task_id="T1")
        self.assertEqual(self.plan()["state"], "resumed")

    def test_preview_and_diagnosis_use_the_same_event_snapshot(self):
        self.diagnose()
        read = StateStore.get_events
        before = self.run.store.get_events(self.run.run_id, limit=-1)
        self.assertEqual(before[-1]["kind"], "failure_diagnosis_completed")

        # The worker completes just after the first full read. Later reads see the completed diagnosis.
        def finish_after_read(store, run_id, task_id=None, limit=100):
            if before and run_id == self.run.run_id and task_id is None and limit == -1:
                snapshot = before[:-1]
                before.clear()
                return snapshot
            return read(store, run_id, task_id, limit)

        with patch.object(StateStore, "get_events", finish_after_read):
            waiting = self.plan()
        self.assertEqual(waiting["state"], "waiting")
        self.assertFalse(waiting["can_execute"])
        self.assertEqual(self.plan()["action"], "retry")
        self.assertEqual(self.submit(waiting)[0], 409)
        self.spawn.assert_not_called()

    def test_preview_and_admission_bind_identity_and_state(self):
        self.diagnose()
        plan = self.plan()
        self.assertEqual(plan["action"], "retry")
        self.assertEqual(self.submit(plan, retry_model="fake")[0], 400)
        self.assertEqual(self.submit(plan, expected_workspace={**self.workspace, "generation": 2})[0], 409)
        self.run.store.log_event(self.run.run_id, "limit_reached")
        self.assertEqual(self.submit(plan)[0], 409)
        self.assertFalse(self.plan()["can_execute"])
        self.spawn.assert_not_called()

    def test_recovery_cannot_launch_for_a_newer_resume(self):
        self.diagnose()
        other = StateStore(self.run.store.db_path)
        launch = web_server._launch_resolved

        def interleave(server, rid, **kwargs):
            other.pause_run(rid, "Pause", manual_request="pause")
            other.resume_run(rid, manual_request="continue")
            return launch(server, rid, **kwargs)

        with patch.object(web_server, "_launch_resolved", side_effect=interleave):
            code, view = self.submit(self.plan())
        self.assertEqual((code, view["state"]), (409, "blocked"))
        self.assertEqual(other.get_run(self.run.run_id)["status"], RunStatus.RUNNING)
        self.spawn.assert_not_called()
        self.assertNotIn("recovery_dispatched", self.run.kinds())

    def test_failed_spawn_resumes_without_resetting_tasks_twice(self):
        self.diagnose()
        self.spawn.side_effect = [OSError("offline"), 4242]
        self.assertEqual(self.submit(self.plan())[1]["state"], "blocked")
        resume = self.plan()
        self.assertEqual(resume["action"], "resume")
        self.assertEqual(self.submit(resume)[0], 200)
        self.assertEqual(self.run.kinds().count("failure_retried"), 1)
        self.assertEqual(self.spawn.call_count, 2)
        self.run.store.update_run_status(self.run.run_id, RunStatus.PAUSED)
        self.run.store.log_event(self.run.run_id, "run_paused", actor="human")
        self.assertFalse(self.plan()["can_execute"])

    def test_retry_interrupted_between_commit_and_spawn_is_resumable_after_grace(self):
        rid, store = self.run.run_id, self.run.store
        store.retry_failed_run(rid, resume_message="Retry committed")
        self.assertEqual(self.plan()["state"], "waiting")
        with store._connect() as conn:
            conn.execute("UPDATE events SET created_at=created_at-31 WHERE run_id=? AND kind='run_resumed'", (rid,))
        plan = self.plan()
        self.assertEqual((plan["state"], plan["action"]), ("ready", "resume"))
        self.assertEqual(self.submit(plan)[0], 200)
        self.assertEqual(self.submit(plan)[0], 409)
        self.assertEqual(self.run.kinds().count("failure_retried"), 1)
        self.spawn.assert_called_once()

    def test_dead_executor_is_only_reaped_on_submit(self):
        rid, store = self.run.run_id, self.run.store
        store.retry_failed_run(rid, resume_message="模拟执行者已接管的重试")
        with store._connect() as conn:
            conn.execute("INSERT INTO run_execution_locks VALUES (?, 'pid:0:0:dead')", (rid,))
        plan = self.plan()
        self.assertEqual(plan["action"], "resume")
        self.assertNotIn("executor_recovered", self.run.kinds())
        self.assertEqual(self.submit(plan)[0], 200)
        self.assertIn("executor_recovered", self.run.kinds())
        self.spawn.assert_called_once()


class ScopeTests(_RecoveryCase):
    exec_error = False

    def test_scoped_retry_requires_original_permission_and_current_configuration(self):
        self.fake.reply = verdict()
        self.diagnose()
        blocked = self.plan()
        self.assertFalse(blocked["can_execute"])
        self.assertEqual(blocked["paths"], ["tests/test_api.py"])
        with self.config_path.open("a", encoding="utf-8") as config:
            config.write("\n[diagnosis]\nauto_apply = true\n")
        self.server.loader.reload(force=True)
        self.assertEqual(self.submit(blocked)[0], 409)
        self.assertEqual(self.submit(self.plan())[0], 200)
        self.assertEqual(self.run.kinds().count("failure_retried"), 1)
        self.spawn.assert_called_once()
