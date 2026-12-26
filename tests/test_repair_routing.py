"""Golden routing examples with offline dispatch and temporary SQLite ledgers."""
import json
import subprocess
import unittest
from contextlib import asynccontextmanager
from dataclasses import asdict, replace
from unittest.mock import patch

from tests import repair_fixtures as fx
from tests.test_engine_poll_and_cleanup import EngineHarness
from vibebaton import review_repair as rr
from vibebaton.cli_runner import CLIResult
from vibebaton.config import FallbackTarget, ProviderConfig, RoleConfig
from vibebaton.engine import RepairStopped, _NodeModelReassigned, _ProviderQuotaExhausted
from vibebaton.model_catalog import ModelCatalogEntry
from vibebaton.panel_ranking import normalize_model_name
from vibebaton.schemas import MilestoneSpec, PlanDAG, RunLimitPause, RunStatus, TaskSpec, VerdictKind


WORKER = rr.RepairTarget.from_spec("bulk_worker", "codex_sub", "gpt-6-luna@medium+fast")
EXPERT = rr.RepairTarget("critical_executor", "codex_sub", "gpt-6.1-terra", "medium")
CORE = rr.RepairTarget("critical_executor", "gemini_sub", "gemini-4-carbon", "medium")
BACKUP = rr.RepairTarget("bulk_worker", "dsh", "deepseek-v4-pro", "medium")
HIGH = replace(WORKER, effort="high")
MAX = replace(WORKER, effort="max")


def entry(t, source="cli_models", efforts=("medium", "high", "max")):
    return ModelCatalogEntry(
        id=t.model, label=t.model, family="fixture", status="synced", rank=1,
        cost_tier="standard", providers=[t.provider], provider_listed=[t.provider],
        provider_efforts={t.provider: list(efforts)}, effort_sources={t.provider: source},
        provider_speeds={t.provider: ["fast"]}, default_effort="medium", efforts=list(efforts),
    )


def routing(*seats, fixed=False, allow=False):
    seats = seats or (rr.RepairSeat(WORKER, "lineup" if fixed else "default"),
                      rr.RepairSeat(EXPERT, "default", "expert"))
    auth = rr.RepairAuthorization("workspace", seats, allow)
    targets = (WORKER, EXPERT, CORE, BACKUP)
    ranks = {normalize_model_name(t.model): i for i, t in enumerate((EXPERT, CORE, WORKER, BACKUP), 1)}
    ready = {replace(s.target, effort=e): "ready" for s in seats for e in ("medium", "high", "max")}
    return rr.RepairRouting(auth, tuple(map(entry, targets)), ready, domain="backend",
                            ranking={"boards": {"Agentic Code": {"ranks": ranks}}})


def initial(kind="task", limit=2):
    node = rr.NodeKey("run", kind, "T1")
    return rr.NodeState(node, 0, limit, rr.Candidate(node, 0, "c0", "base", "head", "tree"))


def reviewed(state, verdict=VerdictKind.MINOR_FIX, new=1, persistent=False, *, cause="", failed_check="", message=""):
    request = rr.ReviewRequest(f"r{len(state.reviews)}", state.candidate, "full",
                               tuple(i.id for i in state.issues), (rr.EvidenceRef("diff", "change", "receipt"),))
    suite = rr.GateSuite("suite-" + request.review_id, state.candidate, not failed_check,
                         (failed_check,) if failed_check else ())
    state = rr.queue_review(state, rr.ReviewDispatch(request, suite))
    checks = tuple(rr.IssueCheck(i.id, "open" if persistent else "resolved", ("diff",), "checked")
                   for i in state.issues)
    findings = tuple(rr.Finding("a.py", "bug", message or f"{request.review_id}-{n}", "AC", "fix", "test", line=1)
                     for n in range(new))
    return rr.apply_review(state, rr.Review(request, "reviewer@ultra", verdict, "checked", findings, checks,
                                            escalate_reason=cause))


def repaired(state, decision):
    """Only register after dispatch, then seal the attempt with its actual target."""
    target = decision.option.target
    number = len(state.rounds) + 1
    item = rr.RepairRound(number, state.pending.request.review_id if state.pending else None,
                          state.candidate, tuple(i.id for i in state.unresolved), ("a.py",),
                          decision.planned.spec, "charged")
    state = rr.apply_round(state, item)
    output = replace(state.candidate, candidate_id=f"c{number}", candidate_sha=f"sha{number}", tree_sha=f"t{number}")
    return rr.apply_round(state, replace(item, output_candidate=output, changed_paths=("a.py",),
                                         attempts=(rr.RepairAttempt(1, target.spec, f"call-{number}"),)))


