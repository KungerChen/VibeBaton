"""M5 task review sequences, scene policy and re-gate failures with real refs and scripted CLI replies."""
import json
import unittest
from dataclasses import asdict, replace
from pathlib import Path
from unittest.mock import patch

from tests import test_repair_review as reviews, test_scene_mode_engine as scenes
from tests import test_repair_routing as routing
from tests.test_repair_routing import BACKUP, EXPERT, WORKER, entry, routing as routing_fixture
from vibebaton import evidence, gates, git_ops, review_repair as rr
from vibebaton.cli_runner import CLIResult
from vibebaton.config import RoleConfig
from vibebaton.schemas import (
    MilestoneSpec, PlanDAG, SchemaValidationError, TaskSpec, TaskTier, VerdictKind,
)

PATH = "web/index.html"
OTHER = "web/other.html"
WRONG = "<main><h1>Wrong</h1></main>"
ALMOST = "<main><h1>Still wrong</h1></main>"
RIGHT = "<main><h1>Right</h1></main>"
BROKEN = "<h1>missing main</h1>"
HIGH = replace(WORKER, effort="high")
MAX = replace(WORKER, effort="max")
EXPERT_HIGH = replace(EXPERT, effort="high")
EXPERT_MAX = replace(EXPERT, effort="max")


def finding(message="Wrong title", path=PATH, *, category="content", line=1):
    return dict(file=path, tier="blocking", category=category, line=line, criterion="AC-1",
                message=message, suggested_fix="Restore h1", verification="Inspect h1")


def repair_prompt(path: Path) -> dict:
    text = path.read_text("utf8")
    return json.loads(text.rsplit("\n\n---\n\n", 1)[1])


