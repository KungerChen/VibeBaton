"""Phase 25 M2: GET and PUT /api/runs/{id}/node-models over a real SQLite run.

A PUT appends one node_model_updated event, checked and written in one transaction. Readiness is
a fixed snapshot of the fixture configuration, so no host CLI or network is consulted.
"""

from __future__ import annotations

import json
import threading
import unittest
from typing import Any
from unittest.mock import patch

from tests.lineage_fixtures import LineageFixture
from tests.readiness_fixtures import make_readiness_snapshot
from tests.test_failure_diagnosis_web import _ServerCase
from vibebaton import diagnosis, scene_mode, web_server
from vibebaton.db import StateStore
from vibebaton.schemas import MilestoneSpec, PlanDAG, RunStatus, TaskSpec, TaskStatus

CONFIG = """\
[daemon]
prevent_sleep_windows = false

[notifications]
enabled = false

[pricing]
auto_sync = false

[providers.codex_sub]
command = ["codex", "exec", "--model", "{model_name}", "-c", "model_reasoning_effort={effort}", "-c", "service_tier={speed}", "-o", "{output_file}", "-"]

[providers.agy_sub]
command = ["agy", "--model", "{model_name}", "--effort", "{effort}"]

[providers.dsh_deepseek]
type = "http"
base_url = "https://example.invalid/v1"
api_key_env = "DEEPSEEK_API_KEY"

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
model = "gpt-6.2-sol@high"
"""
CODEX = "codex_sub:gpt-6.2-sol@high"
AGY = "agy_sub:gemini-4-carbon@medium"
HTTP = "dsh_deepseek:deepseek-v4-pro@high"


class NodeModelsApiCase(_ServerCase):
    def setUp(self) -> None:
        self.fixture = self.enterContext(LineageFixture())
        self.repo = self.fixture.repo.resolve()
        self.start_server(self.repo)
        self.store = self.fixture.open_db()
        self.server.store = self.store
        self.config_path.write_text(CONFIG, encoding="utf-8")
        self.cfg = self.server.loader.reload(force=True)
        self.readiness = self.enterContext(patch.object(
            web_server._CanvasRequestHandler, "_readiness", return_value=make_readiness_snapshot(self.cfg),
        ))
        rfc = self.fixture.root / "rfc.md"
        rfc.write_text("# Node models\n", encoding="utf-8")
        self.run_id = self.store.create_run(self.repo, rfc)
        self.store.register_plan(self.run_id, PlanDAG("v1", "M", [
            MilestoneSpec("M1", "First", tasks=[TaskSpec("M1-T1", "Build"), TaskSpec("M1-T2", "Test")]),
            MilestoneSpec("M2", "Second", tasks=[TaskSpec("M2-T1", "Ship")]),
        ]))
        self.store.update_run_status(self.run_id, RunStatus.RUNNING)

    @property
    def path(self) -> str:
        return f"/api/runs/{self.run_id}/node-models"

    def put(self, body: Any) -> tuple[int, dict[str, Any]]:
        return self.request("PUT", self.path, body)

    def put_task(self, task_id: str = "M1-T1", execute: str | None = None, review: str | None = None) -> tuple[int, Any]:
        return self.put({"node_kind": "task", "target_id": task_id, "execute_model": execute, "review_model": review})

    def put_milestone(self, milestone_id: str = "M1", review: str | None = None, fix: str | None = None) -> tuple[int, Any]:
        return self.put({"node_kind": "milestone", "target_id": milestone_id, "review_model": review, "fix_model": fix})

    def node_events(self) -> list[dict[str, Any]]:
        return [event for event in self.store.get_events(self.run_id, limit=-1) if event["kind"] == "node_model_updated"]

    def assert_rejected(self, result: tuple[int, Any], status: int, code: str) -> None:
        self.assertEqual(result[0], status, result[1])
        self.assertEqual(result[1]["code"], code)
        self.assertIsInstance(result[1]["error"], str)

    def tables(self) -> dict[str, list[tuple[Any, ...]]]:
        with self.store._connect() as conn:
            return {
                table: [tuple(row) for row in conn.execute(f"SELECT * FROM {table} ORDER BY rowid")]
                for table in ("events", "runs", "tasks", "milestones", "run_execution_locks")
            }


