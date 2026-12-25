"""使用离线 CLI、真实候选和 SQLite 验证全部写入源的职责分离。"""
import asyncio
import json
import unittest
from unittest.mock import patch

from tests import test_conflict_resolver_engine as conflict
from tests import test_node_models_engine as nodes
from vibebaton import review_separation as rs
from vibebaton.cli_runner import CLIResult
from vibebaton.config import FallbackTarget, HotReloadConfig
from vibebaton.engine import OrchestrationEngine
from vibebaton.schemas import RunStatus

MODELS = frozenset({
    "author", "second", "independent", "bulk_worker-default", "backup-model",
    "critical_executor-default", "critical-lineup", "fixer",
    "micro_orchestrator-default", "milestone_reviewer-default",
    "critical_executor", "conflict_resolver", "milestone_reviewer", "tactical_planner",
})


def freeze(store, rid, policy="strict", active=True, models=MODELS):
    pool = frozenset(models)
    store.save_review_separation_snapshot(rid, policy, rs.ActivationSnapshot(active, pool, pool, {}))


def active_snapshot():
    return rs.ActivationSnapshot(True, MODELS, MODELS, {})


def payload(event):
    return json.loads(event["payload_json"])


def writer_records(events, source, model):
    rows = []
    for event in events:
        if event["kind"] != rs.WRITER_EVENT:
            continue
        data = payload(event)
        if data.get("source") == source and data.get("model_key") == model:
            rows.append((event, data))
    return rows


def ledger_until(events, event_id, *, include):
    pairs = []
    for event in events:
        if event["id"] > event_id or (event["id"] == event_id and not include):
            break
        if event["kind"] in (rs.WRITER_EVENT, rs.REVIEWER_EVENT):
            pairs.append((event["kind"], payload(event)))
    return rs.replay(pairs)


async def assert_source_exclusion(case, dispatch, *, source, model, milestone_id="M1", task_id=None):
    events = sorted(case.store.get_events(case.run_id, limit=-1), key=lambda event: event["id"])
    rows = writer_records(events, source, model)
    case.assertTrue(rows, f"missing candidate_writer_recorded for {source}")
    case.assertTrue(any(data["integrated"] is False for _, data in rows))
    case.assertTrue(any(data["integrated"] is True for _, data in rows))
    integrated = next(event for event, data in rows
                      if data["scope"] == "milestone" and data["target_id"] == milestone_id
                      and data["integrated"])
    before = ledger_until(events, integrated["id"], include=False)
    after = ledger_until(events, integrated["id"], include=True)
    if task_id is not None:
        task_rows = [data for _, data in rows
                     if data["scope"] == "task" and data["target_id"] == task_id]
        case.assertTrue(task_rows,
                        f"missing task candidate_writer_recorded for {source} {task_id}")
        case.assertTrue(any(data["integrated"] is False for data in task_rows))
        case.assertTrue(any(data["integrated"] is True for data in task_rows))
        case.assertEqual(await dispatch("strict", before, task_id=task_id, milestone_id=milestone_id,
                                        writer_model=model), "selected:independent")
        case.assertEqual(await dispatch("default", after, task_id=task_id, milestone_id=milestone_id,
                                        writer_model=model), f"local:{model}")
    else:
        task_row = next((data for _, data in rows if data["scope"] == "task"), None)
        if task_row:
            tid = task_row["target_id"]
            case.assertEqual(await dispatch("strict", before, task_id=tid, milestone_id=milestone_id,
                                            writer_model=model), "selected:independent")
            case.assertEqual(await dispatch("default", after, task_id=tid, milestone_id=milestone_id,
                                            writer_model=model), f"local:{model}")
    case.assertEqual(await dispatch("strict", before, milestone_id=milestone_id, writer_model=model),
                     "selected:independent")
    case.assertEqual(await dispatch("default", before, milestone_id=milestone_id, writer_model=model),
                     f"local:{model}")
    case.assertEqual(await dispatch("default", after, milestone_id=milestone_id, writer_model=model),
                     "selected:independent")


