"""AC23/34–37. Offline accepted reviews, historical risk and portable traces."""

import json
import os
import unittest
from dataclasses import asdict, replace
from unittest.mock import patch

from tests import repair_fixtures as fx, test_repair_contract as contract, test_repair_review as integration
from tests.test_engine_poll_and_cleanup import EngineHarness
from tests.test_signoff_diff import RunDiffTestCase
from vibebaton import evidence, signoff_diff
from vibebaton.case_export import export_sanitized_case
from vibebaton.diagnosis import failure_facts
from vibebaton.report import compute_run_telemetry, generate_battle_report
from vibebaton.review_repair import IssueCheck, Review, ReviewDispatch
from vibebaton.schemas import TaskSpec, TaskStatus, VerdictKind


class OpenIssues(unittest.TestCase):
    setUp = contract.RepairStoreTests.setUp
    create = contract.RepairStoreTests.create
    start = contract.RepairStoreTests.start
    commit = contract.RepairStoreTests.commit

    def test_same_id_in_two_nodes_and_repeated_checks(self):
        self.create()
        for node in (fx.TASK, replace(fx.TASK, node_kind="milestone")):
            start = self.start(node)
            first = self.commit(start, fx.initial_review(start), "accept")
            ready = fx.awaiting_review(2, first)
            second = self.commit(first, ReviewDispatch(ready.pending.request, ready.gate_suite), "queue")
            self.commit(second, fx.followup_review(second, (fx.SUGGESTION,)), "followup")
        self.store.update_task("v1", fx.TASK.target_id, status=TaskStatus.FAILED, last_review_json=None)
        self.store.update_milestone("v1", fx.TASK.target_id, TaskStatus.FAILED)
        before = self.store.get_events("v1")
        facts = failure_facts(self.store, "v1")
        for key in ("milestones", "failed_tasks"):
            with self.subTest(key=key):
                latest = facts[key][0]["latest_review"]
                issue, = latest["blocking_issues"]
                self.assertEqual((issue["id"], issue["file"], issue["message"], issue["suggested_fix"]),
                                 ("B002", fx.B.file, fx.B.message, fx.B.suggested_fix))
                self.assertEqual([r["status"] for r in latest["evidence"]], ["unregistered"] * 2)
        self.assertEqual(self.store.get_events("v1"), before)