class RepairRoutingTests(unittest.TestCase):
    def test_shipped_opencode_command_carries_the_authorized_worker_model_and_effort(self):
        from vibebaton.allocation import _writable_target
        from vibebaton.cli_registry import load_cli_registry
        from vibebaton.cli_runner import format_command_template
        from vibebaton.config import parse_config_dict
        from pathlib import Path

        target = rr.RepairTarget("bulk_worker", "opencode_cli", "deepseek-v4.1-flash", "max")
        template = next(d["command_template"] for d in load_cli_registry()["drivers"] if d["id"] == "opencode")
        cfg = parse_config_dict({
            "providers": {target.provider: {"command": template}},
            "roles": {target.role: {"model": target.spec, "provider": target.provider}},
        })
        with patch("vibebaton.studio_settings.load_opencode_use_go", return_value=True):
            self.assertTrue(_writable_target(cfg, target))
            cmd = format_command_template(template, model=target.spec, workdir=Path(),
                                          prompt_file=Path(), output_file=Path())
            self.assertEqual(cmd[cmd.index("--model") + 1], "opencode-go/deepseek-v4.1-flash#max")
            self.assertFalse(_writable_target(cfg, replace(target, speed="fast")))
            cfg.providers[target.provider].command = ["opencode-cli.exe", "run", "-m={opencode_model}"]
            self.assertTrue(_writable_target(cfg, target))
            for bad in (["other", "run", "--model", "{opencode_model}"],
                        ["opencode", "run", "--model", "{opencode_model}", "-m", "other"],
                        ["opencode", "run", "--", "--model", "{opencode_model}"],
                        ["opencode", "run", "--model", "other", "--title", "{opencode_model}"],
                        ["opencode", "run", "--model", "{opencode_model}", "--agent", "plan"]):
                cfg.providers[target.provider].command = bad
                self.assertFalse(_writable_target(cfg, target), bad)

    def test_golden_two_repairs_then_pass(self):
        for kind in ("task", "milestone"):
            for count, persistent in ((1, True), (1, False), (5, False)):
                with self.subTest(kind=kind, count=count, persistent=persistent):
                    route = routing()
                    snapshot = rr.preview_repair(route, milestone=kind == "milestone")
                    base = WORKER if kind == "task" else EXPERT
                    preview = next(s for s in snapshot.slots if s.start == base)
                    route = replace(route, confirmed=snapshot)
                    state = reviewed(initial(kind), new=count)
                    first = rr.choose_repair(state, route)
                    self.assertEqual(first.option, rr.RepairOption(base))
                    self.assertEqual((state.valid_rejects, state.repairs_used), (1, 0))
                    state = reviewed(repaired(state, first), new=int(not persistent), persistent=persistent)
                    route = replace(route, writer=base, tried=(base,))
                    second = rr.choose_repair(state, route)
                    self.assertEqual(second.option, preview.upgrades[0])
                    self.assertEqual(second.option, rr.RepairOption(replace(base, effort="high"),
                                                                   capability_upgrade=True))
                    state = reviewed(repaired(state, second), VerdictKind.PASS, new=0)
                    restored = rr.decode_state(json.dumps(asdict(state)))
                    self.assertEqual(restored, state)
                    self.assertEqual((len(state.reviews), state.valid_rejects, state.repairs_used), (3, 0, 2))
                    self.assertEqual([r.attempts[0].actual_target for r in restored.rounds],
                                     [base.spec, second.option.target.spec])
                    self.assertEqual(rr.choose_repair(state, route).action, "stop")

    def test_control_before_budget_before_escalation(self):
        for limit in range(4):
            state = initial(limit=limit)
            route = routing()
            for actual in (WORKER, HIGH, MAX)[:limit]:
                state = reviewed(state)
                decision = rr.choose_repair(state, route)
                self.assertEqual(decision.option.target, actual)
                state = repaired(state, decision)
                route = replace(route, writer=actual, tried=(*route.tried, actual))
            state = reviewed(state, VerdictKind.MAJOR_REWORK)
            before = asdict(state)
            with patch.object(rr, "preview_repair", side_effect=AssertionError):
                for control in ("stop", "pause", "permission", "limit", "unknown_write", None):
                    decision = rr.choose_repair(state, replace(route, control=control))
                    self.assertEqual(decision, rr.RepairDecision("stop", control or "budget_exhausted"))
            self.assertEqual(asdict(state), before)
            self.assertEqual((state.valid_rejects, state.repairs_used), (limit + 1, limit))

    def test_milestone_gate_consumes_round_but_not_rejection(self):
        gate = rr.RepairDecision("dispatch", "gate", rr.RepairOption(EXPERT), EXPERT)
        state = reviewed(repaired(initial("milestone"), gate))
        self.assertEqual((state.valid_rejects, state.repairs_used), (1, 1))
        first = rr.choose_repair(state, routing())
        self.assertEqual(first.option.target, EXPERT)
        self.assertEqual(rr.choose_repair(reviewed(repaired(state, first)), routing()).reason, "budget_exhausted")

    def test_major_is_takeover_then_expert_step(self):
        state = reviewed(initial(), VerdictKind.MAJOR_REWORK)
        for target, upgraded in ((EXPERT, True), (replace(WORKER, role=EXPERT.role), False)):
            route = routing(rr.RepairSeat(WORKER, "default"), rr.RepairSeat(target, "lineup", "expert"), allow=True)
            decision = rr.choose_repair(state, route)
            self.assertEqual(decision.option, rr.RepairOption(target, True, upgraded))
            again = reviewed(repaired(state, decision), VerdictKind.MAJOR_REWORK)
            self.assertEqual(rr.choose_repair(again, replace(route, writer=target)).option,
                             rr.RepairOption(replace(target, effort="high"), capability_upgrade=True))

    def test_regression_requires_same_check_or_actual_change_and_cause(self):
        state = reviewed(repaired(initial("milestone"),
                                  rr.RepairDecision("dispatch", "gate", rr.RepairOption(EXPERT), EXPERT)),
                         cause="diff removed guard", message="diff removed guard allowing invalid presets through")
        for passed, failed, path, cause, expected in (
            ("A", "A", "", "", False), ("A", "B", "", "", False),
            ("", "", "a.py", "diff removed guard", True), ("", "", "a.py", "unreported", False), ("", "", "old.py", "old defect", False),
            ("", "", "a.py", "", False),
        ):
            proof = rr.RegressionProof("r0", passed, failed, path, cause)
            self.assertEqual(rr.choose_repair(state, replace(routing(), regression=proof)).option.capability_upgrade,
                             expected)

    def test_locks_retry_and_fixed_effort(self):
        state = reviewed(initial(), VerdictKind.MAJOR_REWORK)
        for source in ("node", "pinned"):
            route = routing(rr.RepairSeat(WORKER, source), rr.RepairSeat(EXPERT, "default", "expert"),
                            rr.RepairSeat(BACKUP, "retry"), allow=True)
            self.assertEqual(rr.choose_repair(state, route).reason, "locked")
            self.assertEqual(rr.choose_repair(reviewed(initial()), route).option.target, BACKUP)
        route = routing(rr.RepairSeat(EXPERT, "retry"))
        self.assertEqual(rr.choose_repair(reviewed(initial("milestone"), VerdictKind.MAJOR_REWORK), route).reason,
                         "locked")
        for allow in (False, True):
            route = routing(rr.RepairSeat(EXPERT, "lineup", "expert"), allow=allow)
            result = rr.choose_repair(reviewed(initial("milestone"), VerdictKind.MAJOR_REWORK), route)
            self.assertEqual(result.action, "dispatch" if allow else "stop")

    def test_proof_and_no_silent_speed_change(self):
        route = routing(rr.RepairSeat(WORKER, "default"))
        for source in ("default", "feed", "cli_models", "cli_declared", None):
            for listed in (True, False):
                model = entry(WORKER, source)
                if not listed:
                    model.pop("provider_listed")
                if source is None:
                    model.pop("effort_sources")
                live = replace(route, catalog=(model,))
                slot = rr.preview_repair(live).slots[0]
                valid = source in ("cli_models", "cli_declared")
                self.assertEqual([o.target for o in slot.upgrades], [HIGH, MAX] if valid else [])
                self.assertEqual(rr.choose_repair(reviewed(initial()), live).option.target, WORKER)
        for change in ({"provider_efforts": {}}, {"provider_speeds": {}}, {"provider_efforts": {"codex_sub": []}}):
            self.assertFalse(rr.preview_repair(replace(route, catalog=({**entry(WORKER), **change},))).slots[0].upgrades)

    def test_ranking_and_missing_board(self):
        route = routing(rr.RepairSeat(WORKER, "lineup"), rr.RepairSeat(EXPERT, "lineup", "expert"),
                        rr.RepairSeat(CORE, "scene", "core"), rr.RepairSeat(BACKUP, "lineup", "review"))
        state = reviewed(repaired(reviewed(initial()), rr.choose_repair(reviewed(initial()), route)))
        for domain, target, upgraded in (("backend", CORE, True), ("", EXPERT, False)):
            live = replace(route, domain=domain)
            decision = rr.choose_repair(state, live)
            self.assertEqual(decision.option, rr.RepairOption(target, True, upgraded))
        only_core = routing(rr.RepairSeat(WORKER, "default"), rr.RepairSeat(replace(CORE, role=WORKER.role),
                                                                            "default", "core"))
        self.assertEqual(rr.choose_repair(state, replace(only_core, domain="", tried=(HIGH, MAX))).action, "stop")

    def test_confirmed_order_and_recheck_after_wait(self):
        route = routing(rr.RepairSeat(WORKER, "lineup"), allow=True)
        snap = rr.preview_repair(route)
        self.assertFalse(rr.repair_snapshot_changed(snap, replace(snap, generated_at="later")))
        self.assertEqual(snap.slots[0].highest_effort, "max")
        for auth in (replace(route.authorization, workspace="other"),
                     replace(route.authorization, allow_repair_effort_step_up=False)):
            self.assertTrue(rr.repair_snapshot_changed(snap, rr.preview_repair(replace(route, authorization=auth))))
        state = reviewed(repaired(reviewed(initial()), rr.choose_repair(reviewed(initial()), route)))
        route = replace(route, confirmed=snap, tried=(MAX,), availability={WORKER: "ready", HIGH: "cooldown", MAX: "ready"})
        self.assertEqual(rr.choose_repair(state, route).action, "wait")
        self.assertEqual(rr.choose_repair(state, replace(route, control="limit")).reason, "limit")
        self.assertEqual(rr.choose_repair(state, replace(route, catalog=())).action, "stop")
        self.assertEqual(rr.choose_repair(state, replace(route, availability={HIGH: "ready"})).option.target, HIGH)
        added = replace(WORKER, effort="xhigh")
        expanded = replace(route, availability={WORKER: "ready", added: "ready"},
                           catalog=(entry(WORKER, efforts=("medium", "xhigh")),))
        self.assertTrue(rr.repair_snapshot_changed(snap, rr.preview_repair(expanded)))
        self.assertEqual(rr.choose_repair(state, expanded).action, "stop")

    def test_scene_fallback_is_not_an_upgrade(self):
        route = routing(rr.RepairSeat(WORKER, "scene"), rr.RepairSeat(BACKUP, "lineup"))
        route = replace(route, availability={WORKER: "unavailable", BACKUP: "ready"})
        decision = rr.choose_repair(reviewed(initial()), route)
        self.assertEqual(decision.planned, WORKER)
        self.assertEqual(decision.option, rr.RepairOption(BACKUP, availability_fallback=True))
        alias = rr.RepairTarget.from_spec("bulk_worker", "claude_sub", "opus@high")
        self.assertEqual(alias, replace(alias, model="claude-opus-5-5"))

    def test_recheck_next_level_without_skipping_busy_or_recycling_tried(self):
        route = routing(rr.RepairSeat(WORKER, "default"))
        first = reviewed(initial())
        state = reviewed(repaired(first, rr.choose_repair(first, route)))
        for status, tried, expected in (
            ("busy", (), None), ("cooldown", (), None), ("ready", (), HIGH),
            ("ready", (replace(HIGH, speed="", provider="other"),), MAX),
            ("ready", (HIGH, MAX), None),
        ):
            with self.subTest(status=status, tried=tried):
                live = replace(route, availability={**route.availability, HIGH: status}, tried=tried)
                decision = rr.choose_repair(state, live)
                if expected:
                    self.assertEqual(decision.option.target, expected)
                else:
                    self.assertEqual(decision.action, "stop" if tried else "wait")
                    self.assertIsNone(decision.option)
        for omitted in (replace(route, unverifiable=frozenset((HIGH, MAX))),
                        replace(route, availability={WORKER: "ready"})):
            self.assertEqual(rr.choose_repair(state, omitted).reason, "no_eligible_upgrade")

    def test_expert_cross_model_needs_same_board_and_no_known_downgrade(self):
        start = replace(WORKER, role=EXPERT.role)
        route = routing(rr.RepairSeat(start, "default", "expert"),
                        rr.RepairSeat(EXPERT, "default", "expert", fallback=True))
        state = reviewed(initial(), VerdictKind.MAJOR_REWORK)
        route = replace(route, writer=start, tried=(HIGH, MAX))
        self.assertEqual(rr.choose_repair(state, route).option, rr.RepairOption(EXPERT, capability_upgrade=True))
        for live in (replace(route, domain=""), replace(route, ranking=None),
                     replace(route, catalog=(entry(start), {**entry(EXPERT), "cost_tier": "eco"})),
                     replace(route, authorization=replace(route.authorization, seats=(
                         rr.RepairSeat(start, "lineup", "expert"), route.authorization.seats[1])))):
            self.assertEqual(rr.choose_repair(state, live).action, "stop")

    def test_only_execution_authority_and_no_unauthorized_fallback(self):
        state = reviewed(initial())
        for seat in (rr.RepairSeat(WORKER, "lineup", "review"),
                     rr.RepairSeat(replace(WORKER, role="milestone_reviewer"), "lineup"),
                     rr.RepairSeat(replace(WORKER, provider="host_native"), "default"),
                     rr.RepairSeat(replace(WORKER, provider="openai_http"), "default")):
            self.assertEqual(rr.choose_repair(state, routing(seat)).reason, "no_executor")
        start = rr.RepairSeat(WORKER, "scene")
        fallback = rr.RepairSeat(BACKUP, "lineup")
        third = rr.RepairSeat(replace(CORE, role=WORKER.role), "lineup", fallback=True)
        route = routing(start, fallback, third)
        frozen = rr.preview_repair(route)
        self.assertTrue(rr.repair_snapshot_changed(frozen, rr.preview_repair(routing(start, third, fallback))))
        live = replace(route, confirmed=rr.preview_repair(routing(start)), availability={BACKUP: "ready"})
        self.assertEqual(rr.choose_repair(state, live).action, "stop")

    def test_retry_overrides_node_and_expires_after_legal_takeover(self):
        state = reviewed(initial(), VerdictKind.MAJOR_REWORK)
        route = routing(rr.RepairSeat(WORKER, "retry"), rr.RepairSeat(EXPERT, "default", "expert"))
        first = rr.choose_repair(state, route)
        self.assertTrue(first.option.role_takeover)
        again = reviewed(repaired(state, first), VerdictKind.MAJOR_REWORK)
        actual = rr.choose_repair(again, replace(route, writer=EXPERT))
        self.assertEqual(actual.option, rr.RepairOption(replace(EXPERT, effort="high"), capability_upgrade=True))
        locked = routing(rr.RepairSeat(BACKUP, "node"), *route.authorization.seats)
        self.assertEqual(rr.choose_repair(reviewed(initial()), locked).option.target, WORKER)
        self.assertEqual(rr.choose_repair(state, locked).reason, "locked")

    def test_wait_cannot_erase_confirmed_lock_or_add_permission(self):
        state = reviewed(initial())
        route = routing(rr.RepairSeat(WORKER, "node"), rr.RepairSeat(BACKUP, "default"))
        frozen = rr.preview_repair(route)
        waiting = replace(route, confirmed=frozen, availability={WORKER: "busy", BACKUP: "ready"})
        self.assertEqual(rr.choose_repair(state, waiting).action, "wait")
        unlocked = replace(routing(rr.RepairSeat(BACKUP, "default")), confirmed=frozen)
        self.assertEqual(rr.choose_repair(state, unlocked).reason, "locked")
        self.assertEqual(rr.choose_repair(state, replace(waiting, availability={WORKER: "ready"})).option.target,
                         WORKER)
        self.assertEqual(rr.choose_repair(state, replace(waiting, authorization=replace(
            route.authorization, workspace="another"))).reason, "authorization_changed")


