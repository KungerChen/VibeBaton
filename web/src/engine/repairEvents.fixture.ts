/**
 * Golden repair event samples (Phase 32, AC36/AC37) and the call classification the Studio must derive from them.
 *
 * Frozen contract for the canvas, timeline, handoff summary and statistics. Each sample has the shape of a row
 * from `/api/runs/:id` (`payload_json` is the stored JSON text). Downstream readers must reproduce
 * `EXPECTED_CALLS` exactly. Do not edit samples to fit an implementation. Change them only when the server
 * contract changes.
 *
 * - V1 run `repair-v1`: a delegated review (`milestone_reviewer` reviews task T1), executor and reviewer on the
 *   same base model as two independent calls, a review correction that uses no repair round, a fallback repair
 *   call after the planned target became unavailable, an effort step-up, and a stop with an unresolved issue.
 * - Legacy run `legacy`: the same story told by pre-contract events without `purpose`. Classification falls
 *   back to the role, exactly as before Phase 32.
 */
import type { RepairNodePhase, RoleCallPurpose } from '../api/client';

export interface RepairFixtureEvent {
  id: number;
  run_id: string;
  task_id: string | null;
  milestone_id: string | null;
  kind: string;
  actor: string;
  message: string;
  payload_json: string;
  created_at: number;
}

/** Where one model call belongs on the canvas and in statistics. */
export interface ExpectedCallClassification {
  /** The `role_invoked` event; its `role_completed` shares `callId` (or, for legacy rows, the next completion). */
  invokedId: number;
  completedId: number;
  /** Null on legacy rows, which have no call ID. */
  callId: string | null;
  /** Null on legacy rows: the seat then follows the role, as it did before Phase 32. */
  purpose: RoleCallPurpose | null;
  node: { kind: 'task' | 'milestone'; id: string };
  seat: 'executor' | 'reviewer';
  /** The model that actually ran. It is shown on the seat and never replaces the task's executor. */
  actual: { role: string; provider: string; model: string };
  /** 1-based independent attempt for one review or repair round (a correction or fallback adds one); null on legacy rows. */
  attempt: number | null;
}

const RUN = 'repair-v1';
const LEGACY = 'legacy';
const T0 = 1_766_000_000;

function event(
  run_id: string, id: number, kind: string, node: { task?: string; milestone: string },
  actor: string, message: string, payload: Record<string, unknown> = {},
): RepairFixtureEvent {
  return {
    id, run_id, task_id: node.task ?? null, milestone_id: node.milestone, kind, actor, message,
    payload_json: JSON.stringify(payload), created_at: T0 + id,
  };
}

const T1 = { task: 'T1', milestone: 'M1' };
const T2 = { task: 'T2', milestone: 'M1' };
const M1 = { milestone: 'M1' };
const SOL = { provider: 'codex_sub', model: 'gpt-6.2-sol@medium' };
const SOL_HIGH = { provider: 'codex_sub', model: 'gpt-6.2-sol@high' };
const SOL_HTTP = { provider: 'openai_http', model: 'gpt-6.2-sol@high' };
const ASTRA = { provider: 'codex_sub', model: 'gpt-6.2-astra@xhigh' };

function call(
  id: number, node: { task?: string; milestone: string }, role: string, target: { provider: string; model: string },
  meta: Record<string, unknown>, status = 'ok',
): RepairFixtureEvent[] {
  const label = `${role} (${target.provider}/${target.model})`;
  return [
    event(RUN, id, 'role_invoked', node, `${role}:${target.model}`, `Invoking ${label}`,
      { ...meta, role, ...target }),
    event(RUN, id + 1, 'role_completed', node, `${role}:${target.model}`, `Completed ${label} in 30.0s (${status})`,
      { ...meta, role, ...target, duration_sec: 30, status, exit_code: status === 'ok' ? 0 : 1 }),
  ];
}

