"""Golden routing examples. No live catalog, model, Git or persistence required."""
import json
import unittest
from dataclasses import asdict, replace
from unittest.mock import patch

from vibebaton import review_repair as rr
from vibebaton.model_catalog import ModelCatalogEntry
from vibebaton.panel_ranking import normalize_model_name
from vibebaton.schemas import VerdictKind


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


def reviewed(state, verdict=VerdictKind.MINOR_FIX, new=1, persistent=False):
    request = rr.ReviewRequest(f"r{len(state.reviews)}", state.candidate, "full",
                               tuple(i.id for i in state.issues), (rr.EvidenceRef("diff", "change", "receipt"),))
    suite = rr.GateSuite("suite-" + request.review_id, state.candidate, True)
    state = rr.queue_review(state, rr.ReviewDispatch(request, suite))
    checks = tuple(rr.IssueCheck(i.id, "open" if persistent else "resolved", ("diff",), "checked")
                   for i in state.issues)
    findings = tuple(rr.Finding("a.py", "bug", f"{request.review_id}-{n}", "AC", "fix", "test", line=1)
                     for n in range(new))
    return rr.apply_review(state, rr.Review(request, "reviewer@ultra", verdict, "checked", findings, checks))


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
                                  rr.RepairDecision("dispatch", "gate", rr.RepairOption(EXPERT), EXPERT)))
        for passed, failed, path, cause, expected in (
            ("A", "A", "", "", True), ("A", "B", "", "", False),
            ("", "", "a.py", "removed guard", True), ("", "", "old.py", "old defect", False),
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
                valid = listed and source in ("cli_models", "cli_declared")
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
