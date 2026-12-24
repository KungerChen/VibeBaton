"""Table-driven repair choice examples. No live catalog, model, Git or persistence required."""
import unittest
from dataclasses import replace

from vibebaton import review_repair as rr
from vibebaton.model_catalog import ModelCatalogEntry
from vibebaton.panel_ranking import normalize_model_name
from vibebaton.schemas import SchemaValidationError, VerdictKind


WORKER = rr.RepairTarget.from_spec("bulk_worker", "codex_sub", "gpt-6-luna@medium+fast")
EXPERT = rr.RepairTarget("critical_executor", "codex_sub", "gpt-6.1-terra", "medium")
CORE = rr.RepairTarget("critical_executor", "gemini_sub", "gemini-4-carbon", "medium")
BACKUP = rr.RepairTarget("bulk_worker", "dsh", "deepseek-v4-pro", "medium")
CORE_WORKER = replace(CORE, role=WORKER.role)
ALT_CHANNEL = rr.RepairTarget("bulk_worker", "dsh", "gpt-6-luna", "medium", "fast")
ROLE_SWAPPED = replace(WORKER, role=EXPERT.role)
ALT_ROLE_SWAPPED = replace(ALT_CHANNEL, role=EXPERT.role)
OPUS = rr.RepairTarget.from_spec("bulk_worker", "claude_sub", "opus@medium+fast")
OPUS_CANONICAL = rr.RepairTarget("bulk_worker", "claude_sub", "claude-opus-5-5", "medium", "fast")
NO_EFFORT = rr.RepairTarget.from_spec("bulk_worker", "codex_sub", "gpt-6-luna")
HIGH = replace(WORKER, effort="high")
MAX = replace(WORKER, effort="max")
XHIGH = replace(WORKER, effort="xhigh")
ULTRA = replace(WORKER, effort="ultra")

TARGETS = (WORKER, EXPERT, CORE, BACKUP)
RANKS = {normalize_model_name(t.model): i for i, t in enumerate((EXPERT, CORE, WORKER, BACKUP), 1)}
RANKING = {"boards": {"Agentic Code": {"ranks": RANKS}}}


def entry(t, source="cli_models", efforts=("medium", "high", "max"), *, tier="standard", speeds=("fast",)):
    return ModelCatalogEntry(
        id=t.model, label=t.model, family="fixture", status="synced", rank=1,
        cost_tier=tier, providers=[t.provider], provider_listed=[t.provider],
        provider_efforts={t.provider: list(efforts)}, effort_sources={t.provider: source},
        provider_speeds={t.provider: list(speeds)}, default_effort="medium", efforts=list(efforts),
    )


BASE_CATALOG = tuple(map(entry, TARGETS))
CHANNEL_CATALOG = tuple(map(entry, TARGETS + (ALT_CHANNEL,)))
ALIAS_CATALOG = tuple(map(entry, (OPUS_CANONICAL, EXPERT, CORE, BACKUP)))


def catalog_with(target, **changes):
    return tuple(
        {**entry(item), **changes} if (item.provider, item.model) == (target.provider, target.model)
        else entry(item) for item in TARGETS
    )


def routing(*seats, fixed=False, allow=False, domain="backend", catalog=None, ranking=RANKING):
    seats = seats or (rr.RepairSeat(WORKER, "lineup" if fixed else "default"),
                      rr.RepairSeat(EXPERT, "default", "expert"))
    auth = rr.RepairAuthorization("workspace", seats, allow)
    ready = {replace(s.target, effort=e): "ready" for s in seats for e in ("medium", "high", "max")}
    return rr.RepairRouting(auth, BASE_CATALOG if catalog is None else tuple(catalog), ready,
                            domain=domain, ranking=ranking)


def worker_ready(omitted=(), **status):
    return {replace(WORKER, effort=e): status.get(e, "ready")
            for e in ("medium", "high", "max") if e not in omitted}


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
    target = decision.option.target
    number = len(state.rounds) + 1
    item = rr.RepairRound(number, state.pending.request.review_id if state.pending else None,
                          state.candidate, tuple(i.id for i in state.unresolved), ("a.py",),
                          decision.planned.spec, "charged")
    state = rr.apply_round(state, item)
    output = replace(state.candidate, candidate_id=f"c{number}", candidate_sha=f"sha{number}", tree_sha=f"t{number}")
    return rr.apply_round(state, replace(item, output_candidate=output, changed_paths=("a.py",),
                                         attempts=(rr.RepairAttempt(1, target.spec, f"call-{number}"),)))


def escalated(kind="task", limit=2):
    state = reviewed(initial(kind, limit))
    state = repaired(state, rr.RepairDecision("dispatch", "minor_fix", rr.RepairOption(WORKER), WORKER))
    return reviewed(state)


def named_state(name):
    if name == "minor":
        return reviewed(initial())
    if name == "major":
        return reviewed(initial(), VerdictKind.MAJOR_REWORK)
    if name == "milestone_major":
        return reviewed(initial("milestone"), VerdictKind.MAJOR_REWORK)
    return escalated()