/** New-contract run. IDs are sparse so samples can be inserted without renumbering. */
export const V1_REPAIR_EVENTS: readonly RepairFixtureEvent[] = [
  event(RUN, 1, 'run_created', M1, 'engine', 'Run created', { repair_contract: 1 }),
  // T1: executor and reviewer share the base model gpt-6.2-sol. They are two calls with distinct purposes.
  ...call(10, T1, 'bulk_worker', SOL, {
    call_id: 'c-t1-exec', purpose: 'task_execute', artifact_key: 'T1_exec_1', node_kind: 'task', target_id: 'T1',
    cycle: 0, selection_source: 'lineup',
  }),
  ...call(20, T1, 'micro_orchestrator', SOL_HIGH, {
    call_id: 'c-t1-rev1', purpose: 'task_review', artifact_key: 'T1_review_c0_r1', review_id: 'rv-t1-1',
    review_kind: 'initial', correction: 0, cycle: 0, template_version: 1, template: 'repair_v1_task_review.md',
  }),
  event(RUN, 22, 'review_issues_updated', T1, 'engine', 'Review rv-t1-1: 1 new blocking issue', {
    review_id: 'rv-t1-1', candidate_id: 'cand-t1-0', cycle: 0, artifact_key: 'T1_review_c0_r1', verdict: 'reject',
    new_finding: ['B001'], persistent: [], regression: [], resolved: [],
  }),
  event(RUN, 23, 'task_review_rejected', T1, 'engine', 'Task T1 rejected by review (1/2)', { review_id: 'rv-t1-1' }),
  // Repair round 1 is planned on the same seat but the provider is gone, so a fallback channel writes the fix.
  event(RUN, 30, 'repair_routing', T1, 'engine', 'Repair round 1 planned', {
    routing_id: 'rt-t1-1', node_kind: 'task', target_id: 'T1', candidate_id: 'cand-t1-0', cycle: 0, round: 1,
    valid_rejects: 1, repairs_used: 0, repair_limit: 2, reason: 'first_reject', phase: 'plan', status: 'dispatch',
    original_target: { role: 'bulk_worker', provider: 'codex_sub', model: 'gpt-6.2-sol', effort: 'medium', speed: '' },
    planned_target: { role: 'bulk_worker', provider: 'codex_sub', model: 'gpt-6.2-sol', effort: 'medium', speed: '' },
    candidate_target: { role: 'bulk_worker', provider: 'codex_sub', model: 'gpt-6.2-sol', effort: 'medium', speed: '' },
    attempt: 1,
  }),
  ...call(31, T1, 'bulk_worker', SOL, {
    call_id: 'c-t1-fix1a', purpose: 'task_repair', artifact_key: 'T1_repair_c0_r1', node_kind: 'task',
    target_id: 'T1', cycle: 0, round: 1, attempt: 1,
  }, 'error'),
  ...call(33, T1, 'bulk_worker', SOL_HTTP, {
    call_id: 'c-t1-fix1b', purpose: 'task_repair', artifact_key: 'T1_repair_c0_r1_call_2', node_kind: 'task',
    target_id: 'T1', cycle: 0, round: 1, attempt: 2,
  }),
  event(RUN, 35, 'repair_routing', T1, 'engine', 'Repair round 1 used a fallback channel', {
    routing_id: 'rt-t1-1', node_kind: 'task', target_id: 'T1', cycle: 0, round: 1, phase: 'result',
    status: 'dispatched', reason: 'first_reject', availability_fallback: true, capability_upgrade: false,
    actual_target: { role: 'bulk_worker', provider: 'openai_http', model: 'gpt-6.2-sol', effort: 'high', speed: '' },
  }),
  // The re-review omits B001's conclusion: a correction is requested, no repair round is used.
  ...call(40, T1, 'micro_orchestrator', SOL_HIGH, {
    call_id: 'c-t1-rev2', purpose: 'task_review', artifact_key: 'T1_review_c0_r2', review_id: 'rv-t1-2',
    review_kind: 'rereview', correction: 0, cycle: 0, template_version: 1, template: 'repair_v1_task_review.md',
  }),
  event(RUN, 42, 'review_invalid', T1, 'engine', 'Review rv-t1-2 is missing the conclusion for B001', {
    review_id: 'rv-t1-2', candidate_id: 'cand-t1-1', cycle: 0, error: 'missing_issue_check', action: 'correct',
  }),
  // The delegated correction runs on milestone_reviewer but stays on T1's review seat.
  ...call(43, T1, 'milestone_reviewer', ASTRA, {
    call_id: 'c-t1-rev2c', purpose: 'task_review', artifact_key: 'T1_review_c0_r2_fix_1', review_id: 'rv-t1-2',
    review_kind: 'rereview', correction: 1, cycle: 0, template_version: 1, template: 'repair_v1_task_review.md',
  }),
  event(RUN, 45, 'review_issues_updated', T1, 'engine', 'Review rv-t1-2: B001 resolved', {
    review_id: 'rv-t1-2', candidate_id: 'cand-t1-1', cycle: 0, artifact_key: 'T1_review_c0_r2_fix_1',
    verdict: 'pass', new_finding: [], persistent: [], regression: [], resolved: ['B001'],
  }),
  event(RUN, 46, 'task_passed', T1, 'engine', 'Task T1 passed', {}),
  // T2: second effective reject steps the same model up from Medium to High. Still unresolved, the budget ends.
  ...call(50, T2, 'bulk_worker', SOL, {
    call_id: 'c-t2-exec', purpose: 'task_execute', artifact_key: 'T2_exec_1', node_kind: 'task', target_id: 'T2',
    cycle: 0, selection_source: 'lineup',
  }),
  ...call(52, T2, 'micro_orchestrator', SOL_HIGH, {
    call_id: 'c-t2-rev1', purpose: 'task_review', artifact_key: 'T2_review_c0_r1', review_id: 'rv-t2-1',
    review_kind: 'initial', correction: 0, cycle: 0, template_version: 1, template: 'repair_v1_task_review.md',
  }),
  event(RUN, 54, 'review_issues_updated', T2, 'engine', 'Review rv-t2-1: 1 new blocking issue', {
    review_id: 'rv-t2-1', candidate_id: 'cand-t2-0', cycle: 0, artifact_key: 'T2_review_c0_r1', verdict: 'reject',
    new_finding: ['B001'], persistent: [], regression: [], resolved: [],
  }),
  ...call(55, T2, 'bulk_worker', SOL, {
    call_id: 'c-t2-fix1', purpose: 'task_repair', artifact_key: 'T2_repair_c0_r1', node_kind: 'task',
    target_id: 'T2', cycle: 0, round: 1, attempt: 1,
  }),
  ...call(57, T2, 'micro_orchestrator', SOL_HIGH, {
    call_id: 'c-t2-rev2', purpose: 'task_review', artifact_key: 'T2_review_c0_r2', review_id: 'rv-t2-2',
    review_kind: 'rereview', correction: 0, cycle: 0, template_version: 1, template: 'repair_v1_task_review.md',
  }),
  event(RUN, 59, 'review_issues_updated', T2, 'engine', 'Review rv-t2-2: B001 still open', {
    review_id: 'rv-t2-2', candidate_id: 'cand-t2-1', cycle: 0, artifact_key: 'T2_review_c0_r2', verdict: 'reject',
    new_finding: [], persistent: ['B001'], regression: [], resolved: [],
  }),
  event(RUN, 60, 'repair_routing', T2, 'engine', 'Repair round 2 steps up to High', {
    routing_id: 'rt-t2-2', node_kind: 'task', target_id: 'T2', candidate_id: 'cand-t2-1', cycle: 0, round: 2,
    valid_rejects: 2, repairs_used: 1, repair_limit: 2, reason: 'second_reject', phase: 'plan', status: 'dispatch',
    original_target: { role: 'bulk_worker', provider: 'codex_sub', model: 'gpt-6.2-sol', effort: 'medium', speed: '' },
    planned_target: { role: 'bulk_worker', provider: 'codex_sub', model: 'gpt-6.2-sol', effort: 'high', speed: '' },
    candidate_target: { role: 'bulk_worker', provider: 'codex_sub', model: 'gpt-6.2-sol', effort: 'high', speed: '' },
    attempt: 1,
  }),
  ...call(61, T2, 'bulk_worker', SOL_HIGH, {
    call_id: 'c-t2-fix2', purpose: 'task_repair', artifact_key: 'T2_repair_c0_r2', node_kind: 'task',
    target_id: 'T2', cycle: 0, round: 2, attempt: 1,
  }),
  event(RUN, 63, 'repair_routing', T2, 'engine', 'Repair round 2 ran on High', {
    routing_id: 'rt-t2-2', node_kind: 'task', target_id: 'T2', cycle: 0, round: 2, phase: 'result',
    status: 'dispatched', reason: 'second_reject', availability_fallback: false, capability_upgrade: true,
    actual_target: { role: 'bulk_worker', provider: 'codex_sub', model: 'gpt-6.2-sol', effort: 'high', speed: '' },
  }),
  ...call(64, T2, 'micro_orchestrator', SOL_HIGH, {
    call_id: 'c-t2-rev3', purpose: 'task_review', artifact_key: 'T2_review_c0_r3', review_id: 'rv-t2-3',
    review_kind: 'rereview', correction: 0, cycle: 0, template_version: 1, template: 'repair_v1_task_review.md',
  }),
  event(RUN, 66, 'review_issues_updated', T2, 'engine', 'Review rv-t2-3: B001 still open', {
    review_id: 'rv-t2-3', candidate_id: 'cand-t2-2', cycle: 0, artifact_key: 'T2_review_c0_r3', verdict: 'reject',
    new_finding: [], persistent: ['B001'], regression: [], resolved: [],
  }),
  event(RUN, 67, 'repair_stopped', T2, 'engine', 'Repair stopped: budget exhausted', {
    reason: 'budget_exhausted', cycle: 0, target_id: 'T2', node_kind: 'task', repairs_used: 2, repair_limit: 2,
    valid_rejects: 3, unresolved: ['B001'],
  }),
  event(RUN, 68, 'task_failed', T2, 'engine', 'Task T2 failed', {}),
  // Milestone repair and review have their own purposes on the milestone node.
  ...call(70, M1, 'critical_executor', SOL_HIGH, {
    call_id: 'c-m1-fix1', purpose: 'milestone_repair', artifact_key: 'milestone_M1_fix_c0_r1', node_kind: 'milestone',
    target_id: 'M1', cycle: 0, round: 1, attempt: 1,
  }),
  ...call(72, M1, 'milestone_reviewer', ASTRA, {
    call_id: 'c-m1-rev1', purpose: 'milestone_review', artifact_key: 'milestone_M1_review_c0_r1',
    review_id: 'rv-m1-1', review_kind: 'milestone', correction: 0, cycle: 0, template_version: 1,
    template: 'repair_v1_milestone_review.md',
  }),
];