class NodeModelsReadTests(NodeModelsApiCase):
    def test_get_lists_every_node_with_its_choice_and_the_options(self) -> None:
        status, body = self.request("GET", self.path)
        self.assertEqual(status, 200, body)
        self.assertEqual(set(body), {"run_id", "editable", "tasks", "milestones", "options"})
        self.assertEqual((body["run_id"], body["editable"]), (self.run_id, True))
        self.assertEqual(body["tasks"], [
            {"id": task_id, "title": title, "milestone_id": milestone_id, "status": "PENDING", "editable": True,
             "execute_model": None, "review_model": None}
            for task_id, title, milestone_id in (("M1-T1", "Build", "M1"), ("M1-T2", "Test", "M1"), ("M2-T1", "Ship", "M2"))
        ])
        self.assertEqual(body["milestones"], [
            {"id": "M1", "title": "First", "status": "PENDING", "editable": True, "review_model": None, "fix_model": None},
            {"id": "M2", "title": "Second", "status": "PENDING", "editable": True, "review_model": None, "fix_model": None},
        ])
        review = scene_mode.target_options(make_readiness_snapshot(self.cfg))
        self.assertIn("dsh_deepseek", {option["provider"] for option in review})
        self.assertEqual(body["options"], {
            "execute": [option for option in review if option["provider"] != "dsh_deepseek"], "review": review,
        })
        # The cached scan is enough: the route never forces a rescan.
        self.assertEqual(self.readiness.call_count, 1)
        self.assertNotIn("force_refresh", self.readiness.call_args.kwargs)

    def test_get_reads_only_choices_and_launch_selections(self) -> None:
        def choose(execute: object, review: object = None) -> tuple[str, dict[str, Any]]:
            return "node_model_updated", {
                "node_kind": "task", "target_id": "M1-T1", "execute_model": execute, "review_model": review}

        milestone = {"node_kind": "milestone", "target_id": "M1", "review_model": AGY, "fix_model": CODEX}
        for entries, chosen, metered in (
            ([choose(AGY), choose(CODEX, AGY), choose(7), ("node_model_updated", milestone),  # 7 is no model
              ("node_model_updated", {**milestone, "node_kind": []}),
              ("node_model_updated", {**milestone, "target_id": {}}),
              ("guided_launch_selection", {"subscription_only": False}),
              ("guided_launch_selection", {"subscription_only": True})], [CODEX, AGY], False),
            ([choose(None), ("guided_launch_selection", {})], [None, None], True),  # cleared, back to the configuration
        ):
            for kind, payload in entries:
                self.store.log_event(self.run_id, kind, payload=payload)
                self.store.log_event(self.run_id, "gate_progress", message="Still running")
            expected_ids = [event["id"] for event in self.node_events()]
            with self.subTest(chosen=chosen), patch.object(StateStore, "get_events", side_effect=AssertionError("full history")):
                with patch.object(diagnosis, "_payload", wraps=diagnosis._payload) as decode:
                    status, body = self.request("GET", self.path)
                self.assertCountEqual([call.args[0]["id"] for call in decode.call_args_list], expected_ids)
                self.assertEqual(status, 200, body)
                self.assertEqual([body["tasks"][0][key] for key in ("execute_model", "review_model")], chosen)
                self.assertEqual([body["milestones"][0][key] for key in ("review_model", "fix_model")], [AGY, CODEX])
                self.assertEqual("dsh_deepseek" in {option["provider"] for option in body["options"]["review"]}, metered)

    def test_a_run_still_planning_has_no_nodes(self) -> None:
        rfc = self.fixture.root / "rfc.md"
        self.run_id = self.store.create_run(self.repo, rfc, run_id="run-planning-000001")
        status, body = self.request("GET", self.path)
        self.assertEqual(status, 200, body)
        self.assertEqual((body["tasks"], body["milestones"]), ([], []))

    def test_unknown_run_is_404_for_both_methods(self) -> None:
        self.run_id = "run-unknown-000001"
        self.assertEqual(self.request("GET", self.path)[0], 404)
        self.assertEqual(self.put_task(execute=CODEX)[0], 404)
        self.assert_rejected(self.put({"node_kind": "task", "target_id": "M1-T1"}), 400, "invalid_request")

    def test_get_is_read_only_even_with_a_dead_executor_lock(self) -> None:
        self.store.update_task(self.run_id, "M1-T1", status=TaskStatus.RUNNING)
        with self.store._connect() as conn:
            conn.execute("INSERT INTO run_execution_locks (run_id, token) VALUES (?, 'dead-executor')", (self.run_id,))
        before = self.tables()
        with patch("vibebaton.db._is_lock_token_alive", return_value=False):
            status, body = self.request("GET", self.path)
            self.assertEqual(status, 200, body)
            self.assertEqual(self.tables(), before)
        self.assertEqual(body["tasks"][0]["status"], "RUNNING")
        self.assertFalse(body["tasks"][0]["editable"])