class WriterSourceTests(nodes.NodeModelEngineCase):
    async def dispatch(self, policy, ledger, *, task_id=None, milestone_id="M1", writer_model):
        role_name = "micro_orchestrator" if task_id else "milestone_reviewer"
        role = self.engine.cfg.roles[role_name]
        role.fallback[:] = [FallbackTarget("selected", "independent")]
        self.replies.clear()
        snapshot = active_snapshot()
        # 用该写入集成前后的账本切片检查实际派发，避免后续同里程碑写入覆盖默认档判定。
        with patch.object(self.store, "load_review_separation_snapshot", return_value=(policy, snapshot)), \
                patch.object(self.store, "writer_ledger", return_value=ledger):
            result, actor = await self.engine._invoke_role(
                self.run_id, role_name, "review", self.repo, f"{policy}-{task_id or milestone_id}",
                {role_name: f"local:{writer_model}"}, task_id=task_id, milestone_id=milestone_id,
                candidate_predicate=self.engine._separation_guard(self.run_id, task_id, milestone_id))
        self.assertEqual(result.status, "ok")
        return actor

    def set_config(self, mutate):
        data = json.loads(self.config_path.read_text(encoding="utf-8"))
        mutate(data)
        self.config_path.write_text(json.dumps(data), encoding="utf-8")

    async def test_legacy_dispatch_preserves_event_stream(self):
        self.use_plan()
        await self.execute(RunStatus.READY_FOR_FINAL_GATE)
        kinds = {e["kind"] for e in self.store.get_events(self.run_id, limit=-1)}
        self.assertTrue(kinds.isdisjoint({rs.WRITER_EVENT, rs.REVIEWER_EVENT}))

    async def test_calls_that_change_nothing_are_no_writers(self):
        """The second task has nothing to do, and a gate that crashed once needs no fix."""
        self.configure_engine(max_review_rejects=1)
        self.set_config(lambda data: data["roles"]["milestone_reviewer"].update(
            model="bulk_worker-default", fallback=[{"provider": "selected", "model": "independent"}]))
        freeze(self.store, self.run_id, "default")
        flag = (self.repo / ".baton" / "crashed").as_posix()
        self.plan.milestones[0].gate_commands = [
            f"python -c \"from pathlib import Path; p = Path('{flag}'); ok = p.exists(); p.touch(); assert ok\""]
        self.use_plan()
        self.set_models("task", "M1-T2", execute_model="manual:second")
        self.idle = ("M1-T2", "M1")
        await self.execute(RunStatus.READY_FOR_FINAL_GATE)
        self.assertEqual([call.target for call in self.calls if call.milestone_id == "M1"], [
            "local:bulk_worker-default", "manual:second", "local:critical-lineup", "selected:independent"])
        self.assertEqual(self.store.writer_ledger(self.run_id).writers("milestone", "M1"), {"bulk_worker-default"})

    async def test_execute_source(self):
        freeze(self.store, self.run_id)
        self.use_plan()
        await self.execute(RunStatus.READY_FOR_FINAL_GATE)
        await assert_source_exclusion(
            self, self.dispatch, source="execute", model="bulk_worker-default", task_id="M1-T1")

    async def test_fallback_source(self):
        freeze(self.store, self.run_id)
        self.set_config(lambda data: data["roles"]["bulk_worker"].update(
            fallback=[{"provider": "manual", "model": "backup-model"}]))
        self.use_plan()
        self.replies["bulk_worker", "M1-T1"] = [
            CLIResult("auth_failed", 1, "", "expired", 0, []),
            CLIResult("ok", 0, "", "", 0, []),
        ]
        await self.execute(RunStatus.READY_FOR_FINAL_GATE)
        await assert_source_exclusion(
            self, self.dispatch, source="fallback", model="backup-model", task_id="M1-T1")

    async def test_escalate_source(self):
        freeze(self.store, self.run_id)
        self.configure_engine(max_review_rejects=0)
        self.plan.milestones[0].tasks[0].reviewer_role = "micro_orchestrator"
        self.use_plan()
        self.replies["micro_orchestrator", "M1-T1"] = [
            nodes.verdict("MINOR_FIX"), nodes.verdict("PASS"),
        ]
        await self.execute(RunStatus.READY_FOR_FINAL_GATE)
        await assert_source_exclusion(
            self, self.dispatch, source="escalate", model="critical_executor-default", task_id="M1-T1")

    async def test_expert_source(self):
        freeze(self.store, self.run_id)
        self.use_plan()
        self.replies["bulk_worker", "M1-T1"] = [CLIResult("error", 1, "", "boom", 0, [])]
        await self.execute(RunStatus.READY_FOR_FINAL_GATE)
        await assert_source_exclusion(
            self, self.dispatch, source="expert", model="critical-lineup", task_id="M1-T1")

    async def test_repair_source(self):
        freeze(self.store, self.run_id)
        self.configure_engine(max_review_rejects=1)
        self.use_plan()
        self.set_models("milestone", "M1", fix_model="selected:fixer")
        self.replies["milestone_reviewer", "M1"] = [nodes.verdict("MINOR_FIX")]
        await self.execute(RunStatus.READY_FOR_FINAL_GATE)
        await assert_source_exclusion(self, self.dispatch, source="repair", model="fixer")

    async def test_round0_repair_source(self):
        freeze(self.store, self.run_id)
        self.use_plan()
        self.store.complete_task(
            self.run_id, "M1", "M1-T1", actor="local:reviewer", message="挂账",
            duration_sec=0, self_heals=0, rejects=0, escalated=False, summary="",
            scope_deferral=dict(
                deferral_id="D1", task_id="M1-T1", criterion_ref="1",
                missing_behavior="保留 RFC", suggested_paths=["RFC.md"], verification_hint="检查 RFC"))
        self.set_models("milestone", "M1", fix_model="selected:fixer")
        self.replies["milestone_reviewer", "M1"] = [nodes.verdict("PASS", resolved_deferral_ids=["D1"])]
        await self.execute(RunStatus.READY_FOR_FINAL_GATE)
        await assert_source_exclusion(self, self.dispatch, source="round0_repair", model="fixer")

    async def test_narrow_reverse_guard_and_repair_seat_preference(self):
        self.configure_engine(max_review_rejects=1)

        def use_two_models(data):
            data["roles"]["bulk_worker"]["model"] = "author"
            data["roles"]["milestone_reviewer"]["model"] = "second"
            data["roles"]["micro_orchestrator"].update(
                model="second", fallback=[{"provider": "selected", "model": "author"}])
            data["roles"]["critical_executor"].update(
                model="second", fallback=[{"provider": "selected", "model": "author"}])

        self.set_config(use_two_models)
        freeze(self.store, self.run_id, models=("author", "second"))
        task = self.plan.milestones[0].tasks[0]
        task.reviewer_role = "micro_orchestrator"
        task.escalate_role = "micro_orchestrator"
        self.use_plan()
        self.set_models("milestone", "M1", fix_model="local:second")
        self.replies["micro_orchestrator", "M1-T1"] = [nodes.verdict("MAJOR_REWORK")]
        self.replies["milestone_reviewer", "M1"] = [nodes.verdict("MINOR_FIX")]
        await self.execute(RunStatus.READY_FOR_FINAL_GATE)

        events = sorted(self.store.get_events(self.run_id, limit=-1), key=lambda event: event["id"])
        reviewer_events = [
            payload(event) for event in events if event["kind"] == rs.REVIEWER_EVENT
        ]
        task_reviewers = [data for data in reviewer_events
                          if data["scope"] == "task" and data["target_id"] == "M1-T1"]
        milestone_reviewers = [data for data in reviewer_events
                               if data["scope"] == "milestone" and data["target_id"] == "M1"]
        self.assertTrue(task_reviewers)
        self.assertEqual(task_reviewers[-1]["model_key"], "second")
        self.assertEqual(milestone_reviewers[-1]["model_key"], "second")
        ledger = self.store.writer_ledger(self.run_id)
        self.assertEqual(ledger.writers("milestone", "M1"), {"author"})
        self.assertEqual({record.model_key for record in ledger.records}, {"author"})
        self.assertEqual(ledger.reviewers[("task", "M1-T1")], {"second"})
        self.assertEqual(ledger.reviewers[("milestone", "M1")], {"second"})

        # 真实接管派发：已审核任务当前候选的 second 是候选写入者，必须被排除并改用 author。
        micro_calls = [call.target for call in self.calls
                       if call.role == "micro_orchestrator" and call.task_id == "M1-T1"]
        self.assertEqual(micro_calls, ["local:second", "selected:author"])
        task_writers = [data for event in events if event["kind"] == rs.WRITER_EVENT
                        for data in [payload(event)]
                        if data["scope"] == "task" and data["target_id"] == "M1-T1"]
        self.assertTrue(any(data["source"] == "fallback" and data["model_key"] == "author"
                            for data in task_writers))
        self.assertFalse(any(data["model_key"] == "second" for data in task_writers))

        # 真实里程碑修复派发：已审核里程碑的 second 被排除，实际选中 W(M) 内的 author。
        fix_calls = [call.target for call in self.calls
                     if call.role == "critical_executor" and call.milestone_id == "M1"]
        self.assertEqual(fix_calls, ["selected:author"])
        self.assertEqual(ledger.last_integrated_writer("M1"), "author")

        for source in ("expert", "repair"):
            guard = self.engine._separation_guard(self.run_id, "M1-T1", "M1", source)
            self.assertFalse(guard("local", "second"))
            self.assertTrue(guard("local", "author"))
        for source in ("repair", "round0_repair"):
            guard = self.engine._separation_guard(self.run_id, None, "M1", source)
            self.assertFalse(guard("local", "second"))
            self.assertTrue(guard("local", "author"))

        policy, snapshot = self.store.load_review_separation_snapshot(self.run_id)
        self.assertEqual(policy, "strict")
        self.assertEqual(snapshot.exec_models, frozenset({"author", "second"}))
        denied = rs.evaluate_writer(
            "strict", snapshot, ledger, scope="milestone", target_id="M1",
            candidate_key="second", purpose="repair_seat")
        self.assertFalse(denied.allowed)
        self.assertEqual(denied.reason_code, rs.EVENT_PREFIX + "prior_reviewer")
        self.assertEqual(denied.alternatives, ["author"])
        self.assertEqual(denied.preferred, ["author"])
        allowed = rs.evaluate_writer(
            "strict", snapshot, ledger, scope="milestone", target_id="M1",
            candidate_key="author", purpose="repair_seat")
        self.assertTrue(allowed.allowed)
        self.assertEqual(allowed.preferred, ["author"])
        replayed = rs.replay([
            (rs.REVIEWER_EVENT, dict(scope="task", target_id="M1-T1", model_key="author",
                                     candidate_sha="old")),
            (rs.REVIEWER_EVENT, dict(scope="task", target_id="M1-T1", model_key="second",
                                     candidate_sha="new")),
        ])
        self.assertEqual(replayed.reviewers[("task", "M1-T1")], {"second"})