const v1 = (invokedId: number, callId: string, purpose: RoleCallPurpose, node: ExpectedCallClassification['node'],
  seat: ExpectedCallClassification['seat'], actual: ExpectedCallClassification['actual'], attempt = 1,
): ExpectedCallClassification => ({ invokedId, completedId: invokedId + 1, callId, purpose, node, seat, actual, attempt });

const task = (id: string) => ({ kind: 'task' as const, id });
const milestone = (id: string) => ({ kind: 'milestone' as const, id });
const ran = (role: string, target: { provider: string; model: string }) => ({ role, ...target });

export const EXPECTED_V1_CALLS: readonly ExpectedCallClassification[] = [
  v1(10, 'c-t1-exec', 'task_execute', task('T1'), 'executor', ran('bulk_worker', SOL)),
  v1(20, 'c-t1-rev1', 'task_review', task('T1'), 'reviewer', ran('micro_orchestrator', SOL_HIGH)),
  v1(31, 'c-t1-fix1a', 'task_repair', task('T1'), 'executor', ran('bulk_worker', SOL)),
  v1(33, 'c-t1-fix1b', 'task_repair', task('T1'), 'executor', ran('bulk_worker', SOL_HTTP), 2),
  v1(40, 'c-t1-rev2', 'task_review', task('T1'), 'reviewer', ran('micro_orchestrator', SOL_HIGH)),
  v1(43, 'c-t1-rev2c', 'task_review', task('T1'), 'reviewer', ran('milestone_reviewer', ASTRA), 2),
  v1(50, 'c-t2-exec', 'task_execute', task('T2'), 'executor', ran('bulk_worker', SOL)),
  v1(52, 'c-t2-rev1', 'task_review', task('T2'), 'reviewer', ran('micro_orchestrator', SOL_HIGH)),
  v1(55, 'c-t2-fix1', 'task_repair', task('T2'), 'executor', ran('bulk_worker', SOL)),
  v1(57, 'c-t2-rev2', 'task_review', task('T2'), 'reviewer', ran('micro_orchestrator', SOL_HIGH)),
  v1(61, 'c-t2-fix2', 'task_repair', task('T2'), 'executor', ran('bulk_worker', SOL_HIGH)),
  v1(64, 'c-t2-rev3', 'task_review', task('T2'), 'reviewer', ran('micro_orchestrator', SOL_HIGH)),
  v1(70, 'c-m1-fix1', 'milestone_repair', milestone('M1'), 'executor', ran('critical_executor', SOL_HIGH)),
  v1(72, 'c-m1-rev1', 'milestone_review', milestone('M1'), 'reviewer', ran('milestone_reviewer', ASTRA)),
];