class TaskSequenceTests(unittest.IsolatedAsyncioTestCase):
    """Execute the v1 task loop with real Git, scripted transport and content-based gates."""

    def prepare(self, *, limit=2, reviewer="milestone_reviewer", command="check-main", max_self_heal=1,
                task=None, scene_table=None, project_size=None, micro_reviewer=True,
                efforts=("medium", "high"), policy_limit=None, node_model=None, paths=None, overrides=None):
        from tests import test_repair_scope as scope
        from vibebaton.config import build_model_catalog

        case = scope.ScopedEngineTests()
        case.enterContext = self.enterContext
        case.setUp()
        self.case = case
        self.node = scope.NODE
        self.path = PATH
        case.root = case.repo
        for name in (*case.git, "check_path_whitelist"):
            if hasattr(git_ops, name):
                self.enterContext(patch("vibebaton.engine." + name, getattr(git_ops, name)))
        self.git = case.git_command
        self.git("branch", "ms", case.start)
        case.rfc_path.write_text("## Verification & Acceptance Criteria\n1. Restore correct h1.\n")
        case.store.create_run(case.repo, case.rfc_path, run_id="run")
        if efforts is not None:
            models = [entry(t, efforts=efforts) for t in (WORKER, EXPERT, BACKUP)]
            self.enterContext(patch("vibebaton.model_catalog.get_model_catalog",
                                    return_value={"models": models}))
        if policy_limit is not None:
            case.engine.cfg.policies.max_review_rejects = policy_limit
        if scene_table is not None and micro_reviewer:
            case.engine.cfg.roles["micro_orchestrator"] = RoleConfig(
                "micro_orchestrator", WORKER.provider, WORKER.spec)
        if scene_table is not None or project_size is not None:
            selection = {}
            if scene_table is not None:
                selection["scenes"] = {"version": 1, "table": scene_table}
            if project_size is not None:
                selection["lineup"] = {"size": project_size}
            case.store.log_event("run", "guided_launch_selection", payload=selection)
        task = task or TaskSpec("T1", "Heading", domain="backend", reviewer_role=reviewer,
                                verify_cmd=command, max_review_rejects=limit,
                                max_self_heal=max_self_heal, allowed_paths=list(paths or (PATH,)))
        child = TaskSpec("child", "Dependent", depends_on=["T1"])
        plan = PlanDAG("1", "small", [MilestoneSpec("M1", "Title", tasks=[task, child])])
        case.store.register_plan("run", plan)
        with case.store._connect() as conn:
            conn.execute("UPDATE milestones SET branch_name='ms' WHERE id='M1'")
            conn.execute("UPDATE events SET payload_json=? WHERE run_id='run' AND kind='run_created'",
                         ('{"repair_contract":1}',))
        self.task = task
        case.store.freeze_merge_branches("run", "main", "dev")
        self.args = dict(run_id="run", plan=plan, milestone_id="M1", spec=self.task,
                         milestone_branch="ms", overrides=overrides or {},
                         catalog=build_model_catalog(case.engine.cfg, None))
        self.gate_check = lambda text: "<main>" in text
        self.gate_runs = []
        self.enterContext(patch("vibebaton.engine.run_gate_suite", new=self.gate))
        case.cli.side_effect = self.respond
        self.calls = []
        self.replies = []
        self.expected_final = RIGHT
        if node_model:
            case.store.log_event("run", "node_model_updated", task_id="T1", payload=dict(
                node_kind="task", target_id="T1", execute_model=node_model))

    async def gate(self, commands, workdir, timeout_sec=1800, on_command_start=None, capture_command_errors=False):
        runnable = [command for command in commands if command.strip()]
        results = []
        for index, command in enumerate(runnable, 1):
            if on_command_start is not None:
                on_command_start(index, len(runnable), command)
            file = Path(workdir) / self.path
            text = file.read_text("utf8") if file.is_file() else ""
            passed = bool(self.gate_check(text))
            self.gate_runs.append(dict(command=command, passed=passed, text=text, workdir=str(workdir)))
            results.append(gates.GateCommandResult(
                command, passed, 0 if passed else 1, "ok" if passed else "", "" if passed else "missing main", 0.01))
            if not passed:
                return gates.GateSuiteResult(False, results)
        return gates.GateSuiteResult(True, results)

    def events(self, kind):
        return [evidence._payload(event) for event in self.case.store.get_events("run", limit=-1)
                if event["kind"] == kind]

    def invoked(self, *purposes):
        return [call for call in self.events("role_invoked") if not purposes or call["purpose"] in purposes]

    def write_reply(self, workdir: Path, file: Path, reply):
        if isinstance(reply, str):
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text(reply, encoding="utf8")
            return
        if isinstance(reply, dict) and "files" in reply:
            for path, content in reply["files"].items():
                target = workdir / path
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(content, encoding="utf8")
            return
        raise AssertionError(f"Unsupported worker reply: {reply!r}")

    def review_raw(self, state, spec):
        if isinstance(spec, str):
            spec = {"verdict": spec}
        if isinstance(spec, dict) and "raw" in spec:
            return dict(spec["raw"])
        verdict = spec.get("verdict", "MINOR_FIX")
        request = state.pending.request
        issues = list(state.issues)
        required = set(request.required_issue_ids)
        reused = dict(request.reused)
        evidence_ids = [ref.id for ref in request.evidence]
        change_ids = [ref.id for ref in request.evidence if ref.kind == "change"]
        default_refs = change_ids[:1] or evidence_ids[:1]
        delta_present = bool(state.rounds)
        checks_spec = spec.get("checks", {})
        findings = spec.get("findings")
        if findings is None:
            findings = [finding()] if not issues and verdict != "PASS" else []
        issue_checks = []
        for issue in issues:
            override = checks_spec.get(issue.id)
            result_name = (override if isinstance(override, str)
                           else override.get("result") if isinstance(override, dict) else None)
            if issue.id in required:
                pass
            elif result_name == "reopened" and issue.id in reused:
                pass
            else:
                continue
            if override is None:
                result = "resolved" if issue.status == rr.IssueStatus.RESOLVED or verdict == "PASS" else "open"
                refs = default_refs
                text = "Verified against current evidence" if result == "resolved" else "Still failing"
            elif isinstance(override, str):
                result = override
                refs = default_refs
                text = "Verified against current evidence" if result == "resolved" else "Still failing"
            else:
                result = override["result"]
                refs = override.get("refs") or default_refs
                text = override.get("evidence") or (
                    "Verified against current evidence" if result == "resolved" else "Still failing")
            issue_checks.append(dict(id=issue.id, result=result, refs=list(refs), evidence=text))
        if "change_checks" in spec:
            change_checks = spec["change_checks"]
        elif delta_present:
            issue_ids = [issue.id for issue in issues]
            change_checks = [dict(id=ref_id, issue_ids=issue_ids, result="related",
                                  evidence="Change addresses the reported issue") for ref_id in change_ids]
        else:
            change_checks = []
        delta_result = spec.get("delta_result", "related" if delta_present else "not_applicable")
        raw = dict(reviews.initial_pass(), target_id=state.node.target_id,
                   candidate_id=state.candidate.candidate_id, verdict=verdict,
                   summary=spec.get("summary") or f"Review result {verdict}",
                   blocking_issues=findings, issue_checks=issue_checks,
                   change_checks=change_checks, delta_result=delta_result,
                   nitpicks=spec.get("nitpicks", []))
        if "escalate_reason" in spec:
            raw["escalate_reason"] = spec["escalate_reason"]
        return raw

    def respond(self, *args, **kw):
        call = self.case.events("role_invoked")[-1]
        purpose = call["purpose"]
        self.calls.append(purpose)
        state = self.case.store.get_repair_state(self.node)
        workdir = Path(kw["workdir"])
        file = workdir / self.path
        reply = self.replies.pop(0)
        if callable(reply):
            result = reply(file, state)
            if isinstance(result, CLIResult):
                return result
            reply = result
        if purpose == "task_execute":
            self.write_reply(workdir, file, reply)
            return CLIResult("ok", 0, "done", "", 0, [])
        if purpose == "task_repair":
            self.write_reply(workdir, file, reply)
            raw = dict(candidate_id=state.candidate.candidate_id, repairs=[
                dict(id=issue.id, action="as_suggested", files=[issue.finding.file],
                     reason="Fix title", verification="Inspect h1") for issue in state.unresolved])
            return CLIResult("ok", 0, json.dumps(raw), "", 0, [])
        if isinstance(reply, CLIResult):
            return reply
        if reply == "invalid":
            return CLIResult("ok", 0, "{}", "", 0, [])
        return CLIResult("ok", 0, json.dumps(self.review_raw(state, reply)), "", 0, [])

    async def execute(self, replies, success, *, final=None):
        self.replies = list(replies)
        actual = await self.case.engine._execute_task(**self.args)
        self.assertEqual(actual, success, self.case.store.get_task("run", "T1")["last_error"])
        self.assertFalse(self.replies)
        self.assertEqual(len(self.events("task_passed")), int(success))
        if success:
            self.assertEqual(self.git("rev-list", "--count", self.case.start + "..ms"), "1")
            self.assertEqual(self.git("show", "ms:" + self.path), final or self.expected_final)
            self.assertEqual(self.case.store.get_task("run", "T1")["status"], "PASSED")
        else:
            self.assertEqual(self.git("rev-parse", "ms"), self.case.start)
            self.assertEqual(self.case.store.get_task("run", "child")["status"], "PENDING")
        return self.case.store.get_repair_state(self.node)

    async def test_two_minor_rejects_and_inserted_bad_format(self):
        for bad_format in (False, True):
            with self.subTest(bad_format=bad_format):
                self.prepare(limit=2)
                if bad_format:
                    replies = [WRONG, "MINOR_FIX", ALMOST, "invalid", "MINOR_FIX", RIGHT, "PASS"]
                else:
                    replies = [WRONG, "MINOR_FIX", ALMOST, "MINOR_FIX", RIGHT, "PASS"]
                state = await self.execute(replies, True)
                expected = ["task_execute", "task_review", "task_repair", "task_review",
                            "task_repair", "task_review"]
                if bad_format:
                    expected.insert(4, "task_review")
                self.assertEqual(self.calls, expected)
                worker = self.invoked("task_execute", "task_repair")
                review_calls = self.invoked("task_review")
                self.assertEqual(len(worker), 3)
                self.assertEqual(len(review_calls), 4 if bad_format else 3)
                self.assertEqual([call["model"] for call in worker],
                                 [WORKER.spec, WORKER.spec, HIGH.spec])
                self.assertEqual([call["provider"] for call in worker], ["codex_sub"] * 3)
                self.assertEqual([call["role"] for call in review_calls],
                                 ["milestone_reviewer"] * len(review_calls))
                self.assertEqual([call["model"] for call in review_calls],
                                 [BACKUP.spec] * len(review_calls))
                self.assertEqual([call["correction"] for call in review_calls],
                                 [0, 0, 1, 0] if bad_format else [0, 0, 0])
                self.assertEqual(len({call["call_id"] for call in (*worker, *review_calls)}),
                                 len(worker) + len(review_calls))
                if bad_format:
                    self.assertEqual(review_calls[1]["review_id"], review_calls[2]["review_id"])
                    self.assertNotEqual(review_calls[1]["artifact_key"], review_calls[2]["artifact_key"])
                    invalid, = self.events("review_invalid")
                    self.assertEqual(invalid["action"], "correct")
                else:
                    self.assertFalse(self.events("review_invalid"))
                steps = self.events("task_step_up")
                self.assertEqual(len(steps), 1)
                self.assertEqual((steps[0]["from"], steps[0]["to"]),
                                 (f"{WORKER.provider}:{WORKER.spec}", f"{HIGH.provider}:{HIGH.spec}"))
                self.assertFalse(self.events("task_escalated"))
                routes = [payload for payload in self.events("repair_routing") if payload["phase"] == "result"]
                self.assertEqual([payload["reason"] for payload in routes],
                                 ["minor_fix", "repeated_rejection"])
                self.assertEqual([payload["actual_target"] for payload in routes],
                                 [asdict(WORKER), asdict(HIGH)])
                self.assertEqual([payload["capability_upgrade"] for payload in routes], [False, True])
                self.assertEqual([payload["role_takeover"] for payload in routes], [False, False])
                self.assertEqual((state.repairs_used, state.valid_rejects, len(state.rounds)), (2, 0, 2))
                self.assertEqual([issue.id for issue in state.issues], ["B001"])
                self.assertEqual(state.unresolved, ())
                self.assertEqual(state.issues[0].status, rr.IssueStatus.RESOLVED)
                self.assertEqual([event.disposition for event in state.issues[0].history],
                                 ["new_finding", "persistent", "resolved"])
                self.assertEqual(len(self.events("task_review_rejected")), 2)
                self.assertEqual(len(self.events("task_review_passed")), 1)
                self.assertEqual(len(self.events("merge_intent")), 1)
                receipts = self.events("gate_receipt")
                self.assertEqual([payload["passed"] for payload in receipts], [True, True, True])
                self.assertEqual(len({payload["gate_suite_id"] for payload in receipts}), 3)
                self.assertEqual(state.gate_suite.candidate, state.candidate)
                self.assertTrue(state.gate_suite.passed)
                self.assertEqual(len(self.gate_runs), 3)
                for call in self.invoked("task_repair"):
                    prompt_file = (self.case.engine._runtime_dir("run") / "prompts"
                                   / (call["artifact_key"] + ".md"))
                    data = repair_prompt(prompt_file)
                    self.assertEqual([item["id"] for item in data["must_fix"]], ["B001"])
                    self.assertEqual(data["must_fix"][0]["clause"]["text"], "Restore correct h1.")
                    self.assertEqual(data["allowed_files"], [PATH])
                    self.assertEqual(data["approved_scope"][0]["path"], PATH)
                    self.assertEqual(data["baseline"]["round"], call["round"])
                    self.assertEqual(data["baseline"]["candidate"]["candidate_id"],
                                     state.rounds[call["round"] - 1].input_candidate.candidate_id)

    async def test_major_rework_takeover_and_expert_step_up(self):
        for expert in (False, True):
            with self.subTest(expert=expert):
                task = None
                if expert:
                    task = TaskSpec("T1", "Heading", domain="backend", tier=TaskTier.CRITICAL,
                                    assignee_role=EXPERT.role, reviewer_role="milestone_reviewer",
                                    verify_cmd="check-main", max_review_rejects=2, max_self_heal=1,
                                    allowed_paths=[PATH])
                self.prepare(limit=2, task=task)
                state = await self.execute([WRONG, "MAJOR_REWORK", RIGHT, "PASS"], True)
                self.assertEqual(self.calls, ["task_execute", "task_review", "task_repair", "task_review"])
                worker = self.invoked("task_execute", "task_repair")
                target = EXPERT_HIGH if expert else EXPERT
                self.assertEqual([call["model"] for call in worker],
                                 [EXPERT.spec if expert else WORKER.spec, target.spec])
                route, = [payload for payload in self.events("repair_routing") if payload["phase"] == "result"]
                self.assertEqual(route["reason"], "major_rework")
                self.assertEqual(route["actual_target"], asdict(target))
                self.assertEqual(route["role_takeover"], not expert)
                self.assertTrue(route["capability_upgrade"])
                self.assertEqual(len(self.events("task_escalated")), int(not expert))
                step, = self.events("task_step_up")
                start = EXPERT if expert else WORKER
                self.assertEqual((step["from"], step["to"]),
                                 (f"{start.provider}:{start.spec}", f"{target.provider}:{target.spec}"))
                self.assertEqual((state.repairs_used, state.valid_rejects, len(state.rounds)), (1, 0, 1))
                self.assertEqual(state.duty.takeover_reason,
                                 None if expert else rr.TakeoverReason.MAJOR)
                self.assertIn(rr.ReviewSource.UPGRADE, state.duty.sources)
                self.assertTrue(state.review_required)
                task_row = self.case.store.get_task("run", "T1")
                self.assertEqual(task_row["current_role"], "critical_executor")
                self.assertEqual(bool(task_row["escalated"]), not expert)
                self.assertEqual(state.issues[0].status, rr.IssueStatus.RESOLVED)
                self.assertEqual([payload["passed"] for payload in self.events("gate_receipt")], [True, True])
                replay = repair_prompt(self.case.engine._runtime_dir("run") / "prompts"
                                       / (worker[1]["artifact_key"] + ".md"))
                self.assertEqual([item["id"] for item in replay["must_fix"]], ["B001"])
                self.assertEqual(replay["allowed_files"], [PATH])
                self.assertEqual(replay["baseline"]["candidate"]["candidate_id"],
                                 state.rounds[0].input_candidate.candidate_id)
                self.assertEqual(replay["read_only"]["criteria"][0]["text"], "Restore correct h1.")

    async def test_major_takeover_does_not_reset_review_budget(self):
        self.prepare(limit=1, command=None)
        state = await self.execute([WRONG, "MAJOR_REWORK", ALMOST, "MINOR_FIX"], False)
        self.assertEqual(self.calls, ["task_execute", "task_review", "task_repair", "task_review"])
        self.assertEqual((state.valid_rejects, state.repairs_used, len(state.rounds)), (2, 1, 1))
        self.assertEqual(len(self.events("task_step_up")), 1)
        self.assertEqual(len(self.events("task_escalated")), 1)
        stopped, = self.events("repair_stopped")
        self.assertEqual((stopped["reason"], stopped["valid_rejects"], stopped["repairs_used"],
                          stopped["repair_limit"], stopped["unresolved"]),
                         ("budget_exhausted", 2, 1, 1, ["B001"]))
        self.assertEqual(state.issues[0].status, rr.IssueStatus.OPEN)
        self.assertEqual(self.case.store.get_task("run", "T1")["current_role"], "critical_executor")
        self.assertEqual(self.git("rev-parse", "ms"), self.case.start)
        self.assertFalse(self.events("merge_intent"))

    async def test_trusted_regression_upgrades_with_evidence(self):
        self.prepare(limit=3, efforts=("medium", "high", "max"), command=None)
        state = await self.execute([
            WRONG,
            {"verdict": "MINOR_FIX", "summary": "Two blockers",
             "findings": [finding("Wrong title A"), finding("Missing footer B", category="footer")]},
            RIGHT,
            {"verdict": "MINOR_FIX", "summary": "A fixed; B open",
             "checks": {"B001": "resolved", "B002": "open"}},
            WRONG,
            {"verdict": "MINOR_FIX", "summary": "A regressed",
             "checks": {
                 "B001": {"result": "reopened", "refs": ["H1"],
                          "evidence": "H1 removes the title guard, so the old Wrong title A returns"},
                 "B002": "resolved",
             }},
            RIGHT,
            "PASS",
        ], True)
        self.assertEqual(self.calls, ["task_execute", "task_review", "task_repair", "task_review",
                                      "task_repair", "task_review", "task_repair", "task_review"])
        routes = [payload for payload in self.events("repair_routing") if payload["phase"] == "result"]
        self.assertEqual([payload["reason"] for payload in routes],
                         ["minor_fix", "repeated_rejection", "regression"])
        self.assertEqual([payload["actual_target"] for payload in routes],
                         [asdict(WORKER), asdict(HIGH), asdict(MAX)])
        self.assertEqual(routes[2]["regression"]["kind"], "change")
        self.assertEqual(routes[2]["regression"]["issue_id"], "B001")
        self.assertTrue(routes[2]["capability_upgrade"])
        self.assertFalse(routes[2]["role_takeover"])
        self.assertEqual([step["to"] for step in self.events("task_step_up")],
                         [f"{HIGH.provider}:{HIGH.spec}", f"{MAX.provider}:{MAX.spec}"])
        self.assertFalse(self.events("task_escalated"))
        self.assertEqual((state.repairs_used, state.valid_rejects, len(state.rounds)), (3, 0, 3))
        self.assertEqual([issue.id for issue in state.issues], ["B001", "B002"])
        self.assertEqual([issue.status for issue in state.issues],
                         [rr.IssueStatus.RESOLVED, rr.IssueStatus.RESOLVED])
        self.assertEqual([event.disposition for event in state.issues[0].history],
                         ["new_finding", "resolved", "regression", "resolved"])
        self.assertFalse(self.events("gate_receipt"))
        self.assertIsNone(state.gate_suite)
        self.assertEqual(state.rounds[1].input_candidate, state.rounds[0].output_candidate)
        self.assertEqual(state.rounds[2].input_candidate, state.rounds[1].output_candidate)
        last_repair = self.invoked("task_repair")[-1]
        data = repair_prompt(self.case.engine._runtime_dir("run") / "prompts"
                             / (last_repair["artifact_key"] + ".md"))
        self.assertEqual([item["id"] for item in data["must_fix"]], ["B001"])
        self.assertEqual([item["id"] for item in data["must_preserve"]], ["B002"])
        self.assertEqual(data["allowed_files"], [PATH])
        self.assertEqual(data["baseline"]["candidate"]["candidate_id"],
                         state.rounds[2].input_candidate.candidate_id)
        self.assertEqual(data["read_only"]["criteria"][0]["text"], "Restore correct h1.")

    async def test_budget_limits_and_task_specific_override(self):
        for limit in (0, 1, 2, 3):
            with self.subTest(limit=limit):
                self.prepare(limit=limit, efforts=("medium", "high", "max"), command=None)
                if limit == 0:
                    state = await self.execute([WRONG, "MINOR_FIX"], False)
                    self.assertEqual(self.calls, ["task_execute", "task_review"])
                    self.assertEqual((state.valid_rejects, state.repairs_used, state.rounds), (1, 0, ()))
                    stopped, = self.events("repair_stopped")
                    self.assertEqual((stopped["reason"], stopped["valid_rejects"],
                                      stopped["repairs_used"], stopped["repair_limit"],
                                      stopped["unresolved"]),
                                     ("budget_exhausted", 1, 0, 0, ["B001"]))
                    self.assertFalse(self.events("task_step_up"))
                    self.assertFalse(self.events("gate_receipt"))
                    continue
                contents = [ALMOST, "<main><h1>Closer</h1></main>", RIGHT]
                replies = [WRONG]
                for index in range(limit):
                    replies += ["MINOR_FIX", contents[index]]
                replies.append("PASS")
                state = await self.execute(replies, True, final=contents[limit - 1])
                expected_targets = [WORKER, HIGH, MAX][:limit]
                self.assertEqual(len(self.invoked("task_execute", "task_repair")), limit + 1)
                self.assertEqual(len(self.invoked("task_review")), limit + 1)
                self.assertEqual([call["model"] for call in self.invoked("task_execute", "task_repair")],
                                 [WORKER.spec] + [target.spec for target in expected_targets])
                self.assertEqual(len(self.events("task_step_up")), max(0, limit - 1))
                routes = [payload for payload in self.events("repair_routing") if payload["phase"] == "result"]
                self.assertEqual([payload["reason"] for payload in routes],
                                 ["minor_fix"] + ["repeated_rejection"] * (limit - 1))
                self.assertEqual([payload["actual_target"] for payload in routes],
                                 [asdict(target) for target in expected_targets])
                self.assertEqual((state.repairs_used, state.valid_rejects, len(state.rounds)),
                                 (limit, 0, limit))
                self.assertFalse(self.events("gate_receipt"))
                self.assertEqual(len(self.events("task_review_rejected")), limit)
                self.assertEqual(len(self.events("task_passed")), 1)
        for task_limit, policy_limit in ((1, 0),):
            with self.subTest(task_limit=task_limit, policy_limit=policy_limit):
                self.prepare(limit=task_limit, policy_limit=policy_limit, command=None)
                state = await self.execute([WRONG, "MINOR_FIX", ALMOST, "PASS"], True, final=ALMOST)
                self.assertEqual((state.repair_limit, state.repairs_used, state.valid_rejects), (1, 1, 0))
                self.assertEqual(len(self.invoked("task_repair")), 1)

    async def test_stop_reasons_without_false_upgrade(self):
        for mode in ("highest", "unknown_effort", "locked"):
            with self.subTest(mode=mode):
                efforts = ("medium", "high", "max") if mode == "highest" else ("medium", "high")
                if mode == "unknown_effort":
                    models = [entry(t, "default", ("medium", "high")) for t in (WORKER, EXPERT, BACKUP)]
                    self.prepare(limit=2, efforts=None, command=None)
                    self.enterContext(patch("vibebaton.model_catalog.get_model_catalog",
                                            return_value={"models": models}))
                elif mode == "highest":
                    task = TaskSpec("T1", "Heading", domain="backend", tier=TaskTier.CRITICAL,
                                    assignee_role=EXPERT.role, reviewer_role="milestone_reviewer",
                                    verify_cmd=None, max_review_rejects=4, max_self_heal=1,
                                    allowed_paths=[PATH])
                    self.prepare(task=task, efforts=efforts)
                else:
                    self.prepare(limit=2, efforts=efforts, command=None,
                                 node_model=WORKER.provider + ":" + WORKER.spec)
                if mode == "highest":
                    replies = [WRONG, "MINOR_FIX", ALMOST, "MINOR_FIX",
                               "<main><h1>Closer</h1></main>", "MINOR_FIX",
                               "<main><h1>Right</h1></main>", "MINOR_FIX"]
                else:
                    replies = [WRONG, "MINOR_FIX", ALMOST, "MINOR_FIX"]
                state = await self.execute(replies, False)
                routes = [payload for payload in self.events("repair_routing") if payload["phase"] == "result"]
                expected_reason = {"highest": "no_eligible_upgrade", "unknown_effort": "unknown_effort",
                                   "locked": "locked"}[mode]
                self.assertEqual(routes[-1]["status"], "stopped")
                self.assertEqual(routes[-1]["reason"], expected_reason)
                self.assertIsNone(routes[-1]["actual_target"])
                if mode == "highest":
                    self.assertEqual([payload["actual_target"] for payload in routes[:-1]],
                                     [asdict(EXPERT), asdict(EXPERT_HIGH), asdict(EXPERT_MAX)])
                    self.assertEqual([payload["reason"] for payload in routes[:-1]],
                                     ["minor_fix", "repeated_rejection", "repeated_rejection"])
                    self.assertEqual(len(self.events("task_step_up")), 2)
                    self.assertEqual([step["to"] for step in self.events("task_step_up")],
                                     [f"{EXPERT_HIGH.provider}:{EXPERT_HIGH.spec}",
                                      f"{EXPERT_MAX.provider}:{EXPERT_MAX.spec}"])
                    self.assertEqual((state.repairs_used, state.valid_rejects, len(state.rounds)), (3, 4, 3))
                else:
                    self.assertFalse(self.events("task_step_up"))
                    self.assertFalse(self.events("task_escalated"))
                    self.assertEqual((state.repairs_used, state.valid_rejects, len(state.rounds)), (1, 2, 1))
                self.assertEqual(self.git("rev-parse", "ms"), self.case.start)
                self.assertFalse(self.events("merge_intent"))
                self.assertEqual(len(self.invoked("task_repair")),
                                 3 if mode == "highest" else 1)

    async def test_core_scene_rejections_upgrade_and_never_merge_when_open(self):
        slot = BACKUP.provider + ":" + BACKUP.spec
        table = {"backend_core": {"review": [slot]}}

        def scene_task(limit):
            return TaskSpec("T1", "Heading", domain="backend", tier=TaskTier.CRITICAL,
                            assignee_role="critical_executor", reviewer_role=None,
                            verify_cmd=None, max_review_rejects=limit,
                            max_self_heal=1, allowed_paths=[PATH])

        for limit in (0, 2):
            with self.subTest(limit=limit):
                self.prepare(task=scene_task(limit), scene_table=table)
                if limit == 0:
                    state = await self.execute([WRONG, "MINOR_FIX"], False)
                    self.assertEqual(self.calls, ["task_execute", "task_review"])
                    self.assertEqual((state.valid_rejects, state.repairs_used, state.rounds), (1, 0, ()))
                    stopped, = self.events("repair_stopped")
                    self.assertEqual((stopped["reason"], stopped["unresolved"], stopped["repair_limit"]),
                                     ("budget_exhausted", ["B001"], 0))
                else:
                    state = await self.execute(
                        [WRONG, "MINOR_FIX", ALMOST, "MINOR_FIX", RIGHT, "PASS"], True)
                    self.assertEqual(self.calls, ["task_execute", "task_review", "task_repair",
                                                  "task_review", "task_repair", "task_review"])
                    routes = [payload for payload in self.events("repair_routing")
                              if payload["phase"] == "result"]
                    self.assertEqual([payload["reason"] for payload in routes],
                                     ["minor_fix", "repeated_rejection"])
                    self.assertEqual([payload["actual_target"] for payload in routes],
                                     [asdict(EXPERT), asdict(EXPERT_HIGH)])
                    self.assertEqual([step["to"] for step in self.events("task_step_up")],
                                     [f"{EXPERT_HIGH.provider}:{EXPERT_HIGH.spec}"])
                    self.assertEqual((state.repairs_used, state.valid_rejects, len(state.rounds)),
                                     (2, 0, 2))
                    self.assertTrue(all(issue.status == rr.IssueStatus.RESOLVED for issue in state.issues))
                self.assertEqual((state.duty.scene_domain, state.duty.scene_slot), ("backend", (slot,)))
                self.assertEqual(state.duty.sources, (
                    (rr.ReviewSource.SCENE, rr.ReviewSource.REJECT) if limit == 0 else
                    (rr.ReviewSource.SCENE, rr.ReviewSource.REJECT, rr.ReviewSource.UPGRADE)
                ))
                review_calls = self.invoked("task_review")
                self.assertTrue(all(call["role"] == "micro_orchestrator" for call in review_calls))
                self.assertTrue(all(call["provider"] == BACKUP.provider and call["model"] == BACKUP.spec
                                    for call in review_calls))
                self.assertEqual(state.reviews[0].review.request.review_kind, "scene_core_review")
                self.assertFalse(self.events("task_scene_review_unresolved"))
                self.assertFalse(self.events("gate_receipt"))
                self.assertIsNone(state.gate_suite)
                self.assertTrue(state.review_required)
                if limit == 0:
                    self.assertEqual(self.git("rev-parse", "ms"), self.case.start)
                    self.assertFalse(self.events("task_passed"))
                else:
                    self.assertEqual(self.git("rev-list", "--count", self.case.start + "..ms"), "1")
                    self.assertEqual(self.git("show", "ms:" + PATH), RIGHT)

    async def test_core_scene_bad_review_waits_and_cannot_merge(self):
        slot = BACKUP.provider + ":" + BACKUP.spec
        table = {"backend_core": {"review": [slot]}}
        task = TaskSpec("T1", "Heading", domain="backend", tier=TaskTier.CRITICAL,
                        assignee_role="critical_executor", reviewer_role=None, verify_cmd=None,
                        max_review_rejects=2, max_self_heal=1, allowed_paths=[PATH])
        self.prepare(task=task, scene_table=table)
        state = await self.execute([WRONG, "invalid", "invalid"], False)
        self.assertEqual(self.calls, ["task_execute", "task_review", "task_review"])
        self.assertEqual(self.case.store.get_run("run")["status"], "WAITING_HUMAN")
        self.assertEqual(self.case.store.get_task("run", "T1")["status"], "WAITING_HUMAN")
        self.assertEqual(state.pending.kind, "review_wait")
        self.assertEqual(state.approval.purpose, rr.ApprovalPurpose.REVIEW_RETRY)
        self.assertEqual((state.valid_rejects, state.repairs_used, state.rounds, state.reviews), (0, 0, (), ()))
        self.assertEqual([payload["action"] for payload in self.events("review_invalid")], ["correct", "wait"])
        self.assertEqual([call["correction"] for call in self.invoked("task_review")], [0, 1])
        self.assertEqual(len(self.case.store.list_open_decisions("run")), 1)
        self.assertFalse(self.events("task_scene_review_unresolved"))
        self.assertFalse(self.events("task_passed"))
        self.assertFalse(self.events("merge_intent"))
        self.assertEqual(self.git("rev-parse", "ms"), self.case.start)
        self.assertEqual(self.case.store.get_task("run", "child")["status"], "PENDING")

    async def test_core_scene_small_project_keeps_lean_calls(self):
        slot = BACKUP.provider + ":" + BACKUP.spec
        task = TaskSpec("T1", "Heading", domain="backend", tier=TaskTier.CRITICAL,
                        assignee_role="critical_executor", reviewer_role=None,
                        verify_cmd=None, max_review_rejects=2, max_self_heal=1,
                        allowed_paths=[PATH])
        self.prepare(task=task, scene_table={"backend_core": {"review": [slot]}},
                     project_size="small")
        state = await self.execute([RIGHT], True)
        self.assertIsNone(state)
        self.assertEqual(self.calls, ["task_execute"])
        self.assertFalse(self.events("task_review"))
        self.assertFalse(self.events("task_scene_review_unresolved"))
        self.assertEqual(len(self.events("task_passed")), 1)
        self.assertFalse(self.events("merge_intent"))
        self.assertFalse(self.events("gate_receipt"))

    async def test_legacy_scene_unresolved_keeps_historical_merge(self):
        def harness():
            case = scenes.SceneTaskTests()
            case.enterContext = self.enterContext
            case.setUp()
            return case

        case = harness()
        case.script_reviews(VerdictKind.PLAN_AMENDMENT)
        run = await case.execute(case.core_task, case.core_scenes)
        case.assert_unresolved(run, "plan_amendment", VerdictKind.PLAN_AMENDMENT)
        self.assertEqual(case.store.repair_contract(run), rr.Contract.LEGACY)
        self.assertIsNone(case.store.get_repair_state(rr.NodeKey(run, "task", "T1")))

        case = harness()
        case.core_task = replace(case.core_task, max_review_rejects=0)
        case.script_reviews(VerdictKind.MINOR_FIX)
        run = await case.execute(case.core_task, case.core_scenes)
        case.assert_unresolved(run, "rejects_exhausted", VerdictKind.MINOR_FIX, rejects=0)
        self.assertEqual(case.store.repair_contract(run), rr.Contract.LEGACY)
        self.assertIsNone(case.store.get_repair_state(rr.NodeKey(run, "task", "T1")))

    async def test_regate_failure_self_heal_keeps_issue_baseline_and_scope(self):
        round_one = "<main><h1>Right</h1><footer>pending</footer></main>"
        final = "<main><h1>Right</h1><footer>done</footer></main>"
        self.prepare(limit=2)
        state = await self.execute([
            WRONG,
            {"verdict": "MAJOR_REWORK", "summary": "Footer and heading",
             "findings": [finding("Footer pending", category="footer"), finding("Wrong h1")]},
            round_one,
            {"verdict": "MINOR_FIX", "summary": "Heading fixed; footer pending",
             "checks": {"B001": "open", "B002": "resolved"}},
            BROKEN,
            final,
            {"verdict": "PASS", "summary": "Both fixed",
             "checks": {"B001": "resolved", "B002": "resolved"}},
        ], True, final=final)
        self.assertEqual(self.calls, ["task_execute", "task_review", "task_repair", "task_review",
                                      "task_repair", "task_repair", "task_review"])
        worker = self.invoked("task_execute", "task_repair")
        self.assertEqual(len(worker), 4)
        self.assertEqual([call["model"] for call in worker],
                         [WORKER.spec, EXPERT.spec, EXPERT_HIGH.spec, EXPERT_HIGH.spec])
        self.assertEqual([call.get("self_heal", False) for call in self.invoked("task_repair")],
                         [False, False, True])
        self.assertEqual([call["attempt"] for call in self.invoked("task_repair")], [1, 1, 2])
        routes = [payload for payload in self.events("repair_routing") if payload["phase"] == "result"]
        self.assertEqual([payload["reason"] for payload in routes],
                         ["major_rework", "repeated_rejection", "self_heal"])
        self.assertEqual([payload["round"] for payload in routes], [1, 2, 2])
        self.assertEqual([payload["actual_target"] for payload in routes],
                         [asdict(EXPERT), asdict(EXPERT_HIGH), asdict(EXPERT_HIGH)])
        self.assertEqual([payload["capability_upgrade"] for payload in routes], [True, True, False])
        self.assertEqual([payload["role_takeover"] for payload in routes], [True, False, False])
        self.assertEqual(len(self.events("task_escalated")), 1)
        self.assertEqual(len(self.events("task_step_up")), 2)
        task_row = self.case.store.get_task("run", "T1")
        self.assertEqual((task_row["self_heal_count"], task_row["attempts"]), (1, 1))
        self.assertEqual((state.repairs_used, state.valid_rejects, len(state.rounds)), (2, 0, 2))
        self.assertEqual(len(state.rounds[0].attempts), 1)
        self.assertEqual(len(state.rounds[1].attempts), 2)
        self.assertEqual(state.rounds[1].input_candidate, state.rounds[0].output_candidate)
        self.assertEqual((state.rounds[0].issue_ids, state.rounds[1].issue_ids),
                         (("B001", "B002"), ("B001",)))
        self.assertEqual((state.rounds[0].allowed_files, state.rounds[1].allowed_files),
                         ((PATH,), (PATH,)))
        self.assertEqual(state.rounds[1].output_candidate, state.candidate)
        self.assertEqual([issue.id for issue in state.issues], ["B001", "B002"])
        self.assertTrue(all(issue.status == rr.IssueStatus.RESOLVED for issue in state.issues))
        self.assertEqual([event.disposition for event in state.issues[0].history],
                         ["new_finding", "persistent", "resolved"])
        self.assertEqual([event.disposition for event in state.issues[1].history],
                         ["new_finding", "resolved", "resolved"])
        scopes = self.events("repair_scope_checked")
        self.assertEqual([payload["result"] for payload in scopes],
                         ["pending_review", "gate_failed", "pending_review"])
        self.assertEqual(scopes[0]["baseline"]["round"], 1)
        self.assertEqual(scopes[0]["baseline"]["candidate"], asdict(state.rounds[0].input_candidate))
        self.assertEqual(scopes[0]["issue_ids"], ["B001", "B002"])
        self.assertEqual(scopes[1]["baseline"], scopes[2]["baseline"])
        self.assertEqual(scopes[1]["baseline"]["round"], 2)
        self.assertEqual(scopes[1]["baseline"]["candidate"], asdict(state.rounds[1].input_candidate))
        self.assertEqual((scopes[1]["issue_ids"], scopes[2]["issue_ids"]), (["B001"], ["B001"]))
        self.assertEqual(scopes[1]["charge_id"], self.invoked("task_repair")[1]["call_id"])
        receipts = self.events("gate_receipt")
        self.assertEqual([payload["passed"] for payload in receipts], [True, True, False, True])
        self.assertEqual(len({payload["gate_suite_id"] for payload in receipts}), 4)
        self.assertEqual(len({payload["candidate"]["candidate_id"] for payload in receipts}), 4)
        self.assertEqual(receipts[0]["candidate"], asdict(state.rounds[0].input_candidate))
        self.assertEqual(receipts[1]["candidate"], asdict(state.rounds[0].output_candidate))
        self.assertEqual(receipts[3]["candidate"], asdict(state.candidate))
        self.assertTrue(all(payload["candidate"]["candidate_id"] != receipts[3]["candidate"]["candidate_id"]
                            for payload in receipts[:3]))
        self.assertEqual(len(self.events("gate_started")), 4)
        self.assertEqual(state.gate_suite.candidate, state.candidate)
        self.assertEqual(state.gate_suite.receipt_ids, ("G1",))
        final_request = state.reviews[-1].review.request
        self.assertIn("G1", [ref.id for ref in final_request.evidence if ref.kind == "gate"])
        prompts = [repair_prompt(self.case.engine._runtime_dir("run") / "prompts"
                                 / (call["artifact_key"] + ".md"))
                   for call in self.invoked("task_repair")]
        self.assertEqual([item["id"] for item in prompts[0]["must_fix"]], ["B001", "B002"])
        self.assertEqual(prompts[0]["must_preserve"], [])
        for data in prompts[1:]:
            self.assertEqual([item["id"] for item in data["must_fix"]], ["B001"])
            self.assertEqual([item["id"] for item in data["must_preserve"]], ["B002"])
            self.assertEqual(data["allowed_files"], [PATH])
            self.assertEqual([entry["path"] for entry in data["approved_scope"]], [PATH])
            self.assertEqual(data["approved_scope"][0]["issue_id"], "B001")
            self.assertEqual(data["must_fix"][0]["finding"]["file"], PATH)
            self.assertEqual(data["must_preserve"][0]["clause"]["text"], "Restore correct h1.")
            self.assertEqual(data["baseline"]["round"], 2)
            self.assertEqual(data["baseline"]["candidate"]["candidate_id"],
                             state.rounds[1].input_candidate.candidate_id)
        self.assertIn("FAIL", prompts[2]["gate_result"])
        self.assertIn("missing main", prompts[2]["gate_result"])
        self.assertEqual(len(self.events("merge_intent")), 1)
        self.assertEqual(self.git("rev-list", "--count", self.case.start + "..ms"), "1")
        self.assertEqual(self.git("show", "ms:" + PATH), final)
        self.assertEqual(self.case.store.get_task("run", "child")["status"], "PENDING")

        persisted = self.case.store.get_repair_state(self.node)
        self.assertEqual(rr.decode_state(json.dumps(asdict(persisted))), persisted)
        self.assertEqual(persisted.reviews[-1].effective_verdict, VerdictKind.PASS)
        self.assertEqual([issue.id for issue in persisted.issues], ["B001", "B002"])
        self.assertEqual(persisted.rounds[1].input_candidate, persisted.rounds[0].output_candidate)
        self.assertEqual(persisted.rounds[1].issue_ids, ("B001",))
        self.assertEqual(persisted.rounds[1].allowed_files, (PATH,))

        baseline = rr.RepairBaseline(persisted.rounds[1].input_candidate, 2)
        scope = rr.RepairScope(baseline, rr.OuterScope((PATH,)), ("B001",),
                               (rr.RepairPath("B001", PATH, "modify", "Fix footer"),))
        self.assertEqual(scope.allowed_files, (PATH,))
        self.assertEqual(scope.issue_ids, ("B001",))
        self.assertEqual([item.issue_id for item in scope.paths], ["B001"])
        self.assertFalse(scope.outer.permits(baseline.candidate, OTHER, "modify", "B001"))
        receipt = rr.validate_repair_receipt({
            "candidate_id": baseline.candidate.candidate_id,
            "repairs": [dict(id="B001", action="as_suggested", files=[PATH],
                             reason="Fix footer", verification="Inspect footer")],
        }, scope)
        manifest = rr.DeltaManifest(
            baseline,
            replace(baseline.candidate, candidate_id="next", candidate_sha="sha-next", tree_sha="tree-next"),
            (rr.FileDelta(PATH, "modify", (rr.ChangeBlock("H1", "footer patch"),)),),
            complete=True,
        )
        self.assertTrue(rr.check_repair_delta(scope, manifest, receipt).ok)
        self.assertFalse(rr.check_repair_delta(
            scope, replace(manifest, baseline=rr.RepairBaseline(baseline.candidate, 1)), receipt).ok)
        self.assertFalse(rr.check_repair_delta(
            scope, manifest, replace(receipt, baseline=rr.RepairBaseline(baseline.candidate, 1))).ok)
        for bad in (
            dict(candidate_id=persisted.candidate.candidate_id),
            dict(candidate_id=state.rounds[0].input_candidate.candidate_id),
        ):
            with self.subTest(bad=bad), self.assertRaises(SchemaValidationError):
                rr.validate_repair_receipt({
                    "candidate_id": bad["candidate_id"],
                    "repairs": [dict(id="B001", action="as_suggested", files=[PATH],
                                     reason="Fix footer", verification="Inspect footer")],
                }, scope)
        for files in ([OTHER], [PATH, OTHER], []):
            with self.subTest(files=files), self.assertRaises(SchemaValidationError):
                rr.validate_repair_receipt({
                    "candidate_id": baseline.candidate.candidate_id,
                    "repairs": [dict(id="B001", action="as_suggested", files=files,
                                     reason="Fix footer", verification="Inspect footer")],
                }, scope)


