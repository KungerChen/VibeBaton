"""Blocked counts of an open decision (Phase 26 M1).

``blocking.blocked_scope`` is a pure function over the run's task and milestone rows. The run
snapshot carries it per open decision as ``decision_blocking``; every inbox item carries it as
``blocked``. The API cases use a real SQLite run behind a loopback server.
"""

from __future__ import annotations

import ast
import copy
import json
import sys
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

# The editable install may point to the main checkout, not this worktree.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from tests.test_guided_api import GuidedApiTestCase
from vibebaton import blocking
from vibebaton.blocking import blocked_scope
from vibebaton.report import derive_inbox
from vibebaton.schemas import MilestoneSpec, PlanDAG, RunStatus, TaskSpec, TaskStatus

ZERO = {"in_milestone": 0, "later_milestones": 0, "later_tasks": 0}


def task(task_id: str, milestone_id: str, status: str = "PENDING", depends_on: list[str] | None = None,
         **extra: Any) -> dict[str, Any]:
    """A task row as the state store returns it: the dependencies live in ``spec_json``."""
    return {"id": task_id, "milestone_id": milestone_id, "status": status,
            "spec_json": json.dumps({"id": task_id, "depends_on": depends_on or []}), **extra}


def milestone(milestone_id: str, idx: int, status: str = "PENDING") -> dict[str, Any]:
    return {"id": milestone_id, "idx": idx, "status": status}


def chain(a: str = "PENDING", b: str = "PENDING", c: str = "PENDING", d: str = "PENDING") -> list[dict[str, Any]]:
    """M1: B depends on A, C depends on B, D stands alone. M2 and M3 follow."""
    return [
        task("A", "M1", a), task("B", "M1", b, ["A"]), task("C", "M1", c, ["B"]), task("D", "M1", d),
        task("E", "M2"), task("F", "M2", "PASSED"), task("G", "M3"), task("H", "M3"),
    ]


MILESTONES = [milestone("M1", 0, "RUNNING"), milestone("M2", 1), milestone("M3", 2)]