/** The task's executor seat after the whole run: the delegated reviewer never replaces it. */
export const EXPECTED_V1_EXECUTORS: Readonly<Record<string, { provider: string; model: string }>> = {
  T1: SOL_HTTP,
  T2: SOL_HIGH,
};

/** Node state after the run, and after the T1 correction request alone (event 42). */
export const EXPECTED_V1_PHASES: Readonly<Record<string, RepairNodePhase>> = { T1: 'passed', T2: 'human' };
export const EXPECTED_V1_PHASES_AT_42: Readonly<Record<string, RepairNodePhase>> = { T1: 'review_correction' };

/** Business counts derived from the samples. A correction and a fallback call are not extra repair rounds. */
export const EXPECTED_V1_COUNTS = {
  T1: { repairRounds: 1, modelCalls: 6, reviewCalls: 3, corrections: 1, fallbacks: 1, stepUps: 0, unresolved: [] },
  T2: { repairRounds: 2, modelCalls: 6, reviewCalls: 3, corrections: 0, fallbacks: 0, stepUps: 1, unresolved: ['B001'] },
} as const;

function legacy(id: number, kind: string, node: { task?: string; milestone: string }, role: string, model: string,
  message: string, payload: Record<string, unknown>): RepairFixtureEvent {
  return event(LEGACY, id, kind, node, `${role}:${model}`, message, payload);
}