class ConflictResolverWriterTests(unittest.TestCase):
    def test_conflict_resolver_source(self):
        case = conflict.TestConflictResolverEngine()
        case.enterContext = self.enterContext
        case.setUp()
        freeze(case.store, case.run_id)
        status = asyncio.run(case.execute_pipeline())
        self.assertEqual(status, RunStatus.READY_FOR_FINAL_GATE,
                         case.store.get_run(case.run_id)["summary"])
        self.assertTrue(case.resolver_calls)
        self.assertEqual(case.git("show", f"{case.milestone_branch}:features.txt"), case.merged)

        base = json.loads((case.root / "baton.json").read_text(encoding="utf-8"))
        base["providers"].update({"local": {}, "selected": {}})
        for role in ("micro_orchestrator", "milestone_reviewer"):
            base["roles"][role] = {"provider": "local", "model": "author"}
        cfg_path = case.root / "writers_dispatch.json"
        cfg_path.write_text(json.dumps(base), encoding="utf-8")
        engine = OrchestrationEngine(case.repo, HotReloadConfig(cfg_path), case.store)
        targets = []

        def fake_provider(provider, *, model, **kwargs):
            targets.append(f"{provider.name}:{model}")
            return CLIResult("ok", 0, "", "", 0, [])

        async def dispatch(policy, ledger, *, task_id=None, milestone_id="M1", writer_model):
            role_name = "micro_orchestrator" if task_id else "milestone_reviewer"
            role = engine.cfg.roles[role_name]
            role.fallback[:] = [FallbackTarget("selected", "independent")]
            snapshot = active_snapshot()
            with patch.object(case.store, "load_review_separation_snapshot",
                              return_value=(policy, snapshot)), \
                    patch.object(case.store, "writer_ledger", return_value=ledger):
                result, actor = await engine._invoke_role(
                    case.run_id, role_name, "review", case.repo,
                    f"{policy}-{task_id or milestone_id}",
                    {role_name: f"local:{writer_model}"}, task_id=task_id, milestone_id=milestone_id,
                    candidate_predicate=engine._separation_guard(case.run_id, task_id, milestone_id))
            self.assertEqual(result.status, "ok")
            return actor

        async def check():
            await assert_source_exclusion(
                case, dispatch, source="conflict_resolver", model="conflict_resolver",
                milestone_id="M1")

        with patch("vibebaton.engine.run_provider_cli", side_effect=fake_provider):
            asyncio.run(check())
        self.assertTrue(targets)
        self.assertTrue(all(target in ("local:conflict_resolver", "selected:independent")
                            for target in targets))


if __name__ == "__main__":
    unittest.main()