class ReviewArtifacts(EngineHarness):
    prepare = integration.ReviewIntegrationTests.prepare
    call = integration.ReviewIntegrationTests.call
    reply = integration.ReviewIntegrationTests.reply
    events = integration.ReviewIntegrationTests.events

    async def reject(self, kind="task"):
        self.prepare(kind)
        finding = dict(asdict(fx.A), criterion="AC-11", related_paths=[])
        raw = dict(integration.initial_pass(), target_id=self.node.target_id, verdict="MINOR_FIX",
                   blocking_issues=[finding], summary="private-review-text")
        self.cli.side_effect = [self.reply({}), self.reply(raw)]
        await self.call()
        self.accepted, = self.store.get_repair_state(self.node).reviews
        self.key = self.accepted.review.artifact_key
        self.out = self.repo / ".baton" / "runs" / "v1" / "out"
        self.path = self.out / (self.key + ".json")
        self.history = self.store.get_events("v1", limit=-1)

    def lookup(self, events):
        return evidence.ReviewEvidence(self.repo, "v1", events).lookup(self.accepted, self.node, "M1")

    def rank(self):
        files = [{"path": fx.A.file}, {"path": "src/fake.py"}]
        signoff_diff._rank(self.store, self.store.get_run("v1"), self.repo, "", files,
                           self.store.get_tasks("v1"), self.store.get_milestones("v1"))
        self.assertEqual(files[0]["priority"], 1)
        self.assertEqual(files[0]["reasons"][0], dict(kind="review_flagged", source=self.node.node_kind,
                                                     id=self.node.target_id))
        self.assertNotEqual(files[1]["priority"], 1)

    async def test_task_review_and_invalid_correction(self):
        await self.reject()
        self.assertEqual(self.lookup(self.history)["status"], "available")
        for field, value in (("cycle", 99), ("candidate_id", "C99"), ("call_id", "other"),
                             ("purpose", "milestone_review"), ("correction", 0), ("artifact_key", "../other")):
            with self.subTest(field=field), patch.object(evidence, "_read_bounded") as read:
                changed = [dict(e, payload_json=json.dumps(dict(json.loads(e["payload_json"]), **{field: value})))
                           if e["kind"] == "role_completed" else e for e in self.history]
                self.assertEqual(self.lookup(changed)["status"], "unregistered")
                read.assert_not_called()
        foreign = [dict(e, run_id="other") for e in self.history]
        self.assertEqual(self.lookup(foreign)["status"], "unregistered")
        self.assertIsNone(evidence.read_artifact(self.out.parent, foreign, self.key))
        with patch.object(evidence, "_read_bounded") as read:
            for key in ("../escape", "D:outside", "a/b", "NUL"):
                self.assertIsNone(evidence.read_artifact(self.out.parent, [
                    dict(kind="role_invoked", run_id="v1", payload_json=json.dumps(dict(artifact_key=key)))
                ], key))
            read.assert_not_called()
        fake = json.dumps({"blocking_issues": [{"file": "src/fake.py"}]})
        for key in ("unregistered_c1", self.events("role_invoked")[0]["artifact_key"],
                    self.node.target_id + "_review_1"):
            (self.out / (key + ".json")).write_text(fake)
        self.rank()
        self.store.update_task("v1", self.node.target_id, status=TaskStatus.FAILED)
        for status, content in (
            ("mismatch", fake),
            ("truncated", fake + " " * evidence.ARTIFACT_MAX_BYTES),
            ("truncated", "中" * (evidence.ARTIFACT_MAX_BYTES // 3 + 1)),
            ("missing", None),
        ):
            with self.subTest(status=status, utf8=bool(content and "中" in content)):
                if content is None:
                    self.path.unlink()
                else:
                    self.path.write_text(content, encoding="utf-8")
                latest = failure_facts(self.store, "v1")["failed_tasks"][0]["latest_review"]
                self.assertEqual(latest["evidence"][0]["status"], status)
                report = generate_battle_report(self.store, "v1")
                self.assertIn("Review evidence gap", report)
                self.assertIn(status, report)
                self.assertEqual(latest["blocking_issues"][0]["file"], fx.A.file)
                self.rank()

    async def test_same_model_two_purposes_finish_in_reverse_order(self):
        self.prepare()
        for kind, calls in (("role_invoked", (1, 2)), ("role_completed", (2, 1))):
            for number in calls:
                self.store.log_event(
                    "v1", kind, task_id=self.node.target_id, milestone_id="M1", actor="same:model",
                    payload=dict(role="same", model="model", provider="local", call_id=str(number),
                                 artifact_key=f"key{number}", purpose="task_execute" if number == 1 else "task_review",
                                 duration_sec=number, status="ok", cost_usd=0.25),
                )
        events = self.store.get_events("v1", limit=-1)
        bars = evidence.derive_relay_timeline(events)["lanes"][0]["bars"]
        self.assertEqual([(b["purpose"], b["duration_sec"]) for b in bars], [("task_execute", 1), ("task_review", 2)])
        telemetry = compute_run_telemetry(self.store, "v1")
        self.assertEqual(telemetry["models"][0]["calls_by_purpose"], {"task_execute": 1, "task_review": 1})
        self.assertEqual(telemetry["billing"]["total_cost_usd"], 0.5)
        self.cli.assert_not_awaited()

    async def test_milestone(self):
        await self.reject("milestone")
        self.assertEqual(self.lookup(self.history)["status"], "available")
        self.rank()

    async def test_metering_and_export(self):
        await self.reject()
        self.store.log_event("v1", "run_exception", message="private-review-text")
        self.store.log_event(
            "v1", "repair_stopped", task_id=self.node.target_id, message="secret-source-code",
            payload=dict(reason="budget_exhausted", prompt="secret-prompt", output="private-review-text",
                         path=str(self.repo), api_key="hidden-key"),
        )
        history = self.store.get_events("v1", limit=-1)
        telemetry = compute_run_telemetry(self.store, "v1")
        self.assertEqual(telemetry["models"][0]["calls_by_purpose"], {"task_review": 2})
        self.assertEqual(telemetry["billing"]["total_calls"], 2)
        timeline = evidence.derive_relay_timeline(history)
        self.assertEqual(set(timeline), {"calls", "lanes", "range"})
        self.assertEqual(timeline["calls"], 2)
        bars = timeline["lanes"][0]["bars"]
        self.assertEqual([b["correction"] for b in bars], [0, 1])
        self.assertEqual(len({b["call_id"] for b in bars}), 2)
        for lang, label in (("zh", "修复预算"), ("en", "repair budget")):
            report = generate_battle_report(self.store, "v1", lang)
            for token in (label, "budget_exhausted", "corrections=1", "cost_usd=unknown", "review_invalid",
                          "task_review", "milestone_reviewer", bars[-1]["call_id"]):
                self.assertIn(token, report)
        bundle = export_sanitized_case(self.store, "v1")
        text = json.dumps(bundle)
        self.assertNotIn("hidden-key", text)
        self.assertNotIn(json.dumps(str(self.repo))[1:-1], text)
        for token in ("task_review", "milestone_reviewer", "budget_exhausted", bars[-1]["call_id"]):
            self.assertIn(token, text)
        for token in ("secret-source-code", "secret-prompt", "private-review-text", self.key, str(self.repo)):
            self.assertNotIn(token, text)
        self.assertEqual(self.store.get_events("v1", limit=-1), history)
        self.assertEqual(self.cli.await_count, 2)


class DiffArtifacts(RunDiffTestCase):
    start_node = contract.RepairStoreTests.start
    commit = contract.RepairStoreTests.commit

    def test_final_pass_preserves_task_and_milestone_history(self):
        self.plan(M1=[TaskSpec(id="T1", title="One")])
        with self.store._connect() as conn:
            conn.execute("UPDATE events SET payload_json=? WHERE run_id=? AND kind='run_created'",
                         (json.dumps({"repair_contract": 1}), self.run_id))
        for kind, owner in (("task", "T1"), ("milestone", "M1")):
            node = replace(fx.TASK, run_id=self.run_id, node_kind=kind, target_id=owner)
            state = self.start_node(node)
            key = owner + "_review_c0_call"
            candidate = state.candidate
            invocation = dict(call_id=owner, purpose=kind + "_review", role="milestone_reviewer",
                              model="same", provider="local", artifact_key=key, attempt=1,
                              cycle=0, correction=0, node_kind=kind, target_id=owner, review_kind=kind,
                              candidate_id=candidate.candidate_id, candidate_sha=candidate.candidate_sha,
                              tree_sha=candidate.tree_sha, base_sha=candidate.base_sha, review_id="R1")
            for event in ("role_invoked", "role_completed"):
                if event == "role_completed":
                    invocation.update(status="ok", exit_code=0)
                self.store.log_event(self.run_id, event, task_id="T1" if kind == "task" else None,
                                     milestone_id="M1", actor="milestone_reviewer:same", payload=invocation)
            review = replace(fx.initial_review(state), reviewer="local:same", artifact_key=key)
            (self.out_dir() / (key + ".json")).write_text(json.dumps(dict(
                target_id=owner, candidate_id="C1", verdict="MINOR_FIX", summary=review.summary,
                blocking_issues=[asdict(f) for f in review.blocking_issues])))
            first = self.commit(state, review, "review-result/" + owner)
            ready = fx.awaiting_review(2, first)
            second = self.commit(first, ReviewDispatch(ready.pending.request, ready.gate_suite), "next")
            passed = Review(second.pending.request, "local:same", VerdictKind.PASS, "Fixed",
                            issue_checks=tuple(IssueCheck(i.id, "resolved", ("G2",), "Passed") for i in first.issues))
            self.assertFalse(self.commit(second, passed, "pass").unresolved)
        self.finish({fx.A.file: b"pass"})
        entry = self.by_path(self.diff())[fx.A.file]
        self.assertEqual(entry["priority"], 1)
        self.assertEqual([r["source"] for r in entry["reasons"] if r["kind"] == "review_flagged"],
                         ["task", "milestone"])


    def test_all_historical_names(self):
        self.plan(M1=[TaskSpec(id="T1", title="One")])
        names = ["T1_review_1", "T1_review_1_call_2", "T1_scene_review_2", "T1_scope_review_3",
                 "milestone_M1_review_r0"]
        self.finish({f"src/{i}.py": b"pass" for i in range(len(names))})
        for i, name in enumerate(names):
            (self.out_dir() / (name + ".json")).write_text(json.dumps({"blocking_issues": [{"file": f"src/{i}.py"}]}))
        for entry in self.diff()["files"]:
            self.assertEqual(entry["priority"], 1)


class ValidateCandidateDedupTests(unittest.IsolatedAsyncioTestCase):
    def _case(self):
        from tests import test_repair_scope as scoped

        case = scoped.ScopedEngineTests()
        case.enterContext = self.enterContext
        case.setUp()
        self.addCleanup(case.doCleanups)
        return case

    async def test_validate_candidate_deduplicates_sealed_checks(self):
        from vibebaton import engine as engine_mod, git_ops

        case = self._case()
        case.start_run('python -c "print(\'ok\')"')
        orig_check = git_ops._check_sealed_candidate_checkout
        orig_repair_checkout = git_ops.repair_checkout
        orig_run_git = engine_mod._run_git
        checked_dirs: list[str] = []
        repair_checkout_dirs: list[str] = []
        symbolic_head_calls: list[list[str]] = []

        def spy_check(repo, candidate):
            checked_dirs.append(str(repo.resolve()))
            return orig_check(repo, candidate)

        def spy_repair_checkout(repo):
            repair_checkout_dirs.append(str(repo.resolve()))
            return orig_repair_checkout(repo)

        def spy_run_git(cwd, args, **kwargs):
            if list(args) == ["rev-parse", "--symbolic-full-name", "HEAD"]:
                symbolic_head_calls.append(list(args))
            return orig_run_git(cwd, args, **kwargs)

        with (
            patch.object(git_ops, "_check_sealed_candidate_checkout", side_effect=spy_check),
            patch.object(evidence, "_check_sealed_candidate_checkout", side_effect=spy_check),
            patch.object(git_ops, "repair_checkout", side_effect=spy_repair_checkout),
            patch.object(engine_mod, "_run_git", side_effect=spy_run_git),
        ):
            gates = await case.engine.validate_candidate(case.before, case.root)

        self.assertTrue(gates.suite.passed)
        self.assertEqual(gates.suite.receipt_ids, ("G1",))
        # No redundant rev-parse --symbolic-full-name HEAD calls directly from validate_candidate.
        self.assertEqual(symbolic_head_calls, [])
        # repair_checkout is called once for self.repo_path, never redundantly for workdir.
        root_resolved = str(case.root.resolve())
        repo_resolved = str(case.repo.resolve())
        self.assertEqual(repair_checkout_dirs, [repo_resolved])
        # On workdir: entry (1) + record_gate_started source (1) + post-suite check (1) = 3
        # (index_gate_suite reuses the verified source digest after post-suite check).
        self.assertEqual(checked_dirs.count(root_resolved), 3)
        # On isolated gate worktree: record_gate_started (1) + post-suite check (1) = 2
        # (record_gate_receipts reuses the verified checkout digest without re-checking isolated).
        isolated_checks = [d for d in checked_dirs if d != root_resolved]
        self.assertEqual(len(isolated_checks), 2)
        self.assertEqual(len(set(isolated_checks)), 1)

    async def test_validate_candidate_no_commands_deduplicates_final_check(self):
        from vibebaton import git_ops

        case = self._case()
        case.start_run("")
        orig_check = git_ops._check_sealed_candidate_checkout
        checked_dirs: list[str] = []

        def spy_check(repo, candidate):
            checked_dirs.append(str(repo.resolve()))
            return orig_check(repo, candidate)

        with (
            patch.object(git_ops, "_check_sealed_candidate_checkout", side_effect=spy_check),
            patch.object(evidence, "_check_sealed_candidate_checkout", side_effect=spy_check),
        ):
            gates = await case.engine.validate_candidate(case.before, case.root)

        self.assertIsNone(gates.suite)
        # Entry check (1) + index_gate_suite check (1) = 2 (no duplicate check_sealed_candidate before index_gate_suite).
        self.assertEqual(checked_dirs.count(str(case.root.resolve())), 2)

    async def test_validate_candidate_rejects_attachment_change_in_start_and_index(self):
        from vibebaton import git_ops
        from vibebaton.schemas import SchemaValidationError

        # 1. Switching source branch at the same commit SHA before start callback fails the gate
        #    with the attachment mismatch error and does not log gate_started.
        case = self._case()
        case.start_run('python -c "print(\'ok\')"')
        orig_record = evidence.record_gate_started

        def switch_before_start(*args, **kwargs):
            case.git_command("-C", str(case.root), "checkout", "-qb", "switched-start", "HEAD")
            return orig_record(*args, **kwargs)

        with patch.object(evidence, "record_gate_started", side_effect=switch_before_start):
            with self.assertRaisesRegex(Exception, "Gate checkout or source branch changed"):
                await case.engine.validate_candidate(case.before, case.root)
        self.assertFalse(case.events("gate_started"))

        # 2. Switching source branch at the same commit SHA right before index_gate_suite raises GitError.
        case2 = self._case()
        case2.start_run("")
        orig_index = evidence.index_gate_suite

        def switch_before_index(*args, **kwargs):
            case2.git_command("-C", str(case2.root), "checkout", "-qb", "switched-index", "HEAD")
            return orig_index(*args, **kwargs)

        with patch.object(evidence, "index_gate_suite", side_effect=switch_before_index):
            with self.assertRaisesRegex(git_ops.GitError, "Gate checkout or source branch changed"):
                await case2.engine.validate_candidate(case2.before, case2.root)

        # 3. Tampered source hash in gate_started is still rejected by index_gate_suite.
        case3 = self._case()
        case3.start_run('python -c "print(\'ok\')"')
        orig_index3 = evidence.index_gate_suite

        def tamper_source_before_index(validation, events, **kwargs):
            tampered = []
            for ev in events:
                if ev["kind"] == "gate_started":
                    payload = json.loads(ev["payload_json"])
                    payload["source"] = "0" * 64
                    ev = dict(ev, payload_json=json.dumps(payload))
                tampered.append(ev)
            return orig_index3(validation, tampered, **kwargs)

        with patch.object(evidence, "index_gate_suite", side_effect=tamper_source_before_index):
            with self.assertRaisesRegex(SchemaValidationError, "Changed gate source"):
                await case3.engine.validate_candidate(case3.before, case3.root)


class WorkspacePathCasingTests(unittest.TestCase):
    def test_same_workspace_path_handles_windows_casing_and_extended_prefix(self):
        from vibebaton import review_repair as rr

        with patch("os.path.normcase", side_effect=str.lower):
            self.assertTrue(rr._same_workspace_path(r"D:\Projects\VibeBaton", r"d:\projects\vibebaton"))
            self.assertTrue(rr._same_workspace_path(r"\\?\D:\Projects\VibeBaton", r"d:\projects\vibebaton"))
            self.assertTrue(rr._same_workspace_path(r"\\?\UNC\Server\Share\Repo", r"\\server\share\repo"))
            self.assertFalse(rr._same_workspace_path(r"D:\Projects\VibeBaton", r"D:\Projects\Other"))
            self.assertFalse(rr._same_workspace_path("", r"D:\Projects\VibeBaton"))
            self.assertTrue(rr._same_workspace_path("", ""))

    def test_choose_repair_accepts_case_variant_workspace_and_rejects_other(self):
        from vibebaton import review_repair as rr

        waiting = fx.awaiting_review(1)
        state = rr.apply_review(waiting, fx.initial_review(waiting))
        seat = rr.RepairSeat(rr.RepairTarget("coder", "codex", "gpt-5", "medium"), "default")
        auth = rr.RepairAuthorization(
            workspace=r"D:\Projects\VibeBaton",
            seats=(seat,),
            escalate_role="critical_executor",
        )
        routing = rr.RepairRouting(
            authorization=auth,
            catalog=(),
            availability={seat.target: "ready"},
        )
        confirmed = rr.preview_repair(routing, milestone=False)
        cased_auth = replace(auth, workspace=r"d:\projects\vibebaton")
        other_auth = replace(auth, workspace=r"D:\Projects\OtherRepo")

        with patch("os.path.normcase", side_effect=str.lower):
            ok = rr.choose_repair(state, replace(routing, authorization=cased_auth, confirmed=confirmed))
            self.assertEqual(ok.action, "dispatch")
            bad = rr.choose_repair(state, replace(routing, authorization=other_auth, confirmed=confirmed))
            self.assertEqual(bad, rr.RepairDecision("stop", "authorization_changed"))

    def test_engine_task_and_milestone_workspace_checks_accept_case_variant(self):
        from tests import test_repair_scope as scoped
        from vibebaton import engine_repair, review_repair as rr

        case = scoped.ScopedEngineTests()
        case.enterContext = self.enterContext
        case.setUp()
        self.addCleanup(case.doCleanups)
        case.start_run('python -c "print(\'ok\')"')

        repo_str = str(case.repo)
        swapped = repo_str.swapcase()
        self.assertNotEqual(swapped, repo_str)
        other = str(case.repo.parent / "other_unrelated_workspace")

        raw_snapshots = case.engine._repair_snapshots("run")
        task_snapshot = rr.decode_repair_snapshot(raw_snapshots["task:T1"])
        seat = rr._execution_seats(task_snapshot.authorization)[0]
        provider = case.engine.cfg.providers[seat.target.provider]
        ms_node = rr.NodeKey("run", "milestone", "M1")
        ms_state = rr.NodeState(ms_node, 0, 2, replace(case.before, node=ms_node))

        def patch_snapshots(new_workspace: str) -> dict[str, dict]:
            patched = {}
            for key in ("task:T1", "milestone:"):
                raw = dict(raw_snapshots[key])
                raw["authorization"] = dict(raw["authorization"], workspace=new_workspace)
                patched[key] = raw
            return patched

        with (
            patch("os.path.normcase", side_effect=str.lower),
            patch.object(case.engine, "_repair_snapshots", return_value=patch_snapshots(swapped)),
        ):
            self.assertTrue(case.engine._task_target_allowed(
                "run", "T1", seat.target.role, provider, seat.target.spec, case.engine.cfg,
            ))
            targets = case.engine._milestone_targets(ms_state, case.store.get_events("run", limit=-1))
            self.assertTrue(targets)

        with (
            patch("os.path.normcase", side_effect=str.lower),
            patch.object(case.engine, "_repair_snapshots", return_value=patch_snapshots(other)),
        ):
            self.assertFalse(case.engine._task_target_allowed(
                "run", "T1", seat.target.role, provider, seat.target.spec, case.engine.cfg,
            ))
            with self.assertRaisesRegex(engine_repair.RepairStopped, "wrong_milestone_workspace"):
                case.engine._milestone_targets(ms_state, case.store.get_events("run", limit=-1))

    def test_launch_repair_authorization_accepts_equivalent_workspace_path(self):
        from tests import test_repair_scope as scoped
        from vibebaton import review_repair as rr

        case = scoped.ScopedEngineTests()
        case.enterContext = self.enterContext
        case.setUp()
        self.addCleanup(case.doCleanups)
        case.start_run('python -c "print(\'ok\')"')

        raw_snapshots = case.engine._repair_snapshots("run")
        plans = {"task:T1": raw_snapshots["task:T1"]}
        expected = {"task:T1": rr.decode_repair_snapshot(raw_snapshots["task:T1"])}
        repo_str = str(case.repo)
        variants = [repo_str.swapcase(), repo_str.replace("\\", "/")]
        if os.name == "nt":
            variants.append("\\\\?\\" + repo_str)
        other = str(case.repo.parent / "other_unrelated_workspace")

        def make_selection(workspace_path):
            return {
                "allow_repair_effort_step_up": True,
                "repair_snapshot": {
                    "allow_repair_effort_step_up": True,
                    "workspace": {"path": workspace_path},
                    "plans": plans,
                },
            }

        with patch("os.path.normcase", side_effect=str.lower):
            for variant in variants:
                with patch.object(case.engine, "_guided_launch_selection", return_value=make_selection(variant)):
                    self.assertEqual(case.engine._launch_repair_authorization("run"), (True, expected))
            for bad_path in (other, None, 123, ""):
                with patch.object(case.engine, "_guided_launch_selection", return_value=make_selection(bad_path)):
                    self.assertEqual(case.engine._launch_repair_authorization("run"), (False, {}))