/** Pre-contract samples: no `purpose`, no `call_id`, review artifacts named by the old suffixes. */
export const LEGACY_REPAIR_EVENTS: readonly RepairFixtureEvent[] = [
  event(LEGACY, 1, 'run_created', M1, 'engine', 'Run created', {}),
  legacy(10, 'role_invoked', T1, 'bulk_worker', 'gpt-6.2-sol', 'Invoking bulk_worker (codex_sub/gpt-6.2-sol)',
    { artifact_key: 'T1_exec_1' }),
  legacy(11, 'role_completed', T1, 'bulk_worker', 'gpt-6.2-sol',
    'Completed bulk_worker (codex_sub/gpt-6.2-sol) in 30.0s (ok)',
    { role: 'bulk_worker', provider: 'codex_sub', model: 'gpt-6.2-sol', duration_sec: 30, status: 'ok', exit_code: 0 }),
  legacy(20, 'role_invoked', T1, 'micro_orchestrator', 'gpt-6.2-sol',
    'Invoking micro_orchestrator (codex_sub/gpt-6.2-sol)', { artifact_key: 'T1_review_1' }),
  legacy(21, 'role_completed', T1, 'micro_orchestrator', 'gpt-6.2-sol',
    'Completed micro_orchestrator (codex_sub/gpt-6.2-sol) in 30.0s (ok)',
    { role: 'micro_orchestrator', provider: 'codex_sub', model: 'gpt-6.2-sol', duration_sec: 30, status: 'ok', exit_code: 0 }),
  event(LEGACY, 22, 'task_review_rejected', T1, 'engine', 'Task T1 rejected by review (1/2)', {}),
  event(LEGACY, 23, 'task_step_up', T1, 'engine', 'Stepping up T1 to critical_executor', {}),
  legacy(30, 'role_invoked', T1, 'critical_executor', 'gpt-6.2-sol@high',
    'Invoking critical_executor (codex_sub/gpt-6.2-sol@high)', { artifact_key: 'T1_exec_2' }),
  legacy(31, 'role_completed', T1, 'critical_executor', 'gpt-6.2-sol@high',
    'Completed critical_executor (codex_sub/gpt-6.2-sol@high) in 30.0s (ok)',
    { role: 'critical_executor', provider: 'codex_sub', model: 'gpt-6.2-sol@high', duration_sec: 30, status: 'ok', exit_code: 0 }),
  legacy(40, 'role_invoked', T1, 'micro_orchestrator', 'gpt-6.2-sol',
    'Invoking micro_orchestrator (codex_sub/gpt-6.2-sol)', { artifact_key: 'T1_review_2' }),
  legacy(41, 'role_completed', T1, 'micro_orchestrator', 'gpt-6.2-sol',
    'Completed micro_orchestrator (codex_sub/gpt-6.2-sol) in 30.0s (ok)',
    { role: 'micro_orchestrator', provider: 'codex_sub', model: 'gpt-6.2-sol', duration_sec: 30, status: 'ok', exit_code: 0 }),
  event(LEGACY, 42, 'task_passed', T1, 'engine', 'Task T1 passed', {}),
  legacy(50, 'role_invoked', M1, 'milestone_reviewer', 'gpt-6.2-astra@xhigh',
    'Invoking milestone_reviewer (codex_sub/gpt-6.2-astra@xhigh)', { artifact_key: 'milestone_M1_review_1' }),
  legacy(51, 'role_completed', M1, 'milestone_reviewer', 'gpt-6.2-astra@xhigh',
    'Completed milestone_reviewer (codex_sub/gpt-6.2-astra@xhigh) in 30.0s (ok)',
    { role: 'milestone_reviewer', provider: 'codex_sub', model: 'gpt-6.2-astra@xhigh', duration_sec: 30, status: 'ok', exit_code: 0 }),
];

const old = (invokedId: number, node: ExpectedCallClassification['node'], seat: ExpectedCallClassification['seat'],
  actual: ExpectedCallClassification['actual'],
): ExpectedCallClassification => ({ invokedId, completedId: invokedId + 1, callId: null, purpose: null, node, seat, actual, attempt: null });

/** Role-based reading kept for old runs: review roles review, everything else executes. */
export const EXPECTED_LEGACY_CALLS: readonly ExpectedCallClassification[] = [
  old(10, task('T1'), 'executor', ran('bulk_worker', { provider: 'codex_sub', model: 'gpt-6.2-sol' })),
  old(20, task('T1'), 'reviewer', ran('micro_orchestrator', { provider: 'codex_sub', model: 'gpt-6.2-sol' })),
  old(30, task('T1'), 'executor', ran('critical_executor', { provider: 'codex_sub', model: 'gpt-6.2-sol@high' })),
  old(40, task('T1'), 'reviewer', ran('micro_orchestrator', { provider: 'codex_sub', model: 'gpt-6.2-sol' })),
  old(50, milestone('M1'), 'reviewer', ran('milestone_reviewer', { provider: 'codex_sub', model: 'gpt-6.2-astra@xhigh' })),
];