class RepairChoiceTests(unittest.TestCase):
    def test_fixed_lineup_and_same_model_ladder_table(self):
        all_efforts = ("medium", "high", "max", "xhigh", "ultra")
        xhigh_availability = {replace(WORKER, effort=e): "ready" for e in all_efforts}
        cases = (
            ("fixed lineup without opt-in blocks same-model rungs", False, WORKER, None, None, None,
             (WORKER, "fixed_effort", (), "medium"),
             rr.RepairDecision("dispatch", "minor_fix", rr.RepairOption(WORKER), WORKER),
             rr.RepairDecision("stop", "fixed_effort")),
            ("fixed lineup opt-in exposes ordered ladder", True, WORKER, None, None, None,
             (WORKER, "", (rr.RepairOption(HIGH, capability_upgrade=True),
                           rr.RepairOption(MAX, capability_upgrade=True)), "max"),
             rr.RepairDecision("dispatch", "minor_fix", rr.RepairOption(WORKER), WORKER),
             rr.RepairDecision("dispatch", "repeated_rejection",
                               rr.RepairOption(HIGH, capability_upgrade=True), HIGH)),
            ("start at high only considers rungs above it", True, HIGH, None, None, None,
             (HIGH, "", (rr.RepairOption(MAX, capability_upgrade=True),), "max"),
             rr.RepairDecision("dispatch", "minor_fix", rr.RepairOption(HIGH), HIGH),
             rr.RepairDecision("dispatch", "repeated_rejection",
                               rr.RepairOption(MAX, capability_upgrade=True), MAX)),
            ("unlisted availability rung is skipped", True, WORKER, None,
             {WORKER: "ready", MAX: "ready"}, None,
             (WORKER, "", (rr.RepairOption(MAX, capability_upgrade=True),), "max"),
             rr.RepairDecision("dispatch", "minor_fix", rr.RepairOption(WORKER), WORKER),
             rr.RepairDecision("dispatch", "repeated_rejection",
                               rr.RepairOption(MAX, capability_upgrade=True), MAX)),
            ("unsupported middle rung is skipped", True, WORKER,
             catalog_with(WORKER, provider_efforts={"codex_sub": ["medium", "max"]}), None, None,
             (WORKER, "", (rr.RepairOption(MAX, capability_upgrade=True),), "max"),
             rr.RepairDecision("dispatch", "minor_fix", rr.RepairOption(WORKER), WORKER),
             rr.RepairDecision("dispatch", "repeated_rejection",
                               rr.RepairOption(MAX, capability_upgrade=True), MAX)),
            ("canonical effort order skips missing middle rung", True, WORKER,
             catalog_with(WORKER, provider_efforts={"codex_sub": ["medium", "xhigh", "ultra"]}),
             xhigh_availability, None,
             (WORKER, "", (rr.RepairOption(XHIGH, capability_upgrade=True),
                           rr.RepairOption(ULTRA, capability_upgrade=True)), "ultra"),
             rr.RepairDecision("dispatch", "minor_fix", rr.RepairOption(WORKER), WORKER),
             rr.RepairDecision("dispatch", "repeated_rejection",
                               rr.RepairOption(XHIGH, capability_upgrade=True), XHIGH)),
            ("empty provider speeds blocks ladder", True, WORKER,
             catalog_with(WORKER, provider_speeds={"codex_sub": []}), None, None,
             (WORKER, "", (), "medium"),
             rr.RepairDecision("dispatch", "minor_fix", rr.RepairOption(WORKER), WORKER),
             rr.RepairDecision("stop", "no_eligible_upgrade")),
            ("wrong provider speed blocks ladder", True, WORKER,
             catalog_with(WORKER, provider_speeds={"codex_sub": ["slow"]}), None, None,
             (WORKER, "", (), "medium"),
             rr.RepairDecision("dispatch", "minor_fix", rr.RepairOption(WORKER), WORKER),
             rr.RepairDecision("stop", "no_eligible_upgrade")),
            ("a configured model needs no provider listing", True, WORKER,
             catalog_with(WORKER, provider_listed=[]), None, None,
             (WORKER, "", (rr.RepairOption(HIGH, capability_upgrade=True),
                           rr.RepairOption(MAX, capability_upgrade=True)), "max"),
             rr.RepairDecision("dispatch", "minor_fix", rr.RepairOption(WORKER), WORKER),
             rr.RepairDecision("dispatch", "repeated_rejection",
                               rr.RepairOption(HIGH, capability_upgrade=True), HIGH)),
            ("feed effort source is not proof", True, WORKER,
             catalog_with(WORKER, effort_sources={"codex_sub": "feed"}), None, None,
             (WORKER, "", (), "medium"),
             rr.RepairDecision("dispatch", "minor_fix", rr.RepairOption(WORKER), WORKER),
             rr.RepairDecision("stop", "no_eligible_upgrade")),
            ("removed provider makes model unknown", True, WORKER,
             catalog_with(WORKER, providers=["other"], provider_listed=["other"]), None, None,
             (WORKER, "", (), "medium"),
             rr.RepairDecision("dispatch", "minor_fix", rr.RepairOption(WORKER), WORKER),
             rr.RepairDecision("stop", "no_eligible_upgrade")),
            ("unknown start effort needs explicit proof", True, NO_EFFORT, None, None, None,
             (NO_EFFORT, "unknown_effort", (), ""),
             rr.RepairDecision("stop", "unavailable", planned=NO_EFFORT),
             rr.RepairDecision("stop", "unknown_effort")),
            ("unverifiable start blocks ladder", True, WORKER, None, None, frozenset((WORKER,)),
             (WORKER, "unknown_effort", (), "medium"),
             rr.RepairDecision("dispatch", "minor_fix", rr.RepairOption(WORKER), WORKER),
             rr.RepairDecision("stop", "unknown_effort")),
        )
        for label, allow, target, catalog, availability, unverifiable, expected_slot, minor, escal in cases:
            with self.subTest(case=label):
                route = routing(rr.RepairSeat(target, "lineup"), allow=allow, catalog=catalog)
                if availability is not None:
                    route = replace(route, availability=availability)
                if unverifiable is not None:
                    route = replace(route, unverifiable=unverifiable)
                slot = rr.preview_repair(route).slots[0]
                self.assertEqual((slot.start, slot.restriction, slot.upgrades, slot.highest_effort), expected_slot)
                self.assertEqual(rr.choose_repair(reviewed(initial()), route), minor)
                self.assertEqual(rr.choose_repair(escalated(), route), escal)

    def test_tried_targets_and_wait_status_table(self):
        route = routing(rr.RepairSeat(WORKER, "lineup"), allow=True)
        cases = (
            ("no tried picks first rung", {},
             rr.RepairDecision("dispatch", "repeated_rejection",
                               rr.RepairOption(HIGH, capability_upgrade=True), HIGH)),
            ("tried first rung picks next", {"tried": (HIGH,)},
             rr.RepairDecision("dispatch", "repeated_rejection",
                               rr.RepairOption(MAX, capability_upgrade=True), MAX)),
            ("tried higher rung still picks first", {"tried": (MAX,)},
             rr.RepairDecision("dispatch", "repeated_rejection",
                               rr.RepairOption(HIGH, capability_upgrade=True), HIGH)),
            ("tried both rungs is exhausted", {"tried": (HIGH, MAX)},
             rr.RepairDecision("stop", "levels_exhausted")),
            ("tried other channel blocks canonical level", {"tried": (replace(HIGH, provider="dsh"),)},
             rr.RepairDecision("dispatch", "repeated_rejection",
                               rr.RepairOption(MAX, capability_upgrade=True), MAX)),
            ("tried start level does not block higher rung", {"tried": (WORKER,)},
             rr.RepairDecision("dispatch", "repeated_rejection",
                               rr.RepairOption(HIGH, capability_upgrade=True), HIGH)),
            ("busy first rung waits instead of skipping", {"availability": worker_ready(high="busy")},
             rr.RepairDecision("wait", "busy", planned=HIGH)),
            ("cooldown first rung waits instead of skipping", {"availability": worker_ready(high="cooldown")},
             rr.RepairDecision("wait", "cooldown", planned=HIGH)),
            ("explicit unavailable first rung falls through",
             {"availability": worker_ready(high="unavailable")},
             rr.RepairDecision("dispatch", "repeated_rejection",
                               rr.RepairOption(MAX, capability_upgrade=True), HIGH)),
            ("all listed rungs unavailable stops",
             {"availability": worker_ready(high="unavailable", max="unavailable")},
             rr.RepairDecision("stop", "unavailable", planned=HIGH)),
            ("missing high availability key falls to max",
             {"availability": worker_ready(omitted=("high",))},
             rr.RepairDecision("dispatch", "repeated_rejection",
                               rr.RepairOption(MAX, capability_upgrade=True), MAX)),
            ("unsupported high effort falls to max",
             {"catalog": catalog_with(WORKER, provider_efforts={"codex_sub": ["medium", "max"]})},
             rr.RepairDecision("dispatch", "repeated_rejection",
                               rr.RepairOption(MAX, capability_upgrade=True), MAX)),
        )
        for label, changes, expected in cases:
            with self.subTest(case=label):
                self.assertEqual(rr.choose_repair(escalated(), replace(route, **changes)), expected)

    def test_lock_priority_across_lineup_node_pinned_retry_and_writer(self):
        expert = rr.RepairSeat(EXPERT, "default", "expert")
        cases = (
            ("lineup without opt-in dispatches start on minor", (rr.RepairSeat(WORKER, "lineup"),),
             False, None, "minor",
             rr.RepairDecision("dispatch", "minor_fix", rr.RepairOption(WORKER), WORKER)),
            ("lineup without opt-in stops escalation", (rr.RepairSeat(WORKER, "lineup"),),
             False, None, "escalated", rr.RepairDecision("stop", "fixed_effort")),
            ("lineup opt-in escalates first rung", (rr.RepairSeat(WORKER, "lineup"),),
             True, None, "escalated",
             rr.RepairDecision("dispatch", "repeated_rejection",
                               rr.RepairOption(HIGH, capability_upgrade=True), HIGH)),
            ("node lock stops major escalation", (rr.RepairSeat(WORKER, "node"), expert),
             True, None, "major", rr.RepairDecision("stop", "locked")),
            ("node lock stops repeated rejection", (rr.RepairSeat(WORKER, "node"), expert),
             True, None, "escalated", rr.RepairDecision("stop", "locked")),
            ("node lock ignores expert writer on minor", (rr.RepairSeat(WORKER, "node"), expert),
             True, EXPERT, "minor",
             rr.RepairDecision("dispatch", "minor_fix", rr.RepairOption(WORKER), WORKER)),
            ("node lock ignores expert writer on major", (rr.RepairSeat(WORKER, "node"), expert),
             True, EXPERT, "major", rr.RepairDecision("stop", "locked")),
            ("node lock ignores role-swapped writer on minor", (rr.RepairSeat(WORKER, "node"), expert),
             True, ROLE_SWAPPED, "minor",
             rr.RepairDecision("dispatch", "minor_fix", rr.RepairOption(WORKER), WORKER)),
            ("node lock ignores role-swapped writer on major", (rr.RepairSeat(WORKER, "node"), expert),
             True, ROLE_SWAPPED, "major", rr.RepairDecision("stop", "locked")),
            ("pinned lock stops major escalation", (rr.RepairSeat(WORKER, "pinned"), expert),
             True, None, "major", rr.RepairDecision("stop", "locked")),
            ("pinned lock ignores expert writer on minor", (rr.RepairSeat(WORKER, "pinned"), expert),
             True, EXPERT, "minor",
             rr.RepairDecision("dispatch", "minor_fix", rr.RepairOption(WORKER), WORKER)),
            ("pinned lock ignores channel-swapped writer",
             (rr.RepairSeat(WORKER, "pinned"), rr.RepairSeat(ALT_CHANNEL, "default")),
             True, ALT_CHANNEL, "minor",
             rr.RepairDecision("dispatch", "minor_fix", rr.RepairOption(WORKER), WORKER)),
            ("retry seat wins first major takeover", (rr.RepairSeat(WORKER, "retry"), expert),
             True, None, "major",
             rr.RepairDecision("dispatch", "major_rework",
                               rr.RepairOption(EXPERT, role_takeover=True, capability_upgrade=True), EXPERT)),
            ("retry seat owns repeated rejection rung", (rr.RepairSeat(WORKER, "retry"), expert),
             True, None, "escalated",
             rr.RepairDecision("dispatch", "repeated_rejection",
                               rr.RepairOption(HIGH, capability_upgrade=True), HIGH)),
            ("retry with node lock dispatches retry target on minor",
             (rr.RepairSeat(WORKER, "node"), rr.RepairSeat(BACKUP, "retry"), expert),
             True, EXPERT, "minor",
             rr.RepairDecision("dispatch", "minor_fix", rr.RepairOption(BACKUP), BACKUP)),
            ("retry with node lock stops repeated rejection",
             (rr.RepairSeat(WORKER, "node"), rr.RepairSeat(BACKUP, "retry"), expert),
             True, EXPERT, "escalated", rr.RepairDecision("stop", "locked")),
            ("retry with node lock stops major",
             (rr.RepairSeat(WORKER, "node"), rr.RepairSeat(BACKUP, "retry"), expert),
             True, EXPERT, "major", rr.RepairDecision("stop", "locked")),
            ("milestone retry is locked", (rr.RepairSeat(EXPERT, "retry"), rr.RepairSeat(WORKER, "default")),
             True, None, "milestone_major", rr.RepairDecision("stop", "locked")),
            ("task retry expert may step up", (rr.RepairSeat(EXPERT, "retry"), rr.RepairSeat(WORKER, "default")),
             True, None, "major",
             rr.RepairDecision("dispatch", "major_rework",
                               rr.RepairOption(replace(EXPERT, effort="high"), capability_upgrade=True),
                               replace(EXPERT, effort="high"))),
        )
        for label, seats, allow, writer, state_name, expected in cases:
            with self.subTest(case=label):
                live = routing(*seats, allow=allow)
                if writer is not None:
                    live = replace(live, writer=writer)
                self.assertEqual(rr.choose_repair(named_state(state_name), live), expected)

    def test_manual_writer_binding_and_retry_expiry(self):
        expert = rr.RepairSeat(EXPERT, "default", "expert")
        cases = (
            ("authorized writer selects expert seat",
             (rr.RepairSeat(WORKER, "default"), expert), True, EXPERT, "minor",
             rr.RepairDecision("dispatch", "minor_fix", rr.RepairOption(EXPERT), EXPERT)),
            ("authorized writer selects raised rung", (rr.RepairSeat(WORKER, "lineup"),),
             True, MAX, "minor",
             rr.RepairDecision("dispatch", "minor_fix", rr.RepairOption(MAX), MAX)),
            ("fixed lineup rejects writer beyond allowed rung", (rr.RepairSeat(WORKER, "lineup"),),
             False, MAX, "minor", rr.RepairDecision("stop", "unauthorized_writer")),
            ("writer outside authorized seats stops", (rr.RepairSeat(WORKER, "lineup"),),
             True, EXPERT, "escalated", rr.RepairDecision("stop", "unauthorized_writer")),
            ("writer on unauthorized provider stops", (rr.RepairSeat(WORKER, "lineup"),),
             True, ALT_CHANNEL, "minor", rr.RepairDecision("stop", "unauthorized_writer")),
        )
        for label, seats, allow, writer, state_name, expected in cases:
            with self.subTest(case=label):
                live = replace(routing(*seats, allow=allow), writer=writer)
                self.assertEqual(rr.choose_repair(named_state(state_name), live), expected)

        route = routing(rr.RepairSeat(WORKER, "retry"), expert, allow=True)
        state = reviewed(initial(), VerdictKind.MAJOR_REWORK)
        first = rr.choose_repair(state, route)
        self.assertEqual(first, rr.RepairDecision(
            "dispatch", "major_rework",
            rr.RepairOption(EXPERT, role_takeover=True, capability_upgrade=True), EXPERT))
        state = reviewed(repaired(state, first), VerdictKind.MAJOR_REWORK)
        expired = rr.choose_repair(state, replace(route, writer=EXPERT))
        self.assertEqual(expired, rr.RepairDecision(
            "dispatch", "major_rework",
            rr.RepairOption(replace(EXPERT, effort="high"), capability_upgrade=True),
            replace(EXPERT, effort="high")))

    def test_same_role_cross_model_board_and_downgrade_table(self):
        base = routing(rr.RepairSeat(WORKER, "lineup"), rr.RepairSeat(CORE_WORKER, "scene", "core"), allow=True)
        live_base = replace(base, writer=MAX, tried=(HIGH, MAX))
        state = escalated()
        target_choice = rr.RepairDecision(
            "dispatch", "repeated_rejection", rr.RepairOption(CORE_WORKER, capability_upgrade=True), CORE_WORKER)
        cases = (
            ("better rank on same board allows core upgrade", {}, target_choice),
            ("frontend board better rank allows core upgrade",
             {"domain": "frontend", "ranking": {"boards": {"Visual & Structure": {"ranks": {
                 normalize_model_name(WORKER.model): 3, normalize_model_name(CORE.model): 2}}}}},
             target_choice),
            ("empty mixed domain blocks cross-model core", {"domain": ""},
             rr.RepairDecision("stop", "no_eligible_upgrade")),
            ("unknown mixed domain blocks cross-model core", {"domain": "mixed"},
             rr.RepairDecision("stop", "no_eligible_upgrade")),
            ("missing frontend board blocks cross-model core", {"domain": "frontend"},
             rr.RepairDecision("stop", "no_eligible_upgrade")),
            ("missing ranking blocks cross-model core", {"ranking": None},
             rr.RepairDecision("stop", "no_eligible_upgrade")),
            ("empty boards mapping blocks cross-model core", {"ranking": {}},
             rr.RepairDecision("stop", "no_eligible_upgrade")),
            ("board without ranks blocks cross-model core", {"ranking": {"boards": {"Agentic Code": {}}}},
             rr.RepairDecision("stop", "no_eligible_upgrade")),
            ("missing base rank blocks cross-model core",
             {"ranking": {"boards": {"Agentic Code": {"ranks": {normalize_model_name(CORE.model): 2}}}}},
             rr.RepairDecision("stop", "no_eligible_upgrade")),
            ("missing target rank blocks cross-model core",
             {"ranking": {"boards": {"Agentic Code": {"ranks": {normalize_model_name(WORKER.model): 3}}}}},
             rr.RepairDecision("stop", "no_eligible_upgrade")),
            ("worse target rank blocks cross-model core",
             {"ranking": {"boards": {"Agentic Code": {"ranks": {
                 normalize_model_name(WORKER.model): 3, normalize_model_name(CORE.model): 4}}}}},
             rr.RepairDecision("stop", "no_eligible_upgrade")),
            ("equal target rank blocks cross-model core",
             {"ranking": {"boards": {"Agentic Code": {"ranks": {
                 normalize_model_name(WORKER.model): 3, normalize_model_name(CORE.model): 3}}}}},
             rr.RepairDecision("stop", "no_eligible_upgrade")),
            ("known cost downgrade blocks cross-model core",
             {"catalog": catalog_with(CORE_WORKER, cost_tier="eco")},
             rr.RepairDecision("stop", "no_eligible_upgrade")),
            ("flagship target with better rank still allowed",
             {"catalog": catalog_with(CORE_WORKER, cost_tier="flagship")}, target_choice),
            ("flagship tier cannot replace missing rank",
             {"catalog": catalog_with(CORE_WORKER, cost_tier="flagship"),
              "ranking": {"boards": {"Agentic Code": {"ranks": {normalize_model_name(WORKER.model): 3}}}}},
             rr.RepairDecision("stop", "no_eligible_upgrade")),
            ("a configured core model needs no provider listing",
             {"catalog": catalog_with(CORE_WORKER, provider_listed=[])}, target_choice),
            ("feed effort source blocks cross-model core",
             {"catalog": catalog_with(CORE_WORKER, effort_sources={"gemini_sub": "feed"})},
             rr.RepairDecision("stop", "no_eligible_upgrade")),
            ("missing target effort blocks cross-model core",
             {"catalog": catalog_with(CORE_WORKER, provider_efforts={"gemini_sub": ["high"]},
                                     efforts=["high"])},
             rr.RepairDecision("stop", "no_eligible_upgrade")),
            ("removed provider blocks cross-model core",
             {"catalog": catalog_with(CORE_WORKER, providers=["other"], provider_listed=["other"])},
             rr.RepairDecision("stop", "no_eligible_upgrade")),
            ("unverifiable target blocks cross-model core",
             {"unverifiable": frozenset((CORE_WORKER,))},
             rr.RepairDecision("stop", "no_eligible_upgrade")),
            ("tried cross-model target blocks repeat",
             {"tried": (HIGH, MAX, CORE_WORKER)},
             rr.RepairDecision("stop", "levels_exhausted")),
        )
        for label, changes, expected in cases:
            with self.subTest(case=label):
                self.assertEqual(rr.choose_repair(state, replace(live_base, **changes)), expected)

    def test_expert_fallback_requires_same_board_better_rank_and_no_downgrade(self):
        start = replace(WORKER, role=EXPERT.role)
        seats = (rr.RepairSeat(start, "default", "expert"),
                 rr.RepairSeat(EXPERT, "default", "expert", fallback=True))
        base = replace(routing(*seats, allow=True), writer=start,
                       tried=(replace(start, effort="high"), replace(start, effort="max")))
        state = reviewed(initial(), VerdictKind.MAJOR_REWORK)
        upgrade = rr.RepairDecision("dispatch", "major_rework",
                                    rr.RepairOption(EXPERT, capability_upgrade=True), EXPERT)
        stopped = rr.RepairDecision("stop", "levels_exhausted")
        cases = (
            ("expert fallback better rank is allowed", {}, upgrade),
            ("empty mixed domain blocks expert fallback", {"domain": ""}, stopped),
            ("unknown mixed domain blocks expert fallback", {"domain": "mixed"}, stopped),
            ("missing ranking blocks expert fallback", {"ranking": None}, stopped),
            ("missing board blocks expert fallback", {"domain": "frontend"}, stopped),
            ("cost downgrade blocks expert fallback",
             {"catalog": catalog_with(EXPERT, cost_tier="eco")}, stopped),
            ("higher cost tier with better rank is allowed",
             {"catalog": catalog_with(EXPERT, cost_tier="flagship")}, upgrade),
            ("a configured expert fallback needs no provider listing",
             {"catalog": catalog_with(EXPERT, provider_listed=[])}, upgrade),
            ("removed provider blocks expert fallback",
             {"catalog": catalog_with(EXPERT, providers=["other"], provider_listed=["other"])}, stopped),
            ("unverifiable expert fallback is blocked",
             {"unverifiable": frozenset((EXPERT,))}, stopped),
            ("fixed expert seat cannot cross model",
             {"authorization": replace(base.authorization, seats=(
                 rr.RepairSeat(start, "lineup", "expert"), base.authorization.seats[1]))}, stopped),
            ("expert fallback requires the same role",
             {"authorization": replace(base.authorization, seats=(
                 base.authorization.seats[0],
                 replace(base.authorization.seats[1], target=replace(EXPERT, role=WORKER.role))))}, stopped),
            ("unlisted expert target is not a fallback",
             {"availability": {k: v for k, v in base.availability.items() if k.model != EXPERT.model}}, stopped),
        )
        for label, changes, expected in cases:
            with self.subTest(case=label):
                self.assertEqual(rr.choose_repair(state, replace(base, **changes)), expected)

    def test_role_takeover_counts_separately_from_capability_upgrade(self):
        state = reviewed(initial(), VerdictKind.MAJOR_REWORK)
        reversed_ranking = {"boards": {"Agentic Code": {"ranks": {
            normalize_model_name(WORKER.model): 1, normalize_model_name(EXPERT.model): 2}}}}
        cases = (
            ("better board rank sets takeover and capability flags", EXPERT, "backend", BASE_CATALOG, None, None,
             rr.RepairDecision("dispatch", "major_rework",
                               rr.RepairOption(EXPERT, role_takeover=True, capability_upgrade=True), EXPERT)),
            ("missing board allows role-only takeover", EXPERT, "", BASE_CATALOG, None, None,
             rr.RepairDecision("dispatch", "major_rework",
                               rr.RepairOption(EXPERT, role_takeover=True, capability_upgrade=False), EXPERT)),
            ("same model role swap is takeover only", ROLE_SWAPPED, "backend", BASE_CATALOG, None, None,
             rr.RepairDecision("dispatch", "major_rework",
                               rr.RepairOption(ROLE_SWAPPED, role_takeover=True,
                                               capability_upgrade=False), ROLE_SWAPPED)),
            ("cross-channel role swap is takeover only", ALT_ROLE_SWAPPED, "backend", CHANNEL_CATALOG, None,
             None, rr.RepairDecision("dispatch", "major_rework",
                                     rr.RepairOption(ALT_ROLE_SWAPPED, role_takeover=True,
                                                     capability_upgrade=False), ALT_ROLE_SWAPPED)),
            ("tried start level still permits role takeover", ROLE_SWAPPED, "backend", BASE_CATALOG, None,
             (WORKER,), rr.RepairDecision("dispatch", "major_rework",
                                          rr.RepairOption(ROLE_SWAPPED, role_takeover=True,
                                                          capability_upgrade=False), ROLE_SWAPPED)),
            ("worse board rank blocks takeover", EXPERT, "backend", BASE_CATALOG,
             reversed_ranking, None,
             rr.RepairDecision("stop", "no_eligible_upgrade")),
            ("non-expert role is not a takeover", BACKUP, "backend", BASE_CATALOG, None, None,
             rr.RepairDecision("stop", "no_eligible_upgrade")),
        )
        for label, target, domain, catalog, ranking, tried, expected in cases:
            with self.subTest(case=label):
                seats = (rr.RepairSeat(WORKER, "default"), rr.RepairSeat(target, "lineup", "expert"))
                live = routing(*seats, allow=True, domain=domain, catalog=catalog,
                               ranking=RANKING if ranking is None else ranking)
                if tried is not None:
                    live = replace(live, tried=tried)
                self.assertEqual(rr.choose_repair(state, live), expected)

    def test_canonical_aliases_speed_and_cross_channel_inputs(self):
        aliases = {"opus": "claude-opus-5-5", "sonnet": "claude-sonnet-5-5",
                   "haiku": "claude-haiku-5-5", "fable": "claude-fable-5-2"}
        for alias, model in aliases.items():
            with self.subTest(alias=alias):
                target = rr.RepairTarget.from_spec("bulk_worker", "claude_sub", f"{alias}@high+fast")
                self.assertEqual((target.model, target.effort, target.speed, target.spec),
                                 (model, "high", "fast", f"{model}@high+fast"))
        self.assertEqual(OPUS, OPUS_CANONICAL)
        self.assertEqual(OPUS_CANONICAL.spec, "claude-opus-5-5@medium+fast")
        self.assertEqual(rr.RepairTarget.from_spec("bulk_worker", "codex_sub", "opus@medium").model, "opus")
        with self.assertRaises(SchemaValidationError):
            rr.RepairTarget("bulk_worker", "codex_sub", "gpt-6-luna", "", "fast")

        alias_route = routing(rr.RepairSeat(OPUS, "lineup"), rr.RepairSeat(OPUS_CANONICAL, "default"),
                              allow=True, catalog=ALIAS_CATALOG)
        opus_high = replace(OPUS_CANONICAL, effort="high")
        opus_max = replace(OPUS_CANONICAL, effort="max")
        snap = rr.preview_repair(alias_route)
        self.assertEqual([s.start for s in snap.slots], [OPUS_CANONICAL, opus_high, opus_max])
        self.assertEqual(len({s.start for s in snap.slots}), len(snap.slots))
        self.assertEqual(snap.slots[0].upgrades,
                         (rr.RepairOption(opus_high, capability_upgrade=True),
                          rr.RepairOption(opus_max, capability_upgrade=True)))
        alias_cases = (
            ("alias route picks first rung", (),
             rr.RepairDecision("dispatch", "repeated_rejection",
                               rr.RepairOption(opus_high, capability_upgrade=True), opus_high)),
            ("tried raw alias blocks canonical rung",
             (rr.RepairTarget.from_spec("bulk_worker", "claude_sub", "opus@high+fast"),),
             rr.RepairDecision("dispatch", "repeated_rejection",
                               rr.RepairOption(opus_max, capability_upgrade=True), opus_max)),
            ("tried both canonical rungs is exhausted",
             (rr.RepairTarget.from_spec("bulk_worker", "claude_sub", "opus@high+fast"),
              rr.RepairTarget.from_spec("bulk_worker", "claude_sub", "opus@max+fast")),
             rr.RepairDecision("stop", "levels_exhausted")),
        )
        for label, tried, expected in alias_cases:
            with self.subTest(case=label):
                live = replace(alias_route, tried=tried)
                self.assertEqual(rr.choose_repair(escalated(), live), expected)

        fallback = routing(rr.RepairSeat(WORKER, "scene"), rr.RepairSeat(ALT_CHANNEL, "lineup"),
                           allow=False, catalog=CHANNEL_CATALOG)
        slot = rr.preview_repair(fallback).slots[0]
        self.assertEqual((slot.start, slot.restriction, slot.upgrades, slot.fallbacks),
                         (WORKER, "fixed_effort", (), (ALT_CHANNEL,)))
        fallback_choice = rr.RepairDecision("dispatch", "minor_fix",
                                            rr.RepairOption(ALT_CHANNEL, availability_fallback=True), WORKER)
        self.assertEqual(rr.choose_repair(reviewed(initial()), replace(fallback, availability={
            WORKER: "unavailable", ALT_CHANNEL: "ready"})), fallback_choice)

        channel_fallback = routing(rr.RepairSeat(WORKER, "default"),
                                   rr.RepairSeat(ALT_CHANNEL, "default", fallback=True),
                                   allow=True, catalog=CHANNEL_CATALOG)
        slot = next(s for s in rr.preview_repair(channel_fallback).slots if s.start == WORKER)
        self.assertEqual(slot.fallbacks, (ALT_CHANNEL,))
        self.assertEqual(slot.upgrades, (rr.RepairOption(HIGH, capability_upgrade=True),
                                         rr.RepairOption(MAX, capability_upgrade=True)))
        self.assertEqual(slot.takeovers, ())
        self.assertEqual(rr.choose_repair(reviewed(initial()), replace(channel_fallback, availability={
            WORKER: "unavailable", ALT_CHANNEL: "ready"})), fallback_choice)
        channel_escalation = rr.choose_repair(escalated(), channel_fallback)
        self.assertEqual(channel_escalation.option, rr.RepairOption(HIGH, capability_upgrade=True))
        self.assertEqual(channel_escalation.option.target.provider, WORKER.provider)

        channel_ladder = routing(rr.RepairSeat(WORKER, "lineup"),
                                 rr.RepairSeat(replace(ALT_CHANNEL, effort="high"), "scene", "core"),
                                 allow=True, catalog=CHANNEL_CATALOG)
        slot = next(s for s in rr.preview_repair(channel_ladder).slots if s.start == WORKER)
        self.assertEqual(slot.upgrades, (rr.RepairOption(HIGH, capability_upgrade=True),
                                         rr.RepairOption(MAX, capability_upgrade=True)))
        self.assertTrue(all(o.target.provider == WORKER.provider for o in slot.upgrades))

        seat_change = routing(rr.RepairSeat(WORKER, "default"),
                              rr.RepairSeat(WORKER, "lineup", fallback=True), allow=True)
        slot = rr.preview_repair(seat_change).slots[0]
        self.assertEqual(slot.start, WORKER)
        self.assertEqual(slot.upgrades, (rr.RepairOption(HIGH, capability_upgrade=True),
                                         rr.RepairOption(MAX, capability_upgrade=True)))
        self.assertEqual((slot.takeovers, slot.fallbacks), ((), ()))
        self.assertEqual(rr.choose_repair(escalated(), seat_change).option,
                         rr.RepairOption(HIGH, capability_upgrade=True))

    def test_repair_snapshot_drift_matrix(self):
        route = routing(rr.RepairSeat(WORKER, "lineup"), rr.RepairSeat(EXPERT, "default", "expert"), allow=True)
        snap = rr.preview_repair(route)
        unchecked = replace(route, authorization=replace(route.authorization, allow_repair_effort_step_up=False))
        busy = replace(route, availability={**route.availability, HIGH: "busy"})
        removed_max = replace(route, availability={
            k: v for k, v in route.availability.items() if k != MAX})
        capped = replace(route, catalog=catalog_with(
            WORKER, provider_efforts={"codex_sub": ["medium", "high"]}, efforts=["medium", "high"]))
        expanded = replace(route, catalog=catalog_with(
            WORKER, provider_efforts={"codex_sub": ["medium", "high", "xhigh", "max"]},
            efforts=["medium", "high", "xhigh", "max"]),
            availability={**route.availability, XHIGH: "ready"})
        route2 = routing(rr.RepairSeat(WORKER, "lineup"), rr.RepairSeat(CORE_WORKER, "lineup", "core"),
                         allow=True)
        snap2 = rr.preview_repair(route2)
        route2_swapped = replace(route2, authorization=replace(
            route2.authorization, seats=tuple(reversed(route2.authorization.seats))))
        swapped = replace(route, authorization=replace(
            route.authorization, seats=tuple(reversed(route.authorization.seats))))
        workspace = replace(route, authorization=replace(route.authorization, workspace="other"))
        escalate_role = replace(route, authorization=replace(route.authorization, escalate_role="other"))
        digest = replace(route, authorization=replace(route.authorization, lineup_digest="digest"))
        start_effort = replace(route, authorization=replace(route.authorization, seats=(
            replace(route.authorization.seats[0], target=HIGH), route.authorization.seats[1])))
        model = replace(route, authorization=replace(route.authorization, seats=(
            replace(route.authorization.seats[0], target=replace(WORKER, model="gpt-6.2-sol")),
            route.authorization.seats[1])))
        channel = replace(route, authorization=replace(route.authorization, seats=(
            replace(route.authorization.seats[0], target=ALT_CHANNEL), route.authorization.seats[1])))
        source = replace(route, authorization=replace(route.authorization, seats=(
            rr.RepairSeat(WORKER, "default"), route.authorization.seats[1])))
        cases = (
            ("identical rebuild is unchanged", snap, rr.preview_repair(route), False),
            ("timestamp only is ignored", snap, replace(snap, generated_at="2026-12-17T00:00:00Z"), False),
            ("catalog entry order is ignored", snap,
             rr.preview_repair(replace(route, catalog=tuple(reversed(route.catalog)))), False),
            ("transient availability status is ignored", snap, rr.preview_repair(busy), False),
            ("mixed source seat order is detected", snap, rr.preview_repair(swapped), True),
            ("same source seat order is detected", snap2, rr.preview_repair(route2_swapped), True),
            ("workspace change is detected", snap, rr.preview_repair(workspace), True),
            ("checkbox change is detected", snap, rr.preview_repair(unchecked), True),
            ("escalate role change is detected", snap, rr.preview_repair(escalate_role), True),
            ("authorization digest change is detected", snap, rr.preview_repair(digest), True),
            ("snapshot version change is detected", snap, replace(snap, version=2), True),
            ("start effort change is detected", snap, rr.preview_repair(start_effort), True),
            ("model change is detected", snap, rr.preview_repair(model), True),
            ("channel change is detected", snap, rr.preview_repair(channel), True),
            ("seat source change is detected", snap, rr.preview_repair(source), True),
            ("lower effort cap is detected", snap, rr.preview_repair(capped), True),
            ("new xhigh rung is detected", snap, rr.preview_repair(expanded), True),
            ("removed max availability is detected", snap, rr.preview_repair(removed_max), True),
        )
        for label, before, after, expected in cases:
            with self.subTest(case=label):
                self.assertEqual(rr.repair_snapshot_changed(before, after), expected)
                self.assertEqual(rr.repair_snapshot_changed(after, before), expected)
        self.assertEqual(snap, replace(snap, generated_at="later"))
        base_slot = next(s for s in snap.slots if s.start == WORKER)
        self.assertEqual(base_slot.highest_effort, "max")
        capped_slot = next(s for s in rr.preview_repair(capped).slots if s.start == WORKER)
        self.assertEqual(capped_slot.highest_effort, "high")
        expanded_slot = next(s for s in rr.preview_repair(expanded).slots if s.start == WORKER)
        self.assertIn(XHIGH, [o.target for o in expanded_slot.upgrades])
        self.assertEqual(rr.preview_repair(route), rr.preview_repair(route))
        state = escalated()
        self.assertEqual(rr.choose_repair(state, route), rr.choose_repair(state, route))

    def test_confirmed_snapshot_binds_dispatch_and_limits(self):
        route = routing(rr.RepairSeat(WORKER, "lineup"), allow=True)
        snap = rr.preview_repair(route)
        unchecked = replace(route, authorization=replace(route.authorization, allow_repair_effort_step_up=False))
        state = escalated()
        first = rr.RepairDecision("dispatch", "repeated_rejection",
                                  rr.RepairOption(HIGH, capability_upgrade=True), HIGH)
        cases = (
            ("matching snapshot dispatches first checked rung", replace(route, confirmed=snap), first),
            ("workspace drift stops", replace(route, authorization=replace(
                route.authorization, workspace="other"), confirmed=snap),
             rr.RepairDecision("stop", "authorization_changed")),
            ("snapshot version drift stops", replace(route, confirmed=replace(snap, version=2)),
             rr.RepairDecision("stop", "authorization_changed")),
            ("confirmed checked but live unchecked stops", replace(unchecked, confirmed=snap),
             rr.RepairDecision("stop", "fixed_effort")),
            ("confirmed unchecked but live checked stops",
             replace(route, confirmed=rr.preview_repair(unchecked)),
             rr.RepairDecision("stop", "fixed_effort")),
        )
        for label, live, expected in cases:
            with self.subTest(case=label):
                self.assertEqual(rr.choose_repair(state, live), expected)

        capped = replace(route, catalog=catalog_with(
            WORKER, provider_efforts={"codex_sub": ["medium", "high"]}, efforts=["medium", "high"]))
        capped_snap = rr.preview_repair(capped)
        self.assertNotEqual(capped_snap, snap)
        expanded_confirmed = replace(route, confirmed=capped_snap)
        self.assertEqual(rr.choose_repair(state, replace(expanded_confirmed, availability={
            **route.availability, HIGH: "busy"})), rr.RepairDecision("wait", "busy", planned=HIGH))
        self.assertEqual(rr.choose_repair(state, replace(expanded_confirmed, availability={
            **route.availability, HIGH: "unavailable"})),
            rr.RepairDecision("stop", "unavailable", planned=HIGH))
        self.assertEqual(rr.choose_repair(state, replace(expanded_confirmed, availability={
            k: v for k, v in route.availability.items() if k != HIGH})),
            rr.RepairDecision("stop", "levels_exhausted"))

        tie = {"boards": {"Agentic Code": {"ranks": {
            normalize_model_name(WORKER.model): 3,
            normalize_model_name(CORE.model): 2,
            normalize_model_name(BACKUP.model): 2,
        }}}}
        order1 = routing(rr.RepairSeat(WORKER, "lineup"), rr.RepairSeat(CORE_WORKER, "scene", "core"),
                         rr.RepairSeat(BACKUP, "scene", "core"), allow=True, ranking=tie)
        order2 = replace(order1, authorization=replace(order1.authorization, seats=(
            order1.authorization.seats[0], order1.authorization.seats[2], order1.authorization.seats[1])))
        snap1 = rr.preview_repair(order1)
        self.assertTrue(rr.repair_snapshot_changed(snap1, rr.preview_repair(order2)))
        live1 = replace(order1, writer=MAX, tried=(HIGH, MAX))
        live2 = replace(order2, writer=MAX, tried=(HIGH, MAX))
        first_choice = rr.RepairDecision("dispatch", "repeated_rejection",
                                         rr.RepairOption(CORE_WORKER, capability_upgrade=True), CORE_WORKER)
        second_choice = rr.RepairDecision("dispatch", "repeated_rejection",
                                          rr.RepairOption(BACKUP, capability_upgrade=True), BACKUP)
        self.assertEqual(rr.choose_repair(state, live1), first_choice)
        self.assertEqual(rr.choose_repair(state, live2), second_choice)
        self.assertEqual(rr.choose_repair(state, replace(live2, confirmed=snap1)), first_choice)
        without_core = replace(live1, confirmed=snap1, availability={
            k: v for k, v in live1.availability.items() if k.model != CORE.model})
        self.assertEqual(rr.choose_repair(state, without_core), second_choice)
        without_targets = replace(live1, confirmed=snap1, availability={
            k: v for k, v in live1.availability.items()
            if k.model not in (CORE.model, BACKUP.model)})
        self.assertEqual(rr.choose_repair(state, without_targets),
                         rr.RepairDecision("stop", "levels_exhausted"))

    def test_budget_limit_and_control_priority_table(self):
        route = routing(rr.RepairSeat(WORKER, "lineup"), allow=True)
        cases = (
            (0, (("stop", "budget_exhausted", None),)),
            (1, (("dispatch", "minor_fix", WORKER), ("stop", "budget_exhausted", None))),
            (2, (("dispatch", "minor_fix", WORKER), ("dispatch", "repeated_rejection", HIGH),
                 ("stop", "budget_exhausted", None))),
            (3, (("dispatch", "minor_fix", WORKER), ("dispatch", "repeated_rejection", HIGH),
                 ("dispatch", "repeated_rejection", MAX), ("stop", "budget_exhausted", None))),
        )
        for limit, expected in cases:
            with self.subTest(limit=limit):
                state = reviewed(initial(limit=limit), persistent=True)
                live = route
                observed = []
                for _ in expected:
                    decision = rr.choose_repair(state, live)
                    observed.append((decision.action, decision.reason,
                                     None if decision.option is None else decision.option.target))
                    if decision.action == "dispatch":
                        state = reviewed(repaired(state, decision), persistent=True)
                        actual = decision.option.target
                        live = replace(live, writer=actual, tried=(*live.tried, actual))
                self.assertEqual(observed, list(expected))
        zero = reviewed(initial(limit=0))
        for control in ("stop", "pause", "permission", "limit", "unknown_write"):
            with self.subTest(control=control):
                self.assertEqual(rr.choose_repair(zero, replace(route, control=control)),
                                 rr.RepairDecision("stop", control))
        self.assertEqual(rr.choose_repair(zero, route), rr.RepairDecision("stop", "budget_exhausted"))