class BlockedScopeTests(unittest.TestCase):
    def scope(self, tasks: list[dict[str, Any]], milestones: list[dict[str, Any]] | None = None, *,
              task_id: str | None = None, milestone_id: str | None = None) -> dict[str, int]:
        return blocked_scope(tasks, MILESTONES if milestones is None else milestones,
                             task_id=task_id, milestone_id=milestone_id)

    def test_task_counts_itself_and_its_transitive_dependents(self) -> None:
        later = {"later_milestones": 2, "later_tasks": 3}
        self.assertEqual(self.scope(chain(), task_id="A", milestone_id="M1"), {"in_milestone": 3, **later})
        self.assertEqual(self.scope(chain(a="PASSED"), task_id="B", milestone_id="M1"), {"in_milestone": 2, **later})
        self.assertEqual(self.scope(chain(), task_id="D", milestone_id="M1"), {"in_milestone": 1, **later})

    def test_finished_tasks_are_not_counted(self) -> None:
        for done in ("PASSED", "SKIPPED"):
            with self.subTest(done=done):
                self.assertEqual(self.scope(chain(c=done), task_id="A")["in_milestone"], 2)
                # A finished task in the middle still passes the block on to what depends on it.
                self.assertEqual(self.scope(chain(b=done), task_id="A")["in_milestone"], 2)
                # The decision's own task counts only while it is unfinished.
                self.assertEqual(self.scope(chain(a=done), task_id="A")["in_milestone"], 2)
                self.assertEqual(self.scope(chain(d=done), task_id="D")["in_milestone"], 0)

    def test_dependencies_across_milestones_are_ignored(self) -> None:
        tasks = [
            task("A", "M1"), task("B", "M1", depends_on=["A"]),
            # Same milestone as nothing in M1: the scheduler never waits across milestones.
            task("E", "M2", depends_on=["A"]), task("F", "M2", depends_on=["E"]),
        ]
        self.assertEqual(self.scope(tasks, task_id="A", milestone_id="M1"),
                         {"in_milestone": 2, "later_milestones": 2, "later_tasks": 2})
        # M2's own chain is counted from its own task, and a dependency on M1 adds nothing.
        self.assertEqual(self.scope(tasks, task_id="E", milestone_id="M2"),
                         {"in_milestone": 2, "later_milestones": 1, "later_tasks": 0})

    def test_the_tasks_own_milestone_is_used(self) -> None:
        # A decision row may name only the task; the task row knows its milestone.
        self.assertEqual(self.scope(chain(), task_id="E"), {"in_milestone": 1, "later_milestones": 1, "later_tasks": 2})

    def test_a_dependency_cycle_ends(self) -> None:
        tasks = [task("A", "M1", depends_on=["B"]), task("B", "M1", depends_on=["A"])]
        self.assertEqual(self.scope(tasks, task_id="A")["in_milestone"], 2)

    def test_milestone_target_counts_its_unfinished_tasks(self) -> None:
        self.assertEqual(self.scope(chain(a="PASSED", d="SKIPPED"), milestone_id="M1"),
                         {"in_milestone": 2, "later_milestones": 2, "later_tasks": 3})
        self.assertEqual(self.scope(chain(), milestone_id="M2"),
                         {"in_milestone": 1, "later_milestones": 1, "later_tasks": 2})
        self.assertEqual(self.scope(chain(), milestone_id="M3"),
                         {"in_milestone": 2, "later_milestones": 0, "later_tasks": 0})

    def test_later_counts_skip_finished_milestones_and_follow_idx(self) -> None:
        milestones = [milestone("M3", 2), milestone("M1", 0, "PASSED"), milestone("M2", 1, "SKIPPED")]
        # Rows arrive in any order; idx decides what comes later. M2 is finished, so only M3 waits.
        self.assertEqual(self.scope(chain(), milestones, milestone_id="M1"),
                         {"in_milestone": 4, "later_milestones": 1, "later_tasks": 2})

    def test_no_target_counts_everything_unfinished(self) -> None:
        self.assertEqual(self.scope(chain(a="PASSED")), {"in_milestone": 0, "later_milestones": 3, "later_tasks": 6})
        self.assertEqual(self.scope(chain(), task_id="", milestone_id=""),
                         {"in_milestone": 0, "later_milestones": 3, "later_tasks": 7})

    def test_unknown_ids_and_a_run_without_a_plan_give_zero(self) -> None:
        self.assertEqual(self.scope(chain(), task_id="missing", milestone_id="M1"), ZERO)
        self.assertEqual(self.scope(chain(), milestone_id="missing"), ZERO)
        for target in ({}, {"task_id": "A"}, {"milestone_id": "M1"}, {"task_id": "A", "milestone_id": "M1"}):
            with self.subTest(target=target):
                self.assertEqual(blocked_scope([], [], task_id=target.get("task_id"),
                                               milestone_id=target.get("milestone_id")), ZERO)

    def test_unreadable_dependencies_count_as_none(self) -> None:
        tasks = chain()
        for broken in ("{not json", "[]", "null", json.dumps({"depends_on": "A"}), json.dumps({"depends_on": [1, None]})):
            with self.subTest(spec_json=broken):
                tasks[1]["spec_json"] = broken  # B no longer names A
                self.assertEqual(self.scope(tasks, task_id="A")["in_milestone"], 1)
        del tasks[1]["spec_json"]
        self.assertEqual(self.scope(tasks, task_id="A")["in_milestone"], 1)

    def test_same_rows_give_the_same_answer_and_are_not_changed(self) -> None:
        tasks, milestones = chain(a="PASSED"), copy.deepcopy(MILESTONES)
        before = copy.deepcopy((tasks, milestones))
        first = blocked_scope(tasks, milestones, task_id="B", milestone_id="M1")
        self.assertEqual(blocked_scope(tasks, milestones, task_id="B", milestone_id="M1"), first)
        self.assertEqual((tasks, milestones), before)
        # Row order does not matter either.
        self.assertEqual(blocked_scope(tasks[::-1], milestones[::-1], task_id="B", milestone_id="M1"), first)
        self.assertEqual({key: type(value) for key, value in first.items()},
                         {"in_milestone": int, "later_milestones": int, "later_tasks": int})

    def test_module_stays_pure(self) -> None:
        tree = ast.parse(Path(blocking.__file__).read_text(encoding="utf-8"))
        imported: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                imported.add(node.module or "")
                imported.update(alias.name for alias in node.names)
        self.assertFalse({name for name in imported if "subprocess" in name or "web_server" in name}, imported)