class NodeModelsWriteTests(NodeModelsApiCase):
    def test_a_pending_task_records_its_choice_and_get_returns_it(self) -> None:
        status, body = self.put_task(execute=CODEX)
        self.assertEqual(status, 200, body)
        # One cached snapshot serves both the checks and the response.
        self.assertEqual(self.readiness.call_count, 1)
        self.assertNotIn("force_refresh", self.readiness.call_args.kwargs)
        self.assertEqual(body, self.request("GET", self.path)[1])
        self.assertEqual(body["tasks"][0]["execute_model"], CODEX)
        self.assertIsNone(body["tasks"][0]["review_model"])
        [event] = self.node_events()
        self.assertEqual(
            (event["task_id"], event["milestone_id"], event["actor"], event["message"]),
            ("M1-T1", "M1", "human", f"M1-T1 execute model set to {CODEX}"),
        )
        self.assertEqual(json.loads(event["payload_json"]), {
            "node_kind": "task", "target_id": "M1-T1", "execute_model": CODEX, "review_model": None,
        })

    def test_a_milestone_records_its_choice_and_two_nulls_reset_it(self) -> None:
        self.assertEqual(self.put_milestone(review=AGY, fix=CODEX)[0], 200)
        status, body = self.put_milestone()
        self.assertEqual(status, 200, body)
        self.assertEqual((body["milestones"][0]["review_model"], body["milestones"][0]["fix_model"]), (None, None))
        first, reset = self.node_events()
        self.assertEqual((first["task_id"], first["milestone_id"]), (None, "M1"))
        self.assertEqual(first["message"], f"M1 review model set to {AGY}, fix model set to {CODEX}")
        self.assertEqual(json.loads(first["payload_json"]), {
            "node_kind": "milestone", "target_id": "M1", "review_model": AGY, "fix_model": CODEX,
        })
        self.assertEqual(reset["message"], "M1 models reset to defaults")
        self.assertEqual(json.loads(reset["payload_json"]), {
            "node_kind": "milestone", "target_id": "M1", "review_model": None, "fix_model": None,
        })

    def test_an_identical_write_is_appended_again(self) -> None:
        self.assertEqual(self.put_task(review=AGY)[0], 200)
        self.assertEqual(self.put_task(review=AGY)[0], 200)
        self.assertEqual(len(self.node_events()), 2)

    def test_task_and_milestone_states_that_cannot_change(self) -> None:
        for status in (TaskStatus.RUNNING, TaskStatus.PASSED, TaskStatus.WAITING_HUMAN, TaskStatus.FAILED):
            with self.subTest(task=status):
                self.store.update_task(self.run_id, "M1-T1", status=status)
                self.assert_rejected(self.put_task(execute=CODEX), 409, "NODE_NOT_EDITABLE")
        self.store.update_milestone(self.run_id, "M1", TaskStatus.RUNNING)
        self.assertEqual(self.put_milestone(review=AGY)[0], 200)
        for status in (TaskStatus.PASSED, TaskStatus.FAILED, TaskStatus.SKIPPED):
            with self.subTest(milestone=status):
                if status == TaskStatus.PASSED:
                    with self.store._connect() as conn:
                        conn.execute("UPDATE milestones SET status = ? WHERE run_id = ? AND id = ?",
                                     (status.value, self.run_id, "M1"))
                else:
                    self.store.update_milestone(self.run_id, "M1", status)
                self.assert_rejected(self.put_milestone(review=AGY), 409, "NODE_NOT_EDITABLE")
        self.assertEqual(len(self.node_events()), 1)
        status, body = self.request("GET", self.path)
        self.assertEqual([task["editable"] for task in body["tasks"]], [False, True, True])
        self.assertEqual([milestone["editable"] for milestone in body["milestones"]], [False, True])

    def test_run_states(self) -> None:
        for status in (RunStatus.FAILED, RunStatus.PAUSED, RunStatus.WAITING_HUMAN):
            with self.subTest(run=status):
                self.store.update_run_status(self.run_id, status)
                self.assertEqual(self.put_task(execute=CODEX)[0], 200)
        written = len(self.node_events())
        for status, code in ((RunStatus.COMPLETED, "RUN_STALE"), (RunStatus.SUPERSEDED, "RUN_SUPERSEDED")):
            with self.subTest(run=status):
                with self.store._connect() as conn:
                    conn.execute("UPDATE runs SET status = ? WHERE id = ?", (status.value, self.run_id))
                self.assert_rejected(self.put_task(execute=CODEX), 409, code)
                body = self.request("GET", self.path)[1]
                self.assertFalse(body["editable"])
                self.assertFalse(any(node["editable"] for node in body["tasks"] + body["milestones"]))
        self.assertEqual(len(self.node_events()), written)

    def test_archive_keeps_choices_visible_and_blocks_edits_until_restore(self) -> None:
        self.store.update_run_status(self.run_id, RunStatus.PAUSED)
        self.assertEqual(self.put_task(execute=CODEX)[0], 200)
        self.store.archive_run(self.run_id)
        before = self.tables()
        status, body = self.request("GET", self.path)
        self.assertEqual((status, body["tasks"][0]["execute_model"]), (200, CODEX))
        self.assertFalse(body["editable"])
        self.assertFalse(any(node["editable"] for node in body["tasks"] + body["milestones"]))
        self.assert_rejected(self.put_task(), 409, "RUN_STALE")
        self.assert_rejected(self.put_milestone(review=AGY), 409, "RUN_STALE")
        self.assertEqual(self.tables(), before)
        self.store.unarchive_run(self.run_id)
        self.assertEqual(self.put_task()[0], 200)
        self.assertEqual(self.put_milestone(review=AGY)[0], 200)

    def test_model_checks_and_their_codes(self) -> None:
        cases = [
            ({"execute": "codex_sub"}, 400, "invalid_model"),
            ({"execute": "codex_sub:gpt 6.2-sol"}, 400, "invalid_model"),
            ({"execute": " codex_sub:gpt-6.2-sol@high "}, 400, "invalid_model"),
            ({"review": "agy_sub:gemini-4-carbon@medium\n"}, 400, "invalid_model"),
            ({"execute": "codex_sub:" + "x" * 256}, 400, "invalid_model"),
            ({"execute": "codex_sub:gpt-6.2-sol@"}, 400, "invalid_model"),
            ({"execute": "unknown:model"}, 400, "unknown_provider"),
            ({"execute": HTTP}, 400, "http_provider_cannot_edit"),
            ({"execute": "codex_sub:not-in-the-catalog@high"}, 400, "invalid_model"),
            ({"execute": "codex_sub:gpt-6.2-sol@ultra"}, 400, "invalid_model"),
            ({"review": "agy_sub:gemini-4-carbon@high+fast"}, 400, "invalid_model"),
            ({"execute": "codex_sub:gpt-6.2-sol@high+"}, 400, "invalid_model"),
            ({"execute": "codex_sub:gpt-6.2-sol@high+fa/st"}, 400, "invalid_model"),
        ]
        for models, status, code in cases:
            with self.subTest(models=models):
                self.assert_rejected(self.put_task(**models), status, code)
        self.assert_rejected(self.put_milestone(fix=HTTP), 400, "http_provider_cannot_edit")
        self.assertEqual(self.node_events(), [])

        for result in (
            self.put_task(execute="codex_sub:gpt-6.2-sol@high+fast", review=HTTP),
            self.put_task("M1-T2", execute="codex_sub:gpt-6.2-sol", review="agy_sub:gemini-4-neon@low"),
            self.put_milestone(review=HTTP, fix=CODEX),
        ):
            self.assertEqual(result[0], 200, result[1])
        self.assertEqual(len(self.node_events()), 3)

    def test_an_unready_provider_is_409(self) -> None:
        self.readiness.return_value = make_readiness_snapshot(self.cfg, not_ready={"agy_sub"})
        self.assert_rejected(self.put_task(review=AGY), 409, "PROVIDER_NOT_READY")
        self.assert_rejected(self.put_milestone(review=AGY), 409, "PROVIDER_NOT_READY")
        # Form errors come first, then readiness, then the catalog checks.
        self.assert_rejected(self.put_task(execute="codex_sub", review=AGY), 400, "invalid_model")
        self.assert_rejected(self.put_task(execute="codex_sub:not-in-the-catalog", review=AGY), 409, "PROVIDER_NOT_READY")
        self.assertEqual(self.node_events(), [])

    def test_an_unchanged_choice_is_kept_even_when_its_provider_is_not_ready(self) -> None:
        self.assertEqual(self.put_task(review=AGY)[0], 200)
        self.readiness.return_value = make_readiness_snapshot(self.cfg, not_ready={"agy_sub"})
        status, body = self.put_task(execute=CODEX, review=AGY)
        self.assertEqual(status, 200, body)
        self.assertEqual(json.loads(self.node_events()[-1]["payload_json"]), {
            "node_kind": "task", "target_id": "M1-T1", "execute_model": CODEX, "review_model": AGY,
        })
        self.assertEqual((body["tasks"][0]["execute_model"], body["tasks"][0]["review_model"]), (CODEX, AGY))

    def test_malformed_bodies_are_400_invalid_request(self) -> None:
        task = {"node_kind": "task", "target_id": "M1-T1", "execute_model": None, "review_model": None}
        for body in (
            {key: value for key, value in task.items() if key != "review_model"},
            {**task, "fix_model": None},
            {**task, "note": "extra"},
            {**task, "execute_model": 3},
            {**task, "review_model": ["agy_sub:gemini-4-carbon"]},
            {**task, "node_kind": "stage"},
            {**task, "target_id": 5},
            {**task, "target_id": ""},
            {"node_kind": "milestone", "target_id": "M1", "review_model": None, "execute_model": None},
            {**task, "expected_workspace": "elsewhere"},
            [task],
        ):
            with self.subTest(body=body):
                self.assert_rejected(self.put(body), 400, "invalid_request")
        self.assertEqual(self.node_events(), [])

    def test_body_workspace_binding(self) -> None:
        here = {"path": str(self.server.repo_path), "generation": self.server.workspace_generation}
        task = {"node_kind": "task", "target_id": "M1-T1", "execute_model": CODEX, "review_model": None}
        self.assert_rejected(self.put({**task, "expected_workspace": {**here, "path": str(self.fixture.root)}}),
                             409, "WORKSPACE_CHANGED")
        self.assertEqual(self.put({**task, "expected_workspace": here})[0], 200)
        self.assertEqual(len(self.node_events()), 1)

    def test_unknown_node_is_404_after_the_model_checks(self) -> None:
        self.assertEqual(self.put_task("M9-T9", execute=CODEX)[0], 404)
        self.assertEqual(self.put_milestone("M9", review=AGY)[0], 404)
        self.assert_rejected(self.put_task("M9-T9", execute="codex_sub"), 400, "invalid_model")
        self.assertEqual(self.node_events(), [])

    def test_a_write_before_dispatch_counts_and_one_after_dispatch_is_refused(self) -> None:
        self.assertEqual(self.put_task(execute=CODEX)[0], 200)
        self.assertTrue(self.store.try_dispatch_task(self.run_id, "M1-T1"))
        self.assert_rejected(self.put_task(execute=AGY), 409, "NODE_NOT_EDITABLE")
        [event] = self.node_events()
        self.assertEqual(json.loads(event["payload_json"])["execute_model"], CODEX)

    def test_a_dead_executor_lock_is_left_for_the_recovery_path(self) -> None:
        self.store.update_task(self.run_id, "M1-T1", status=TaskStatus.RUNNING)
        with self.store._connect() as conn:
            conn.execute("INSERT INTO run_execution_locks (run_id, token) VALUES (?, 'dead-executor')", (self.run_id,))
        before = self.tables()
        with patch("vibebaton.db._is_lock_token_alive", return_value=False):
            self.assert_rejected(self.put_task(execute=CODEX), 409, "NODE_NOT_EDITABLE")
        self.assertEqual(self.tables(), before)

    def test_put_waits_for_the_launch_lock_without_expected_workspace(self) -> None:
        results: list[tuple[int, Any]] = []
        with self.server._launch_lock:
            writer = threading.Thread(target=lambda: results.append(self.put_task(execute=CODEX)))
            writer.start()
            writer.join(timeout=1.0)
            self.assertTrue(writer.is_alive())
            self.assertEqual(self.node_events(), [])
        writer.join(timeout=30)
        self.assertEqual(results[0][0], 200, results)

    def test_a_run_waiting_for_plan_signoff_accepts_choices(self) -> None:
        self.assertEqual(self.store.wait_for_plan_signoff(self.run_id, "The plan is ready."), "opened")
        self.assertEqual(self.store.get_run(self.run_id)["status"], RunStatus.WAITING_HUMAN.value)
        self.assertEqual(self.put_task(execute=CODEX)[0], 200)
        self.assertEqual(self.put_milestone("M2", review=AGY)[0], 200)
        [decision] = self.store.list_open_decisions(self.run_id)
        self.assertEqual(decision["decision_kind"], "plan_signoff")

    def test_opencode_cli_channel_qualified_models_round_trip(self) -> None:
        from vibebaton import cli_runner, model_catalog

        opencode_cfg = CONFIG + """
[providers.opencode_cli]
command = ["opencode", "run", "--auto", "--model", "{opencode_model}", "--format", "json", "--thinking", "--archived"]
"""
        self.config_path.write_text(opencode_cfg, encoding="utf-8")
        self.cfg = self.server.loader.reload(force=True)
        extra_entries = [
            {
                "id": "opencode-go/deepseek-v4.1-flash",
                "label": "OpenCode Go · DeepSeek V4.1 Flash",
                "family": "deepseek",
                "providers": ["opencode_cli"],
                "provider_listed": [],
                "status": "synced",
                "cost_tier": "eco",
                "rank": 50,
                "efforts": ["low", "high", "max"],
                "default_effort": "high",
                "provider_efforts": {"opencode_cli": ["low", "high", "max"]},
                "effort_sources": {"opencode_cli": "opencode_api"},
            },
            {
                "id": "opencode/gpt-6.1-sol",
                "label": "OpenCode API · GPT-6.1 Sol",
                "family": "openai",
                "providers": ["opencode_cli"],
                "provider_listed": [],
                "status": "synced",
                "cost_tier": "standard",
                "rank": 50,
                "efforts": ["low", "high", "max"],
                "default_effort": "high",
                "provider_efforts": {"opencode_cli": ["low", "high", "max"]},
                "effort_sources": {"opencode_cli": "opencode_api"},
            },
            {
                "id": "opencode/big-pickle",
                "label": "OpenCode Free · Big Pickle",
                "family": "opencode",
                "providers": ["opencode_cli"],
                "provider_listed": [],
                "status": "synced",
                "cost_tier": "eco",
                "rank": 50,
                "efforts": [],
                "default_effort": "",
                "provider_efforts": {"opencode_cli": []},
                "effort_sources": {"opencode_cli": "opencode_api"},
            },
        ]
        base_catalog = model_catalog.ensure_resolved(model_catalog.BUNDLED_MODELS)
        base_snapshot = make_readiness_snapshot(self.cfg)
        snapshot = type(base_snapshot)(
            providers=base_snapshot.providers,
            catalog=tuple([*base_catalog, *extra_entries]),
        )
        self.readiness.return_value = snapshot

        status, body = self.request("GET", self.path)
        self.assertEqual(status, 200, body)
        for slot, expected in (("execute", [
                "opencode-go/deepseek-v4.1-flash",
                "opencode/gpt-6.1-sol",
                "opencode/big-pickle",
        ]), ("review", [])):  # the engine never starts a review with this command
            oc_ids = [opt["model"] for opt in body["options"][slot] if opt["provider"] == "opencode_cli"]
            self.assertEqual(oc_ids, expected)

        for spec, expected_cli_model in (
            ("opencode_cli:opencode-go/deepseek-v4.1-flash@high", "opencode-go/deepseek-v4.1-flash#high"),
            ("opencode_cli:opencode/gpt-6.1-sol@max", "opencode/gpt-6.1-sol#max"),
            ("opencode_cli:opencode/big-pickle", "opencode/big-pickle"),
        ):
            with self.subTest(spec=spec):
                status, body = self.put_task(execute=spec)
                self.assertEqual(status, 200, body)
                self.assertEqual(body["tasks"][0]["execute_model"], spec)
                rendered = cli_runner.format_command_template(
                    self.cfg.providers["opencode_cli"].command,
                    model=spec.partition(":")[2],
                    workdir=self.repo,
                    prompt_file=self.repo / "p.md",
                    output_file=self.repo / "o.json",
                )
                self.assertEqual(rendered[4], expected_cli_model)


if __name__ == "__main__":
    unittest.main()