class RepairEvidenceBindingTests(unittest.TestCase):
    def test_wrong_sha_and_cross_round_receipts_cannot_advance(self):
        node = rr.NodeKey("run", "task", "T1")
        candidate = rr.Candidate(node, 0, "C17", "a" * 40, "b" * 40, "c" * 40)
        validation = rr.ValidationRound(candidate, "suite-1", ("check-main",))
        receipt = rr.CommandReceipt(validation, 1, 1, "check-main", "log-1", 0)
        suite = rr.validate_gate_suite(validation, (receipt,), observed=candidate, clean=True)
        self.assertEqual(suite.receipt_ids, ("G1",))
        wrong = replace(candidate, candidate_sha="d" * 40)
        with self.assertRaises(SchemaValidationError):
            rr.validate_gate_suite(validation, (receipt,), observed=wrong, clean=True)
        other_round = rr.ValidationRound(candidate, "suite-2", ("check-main",))
        with self.assertRaises(SchemaValidationError):
            rr.validate_gate_suite(other_round, (receipt,), observed=candidate, clean=True)
        with self.assertRaises(SchemaValidationError):
            rr.validate_gate_suite(validation, (replace(receipt, validation=other_round),),
                                   observed=candidate, clean=True)
        request = rr.ReviewRequest("R1", candidate, "task", (), ())
        state = rr.NodeState(node, 0, 2, candidate, suite, pending=rr.Pending("review", request))
        state = rr.apply_review(state, rr.Review(request, "reviewer", VerdictKind.PASS, "ok"))
        facts = rr.ProgressFacts(candidate, ("check-main",), suite, (), ())
        rr.require_progress(state, rr.MergePath.TASK, facts)
        with self.assertRaises(SchemaValidationError):
            rr.require_progress(state, rr.MergePath.TASK, replace(facts, gates=None))
        with self.assertRaises(SchemaValidationError):
            rr.require_progress(state, rr.MergePath.TASK, replace(facts, candidate=wrong))
        cross_round = replace(suite, gate_suite_id="suite-2")
        with self.assertRaises(SchemaValidationError):
            rr.require_progress(state, rr.MergePath.TASK, replace(facts, gates=cross_round))
        intent = rr.MergeIntent(rr.MergePath.TASK, candidate, "refs/heads/task", candidate.candidate_sha,
                                "refs/heads/ms", "a" * 40, candidate.tree_sha)
        ready = rr.prepare_merge(state, facts, intent)
        rr.require_completion(ready, facts, intent=intent, result_sha="e" * 40,
                              target_sha="e" * 40, target_tree=candidate.tree_sha)
        for change in (dict(result_sha="f" * 40, target_sha="e" * 40),
                       dict(result_sha="e" * 40, target_sha="f" * 40),
                       dict(result_sha="e" * 40, target_sha="e" * 40, target_tree="other"),
                       dict(result_sha="", target_sha="e" * 40)):
            with self.subTest(change=change), self.assertRaises(SchemaValidationError):
                proof = dict(intent=intent, result_sha="e" * 40, target_sha="e" * 40,
                             target_tree=candidate.tree_sha) | change
                rr.require_completion(ready, facts, **proof)
        with self.assertRaises(SchemaValidationError):
            rr.require_completion(ready, replace(facts, open_decisions=("pending",)),
                                  intent=intent, result_sha="e" * 40, target_sha="e" * 40,
                                  target_tree=candidate.tree_sha)

    def test_untouched_old_defect_is_not_a_verified_regression(self):
        from tests import test_repair_thresholds as thresholds
        from tests.test_repair_routing import WORKER as worker

        state = thresholds.seal_mechanical(routing.initial("task", limit=2), worker)
        request = rr.ReviewRequest("r1", state.candidate, "task", (),
                                   (rr.EvidenceRef("H1", "change", "diff"),))
        state = rr.queue_review(state, rr.ReviewDispatch(
            request, rr.GateSuite("s1", state.candidate, True)))
        old = rr.Finding("old.py", "bug", "Old defect in untouched file", "AC-1", "fix", "test", line=1)
        review = rr.Review(request, "reviewer", VerdictKind.MINOR_FIX, "Old defect", (old,),
                           artifact_key="raw")
        state = rr.apply_review(state, review)
        self.assertEqual((state.valid_rejects, len(state.rounds)), (1, 1))
        proof = rr.RegressionProof("r1", changed_path="old.py",
                                   violation="H1 removed guard so old defect returns")
        self.assertFalse(proof.verified(state))
        decision = rr.choose_repair(state, replace(routing_fixture(), regression=proof))
        self.assertEqual(decision.action, "dispatch")
        self.assertEqual(decision.reason, "minor_fix")
        self.assertEqual(decision.option, rr.RepairOption(worker))
        self.assertFalse(decision.option.capability_upgrade)


if __name__ == "__main__":
    unittest.main()