class BlockingApiTests(GuidedApiTestCase):
    """``decision_blocking`` in the run snapshot and ``blocked`` on inbox items."""

    def seed_blocked_run(self) -> str:
        rfc = self.repo / ".baton" / "00_RFC.md"
        rfc.write_text("# Blocking RFC\n", encoding="utf-8")
        run_id = self.store.create_run(self.repo, rfc)
        self.store.register_plan(run_id, PlanDAG(rfc_version="v1.0", complexity_tier="M", milestones=[
            MilestoneSpec(id="M1", title="First", tasks=[
                TaskSpec(id="M1-T1", title="A", description="a"),
                TaskSpec(id="M1-T2", title="B", description="b", depends_on=["M1-T1"]),
                TaskSpec(id="M1-T3", title="C", description="c", depends_on=["M1-T2"]),
                TaskSpec(id="M1-T4", title="D", description="d"),
            ]),
            MilestoneSpec(id="M2", title="Second", tasks=[
                TaskSpec(id="M2-T1", title="E", description="e"),
                TaskSpec(id="M2-T2", title="F", description="f", depends_on=["M2-T1"]),
            ]),
        ]))
        self.store.update_run_status(run_id, RunStatus.RUNNING)
        return run_id

    def wait_on_task(self, run_id: str, task_id: str, milestone_id: str) -> str:
        """Open a task decision the way the engine does and return its id."""
        return self.store.open_decision(
            run_id, "general", milestone_id, task_id, None, prompt=f"Task {task_id} needs a decision",
            reason="auth_expired", details={"provider": "fixture"},
        )

    def test_snapshot_maps_each_open_decision_to_its_scope(self) -> None:
        run_id = self.seed_blocked_run()
        status, body = self._get(f"/api/runs/{run_id}")
        self.assertEqual(status, 200, body)
        # Nothing is open: an empty object.
        self.assertEqual(body["decision_blocking"], {})
        self.assertEqual(body["open_decisions"], [])

        first = self.wait_on_task(run_id, "M1-T1", "M1")
        second = self.wait_on_task(run_id, "M1-T4", "M1")
        state = self.store.get_decision_state(run_id)
        assert state is not None
        # What the snapshot listed for these decisions before this phase, built by the function it still uses.
        expected_decisions = self.json_round_trip(self.open_decision_payloads(state))

        status, body = self._get(f"/api/runs/{run_id}")
        self.assertEqual(status, 200, body)
        self.assertEqual(body["open_decisions"], expected_decisions)
        self.assertEqual(sorted(body["decision_blocking"]), sorted(row["decision_id"] for row in body["open_decisions"]))
        self.assertEqual(body["decision_blocking"], {
            first: {"in_milestone": 3, "later_milestones": 1, "later_tasks": 2},
            second: {"in_milestone": 1, "later_milestones": 1, "later_tasks": 2},
        })
        for item in body["open_decisions"]:
            self.assertEqual(set(item) & {"blocked", "decision_blocking", "in_milestone"}, set(), item)

        # The same snapshot is served for the latest run.
        status, latest = self._get("/api/runs/latest")
        self.assertEqual(status, 200, latest)
        self.assertEqual(latest["decision_blocking"], body["decision_blocking"])
        self.assertEqual(latest["open_decisions"], expected_decisions)

    def test_snapshot_follows_task_progress(self) -> None:
        run_id = self.seed_blocked_run()
        decision_id = self.wait_on_task(run_id, "M1-T2", "M1")
        self.store.update_task(run_id, "M1-T1", status=TaskStatus.PASSED)
        self.store.update_task(run_id, "M1-T3", status=TaskStatus.SKIPPED)
        status, body = self._get(f"/api/runs/{run_id}")
        self.assertEqual(status, 200, body)
        self.assertEqual(body["decision_blocking"],
                         {decision_id: {"in_milestone": 1, "later_milestones": 1, "later_tasks": 2}})

    def test_inbox_items_carry_blocked_and_keep_their_order(self) -> None:
        older = self.seed_blocked_run()
        self.wait_on_task(older, "M1-T1", "M1")
        newer = self.seed_run(RunStatus.WAITING_HUMAN)
        paused = self.seed_run(RunStatus.PAUSED)

        pure = derive_inbox(self.store)
        status, body = self._get("/api/inbox")
        self.assertEqual(status, 200, body)
        self.assertEqual(body, self.json_round_trip(pure))
        items = body["items"]
        self.assertEqual({item["run_id"] for item in items}, {older, newer, paused})
        by_run = {item["run_id"]: item for item in items}
        self.assertEqual(by_run[older]["target"], {"stage": "build", "milestone_id": "M1", "task_id": "M1-T1"})
        self.assertEqual(by_run[older]["blocked"], {"in_milestone": 3, "later_milestones": 1, "later_tasks": 2})
        for item in items:
            self.assertEqual(set(item["blocked"]), set(ZERO), item)
            target = item["target"]
            tasks, milestones = self.store.get_tasks(item["run_id"]), self.store.get_milestones(item["run_id"])
            self.assertEqual(item["blocked"], blocked_scope(
                tasks, milestones, task_id=target["task_id"], milestone_id=target["milestone_id"]))

        # Order as before this phase: the runs in listing order, stably sorted newest attention first.
        position = {str(run["id"]): index for index, run in enumerate(self.store.list_runs(limit=20))}
        expected = sorted(items, key=lambda item: position[item["run_id"]])
        expected.sort(key=lambda item: item["created_at"], reverse=True)
        self.assertEqual([item["id"] for item in items], [item["id"] for item in expected])

        # The counts never decide the order, whatever they are.
        sizes = iter(range(100, 0, -7))
        with patch("vibebaton.report.blocked_scope", side_effect=lambda *args, **kwargs: {
            "in_milestone": next(sizes), "later_milestones": next(sizes), "later_tasks": next(sizes),
        }):
            shuffled = derive_inbox(self.store)["items"]
        self.assertEqual([item["id"] for item in shuffled], [item["id"] for item in items])
        strip = lambda item: {key: value for key, value in item.items() if key != "blocked"}  # noqa: E731
        self.assertEqual([strip(item) for item in shuffled], [strip(item) for item in pure["items"]])

    def test_inbox_run_level_item_counts_the_whole_plan(self) -> None:
        run_id = self.seed_run(RunStatus.PAUSED)
        items = derive_inbox(self.store)["items"]
        self.assertEqual([item["run_id"] for item in items], [run_id])
        self.assertEqual(items[0]["target"], {"stage": "build", "milestone_id": None, "task_id": None})
        self.assertEqual(items[0]["blocked"], {"in_milestone": 0, "later_milestones": 1, "later_tasks": 1})
        # A run without a plan has nothing to hold up.
        rfc = self.repo / ".baton" / "00_RFC.md"
        unplanned = self.store.create_run(self.repo, rfc)
        self.store.update_run_status(unplanned, RunStatus.PAUSED)
        item = next(item for item in derive_inbox(self.store)["items"] if item["run_id"] == unplanned)
        self.assertEqual(item["blocked"], ZERO)

    @staticmethod
    def json_round_trip(value: Any) -> Any:
        return json.loads(json.dumps(value))

    def open_decision_payloads(self, state: Any) -> Any:
        from vibebaton.web_server import _open_decision_payloads

        return _open_decision_payloads(self.store, state["open_decisions"])


if __name__ == "__main__":
    unittest.main()