class RepairDispatchTests(EngineHarness):
    """Script the transport only. Use real candidate selection, slots, metering and SQLite."""

    def setUp(self):
        super().setUp()
        self.cfg = self.engine.cfg
        self.engine.credentials_path = self.repo / "credentials.json"
        self.before = self.config_path.read_bytes()
        self.cfg.providers.clear()
        for t in (WORKER, BACKUP):
            self.cfg.providers[t.provider] = ProviderConfig(
                t.provider, command=["worker", "{model_name}", "{effort}", "{speed}"])
        for t in (WORKER, EXPERT):
            self.cfg.roles[t.role] = RoleConfig(t.role, t.provider, t.spec)
        # Two configured providers keep the balanced worker at Medium. The reviewer is never a repair seat.
        self.cfg.roles["milestone_reviewer"] = RoleConfig("milestone_reviewer", BACKUP.provider, BACKUP.spec)
        self.models = [entry(t, efforts=("medium", "high")) for t in (WORKER, EXPERT, BACKUP)]
        self.enterContext(patch("vibebaton.model_catalog.get_model_catalog", return_value={"models": self.models}))
        self.enterContext(patch("vibebaton.panel_ranking.read_scene_ranking", return_value=routing().ranking))
        self.task = TaskSpec(fx.TASK.target_id, "repair", domain="backend")
        self.index = 0

    def writer_repo(self):
        """Only the writer-path tests need a real sealed Git checkout."""
        from vibebaton import git_ops

        if not (self.repo / ".git").exists():
            subprocess.run(["git", "init", "-q", "-b", "ms"], cwd=self.repo, check=True)
            subprocess.run(["git", "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                            "-c", "commit.gpgsign=false", "commit", "--allow-empty", "-qm", "base"],
                           cwd=self.repo, check=True)
            self.enterContext(patch.multiple(
                "vibebaton.engine", create_worktree=git_ops.create_worktree, remove_worktree=git_ops.remove_worktree,
                resolve_ref_sha=git_ops.resolve_ref_sha, commit_worktree_changes=git_ops.commit_worktree_changes,
                check_path_whitelist=git_ops.check_path_whitelist,
            ))
        return self.repo

    def initial_writer(self):
        from vibebaton import git_ops

        checkout = self.writer_repo() / ("initial-" + self.rid)
        git_ops.create_worktree(self.repo, checkout, None, "ms")
        return checkout

    async def run_worker(self, **kwargs):
        self.writer_repo()
        return await self.engine._execute_task(**kwargs)

    def start(self, *, milestone=False, major=False, limit=2, overrides=None, mechanical=False, fresh=False, cfg=None):
        self.index += 1
        self.rid = f"v{self.index}"
        self.store.create_run(self.repo, self.rfc_path, run_id=self.rid, model_overrides=overrides, cfg=cfg)
        self.store.register_plan(self.rid, PlanDAG("1", "small", [MilestoneSpec("M1", "test", tasks=[self.task])]))
        with self.store._connect() as conn:
            conn.execute("UPDATE events SET payload_json=? WHERE run_id=? AND kind='run_created'",
                         (json.dumps(dict(run_id=self.rid, repair_contract=1)), self.rid))
        self.node = rr.NodeKey(self.rid, "milestone", "M1") if milestone else replace(fx.TASK, run_id=self.rid)
        if fresh:
            # Initial workers have no retained review or rejected candidate to recover.
            self.assertIsNone(self.store.get_repair_state(self.node))
            return
        state = replace(fx.awaiting_review(node=self.node), repair_limit=limit)
        if mechanical:
            state = replace(state, pending=None)
            self.store.commit_repair(self.node, state, expected_revision=None, operation_id="start",
                                     request_id=None, entry="takeover")
            item = rr.RepairRound(1, None, state.candidate, (), ("src/presets.py",), WORKER.spec, "charged")
            self.commit(item)
            self.commit(replace(item, output_candidate=fx.candidate(2, self.node), changed_paths=item.allowed_files))
            pending = fx.awaiting_review(2, node=self.node)
            request = replace(pending.pending.request, evidence=pending.pending.request.evidence[:1])
            state = self.commit(rr.ReviewDispatch(request, replace(pending.gate_suite, passed=False)))
            return state
        self.store.commit_repair(self.node, state, expected_revision=None, operation_id="start", request_id=None)
        review = fx.initial_review(state)
        self.commit(replace(review, verdict=VerdictKind.MAJOR_REWORK) if major else review)

    def commit(self, change):
        state = self.store.get_repair_state(self.node)
        return self.store.commit_repair(
            self.node, change, expected_revision=state.revision, operation_id=str(state.revision),
            request_id=state.pending.request.review_id if state.pending else None)

    def events(self, kind):
        return [json.loads(e["payload_json"]) for e in self.store.get_events(self.rid, limit=-1) if e["kind"] == kind]

    async def invoke(self, **kw):
        return await self.engine.invoke_repair(
            self.node, prompt="repair", workdir=self.repo, artifact_key="fix", allowed_files=("src/presets.py",), **kw)

    def reject_in_retry_cycle(self):
        # The routing sample starts after a fresh rejection, with the launch snapshot kept.
        previous = self.store.get_repair_state(self.node)
        event = self.store.get_events(self.rid, limit=-1)[-1]
        scope = rr.RetryScope.from_event(event)
        candidate = replace(previous.candidate, cycle=scope.event_id, candidate_id="retry-input")
        opened = self.commit(rr.CycleOpening(scope, candidate))
        request = replace(previous.pending.request, review_id="retry-review", candidate=candidate,
                          required_issue_ids=tuple(i.id for i in opened.unresolved))
        self.commit(rr.ReviewDispatch(request, rr.GateSuite("retry-suite", candidate, True, ("G1",))))
        checks = tuple(rr.IssueCheck(i.id, "open", ("H1",), "still open in the new cycle")
                       for i in opened.unresolved)
        verdict = previous.reviews[-1].effective_verdict
        rejected = self.commit(rr.Review(request, "reviewer", verdict, "checked again", issue_checks=checks))
        self.assertEqual((rejected.cycle, rejected.valid_rejects, rejected.repairs_used), (scope.event_id, 1, 0))

    def seal_and_reject(self, number=2):
        state = self.store.get_repair_state(self.node)
        item = state.rounds[-1]
        attempts = tuple(rr.RepairAttempt(p["attempt"], p["provider"] + ":" + p["model"], p["artifact_key"])
                         for p in self.events("role_completed") if p.get("round") == item.round)
        state = self.commit(replace(item, attempts=attempts, output_candidate=fx.candidate(number, self.node, state.cycle),
                                    changed_paths=("src/presets.py",)))
        pending = fx.awaiting_review(number, state)
        state = self.commit(rr.ReviewDispatch(pending.pending.request, pending.gate_suite))
        if number == 2:
            self.commit(fx.followup_review(state))
        else:
            checks = tuple(rr.IssueCheck(i.id, "resolved" if i.status == rr.IssueStatus.RESOLVED else "open",
                                         ("H1",), "checked") for i in state.issues)
            self.commit(replace(fx.followup_review(state, ()), issue_checks=checks))

    async def test_preview_to_actual_then_budget_stop(self):
        for milestone in (False, True):
            for limit in range(3):
                with self.subTest(milestone=milestone, limit=limit):
                    self.start(milestone=milestone, limit=limit)
                    base = EXPERT if milestone else WORKER
                    preview = self.engine.preview_repair(task=None if milestone else self.task, overrides={})
                    high = next(s for s in preview.slots if s.start == base).upgrades[0].target
                    if limit:
                        await self.invoke()
                        self.seal_and_reject()
                    if limit == 2:
                        await self.invoke()
                    else:
                        with self.assertRaisesRegex(RepairStopped, "budget_exhausted"):
                            await self.invoke()
                    self.assertEqual([x["model"] for x in self.events("role_invoked")], [base.spec, high.spec][:limit])
                    self.assertEqual(len(self.events("repair_round_registered")), limit)
                    self.assertEqual(self.store.get_repair_state(self.node).repairs_used, limit)
                    self.assertEqual(len(self.events("repair_authorization")), int(limit > 0))
                    self.assertEqual(self.config_path.read_bytes(), self.before)

    async def test_major_regression_retry_and_locks(self):
        for mode, expected in (("major", EXPERT), ("proof", WORKER), ("old", WORKER),
                               ("retry", WORKER), ("milestone", None), ("locked", None), ("fixed", EXPERT)):
            with self.subTest(mode=mode):
                self.start(major=mode in ("major", "locked", "milestone", "fixed"), milestone=mode == "milestone",
                           overrides={WORKER.role: WORKER.provider + ":" + WORKER.spec} if mode == "fixed" else {})
                if mode in ("retry", "milestone", "locked"):
                    self.store.log_event(self.rid, "failure_retried", payload={
                        "task_ids": [] if mode == "milestone" else [self.task.id], "milestone_ids": ["M1"],
                        "retry_model": WORKER.provider + ":" + WORKER.spec})
                    self.reject_in_retry_cycle()
                if mode == "locked":
                    self.manual(BACKUP)
                proof = rr.RegressionProof("R1", "check", "other" if mode == "old" else "check")
                if expected:
                    await self.invoke(regression=proof)
                    result = self.events("repair_routing")[-1]
                    self.assertEqual(result["actual_target"], asdict(expected))
                    self.assertEqual(result["role_takeover"], mode in ("major", "fixed"))
                    self.assertEqual(result["capability_upgrade"], mode in ("major", "fixed"))
                else:
                    with self.assertRaises(RepairStopped):
                        await self.invoke(regression=proof)
                    self.assertFalse(self.events("role_invoked"))
                    self.assertFalse(self.events("repair_round_registered"))

    def manual(self, t):
        self.store.log_event(self.rid, "node_model_updated", payload={
            "node_kind": "task", "target_id": self.task.id, "execute_model": t.provider + ":" + t.spec})

    async def test_fallback_requires_proof_and_meters_each_attempt(self):
        self.cfg.roles[WORKER.role].fallback.append(FallbackTarget(BACKUP.provider, BACKUP.spec))
        for proof, limit in ((False, ""), (True, ""), (True, "max_invocations"),
                             (True, "max_model_minutes"), (True, "max_reported_cost_usd")):
            with self.subTest(proof=proof, limit=limit):
                self.start()
                if limit:
                    self.store.log_event(self.rid, "limits_in_force", payload={limit: 1})
                self.cli.side_effect = [CLIResult("error", 1, "", "", 60, [], cost_usd=1),
                                        CLIResult("ok", 0, "", "", 1, [])]
                if limit or not proof:
                    with self.assertRaises(RunLimitPause if limit else RepairStopped):
                        await self.invoke(unchanged=lambda: proof)
                else:
                    res, actor = await self.invoke(unchanged=lambda: True)
                    self.assertEqual(actor, BACKUP.provider + ":" + BACKUP.spec)
                    self.assertEqual(res.call_id, self.events("role_completed")[-1]["call_id"])
                    self.assertTrue(self.events("repair_routing")[-1]["availability_fallback"])
                    self.seal_and_reject()
                    self.cli.side_effect = None
                    await self.invoke()
                    self.assertEqual(self.events("role_completed")[-1]["provider"], BACKUP.provider)
                attempts = [p for p in self.events("role_invoked") if p["round"] == 1]
                self.assertEqual(len(attempts), 1 if limit or not proof else 2)
                self.assertEqual(len({p["artifact_key"] for p in attempts}), len(attempts))
                self.assertEqual([p["call_id"] for p in self.events("role_invoked")],
                                 [p["call_id"] for p in self.events("role_completed")])
                self.assertEqual(sum(e["revision"] == 2 for e in self.events("repair_round_registered")), 1)

    async def test_slot_revalidates_authority_and_catalog(self):
        original = self.engine._provider_slot
        for mode in ("manual", "removed", "pause", "catalog"):
            with self.subTest(mode=mode):
                self.start()
                if mode == "catalog":
                    self.models[0] = entry(WORKER, efforts=("medium", "high"))
                    await self.invoke()
                    self.seal_and_reject()
                provider = self.cfg.providers[WORKER.provider]
                changed = False

                @asynccontextmanager
                async def slot(active):
                    nonlocal changed
                    async with original(active):
                        if not changed:
                            changed = True
                            if mode == "manual":
                                self.manual(BACKUP)
                            elif mode == "removed":
                                del self.cfg.providers[WORKER.provider]
                            elif mode == "pause":
                                self.store.update_run_status(self.rid, RunStatus.PAUSED)
                            else:
                                self.models[0] = entry(WORKER, efforts=("medium", "max"))
                        yield

                with patch.object(self.engine, "_provider_slot", slot):
                    if mode in ("manual", "catalog"):
                        await self.invoke()
                        expected = EXPERT if mode == "catalog" else BACKUP
                        self.assertEqual([e["model"] for e in self.events("role_completed")],
                                         ([WORKER.spec] if mode == "catalog" else []) + [expected.spec])
                    else:
                        with self.assertRaises(RunLimitPause if mode == "pause" else RepairStopped):
                            await self.invoke(regression=rr.RegressionProof("R1", "test", "test"))
                        self.assertFalse(self.events("role_invoked"))
                        self.assertFalse(self.events("repair_round_registered"))
                self.cfg.providers[WORKER.provider] = provider
                plans = self.events("repair_routing")
                self.assertEqual([p["routing_id"] for p in plans[::2]], [p["routing_id"] for p in plans[1::2]])

    async def test_billing_exhausted_while_queued_keeps_first_attempt_for_backup(self):
        self.cfg.roles[WORKER.role].fallback.append(FallbackTarget(BACKUP.provider, BACKUP.spec))
        self.start(cfg=replace(self.cfg, unattended=replace(self.cfg.unattended, enabled=True)))
        original = self.engine._provider_slot

        @asynccontextmanager
        async def slot(active):
            async with original(active) as released:
                if active.name == WORKER.provider:
                    self.store.trigger_provider_cooldown(active.name, [30], "empty", quota_kind="billing_exhausted")
                yield released

        with patch.object(self.engine, "_provider_slot", slot):
            await self.invoke(unchanged=lambda: True)
        call, = self.events("role_invoked")
        self.assertEqual((call["provider"], call["attempt"]), (BACKUP.provider, 1))
        self.assertEqual(self.store.get_repair_state(self.node).repairs_used, 1)
        self.assertEqual(self.store.get_provider_quota(WORKER.provider)["cooldown_hits"], 1)

    async def test_cooldown_wake_ignores_unverified_reassignment(self):
        self.start()
        self.store.trigger_provider_cooldown(WORKER.provider, [30], "busy", explicit_wait_sec=30)

        async def wake(*args, **kwargs):
            self.manual(BACKUP)
            raise _NodeModelReassigned(self.cfg.providers[WORKER.provider], MAX.spec)

        with patch.object(self.engine, "_wait_provider_cooldown", wake):
            await self.invoke()
        self.assertEqual([p["model"] for p in self.events("role_invoked")], [BACKUP.spec])

    async def test_scene_order_and_actual_initial_writer(self):
        for mode in ("scene", "writer", "cooldown"):
            with self.subTest(mode=mode):
                self.start(overrides={WORKER.role: WORKER.provider + ":" + WORKER.spec})
                self.store.log_event(self.rid, "guided_launch_selection", payload={
                    "scenes": {"table": {"backend_bulk": {"execute": [BACKUP.provider + ":" + BACKUP.spec]}}}})
                if mode == "writer":
                    await self.engine._invoke_role(
                        self.rid, WORKER.role, "initial", self.initial_writer(), self.task.id + "_exec_1", {},
                        task_id=self.task.id, milestone_id="M1")
                    self.store.log_event(self.rid, "role_completed", task_id=self.task.id,
                                         payload={"purpose": "task_review", "model": MAX.spec, "status": "ok"})
                if mode == "cooldown":
                    self.store.trigger_provider_cooldown(BACKUP.provider, [30], "wait", explicit_wait_sec=30)
                await self.invoke()
                result = self.events("repair_routing")[-1]
                expected = BACKUP if mode == "scene" else WORKER
                self.assertEqual(result["actual_target"], asdict(expected))
                self.assertEqual(result["availability_fallback"], mode == "cooldown")
                self.assertFalse(self.events("task_step_up"))
                self.assertEqual(self.events("role_completed")[-1]["purpose"], "task_repair")

    async def test_same_model_expert_is_only_a_role_change(self):
        self.cfg.roles[EXPERT.role] = RoleConfig(EXPERT.role, WORKER.provider, WORKER.spec)
        self.start(major=True)
        await self.invoke()
        self.assertEqual(len(self.events("task_escalated")), 1)
        self.assertFalse(self.events("task_step_up"))
        self.assertEqual(self.events("role_completed")[0]["role"], EXPERT.role)

    async def test_removed_rung_and_new_rung_cannot_expand_frozen_authorization(self):
        del self.cfg.roles[EXPERT.role]
        self.start()
        await self.invoke()
        self.seal_and_reject()
        self.models[0] = entry(WORKER, efforts=("medium", "max"))
        with self.assertRaises(RepairStopped):
            await self.invoke()
        self.assertEqual(self.cli.call_count, 1)
        self.assertEqual(len(self.events("repair_round_registered")), 1)
        self.assertIsNone(self.events("repair_routing")[-1]["actual_target"])
        self.assertFalse(self.events("task_step_up"))

    async def test_limit_race_at_reservation_rolls_back_registration(self):
        self.start()
        original = self.store.register_repair_call

        def raced(*args, **kwargs):
            self.store.log_event(self.rid, "limits_in_force", payload={"max_invocations": 1})
            self.store.log_event(self.rid, "role_invoked", payload={"call_id": "parallel"})
            return original(*args, **kwargs)

        with patch.object(self.store, "register_repair_call", raced), self.assertRaises(RunLimitPause):
            await self.invoke()
        self.assertEqual(len(self.events("limit_reached")), 1)
        self.assertFalse(self.events("repair_round_registered"))
        self.assertEqual(self.store.get_repair_state(self.node).repairs_used, 0)
        self.cli.assert_not_called()

    async def test_removed_lock_does_not_fall_through_to_worker(self):
        for provider in ("gone", "host_native", "only_http"):
            with self.subTest(provider=provider):
                self.start()
                self.manual(replace(BACKUP, provider=provider))
                with self.assertRaises(RepairStopped):
                    await self.invoke()
                self.assertFalse(self.events("role_invoked"))
                self.assertFalse(self.events("repair_round_registered"))
        self.cli.assert_not_called()

    async def test_changed_baseline_before_fallback_stops_in_same_round(self):
        self.cfg.roles[WORKER.role].fallback.append(FallbackTarget(BACKUP.provider, BACKUP.spec))
        self.start()
        self.cli.return_value = CLIResult("error", 1, "", "", 1, [])
        checks = iter((True, False))
        with self.assertRaisesRegex(RepairStopped, "unknown_write"):
            await self.invoke(unchanged=lambda: next(checks))
        self.assertEqual(len(self.events("role_invoked")), 1)
        self.assertEqual(len(self.events("repair_round_registered")), 1)
        self.assertIsNone(self.events("repair_routing")[-1]["actual_target"])
        self.assertEqual(self.cli.call_count, 1)

    async def test_derived_slots_never_override_locks(self):
        for milestone in (False, True):
            for major in (False, True):
                with self.subTest(milestone=milestone, major=major):
                    base = EXPERT if milestone else WORKER
                    high = replace(base, effort="high")
                    self.models[int(milestone)] = entry(base)
                    self.start(milestone=milestone, major=major)
                    field = "fix_model" if milestone else "execute_model"
                    self.store.log_event(self.rid, "node_model_updated", payload={
                        "node_kind": self.node.node_kind, "target_id": self.node.target_id,
                        field: high.provider + ":" + high.spec})
                    if not major:
                        await self.invoke()
                        self.seal_and_reject()
                    with self.assertRaisesRegex(RepairStopped, "locked"):
                        await self.invoke()
                    self.assertEqual([x["model"] for x in self.events("role_invoked")], [] if major else [high.spec])
                    self.assertFalse(self.events("task_step_up"))

    async def test_budget_before_freeze_and_lookup(self):
        for frozen in (False, True):
            self.start(limit=0)
            if frozen:
                self.engine._repair_snapshots(self.rid)
            with patch("vibebaton.allocation.build_repair_routing", side_effect=AssertionError), self.assertRaisesRegex(
                    RepairStopped, "budget_exhausted"):
                await self.invoke()
            self.assertFalse(self.events("role_invoked"))
            self.assertFalse(self.events("repair_round_registered"))

    async def test_refund_only_proven_startup_or_auth(self):
        for status, refund in (("startup_error", True), ("auth_failed", True), ("error", False)):
            self.start(milestone=True)
            self.cli.return_value = CLIResult("error" if status == "startup_error" else status, 1, "", "", 1, [],
                                              failure_kind="startup_error" if status == "startup_error" else "")
            with self.assertRaises(RepairStopped):
                await self.invoke(unchanged=lambda: True)
            state = self.store.get_repair_state(self.node)
            self.assertEqual(state.repairs_used, int(not refund))
            self.assertEqual(len(self.events("milestone_fix_round_voided")), int(refund))
            self.assertEqual(len(self.events("role_completed")), 1)
            if refund:
                self.assertEqual(state.rounds[-1].billing_status, "voided")
                self.cli.return_value = CLIResult("ok", 0, "", "", 1, [])
                await self.invoke()
                self.assertEqual(self.store.get_repair_state(self.node).repairs_used, 1)

    async def test_verified_pin_and_allocated_start(self):
        self.cfg.providers.pop(BACKUP.provider)
        self.models[0] = entry(WORKER, "default")
        for pin in ("gpt-6-luna@medium", WORKER.spec, None):
            self.task = replace(self.task, assigned_model=pin, pinned=bool(pin))
            self.start()
            start = WORKER if pin else HIGH
            preview = self.engine.preview_repair(task=self.task, overrides={})
            self.assertEqual(preview.authorization.seats[0].source, "pinned" if pin else "default")
            self.assertEqual(preview.slots[0].start, start)
            self.store.log_event(self.rid, "role_completed", task_id=self.task.id, payload={
                "purpose": "task_execute", "role": start.role, "provider": start.provider,
                "model": start.spec, "status": "ok"})
            await self.invoke()
            self.assertEqual(self.events("role_invoked")[0]["model"], start.spec)
            if pin:
                self.models[0] = entry(WORKER)
                self.seal_and_reject()
                with self.assertRaisesRegex(RepairStopped, "locked"):
                    await self.invoke()
                self.models[0] = entry(WORKER, "default")

    async def test_retry_can_reach_only_frozen_expert(self):
        for major in (False, True):
            self.start(major=major)
            self.engine._repair_snapshots(self.rid)
            self.store.log_event(self.rid, "failure_retried", payload={
                "task_ids": [self.task.id], "retry_model": BACKUP.provider + ":" + BACKUP.spec})
            self.reject_in_retry_cycle()
            if not major:
                await self.invoke()
                self.seal_and_reject()
            await self.invoke()
            self.assertEqual([e["model"] for e in self.events("role_invoked")],
                             ([BACKUP.spec] if not major else []) + [EXPERT.spec])

    async def test_major_same_model_confirmed_expert(self):
        for effort in ("high", "medium", "low"):
            other = replace(WORKER, role=EXPERT.role, effort=effort)
            self.cfg.roles[EXPERT.role] = RoleConfig(other.role, other.provider, other.spec)
            self.models[0] = entry(WORKER, efforts=("low", "medium", "high"))
            self.start(major=True)
            if effort == "low":
                with self.assertRaises(RepairStopped):
                    await self.invoke()
                self.assertFalse(self.events("role_invoked"))
            else:
                await self.invoke()
                self.assertEqual(self.events("role_completed")[0]["model"], other.spec)
                self.assertEqual(len(self.events("task_escalated")), 1)
                self.assertEqual(len(self.events("task_step_up")), int(effort == "high"))

    async def test_cooldown_waits_for_eligible_provider_and_rechecks(self):
        self.cfg.roles[WORKER.role].fallback.append(FallbackTarget(BACKUP.provider, BACKUP.spec))
        for mode in ("removed", "failed", "billing"):
            with self.subTest(mode=mode):
                self.start()
                self.engine._repair_snapshots(self.rid)
                self.store.trigger_provider_cooldown(BACKUP.provider, [30], "busy", explicit_wait_sec=30)
                if mode == "removed":
                    provider = self.cfg.providers.pop(WORKER.provider)
                elif mode == "billing":
                    self.store.trigger_provider_cooldown(WORKER.provider, [30], "empty", quota_kind="billing_exhausted")
                else:
                    self.cli.side_effect = [CLIResult("error", 1, "", "", 1, []), CLIResult("ok", 0, "", "", 1, [])]
                waits = []

                async def wake(rid, name, seconds, **kwargs):
                    self.assertEqual(name, BACKUP.provider)
                    self.assertGreater(seconds, 0)
                    waits.append(name)
                    self.store.reset_provider_backoff(name)

                with patch.object(self.engine, "_wait_provider_cooldown", wake):
                    await self.invoke(unchanged=lambda: True)
                self.assertEqual(waits, [BACKUP.provider])
                self.assertEqual(self.events("role_completed")[-1]["model"], BACKUP.spec)
                self.assertEqual(len(self.events("repair_round_registered")), 1)
                self.assertEqual(self.events("repair_routing")[-1]["planned_target"], asdict(WORKER))
                if mode == "removed":
                    self.cfg.providers[WORKER.provider] = provider
                self.cli.side_effect = None

    async def test_rate_limit_retries_without_extra_round(self):
        self.start()
        limited = CLIResult("rate_limited", 1, "", "", 1, [], retry_after_sec=1)
        self.cli.side_effect = [limited, CLIResult("ok", 0, "", "", 1, [])]

        async def expire(rid, name, seconds, **kwargs):
            self.assertEqual(name, WORKER.provider)
            self.assertGreater(seconds, 0)
            self.store.reset_provider_backoff(name)

        with patch.object(self.engine, "_wait_provider_cooldown", expire):
            await self.invoke(unchanged=lambda: True)
        self.assertEqual([e["attempt"] for e in self.events("role_completed")], [1, 2])
        self.assertEqual(len(self.events("repair_round_registered")), 1)
        self.assertEqual(len([e for e in self.events("repair_routing") if e["status"] == "waited"]), 1)

    async def test_expert_alternate_channel_counts_one_transition(self):
        alternate = replace(EXPERT, provider=BACKUP.provider)
        self.cfg.roles[EXPERT.role].fallback.append(FallbackTarget(alternate.provider, alternate.spec))
        model = self.models[1]
        model["providers"].append(alternate.provider)
        model["provider_listed"].append(alternate.provider)
        model["provider_efforts"][alternate.provider] = ["medium"]
        model["effort_sources"][alternate.provider] = "cli_models"
        for mode in ("startup", "template", "long_wait"):
            with self.subTest(mode=mode):
                self.start(major=True)
                self.cfg.policies.max_quota_sleep_sec = 5
                if mode != "long_wait":
                    self.cli.side_effect = [CLIResult("error", 1, "", "", 0, [], failure_kind=mode + "_error"),
                                            CLIResult("ok", 0, "", "", 1, [])]
                else:
                    self.cli.side_effect = None
                    self.store.trigger_provider_cooldown(EXPERT.provider, [30], "busy", explicit_wait_sec=30)
                with patch.object(self.engine, "_wait_provider_cooldown", side_effect=AssertionError):
                    await self.invoke(unchanged=lambda: True)
                result = self.events("repair_routing")[-1]
                self.assertEqual(result["actual_target"], asdict(alternate))
                self.assertTrue(result["availability_fallback"])
                self.assertEqual(len(self.events("role_completed")), 2 if mode != "long_wait" else 1)
                for kind in ("task_step_up", "task_escalated", "repair_round_registered"):
                    self.assertEqual(len(self.events(kind)), 1)
                self.assertFalse(self.events("repair_round_voided"))

    async def test_startup_failure_does_not_count_as_step(self):
        self.models[0] = entry(WORKER)
        self.start()
        await self.invoke()
        self.seal_and_reject()
        self.cli.side_effect = [CLIResult("error", 1, "", "", 0, [], failure_kind="startup_error"),
                                CLIResult("ok", 0, "", "", 1, [])]
        await self.invoke(unchanged=lambda: True)
        self.assertEqual([e["model"] for e in self.events("role_completed")], [WORKER.spec, HIGH.spec, MAX.spec])
        self.assertEqual([e["to"] for e in self.events("task_step_up")], [MAX.provider + ":" + MAX.spec])
        self.assertEqual(self.events("role_completed")[1]["failure_kind"], "startup_error")
        self.assertIsNone(self.events("repair_routing")[-3]["actual_target"])
        self.assertEqual(self.store.get_repair_state(self.node).repairs_used, 2)

    async def test_fixed_scene_and_revoked_locked_start(self):
        self.models[0] = entry(WORKER)
        table = {"backend_bulk": {"execute": [HIGH.provider + ":" + HIGH.spec]}}
        preview = self.engine.preview_repair(task=self.task, overrides={}, scenes=table)
        slot = next(s for s in preview.slots if s.start == HIGH)
        self.assertEqual((slot.restriction, slot.highest_effort), ("fixed_effort", "high"))
        self.start()
        self.store.log_event(self.rid, "guided_launch_selection", payload={"scenes": {"table": table}})
        await self.invoke()
        self.seal_and_reject()
        await self.invoke()
        self.assertEqual([p["model"] for p in self.events("role_completed")], [HIGH.spec, EXPERT.spec])
        for revoked in ("effort", "speed"):
            self.models[0] = entry(WORKER)
            self.start()
            self.manual(WORKER)
            self.engine._repair_snapshots(self.rid)
            self.models[0]["provider_" + revoked + "s"][WORKER.provider] = ["high"] if revoked == "effort" else []
            with self.assertRaisesRegex(RepairStopped, "unavailable"):
                await self.invoke()
            self.assertFalse(self.events("role_invoked"))

    async def test_scene_revocation_uses_confirmed_lineup(self):
        self.start(overrides={WORKER.role: WORKER.provider + ":" + WORKER.spec})
        self.store.log_event(self.rid, "guided_launch_selection", payload={
            "scenes": {"table": {"backend_bulk": {"execute": [BACKUP.provider + ":" + BACKUP.spec]}}}})
        self.engine._repair_snapshots(self.rid)
        self.models[2] = entry(BACKUP, efforts=("high",))
        await self.invoke()
        self.assertEqual(self.events("role_completed")[0]["model"], WORKER.spec)
        self.assertTrue(self.events("repair_routing")[-1]["availability_fallback"])

    async def test_inferred_board_rejects_weaker_expert(self):
        ranking = {"boards": {"Visual & Structure": {"ranks": {
            normalize_model_name(WORKER.model): 1, normalize_model_name(EXPERT.model): 2}}}}
        for domain, paths in (("frontend", []), (None, ["web/index.tsx"]), (None, [])):
            self.task = replace(self.task, domain=domain, allowed_paths=paths, description="Edit `web/index.tsx`")
            self.start(major=True)
            with patch("vibebaton.panel_ranking.read_scene_ranking", return_value=ranking):
                preview = self.engine.preview_repair(task=self.task, overrides={})
                self.assertFalse(preview.slots[0].takeovers)
                with self.assertRaisesRegex(RepairStopped, "no_eligible_upgrade"):
                    await self.invoke()
            self.assertFalse(self.events("role_invoked"))

    async def test_snapshot_detects_readiness_and_review_changes(self):
        lineup = {EXPERT.role: EXPERT.provider + ":" + EXPERT.spec}
        scene = {"backend_core": {"review": ["codex_sub:review@high"], "execute": []}}

        def preview(**kw):
            return self.engine.preview_repair(task=None, overrides=kw.get("overrides", lineup), scenes=kw.get("scenes"))

        before = preview()
        self.assertTrue(rr.repair_snapshot_changed(before, preview(scenes=scene)))
        self.assertTrue(rr.repair_snapshot_changed(before, preview(overrides={**lineup, "micro_orchestrator": "x"})))
        self.store.trigger_provider_cooldown(EXPERT.provider, [30], "busy", explicit_wait_sec=30)
        self.assertEqual(before, preview())
        self.cfg.providers[EXPERT.provider].command = []
        self.assertEqual(preview().slots[0].unavailable_reason, "invalid_command")
        self.assertNotEqual(before, preview())
        del self.cfg.providers[EXPERT.provider]
        self.assertEqual(preview().slots[0].unavailable_reason, "provider_removed")

    async def test_invalid_fallback_and_malformed_manual(self):
        self.cfg.roles[WORKER.role].fallback.append(FallbackTarget(BACKUP.provider, "deepseek-v4-pro@bogus"))
        self.start()
        await self.invoke()
        self.assertEqual(self.events("role_completed")[0]["model"], WORKER.spec)
        self.assertTrue(self.events("repair_authorization")[0]["task:" + self.task.id]["authorization"]["exclusions"])
        for spec in ("model@", "model@high+", "model@high+fast+slow", "model@bogus"):
            self.start()
            with self.assertRaises(ValueError):
                rr.RepairTarget.from_spec(WORKER.role, WORKER.provider, spec)
            self.store.log_event(self.rid, "node_model_updated", payload={
                "node_kind": "task", "target_id": self.task.id, "execute_model": WORKER.provider + ":" + spec})
            with self.assertRaises(RepairStopped):
                await self.invoke()
            self.assertFalse(self.events("role_invoked"))

    async def test_regression_requires_bound_opposite_receipts(self):
        from vibebaton.evidence import record_gate_receipts, record_gate_started
        self.enterContext(patch("vibebaton.evidence.check_gate_candidate",
                                side_effect=lambda c, root: c.tree_sha + ":" + str(root)))

        for mode in ("verified", "wrong_candidate", "other_check", "wrong_suite", "no_failure", "environment", "late"):
            with self.subTest(mode=mode):
                state = self.start(mechanical=True)
                if mode == "late":
                    self.commit(fx.initial_review(state))
                previous = rr.GateSuite("S1", state.rounds[0].input_candidate, True, ("G1",))
                current = state.gate_suite
                if mode == "wrong_candidate":
                    previous = replace(previous, candidate=fx.candidate(3, self.node))
                if mode == "wrong_suite":
                    current = replace(current, gate_suite_id="stale")
                for suite, code in ((previous, 0), (current, 1)):
                    result = dict(command="other" if code and mode == "other_check" else "test guard",
                                  exit_code=0 if mode == "no_failure" else code, passed=not code,
                                  duration_sec=1, stdout="", stderr="", environment_error=mode == "environment")
                    # G1 of the first validation and G2 of the next one refer
                    # to the same command, executed for different candidates.
                    checks = ([dict(result, command="setup", passed=True, exit_code=0,
                                    environment_error=False)] if code else []) + [result]
                    manifest = rr.ValidationRound(suite.candidate, suite.gate_suite_id,
                                                  tuple(r["command"] for r in checks))
                    for i, check in enumerate(checks, 1):
                        record_gate_started(self.store, manifest, i, len(checks), check["command"],
                                            workdir=self.repo, milestone_id="M1", timeout_sec=30)
                    record_gate_receipts(self.store, self.rid, "task", self.task.id, checks, task_id=self.task.id,
                                         validation=manifest, workdir=self.repo, milestone_id="M1")
                if mode != "late":
                    self.commit(fx.initial_review(state))
                await self.invoke(regression=rr.RegressionProof("R2", "G1", "G2"))
                verified = mode == "verified"
                self.assertEqual(self.events("role_completed")[0]["model"], (HIGH if verified else WORKER).spec)
                self.assertEqual(self.events("repair_routing")[-1]["reason"], "regression" if verified else "minor_fix")
                self.assertEqual(self.store.get_repair_state(self.node).repairs_used, 1)

    async def test_claude_choice_and_pin_use_resolved_identity(self):
        provider = "claude_sub"
        canonical = "claude-opus-5-5@high"
        self.cfg.providers[provider] = ProviderConfig(provider, command=["worker", "{model}"],
                                                      env={"CLAUDE_CODE_OAUTH_TOKEN": "fixture"})
        self.cfg.roles[WORKER.role] = RoleConfig(WORKER.role, provider, canonical)
        for model in ("opus-5.5@high", "opus@high", canonical):
            for pin in (False, True):
                with self.subTest(model=model, pin=pin):
                    self.task = replace(self.task, assigned_model=model if pin else None, pinned=pin)
                    overrides = {} if pin else {WORKER.role: provider + ":" + model}
                    self.start(overrides=overrides)
                    preview = self.engine.preview_repair(task=self.task, overrides=overrides)
                    self.assertEqual(preview.authorization.seats[0].source, "pinned" if pin else "lineup")
                    self.assertEqual(preview.slots[0].start.spec, canonical)
                    await self.invoke()
                    self.assertEqual(self.events("role_completed")[0]["model"], canonical)

    async def test_bad_template_prevents_registration(self):
        for token in ("{{effort}}", "{bad_flag}", "{effort"):
            self.cfg.providers[WORKER.provider].command = ["worker", "{model_name}", token, "{speed}"]
            self.start()
            with self.assertRaises(RepairStopped):
                await self.invoke()
            self.assertFalse(self.events("role_invoked"))
            self.assertFalse(self.events("repair_round_registered"))
        self.cli.assert_not_called()

    async def test_wait_budget_and_billing_exhaustion_are_terminal(self):
        for kind in ("window_cooldown", "billing_exhausted"):
            with self.subTest(kind=kind):
                self.start()
                self.cli.return_value = CLIResult("rate_limited", 1, "", "", 1, [], retry_after_sec=30,
                                                  quota_kind=kind)
                waits = []

                async def expire(rid, name, seconds, **kwargs):
                    waits.append(name)
                    self.assertLessEqual(len(waits), 4)
                    self.store.reset_provider_backoff(name)

                with patch.object(self.engine, "_wait_provider_cooldown", expire), self.assertRaises(
                        _ProviderQuotaExhausted):
                    await self.invoke(unchanged=lambda: True)
                self.assertEqual(len(waits), 4 if kind == "window_cooldown" else 0)
                self.assertEqual(len(self.events("role_invoked")), len(waits) + 1)
                self.assertEqual(self.store.get_repair_state(self.node).repairs_used, 1)
                self.assertFalse(self.events("task_step_up"))
                self.store.reset_provider_backoff(WORKER.provider)

    async def test_quota_question_names_only_limited_models(self):
        self.start()
        self.cli.return_value = CLIResult("rate_limited", 1, "", "", 1, [], retry_after_sec=1)

        def limit_is_over():
            self.store.reset_provider_backoff(WORKER.provider)
            return True
        with self.assertRaisesRegex(_ProviderQuotaExhausted, f"{WORKER.model} 限流，已到恢复时间"):
            await self.invoke(unchanged=limit_is_over)

        self.cfg.roles[WORKER.role].fallback.append(FallbackTarget(BACKUP.provider, BACKUP.spec))
        self.start()
        self.cli.return_value = CLIResult("auth_failed", 1, "", "", 1, [])
        self.store.trigger_provider_cooldown(BACKUP.provider, [90_000], "limit", explicit_wait_sec=90_000)
        with self.assertRaisesRegex(_ProviderQuotaExhausted, f"{BACKUP.model} 限流，预计") as stopped:
            await self.invoke(unchanged=lambda: True)
        self.assertNotIn(WORKER.model + " ", str(stopped.exception))

    async def test_waiting_approval_preempts_route(self):
        self.start()
        self.store.open_decision(self.rid, "general", "M1", self.task.id, None, prompt="review")
        with patch("vibebaton.allocation.build_repair_routing", side_effect=AssertionError), self.assertRaises(
                RunLimitPause):
            await self.invoke()
        self.assertFalse(self.events("repair_authorization"))
        self.assertFalse(self.events("role_invoked"))

    async def test_retry_cannot_add_expert_proof_after_launch(self):
        self.models[1] = entry(EXPERT, "default")
        self.start(major=True)
        self.engine._repair_snapshots(self.rid)
        self.models[1] = entry(EXPERT)
        self.store.log_event(self.rid, "failure_retried", payload={
            "task_ids": [self.task.id], "retry_model": BACKUP.provider + ":" + BACKUP.spec})
        self.reject_in_retry_cycle()
        with self.assertRaises(RepairStopped):
            await self.invoke()
        self.assertFalse(self.events("role_invoked"))

    async def test_multi_provider_planner_assignment_and_shadowed_pin(self):
        self.task = replace(self.task, assigned_model=BACKUP.provider + ":" + BACKUP.spec)
        self.start()
        await self.invoke()
        self.assertEqual(self.events("role_completed")[0]["model"], BACKUP.spec)
        self.task = replace(self.task, pinned=True)
        for overrides, scenes in (({WORKER.role: WORKER.provider + ":" + WORKER.spec}, None),
                                  ({}, {"backend_bulk": {"execute": [WORKER.provider + ":" + WORKER.spec]}})):
            preview = self.engine.preview_repair(task=self.task, overrides=overrides, scenes=scenes)
            self.assertFalse(any(s.source == "pinned" for s in preview.authorization.seats))
            self.assertEqual(preview.slots[0].start, WORKER)

    async def test_same_model_scene_with_revoked_effort_returns_to_lineup(self):
        self.start(overrides={WORKER.role: WORKER.provider + ":" + WORKER.spec})
        self.store.log_event(self.rid, "guided_launch_selection", payload={
            "scenes": {"table": {"backend_bulk": {"execute": [HIGH.provider + ":" + HIGH.spec]}}}})
        self.engine._repair_snapshots(self.rid)
        self.models[0] = entry(WORKER, efforts=("medium",))
        await self.invoke()
        self.assertEqual(self.events("role_completed")[0]["model"], WORKER.spec)
        self.assertTrue(self.events("repair_routing")[-1]["availability_fallback"])
        self.assertFalse(self.events("task_step_up"))

    async def test_budget_never_grants_reviewer_execution(self):
        for profile in ("max_quality", "eco"):
            self.cfg.policies.budget_profile = profile
            for reverse in (False, True):
                with self.subTest(profile=profile, reverse=reverse):
                    self.cfg.roles = dict(reversed(self.cfg.roles.items()))
                    self.start()
                    preview = self.engine.preview_repair(task=self.task, overrides={})
                    self.assertEqual(preview.slots[0].start, WORKER)
                    await self.invoke()
                    self.seal_and_reject()
                    await self.invoke()
                    self.assertEqual([p["model"] for p in self.events("role_completed")], [WORKER.spec, HIGH.spec])

    async def test_removed_allocated_model_revokes_all_levels(self):
        self.cfg.providers.pop(BACKUP.provider)
        self.models[0] = entry(WORKER)
        self.start()
        self.engine._repair_snapshots(self.rid)
        self.cfg.roles[WORKER.role].model = "gpt-new@medium"
        with self.assertRaises(RepairStopped):
            await self.invoke()
        self.assertFalse(self.events("role_invoked"))
        self.assertEqual(self.store.get_repair_state(self.node).repairs_used, 0)

    async def test_missing_scenes_preserve_effective_pin(self):
        self.task = replace(self.task, pinned=True, assigned_model=WORKER.spec)
        for targets in (["absent:other@medium"], ["absent:other@medium", "dsh:deepseek-v4-pro@max"]):
            with self.subTest(targets=targets):
                table = {"backend_bulk": {"execute": targets}}
                self.start()
                self.store.log_event(self.rid, "guided_launch_selection", payload={"scenes": {"table": table}})
                preview = self.engine.preview_repair(task=self.task, overrides={}, scenes=table)
                self.assertEqual(rr._primary_seat(preview.authorization, False).source, "pinned")
                await self.invoke()
                self.seal_and_reject()
                with self.assertRaisesRegex(RepairStopped, "locked"):
                    await self.invoke()
                self.assertEqual([e["model"] for e in self.events("role_completed")], [WORKER.spec])

    async def test_invalid_lineup_cannot_select_expert(self):
        self.cfg.roles[WORKER.role].fallback.append(FallbackTarget("dsh", "bad@bogus"))
        for suffix in ("high+", "bogus"):
            self.start(overrides={WORKER.role: "codex_sub:gpt-6-luna@" + suffix})
            with self.assertRaises(RepairStopped):
                await self.invoke()
            self.assertFalse(self.events("role_invoked"))
            self.assertFalse(self.events("repair_round_registered"))

    async def test_default_backend_ranking(self):
        ranking = {"boards": {"Agentic Code": {"ranks": {
            normalize_model_name(WORKER.model): 1, normalize_model_name(EXPERT.model): 2}}}}
        with patch("vibebaton.panel_ranking.read_scene_ranking", return_value=ranking):
            for domain in (None, "backend"):
                self.task = replace(self.task, domain=domain)
                self.start(major=True)
                self.engine._repair_snapshots(self.rid)
                with self.assertRaisesRegex(RepairStopped, "no_eligible_upgrade"):
                    await self.invoke()
                self.assertFalse(self.events("role_invoked"))

    async def test_empty_authoritative_efforts_revoke_target(self):
        for source in ("cli_declared", "cli_models"):
            self.models[2] = entry(BACKUP)
            self.start()
            if source == "cli_declared":
                self.manual(BACKUP)
            else:
                self.store.log_event(self.rid, "guided_launch_selection", payload={
                    "scenes": {"table": {"backend_bulk": {"execute": ["dsh:" + BACKUP.spec]}}}})
            self.engine._repair_snapshots(self.rid)
            self.models[2] = entry(BACKUP, source, ())
            if source == "cli_declared":
                with self.assertRaises(RepairStopped):
                    await self.invoke()
                self.assertFalse(self.events("role_invoked"))
            else:
                await self.invoke()
                self.assertEqual(self.events("role_completed")[0]["model"], WORKER.spec)

    async def test_lower_effort_revocation_preserves_frozen_ladder(self):
        for after in (1, 2):
            with self.subTest(after=after):
                self.models[0] = entry(WORKER)
                self.start(limit=3)
                for number in (1, 2, 3):
                    await self.invoke()
                    if number == after:
                        self.models[0] = entry(WORKER, efforts=("high", "max"))
                    if number < 3:
                        self.seal_and_reject(number + 1)
                self.assertEqual([p["model"] for p in self.events("role_completed")],
                                 [WORKER.spec, HIGH.spec, MAX.spec])
                self.assertEqual(self.store.get_repair_state(self.node).repairs_used, 3)

    async def test_template_error_voids_unstarted_calls(self):
        from vibebaton.cli_runner import run_provider_cli
        self.cli.side_effect = run_provider_cli
        for provider in self.cfg.providers.values():
            provider.command = ["worker.cmd", "{model}", "{prompt}"]
        for fallback in (False, True):
            self.start(major=True)
            if fallback:
                self.cfg.roles[EXPERT.role].fallback.append(FallbackTarget(BACKUP.provider, BACKUP.spec))
            # Simulate the launcher changing after preflight. The late rejection
            # still needs to void an already reserved round, unlike a known bad argv.
            with patch("vibebaton.allocation.repair_command_ready", return_value=True), patch(
                    "vibebaton.cli_runner.sys.platform", "win32"), patch(
                    "vibebaton.cli_runner.resolve_cli_binary", return_value=None), patch(
                    "vibebaton.cli_runner._start_cli_process", side_effect=AssertionError) as launch, patch(
                    "vibebaton.panel_ranking.read_scene_ranking", return_value=None):
                with self.assertRaises(RepairStopped):
                    await self.engine.invoke_repair(self.node, prompt="a & b", workdir=self.repo,
                        artifact_key="batch", allowed_files=(fx.A.file,), unchanged=(lambda: True) if fallback else None)
                launch.assert_not_called()
            self.assertEqual([e["failure_kind"] for e in self.events("role_completed")],
                             ["template_error"] * (2 if fallback else 1))
            self.assertFalse(self.events("task_step_up"))
            self.assertFalse(self.events("task_escalated"))
            self.assertEqual(self.store.get_repair_state(self.node).repairs_used, 0)
            self.assertEqual(len(self.events("repair_round_voided")), 1)

    async def test_takeover_after_started_step(self):
        self.start()
        await self.invoke()
        self.seal_and_reject()
        self.cli.side_effect = [CLIResult("error", 1, "", "", 1, []), CLIResult("ok", 0, "", "", 1, [])]
        await self.invoke(unchanged=lambda: True)
        calls = self.events("role_completed")
        self.assertEqual([p["model"] for p in calls], [WORKER.spec, HIGH.spec, EXPERT.spec])
        for kind, call in (("task_step_up", calls[1]), ("task_escalated", calls[2])):
            self.assertEqual([p["call_id"] for p in self.events(kind)], [call["call_id"]])
        self.assertTrue(self.events("repair_routing")[-1]["role_takeover"])

    async def test_legacy_pin_resolution_is_unchanged(self):
        from vibebaton.config import build_model_catalog
        task = replace(self.task, pinned=True, assigned_model="gpt-6-luna@medium")
        catalog = build_model_catalog(self.cfg, None)
        legacy = self.engine._resolve_task_worker_model(task, self.cfg, catalog, WORKER.role, {}, None)
        self.assertEqual((legacy[1], legacy[3]), (WORKER.spec, False))
        self.assertEqual(self.engine.preview_repair(task=task, overrides={}).authorization.seats[0].source, "pinned")

    async def test_review_cause_requires_behavior_and_stays_private(self):
        for cause, valid in (("H1", False), ("H1 H1", False), ("H1 existing independent defect", False),
                             ("H1 removed guard causing unrelated damage", False),
                             ("H1 removed guard PRIVATE_TOKEN causing Preset A is overwritten", True),
                             ("H1 删除来源校验，导致 Preset A is overwritten", True)):
            with self.subTest(cause=cause):
                state = self.start(mechanical=True)
                request = state.pending.request
                evidence = rr.CandidateEvidence(state.candidate, request.evidence, state.gate_suite, {}, True)
                ctx = rr.ReviewContext(state, request, "reviewer", "artifact",
                                       (rr.CriterionRef("AC11", "f" * 64, 11, "Preserve preset"),), evidence, {})
                finding = asdict(fx.A)
                finding.pop("related_paths")
                if not valid:
                    finding["message"] = "Existing independent defect"
                review = rr.validate_review(dict(target_id=self.node.target_id, candidate_id="C2",
                    verdict="MINOR_FIX", summary="failure", blocking_issues=[finding], issue_checks=[],
                    change_checks=[], delta_result="related", escalate_reason=cause), ctx)
                self.assertIsInstance(review, rr.Review)
                self.commit(review)
                await self.invoke(regression=rr.RegressionProof("R2", changed_path=fx.A.file, violation=cause))
                self.assertEqual(self.events("role_completed")[0]["model"], (HIGH if valid else WORKER).spec)
                events = self.events("repair_routing")
                self.assertEqual(len(events), 2)
                if valid:
                    for event in events:
                        self.assertEqual(event["regression"], dict(kind="change", issue_id="B001", review_id="R2"))
                self.assertNotIn("PRIVATE_TOKEN", json.dumps(events))
                self.assertNotIn(fx.A.file, json.dumps(events))

    async def test_legacy_and_v1_mechanical_pin_behavior(self):
        from vibebaton.config import build_model_catalog
        from vibebaton.gates import GateSuiteResult

        provider = "claude_sub"
        canonical = "claude-opus-5-5@high"
        self.cfg.providers[provider] = ProviderConfig(provider, command=["worker", "{model}"],
                                                      env={"CLAUDE_CODE_OAUTH_TOKEN": "fixture"})
        self.cfg.roles[EXPERT.role] = RoleConfig(EXPERT.role, provider, canonical)
        catalog = build_model_catalog(self.cfg, None)
        for pin in ("claude_sub:opus@high", "gpt-6-luna@medium"):
            for v1 in (False, True):
                with self.subTest(pin=pin, v1=v1):
                    self.index += 1
                    self.rid = f"mechanical{self.index}"
                    self.store.create_run(self.repo, self.rfc_path, run_id=self.rid)
                    task = replace(self.task, pinned=True, assigned_model=pin, reviewer_role=None,
                                   verify_cmd="verify", max_self_heal=0, escalate_role=WORKER.role)
                    plan = PlanDAG("1", "small", [MilestoneSpec("M1", "test", tasks=[task])])
                    self.store.register_plan(self.rid, plan)
                    if not v1:
                        fx.legacy_sample(self.store, self.rid)
                    with patch("vibebaton.engine.run_gate_suite", return_value=GateSuiteResult(False, [])), patch(
                            "vibebaton.engine.compute_step_up_target", side_effect=[(HIGH.provider, HIGH.spec), None]):
                        await self.run_worker(run_id=self.rid, plan=plan, milestone_id="M1", spec=task,
                                                        milestone_branch="ms", overrides={}, catalog=catalog)
                    first = canonical if v1 and pin.startswith("claude") else WORKER.spec
                    self.assertEqual([e["model"] for e in self.events("role_completed")],
                                     [first] if v1 else [first, HIGH.spec])
                    self.assertEqual(len(self.events("task_step_up")), int(not v1))

    async def test_scene_fallback_writer_keeps_pin(self):
        self.task = replace(self.task, pinned=True, assigned_model=WORKER.spec)
        self.start()
        self.store.log_event(self.rid, "guided_launch_selection", payload={
            "scenes": {"table": {"backend_bulk": {"execute": ["dsh:" + BACKUP.spec]}}}})
        self.engine._repair_snapshots(self.rid)
        self.models[2] = entry(BACKUP, efforts=())
        await self.invoke()
        self.seal_and_reject()
        with self.assertRaisesRegex(RepairStopped, "locked"):
            await self.invoke()
        self.assertEqual([e["model"] for e in self.events("role_completed")], [WORKER.spec])

    async def test_mechanical_escalation_stays_on_authorized_rungs(self):
        from vibebaton.config import build_model_catalog
        from vibebaton.gates import GateSuiteResult
        self.cfg.policies.budget_profile = "max_quality"
        catalog = build_model_catalog(self.cfg, None)
        for pin in (None, "gpt-6-luna@medium"):
            with self.subTest(pin=pin):
                self.task = replace(self.task, assigned_model=pin, pinned=bool(pin), reviewer_role=None,
                                    verify_cmd="verify", max_self_heal=0)
                self.start(fresh=True)
                plan = PlanDAG("1", "small", [MilestoneSpec("M1", "test", tasks=[self.task])])
                self.engine._repair_snapshots(self.rid, catalog)
                with patch("vibebaton.engine.run_gate_suite", return_value=GateSuiteResult(False, [])):
                    await self.run_worker(run_id=self.rid, plan=plan, milestone_id="M1", spec=self.task,
                                                    milestone_branch="ms", overrides={}, catalog=catalog)
                calls = self.events("role_completed")
                allowed = {WORKER.spec} if pin else {WORKER.spec, HIGH.spec, EXPERT.spec,
                                                     replace(EXPERT, effort="high").spec}
                self.assertTrue(calls)
                self.assertTrue(all(x["model"] in allowed and x["provider"] == WORKER.provider for x in calls),
                                [(x["role"], x["model"]) for x in calls])
                if not pin:
                    self.assertIn(HIGH.spec, [x["model"] for x in calls])

    async def test_scene_waking_after_freeze_and_retry_lock(self):
        self.task = replace(self.task, pinned=True, assigned_model=WORKER.spec)
        table = {"backend_bulk":{"execute":["dsh:"+BACKUP.spec]}}
        for cold in (True, False):
            with self.subTest(cold=cold):
                self.start()
                self.store.log_event(self.rid, "guided_launch_selection", payload={"scenes":{"table":table}})
                if cold:
                    self.store.trigger_provider_cooldown(BACKUP.provider,[30],"wait",explicit_wait_sec=30)
                self.engine._repair_snapshots(self.rid)
                self.store.reset_provider_backoff(BACKUP.provider)
                if not cold:
                    self.cli.side_effect = [CLIResult("error",1,"","offline",0,[]),CLIResult("ok",0,"ok","",0,[])]
                await self.engine._invoke_role(self.rid,WORKER.role,"initial",self.initial_writer(),self.task.id+"_exec_1",{},
                    task_id=self.task.id,milestone_id="M1",preferred=table["backend_bulk"]["execute"])
                self.cli.side_effect = None
                self.assertEqual(self.events("role_completed")[-1]["model"], (BACKUP if cold else WORKER).spec)
                if cold:
                    await self.invoke()
                    self.assertEqual(self.events("role_completed")[-1]["model"], BACKUP.spec)
                else:
                    self.store.log_event(self.rid,"failure_retried",payload={
                        "task_ids":[self.task.id],"retry_model":"dsh:"+BACKUP.spec})
                    self.reject_in_retry_cycle()
                    await self.invoke()
                    self.seal_and_reject()
                    with self.assertRaisesRegex(RepairStopped,"locked"):
                        await self.invoke()

    async def test_actual_derived_writer_retained_for_comparison_only(self):
        # Isolate a single ladder: an independently permitted stronger expert
        # would still be eligible if the next local effort were withdrawn.
        del self.cfg.roles[EXPERT.role]
        for efforts in (("medium", "max"), ("max",), ("medium",), ()):
            with self.subTest(efforts=efforts):
                self.models[0] = entry(WORKER)
                self.start(limit=3)
                for n in (2,3):
                    await self.invoke()
                    self.seal_and_reject(n)
                self.models[0] = entry(WORKER,efforts=efforts)
                if "max" in efforts:
                    await self.invoke()
                else:
                    with self.assertRaises(RepairStopped):
                        await self.invoke()
                self.assertEqual([x["model"] for x in self.events("role_completed")],
                                 [WORKER.spec,HIGH.spec]+([MAX.spec] if "max" in efforts else []))

    async def test_causal_text_cannot_borrow_a_finding_or_require_a_conjunction(self):
        for cause, message, valid in (
            ("H1 Existing defect", "Existing defect causes Preset A to be overwritten", False),
            ("H1 Preset A is now overwritten", "Preset A is overwritten", False),
            ("H1 Preset A is overwritten because the patch removed the source check", "Preset A is overwritten", True),
            ("H1 Existing defect in settings causes Preset A to be overwritten", "Preset A is overwritten", False),
            ("H1 Existing defect", "H1 Existing defect in the parser causes Preset A to be overwritten", False),
            ("H1 removed the source check and now overwrites Preset A", "Preset A is overwritten", True),
            ("H1 removed the source check and now overwrites Preset A",
             "H1 removed the source check and now overwrites Preset A", True),
            ("H1 removed another check and now overwrites Preset B", "Preset A is overwritten", False),
        ):
            with self.subTest(cause=cause,message=message):
                state = self.start(mechanical=True)
                req = state.pending.request
                proof = rr.CandidateEvidence(state.candidate,req.evidence,state.gate_suite,{},True)
                ctx = rr.ReviewContext(state,req,"reviewer","artifact",
                                       (rr.CriterionRef("AC11","f"*64,11,"Preserve preset"),),proof,{})
                finding = asdict(fx.A)
                finding.pop("related_paths")
                finding["message"] = message
                review = rr.validate_review(dict(target_id=self.node.target_id,candidate_id="C2", verdict="MINOR_FIX",
                    summary="failure", blocking_issues=[finding],issue_checks=[],change_checks=[],
                    delta_result="related",escalate_reason=cause),ctx)
                self.commit(review)
                await self.invoke(regression=rr.RegressionProof("R2",changed_path=fx.A.file,violation=cause))
                self.assertEqual(self.events("role_completed")[0]["model"],(HIGH if valid else WORKER).spec)

    async def test_preflight_never_debits_a_blocked_transport(self):
        from vibebaton.cli_runner import run_provider_cli
        from vibebaton.report import compute_run_limit_state
        for driver in ("dsh","batch","all-invalid"):
            with self.subTest(driver=driver):
                self.cfg.roles[EXPERT.role] = RoleConfig(EXPERT.role, BACKUP.provider, BACKUP.spec)
                primary = self.cfg.providers[BACKUP.provider]
                primary.command = (["dsh", "--patch", "{package_root}/presets/dsh-headless-opencode-go.patch.yml",
                                    "--model", "{model}"] if driver=="dsh" else ["worker.cmd","{model}","{prompt}"])
                if driver!="all-invalid":
                    self.cfg.roles[EXPERT.role].fallback = [FallbackTarget(EXPERT.provider,EXPERT.spec)]
                self.start(major=True)
                self.store.log_event(self.rid,"limits_in_force",payload={"max_invocations":1})
                async def transport(provider, **kw):
                    if provider.name == BACKUP.provider:
                        return await run_provider_cli(provider, **kw)
                    return CLIResult("ok",0,"done","",0,[])
                self.cli.side_effect = transport
                with patch("vibebaton.cli_runner.sys.platform","win32"), patch(
                        "vibebaton.cli_runner.resolve_cli_binary",return_value=None), patch(
                        "vibebaton.cli_runner._start_cli_process",side_effect=AssertionError), patch(
                        "vibebaton.panel_ranking.read_scene_ranking",return_value=None):
                    async def dispatch():
                        return await self.engine.invoke_repair(self.node,prompt="a & b",workdir=self.repo,
                            artifact_key="batch",allowed_files=(fx.A.file,),unchanged=lambda:True)
                    if driver=="all-invalid":
                        with self.assertRaises(RepairStopped):
                            await dispatch()
                    else:
                        await dispatch()
                expected = int(driver!="all-invalid")
                self.assertEqual([e["provider"] for e in self.events("role_invoked")],
                                 [EXPERT.provider]*expected)
                self.assertEqual(self.store.get_repair_state(self.node).repairs_used,expected)
                self.assertFalse(self.events("limit_reached"))
                self.assertEqual(len(self.events("task_escalated")),expected)
                limits = compute_run_limit_state(self.store.get_events(self.rid,limit=-1))
                self.assertEqual(limits["reached"] is not None, bool(expected))

    async def run_mechanical(self, *, scene=None, pin=False, retry=False, self_heal=0):
        from vibebaton.config import build_model_catalog
        from vibebaton.gates import GateSuiteResult
        self.task = replace(self.task, pinned=pin, assigned_model=WORKER.spec if pin else None,
                            reviewer_role=None, verify_cmd="verify", max_self_heal=self_heal)
        self.start(fresh=True)
        if scene:
            self.store.log_event(self.rid, "guided_launch_selection", payload={"scenes":{"table":scene}})
        if retry:
            self.store.log_event(self.rid,"failure_retried",payload={
                "task_ids":[self.task.id],"retry_model":WORKER.provider+":"+WORKER.spec})
        plan = PlanDAG("1","small",[MilestoneSpec("M1","test",tasks=[self.task])])
        catalog = build_model_catalog(self.cfg, None)
        self.engine._repair_snapshots(self.rid, catalog)
        with patch("vibebaton.engine.run_gate_suite",return_value=GateSuiteResult(False,[])):
            await self.run_worker(run_id=self.rid,plan=plan,milestone_id="M1",spec=self.task,
                                            milestone_branch="ms",overrides={},catalog=catalog)
        return [x["model"] for x in self.events("role_completed") if x["status"]=="ok"]

    async def test_mechanical_pin_matches_actual_scene_result(self):
        table = {"backend_bulk":{"execute":["dsh:"+BACKUP.spec]},
                 "backend_core":{"execute":[EXPERT.provider+":"+EXPERT.spec]}}
        ok = CLIResult("ok",0,"ok","",0,[])
        for fallback in (True,False):
            with self.subTest(fallback=fallback):
                self.cli.side_effect = [CLIResult("error",1,"","offline",0,[])]*int(fallback)+[ok]*8
                models = await self.run_mechanical(scene=table,pin=True,self_heal=1)
                if fallback:
                    self.assertGreaterEqual(len(models),2)
                    self.assertEqual(set(models),{WORKER.spec})
                else:
                    self.assertEqual(models,[BACKUP.spec,BACKUP.spec,EXPERT.spec,EXPERT.spec])
                self.assertEqual(len(self.events("task_escalated")),1)

    async def test_mechanical_retry_uses_confirmed_step_not_a_fake_transition(self):
        for pin in (True,False):
            with self.subTest(pin=pin):
                models = await self.run_mechanical(retry=True,pin=pin)
                if pin:
                    self.assertEqual(set(models),{WORKER.spec})
                    self.assertFalse(self.events("task_step_up"))
                else:
                    self.assertEqual(models[:2],[WORKER.spec,HIGH.spec])
                    self.assertEqual(self.events("task_step_up")[0]["to"],HIGH.provider+":"+HIGH.spec)
                self.assertFalse(self.events("task_exec_error"))

    async def test_one_provider_uses_authorized_efforts_at_takeover(self):
        self.cfg.providers.pop(BACKUP.provider)
        for profile in ("balanced","max_quality"):
            self.cfg.policies.budget_profile = profile
            with self.subTest(profile=profile):
                models = await self.run_mechanical()
                self.assertIn(EXPERT.spec,models)
                self.assertIn(HIGH.spec,models)
                self.assertNotIn(MAX.spec,models)
                self.assertFalse(self.events("task_exec_error"))
                self.assertEqual(len(self.events("task_escalated")),1)

    async def test_proven_failed_launch_releases_invocation_for_fallback(self):
        from vibebaton.cli_runner import run_provider_cli
        from vibebaton.report import compute_run_limit_state
        for error in (FileNotFoundError,PermissionError):
            for fallback in (True, False):
                with self.subTest(failure=error.__name__,fallback=fallback):
                    self.cfg.roles[EXPERT.role].fallback = (
                        [FallbackTarget(BACKUP.provider, BACKUP.spec)] if fallback else [])
                    self.start(major=True)
                    self.store.log_event(self.rid,"limits_in_force",payload={"max_invocations":1})
                    async def transport(provider, **kw):
                        if provider.name == EXPERT.provider:
                            return await run_provider_cli(provider, recover_startup_errors=True, **kw)
                        return CLIResult("ok",0,"fixed","",1,[])
                    self.cli.side_effect = transport
                    with patch("vibebaton.cli_runner._start_cli_process",side_effect=error("entry")), patch(
                            "vibebaton.panel_ranking.read_scene_ranking",return_value=None):
                        if fallback:
                            await self.invoke(unchanged=lambda:True)
                        else:
                            with self.assertRaises(RepairStopped):
                                await self.invoke(unchanged=lambda:True)
                    events=self.store.get_events(self.rid,limit=-1)
                    self.assertFalse(self.events("limit_reached"))
                    self.assertEqual(self.events("role_completed")[0]["failure_kind"],"startup_error")
                    self.assertEqual(compute_run_limit_state(events)["usage"]["invocations"],int(fallback))
                    self.assertEqual(self.store.get_repair_state(self.node).repairs_used,int(fallback))
                    done=next(e for e in events if e["kind"]=="role_completed")
                    self.assertEqual(compute_run_limit_state([*events,done])["usage"]["invocations"],int(fallback))
                    invoked=next(e for e in events if e["kind"]=="role_invoked")
                    self.assertEqual(compute_run_limit_state([invoked])["usage"]["invocations"],1)

    async def test_scene_matches_pin_without_falling_back(self):
        self.cli.return_value = CLIResult("ok",0,"done","",0,[])
        table = {"backend_bulk":{"execute":[WORKER.provider+":"+WORKER.spec]},
                 "backend_core":{"execute":[EXPERT.provider+":"+EXPERT.spec]}}
        models = await self.run_mechanical(scene=table, pin=True)
        self.assertEqual(models, [WORKER.spec,EXPERT.spec])
        self.assertEqual(self.events("role_completed")[0]["selection_source"], "scene")
        self.assertEqual(self.events("task_escalated")[0]["to"], EXPERT.provider+":"+EXPERT.spec)

    async def test_failed_scene_launch_releases_only_its_own_invocation(self):
        from vibebaton.cli_runner import run_provider_cli
        from vibebaton.config import build_model_catalog
        from vibebaton.gates import GateSuiteResult
        from vibebaton.report import compute_run_limit_state
        for which in ("backend_bulk", "backend_core"):
            for error in (FileNotFoundError,PermissionError):
                with self.subTest(which=which, error=error.__name__):
                    limit = 1 if which=="backend_bulk" else 2
                    self.task=replace(self.task, assigned_model=None, reviewer_role=None,verify_cmd="verify",max_self_heal=0)
                    self.cfg.policies.budget_profile = "balanced"
                    self.models[0] = entry(WORKER,efforts=("medium",))
                    self.start(fresh=True)
                    self.engine._limited_runs.add(self.rid)
                    self.store.log_event(self.rid,"limits_in_force",payload={"max_invocations":limit})
                    self.store.log_event(self.rid,"guided_launch_selection",payload={"scenes":{
                        "table":{which:{"execute":[BACKUP.provider+":"+BACKUP.spec]}}}})
                    plan=PlanDAG("1","small",[MilestoneSpec("M1","test",tasks=[self.task])])
                    async def transport(provider, **kw):
                        if provider.name == BACKUP.provider:
                            kw["workdir"].mkdir(parents=True, exist_ok=True)
                            return await run_provider_cli(provider, recover_startup_errors=True, **kw)
                        return CLIResult("ok",0,"done","",1,[])
                    self.cli.side_effect=transport
                    with patch("vibebaton.cli_runner._start_cli_process",side_effect=error("entry")), patch(
                            "vibebaton.engine.run_gate_suite", return_value=GateSuiteResult(which=="backend_bulk",[])):
                        await self.run_worker(run_id=self.rid,plan=plan,milestone_id="M1",spec=self.task,
                            milestone_branch="ms",overrides={},catalog=build_model_catalog(self.cfg,None))
                    ok = [x for x in self.events("role_completed") if x.get("purpose")=="task_execute"]
                    self.assertEqual([x["model"] for x in ok if x["status"]=="ok"],
                                     [WORKER.spec] + ([EXPERT.spec] if limit==2 else []))
                    failed = [x for x in ok if x["status"]=="error"]
                    self.assertEqual([x.get("failure_kind") for x in failed], ["startup_error"])
                    self.assertFalse(self.events("limit_reached"))
                    events=self.store.get_events(self.rid,limit=-1)
                    self.assertEqual(compute_run_limit_state(events)["usage"]["invocations"],limit)
                    done = next(e for e in events if e["kind"]=="role_completed" and
                                json.loads(e["payload_json"]).get("failure_kind")=="startup_error")
                    self.assertEqual(compute_run_limit_state([*events,done])["usage"]["invocations"],limit)
