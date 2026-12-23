import type { RepairNodePhase, RoleCallPurpose } from '../api/client';
import type { CanvasRunState } from '../components/edges/BatonEdge';
import { MESSAGES, type Locale } from '../i18n/messages';
import type {
  ExecutionState,
  LiveRunSnapshot,
  NodeTimingConfig,
  StageTelemetry,
  TaskTiming,
  WorkflowEdge,
  WorkflowGraph,
  WorkflowNode,
} from '../types/graph';
import { computeLiveSeconds, isRunStatusActive } from './liveClock';
import { taskDomain } from './taskDomain';

export const LIVE_GRAPH_ID = '__live_run__';

/** Stage id the backend reports for the panel-mode specialist consultation. */
export const PANEL_STAGE = '00_PANEL';
/** Live-graph node ids for panel-mode runs; specialists append their member id. */
export const PANEL_SPECIALIST_NODE_PREFIX = 'live-panel-specialist-';
export const PANEL_SYNTHESIZER_NODE_ID = 'live-panel-synthesizer';

// Vertical distance between stacked cards; a worker card renders about 175px tall.
const LIVE_ROW_GAP = 232;
/** Horizontal step between dependency columns inside a milestone, and from the last column to its review. */
const LIVE_COLUMN_GAP = 340;

/** A task's in-milestone dependencies, read from `depends_on` or its plan spec (`spec_json`). */
function taskDependencies(task: Record<string, unknown>): string[] {
  let deps: unknown = task.depends_on;
  if (deps === undefined && typeof task.spec_json === 'string') {
    try {
      deps = (JSON.parse(task.spec_json) as { depends_on?: unknown }).depends_on;
    } catch {
      deps = undefined;
    }
  }
  return Array.isArray(deps) ? deps.filter((dep): dep is string => typeof dep === 'string') : [];
}

/** Column per task: 0 without in-milestone dependencies, else one past its deepest dependency (cycles count as 0). */
function dependencyColumns(ids: readonly string[], depsById: ReadonlyMap<string, string[]>): Map<string, number> {
  const columns = new Map<string, number>();
  const visiting = new Set<string>();
  const column = (id: string): number => {
    const known = columns.get(id);
    if (known !== undefined) return known;
    if (visiting.has(id)) return 0;
    visiting.add(id);
    const deps = depsById.get(id) ?? [];
    const value = deps.length === 0 ? 0 : 1 + Math.max(...deps.map(column));
    visiting.delete(id);
    columns.set(id, value);
    return value;
  };
  ids.forEach(column);
  return columns;
}
const PANEL_EVENT_KINDS = new Set(['panel_started', 'panel_member_completed', 'panel_synthesized']);

export interface LiveRunGraphView {
  graph: WorkflowGraph;
  nodeStates: Record<string, ExecutionState>;
  activeEdgeIds: Set<string>;
  traversedEdgeIds: Set<string>;
  /** What the run is doing as a whole; edges flow only while it is `running`. */
  runState: CanvasRunState;
  /** Edges into the nodes that failed; empty unless `runState` is `failed`. */
  failedEdgeIds: Set<string>;
}

/** Keep snapshot timings out of the canvas layout and the editable recipe. */
export function projectLiveRunCanvas(graph: WorkflowGraph) {
  const nodeTimings = new Map<string, NodeTimingConfig>();
  const nodes = graph.nodes.map((node) => {
    const { duration_sec, started_at, is_timing_active, ...config } = node.config ?? {};
    if (duration_sec === undefined && started_at === undefined && is_timing_active === undefined) return node;

    nodeTimings.set(node.id, { duration_sec, started_at, is_timing_active });
    return { ...node, config: Object.keys(config).length > 0 ? config : undefined };
  });
  const signature = JSON.stringify({
    name: graph.name,
    nodes: nodes.map(({ id, label, role, config }) => [id, label, role, config]),
    edges: graph.edges.map(({ id }) => id),
  });
  return { graph: { ...graph, nodes }, signature, nodeTimings };
}

function asText(value: unknown): string {
  return typeof value === 'string' ? value.trim() : '';
}

function asRecord(value: unknown): Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
    ? value as Record<string, unknown>
    : {};
}

function readEventPayload(event: Record<string, unknown>): Record<string, unknown> {
  const raw = event.payload_json;
  if (typeof raw !== 'string') return asRecord(raw);
  try {
    return asRecord(JSON.parse(raw));
  } catch {
    return {};
  }
}

function parseProviderModel(target: string): { provider?: string; model?: string } {
  const clean = target.trim();
  if (!clean) return {};
  const slash = clean.indexOf('/');
  if (slash > 0) {
    return {
      provider: clean.slice(0, slash).trim(),
      model: clean.slice(slash + 1).trim(),
    };
  }
  const colon = clean.indexOf(':');
  if (colon > 0) {
    return {
      provider: clean.slice(0, colon).trim(),
      model: clean.slice(colon + 1).trim(),
    };
  }
  return { model: clean };
}

function truncateLabel(text: string, maxLen = 42): string {
  const clean = text.trim();
  if (clean.length <= maxLen) return clean;
  return `${clean.slice(0, maxLen - 1)}…`;
}

export function mapRunStatusToExecutionState(status: unknown): ExecutionState {
  const upper = asText(status).toUpperCase();
  if (upper === 'PASSED' || upper === 'COMPLETED' || upper === 'APPROVED') return 'passed';
  if (
    upper === 'RUNNING'
    || upper === 'PLANNING'
    || upper === 'IN_PROGRESS'
    || upper === 'REVIEWING'
    || upper === 'GATE_CHECKING'
    || upper === 'READY_FOR_FINAL_GATE'
    || upper === 'WAITING_HUMAN'
  ) {
    return 'active';
  }
  if (upper === 'RETRYING' || upper === 'FIXING' || upper === 'NEEDS_FIX' || upper === 'PAUSED') {
    return 'retrying';
  }
  if (upper === 'ESCALATED') return 'escalated';
  if (upper === 'FAILED' || upper === 'REJECTED' || upper === 'CANCELLED') return 'failed';
  return 'idle';
}

/** The canvas state of a whole run. An unknown or empty status is `complete`, so it never shows as flowing. */
export function mapRunStatusToCanvasRunState(status: unknown): CanvasRunState {
  const upper = asText(status).toUpperCase();
  if (isRunStatusActive(upper)) return 'running';
  if (upper === 'PAUSED' || upper === 'WAITING_HUMAN') return 'paused';
  if (upper === 'FAILED' || upper === 'REJECTED' || upper === 'CANCELLED') return 'failed';
  return 'complete';
}

type Assignment = { provider?: string; model?: string };
type ReviewState = 'running' | 'passed' | 'rejected' | null;
type TaskReview = Assignment & { state: ReviewState };
type MilestoneRemediation = {
  fixing: boolean;
  round?: number;
  fixRole?: string;
  fixAssign?: Assignment;
  reviewerAssign?: Assignment;
  completedFixRoles: Set<string>;
};

/** Roles that only review a task's result; their calls never replace the task's executor. */
const TASK_REVIEW_ROLES = new Set(['micro_orchestrator']);
const ROLE_CALL_PURPOSES: ReadonlySet<string> = new Set<RoleCallPurpose>([
  'task_execute', 'task_repair', 'task_review', 'task_scope_review',
  'milestone_repair', 'milestone_review', 'merge_conflict',
]);
const REVIEW_PURPOSES: ReadonlySet<RoleCallPurpose> = new Set<RoleCallPurpose>([
  'task_review', 'task_scope_review', 'milestone_review',
]);
const UPGRADE_RESTRICTED_REASONS = new Set([
  'locked', 'fixed_effort', 'unknown_effort', 'no_eligible_upgrade', 'levels_exhausted',
]);

type NodeTarget = { kind: 'task' | 'milestone'; id: string };
type RepairPhaseInfo = { phase: RepairNodePhase };
interface RepairEventView {
  phases: Map<string, RepairPhaseInfo>;
  newContract: Set<string>;
  contractRun: boolean;
}

function nodeKey(kind: NodeTarget['kind'], id: string): string {
  return `${kind}:${id}`;
}

function positiveNumber(value: unknown): number | undefined {
  return typeof value === 'number' && Number.isFinite(value) && value > 0 ? value : undefined;
}

function repairTargetAssignment(raw: unknown): Assignment | null {
  const target = asRecord(raw);
  const provider = asText(target.provider);
  const baseModel = asText(target.model);
  if (!provider && !baseModel) return null;
  const effort = asText(target.effort);
  const speed = asText(target.speed);
  const model = baseModel && effort && !baseModel.includes('@')
    ? `${baseModel}@${effort}${speed ? `+${speed}` : ''}`
    : baseModel;
  return { provider: provider || undefined, model: model || undefined };
}

function readCallPurpose(payload: Record<string, unknown>): RoleCallPurpose | undefined {
  const raw = asText(payload.purpose);
  return ROLE_CALL_PURPOSES.has(raw) ? raw as RoleCallPurpose : undefined;
}

function eventNodeTarget(event: Record<string, unknown>, payload: Record<string, unknown>): NodeTarget | null {
  const taskId = asText(event.task_id);
  if (taskId) return { kind: 'task', id: taskId };
  const payloadKind = asText(payload.node_kind);
  const payloadId = asText(payload.target_id);
  if ((payloadKind === 'task' || payloadKind === 'milestone') && payloadId) {
    return { kind: payloadKind, id: payloadId };
  }
  const milestoneId = asText(event.milestone_id);
  return milestoneId ? { kind: 'milestone', id: milestoneId } : null;
}

function purposeNodeTarget(
  event: Record<string, unknown>,
  payload: Record<string, unknown>,
  purpose: RoleCallPurpose,
): NodeTarget | null {
  const kind: NodeTarget['kind'] | null = purpose.startsWith('task_')
    ? 'task'
    : purpose.startsWith('milestone_')
      ? 'milestone'
      : null;
  if (kind === 'task') {
    const id = asText(event.task_id) || (asText(payload.node_kind) === 'task' ? asText(payload.target_id) : '');
    return id ? { kind, id } : null;
  }
  if (kind === 'milestone') {
    const id = asText(event.milestone_id) || (asText(payload.node_kind) === 'milestone' ? asText(payload.target_id) : '');
    return id ? { kind, id } : null;
  }
  return eventNodeTarget(event, payload);
}

function parseRoleCall(
  event: Record<string, unknown>,
  payload: Record<string, unknown>,
): { role: string; assignment: Assignment } | null {
  const match = /^(?:Invoking|Completed)\s+([a-z0-9_]+)\s*\(([^)]+)\)/i.exec(asText(event.message));
  const parsedTarget = match ? parseProviderModel(match[2]) : {};
  const role = asText(payload.role) || (match ? match[1] : '');
  const provider = asText(payload.provider) || parsedTarget.provider;
  const model = asText(payload.model) || parsedTarget.model;
  if (!provider && !model) return null;
  return { role, assignment: { provider, model } };
}

function extractRepairEventView(events: readonly Record<string, unknown>[]): RepairEventView {
  const view: RepairEventView = { phases: new Map(), newContract: new Set(), contractRun: false };
  const isContract = (target: NodeTarget) => view.contractRun || view.newContract.has(nodeKey(target.kind, target.id));
  const mark = (target: NodeTarget) => {
    view.newContract.add(nodeKey(target.kind, target.id));
  };
  const phaseOf = (target: NodeTarget) => view.phases.get(nodeKey(target.kind, target.id))?.phase;
  const setPhase = (target: NodeTarget, phase: RepairNodePhase) => {
    mark(target);
    view.phases.set(nodeKey(target.kind, target.id), { phase });
  };

  for (const event of events) {
    const kind = asText(event.kind);
    if (kind === 'run_created') {
      if (readEventPayload(event).repair_contract === 1) view.contractRun = true;
      continue;
    }
    if (kind === 'role_invoked' || kind === 'role_completed') {
      const payload = readEventPayload(event);
      const purpose = readCallPurpose(payload);
      if (!purpose) continue;
      const target = purposeNodeTarget(event, payload, purpose);
      if (!target) continue;
      mark(target);
      const current = phaseOf(target);
      const correction = positiveNumber(payload.correction) ?? 0;
      const status = asText(payload.status);
      if (purpose === 'task_execute') {
        if (kind === 'role_completed' && status !== 'error' && status !== 'failed') {
          setPhase(target, 'awaiting_review');
        }
      } else if (purpose === 'task_repair' || purpose === 'milestone_repair' || purpose === 'merge_conflict') {
        if (kind === 'role_invoked') {
          setPhase(target, 'repairing');
        } else if (!status || status === 'ok') {
          setPhase(target, 'awaiting_review');
        } else {
          setPhase(target, 'repairing');
        }
      } else if (REVIEW_PURPOSES.has(purpose)) {
        if (kind === 'role_invoked') {
          setPhase(target, correction > 0 ? 'review_correction' : 'awaiting_review');
        } else if (correction > 0 && current === 'review_correction') {
          // Keep the correction phase until a valid verdict arrives.
        } else if (current !== 'review_correction') {
          setPhase(target, 'awaiting_review');
        }
      }
      continue;
    }
    if (kind === 'review_invalid') {
      const payload = readEventPayload(event);
      const target = eventNodeTarget(event, payload);
      if (!target) continue;
      setPhase(target, asText(payload.action).toLowerCase() === 'correct' ? 'review_correction' : 'human');
      continue;
    }
    if (kind === 'review_issues_updated') {
      const payload = readEventPayload(event);
      const target = eventNodeTarget(event, payload);
      if (!target) continue;
      const verdict = asText(payload.verdict).toLowerCase();
      setPhase(target, verdict === 'pass' ? 'passed' : verdict ? 'repairing' : 'human');
      continue;
    }
    if (kind === 'repair_routing') {
      const payload = readEventPayload(event);
      const target = eventNodeTarget(event, payload);
      if (!target) continue;
      mark(target);
      const phaseName = asText(payload.phase);
      if (phaseName === 'result') {
        const actual = asRecord(payload.actual_target);
        const hasActual = Boolean(asText(actual.provider) || asText(actual.model));
        const current = phaseOf(target);
        if (hasActual && current !== 'review_correction' && current !== 'human' && current !== 'upgrade_restricted') {
          setPhase(target, 'awaiting_review');
        }
      } else if (phaseName === 'plan' || !phaseName) {
        const reason = asText(payload.reason);
        if (asText(payload.status) === 'stop') {
          setPhase(target, UPGRADE_RESTRICTED_REASONS.has(reason) ? 'upgrade_restricted' : 'human');
        } else {
          setPhase(target, 'repairing');
        }
      }
      continue;
    }
    if (kind === 'repair_stopped') {
      const payload = readEventPayload(event);
      const target = eventNodeTarget(event, payload);
      if (!target) continue;
      const reason = asText(payload.reason);
      setPhase(target, UPGRADE_RESTRICTED_REASONS.has(reason) ? 'upgrade_restricted' : 'human');
      continue;
    }
    if (kind === 'repair_round_registered' || kind === 'repair_round_finished'
      || kind === 'repair_round_voided' || kind === 'review_requested') {
      const payload = readEventPayload(event);
      const target = eventNodeTarget(event, payload);
      if (!target) continue;
      if (kind === 'review_requested' && !isContract(target)) continue;
      const phase: RepairNodePhase = kind === 'repair_round_registered'
        ? 'repairing'
        : kind === 'repair_round_voided'
          ? (phaseOf(target) ?? 'repairing')
          : 'awaiting_review';
      setPhase(target, phase);
      continue;
    }
    if (kind === 'task_review_passed' || kind === 'task_review_rejected' || kind === 'task_scene_review_unresolved'
      || kind === 'task_step_up' || kind === 'task_escalated' || kind === 'task_passed' || kind === 'task_failed'
      || kind === 'milestone_rejected' || kind === 'milestone_fix_round' || kind === 'milestone_fix_applied'
      || kind === 'milestone_fix_round_voided' || kind === 'milestone_passed') {
      const payload = readEventPayload(event);
      const target = eventNodeTarget(event, payload);
      if (!target) continue;
      if (!isContract(target)) {
        if ((kind === 'task_step_up' || kind === 'task_escalated') && asText(payload.call_id)) mark(target);
        else continue;
      }
      const current = phaseOf(target);
      if (kind === 'task_review_passed' || kind === 'task_passed' || kind === 'milestone_passed') {
        setPhase(target, 'passed');
      } else if (kind === 'task_review_rejected' || kind === 'milestone_rejected' || kind === 'milestone_fix_round') {
        if (current !== 'human' && current !== 'upgrade_restricted' && current !== 'review_correction') {
          setPhase(target, 'repairing');
        } else {
          mark(target);
        }
      } else if (kind === 'milestone_fix_applied' || kind === 'milestone_fix_round_voided') {
        setPhase(target, 'awaiting_review');
      } else if (kind === 'task_scene_review_unresolved') {
        if (current !== 'passed') setPhase(target, 'human'); else mark(target);
      } else if (kind === 'task_failed') {
        if (current !== 'passed' && current !== 'upgrade_restricted') setPhase(target, 'human'); else mark(target);
      } else {
        mark(target);
      }
      continue;
    }
  }
  return view;
}

function repairPhaseToExecutionState(phase: RepairNodePhase): ExecutionState {
  switch (phase) {
    case 'passed': return 'passed';
    case 'awaiting_review': return 'active';
    case 'review_correction':
    case 'repairing': return 'retrying';
    case 'upgrade_restricted':
    case 'human': return 'escalated';
  }
}

function extractMilestoneRemediation(events: readonly Record<string, unknown>[]): Map<string, MilestoneRemediation> {
  const byMilestone = new Map<string, MilestoneRemediation>();
  const ensure = (msId: string): MilestoneRemediation => {
    let item = byMilestone.get(msId);
    if (!item) {
      item = { fixing: false, completedFixRoles: new Set() };
      byMilestone.set(msId, item);
    }
    return item;
  };

  for (const event of events) {
    const kind = asText(event.kind);
    if (kind === 'failure_retried') {
      for (const item of byMilestone.values()) {
        item.fixing = false;
        item.round = undefined;
      }
      continue;
    }
    const msId = asText(event.milestone_id);
    if (!msId) continue;
    const taskId = asText(event.task_id);
    const msg = asText(event.message);
    if (kind === 'milestone_fix_round') {
      const entry = ensure(msId);
      const payload = readEventPayload(event);
      const rawRound = payload.round;
      const msgRound = /\bround\s+(\d+)\b/i.exec(msg);
      entry.fixing = true;
      entry.round = typeof rawRound === 'number' && Number.isFinite(rawRound) && rawRound > 0
        ? rawRound
        : (msgRound ? Number(msgRound[1]) : 1);
      entry.fixRole = 'critical_executor';
      entry.fixAssign = undefined;
    } else if (kind === 'milestone_fix_round_voided' || kind === 'milestone_passed') {
      ensure(msId).fixing = false;
    } else if (kind === 'milestone_fix_applied') {
      const entry = ensure(msId);
      entry.completedFixRoles.add(entry.fixRole ?? 'critical_executor');
    } else if ((kind === 'role_invoked' || kind === 'role_completed') && !taskId) {
      const payload = readEventPayload(event);
      const purpose = readCallPurpose(payload);
      if (purpose) {
        if (purpose !== 'milestone_repair' && purpose !== 'milestone_review') continue;
        const parsedCall = parseRoleCall(event, payload);
        if (!parsedCall || !(parsedCall.assignment.provider || parsedCall.assignment.model)) continue;
        const entry = ensure(msId);
        const role = parsedCall.role || (purpose === 'milestone_review' ? 'milestone_reviewer' : 'critical_executor');
        if (purpose === 'milestone_review') {
          entry.reviewerAssign = parsedCall.assignment;
          if (kind === 'role_invoked') {
            if (entry.fixing && entry.fixRole) entry.completedFixRoles.add(entry.fixRole);
            entry.fixing = false;
          }
        } else {
          entry.fixing = true;
          const round = positiveNumber(payload.round);
          if (round !== undefined) entry.round = round;
          entry.fixRole = role;
          entry.fixAssign = parsedCall.assignment;
          if (kind === 'role_completed') entry.completedFixRoles.add(role);
        }
        continue;
      }
      const match = /^(?:Invoking|Completed)\s+([a-z0-9_]+)\s*\(([^)]+)\)/i.exec(msg);
      if (!match) continue;
      const [, role, target] = match;
      const parsed = parseProviderModel(target);
      const entry = ensure(msId);
      if (role === 'milestone_reviewer') {
        if (parsed.provider || parsed.model) entry.reviewerAssign = parsed;
        if (kind === 'role_invoked') {
          if (entry.fixing && entry.fixRole) entry.completedFixRoles.add(entry.fixRole);
          entry.fixing = false;
        }
      } else {
        entry.fixRole = role;
        if (parsed.provider || parsed.model) entry.fixAssign = parsed;
        if (kind === 'role_completed') entry.completedFixRoles.add(role);
      }
    } else if (kind === 'repair_routing') {
      const payload = readEventPayload(event);
      const nodeKind = asText(payload.node_kind);
      const targetId = asText(payload.target_id);
      if ((nodeKind && nodeKind !== 'milestone') || (targetId && targetId !== msId)) continue;
      const phase = asText(payload.phase);
      const round = positiveNumber(payload.round);
      const entry = ensure(msId);
      if (phase === 'plan') {
        if (asText(payload.status) === 'stop') {
          entry.fixing = false;
        } else {
          entry.fixing = true;
          if (round !== undefined) entry.round = round;
          const plannedRaw = asRecord(payload.candidate_target ?? payload.planned_target);
          entry.fixRole = asText(plannedRaw.role) || entry.fixRole || 'critical_executor';
          const planned = repairTargetAssignment(plannedRaw);
          if (planned) entry.fixAssign = planned;
        }
      } else if (phase === 'result') {
        if (round !== undefined) entry.round = round;
        const actualRaw = asRecord(payload.actual_target);
        const actual = repairTargetAssignment(actualRaw);
        if (actual) {
          entry.fixRole = asText(actualRaw.role) || entry.fixRole || 'critical_executor';
          entry.fixAssign = actual;
        }
      }
    } else if (kind === 'repair_stopped') {
      const payload = readEventPayload(event);
      const nodeKind = asText(payload.node_kind);
      const targetId = asText(payload.target_id);
      if ((nodeKind && nodeKind !== 'milestone') || (targetId && targetId !== msId)) continue;
      ensure(msId).fixing = false;
    }
  }
  return byMilestone;
}

function extractActorAssignments(snapshot: LiveRunSnapshot, repairView: RepairEventView): {
  byTaskId: Map<string, Assignment>;
  executed: Map<string, Assignment>;
  byRole: Map<string, Assignment>;
  reviewByTaskId: Map<string, TaskReview>;
} {
  const byTaskId = new Map<string, Assignment>();
  const executed = new Map<string, Assignment>();
  function recordExecution(id: string, assignment: Assignment) {
    executed.set(id, assignment);
    byTaskId.set(id, assignment);
  }
  const byRole = new Map<string, Assignment>();
  const reviewByTaskId = new Map<string, TaskReview>();
  const callsById = new Map<string, {
    node: NodeTarget;
    seat: 'executor' | 'reviewer';
    assignment: Assignment;
    role: string;
    purpose: RoleCallPurpose;
  }>();
  const latestCallBySeat = new Map<string, string>();
  const isNewTask = (taskId: string) => repairView.contractRun
    || repairView.newContract.has(nodeKey('task', taskId));

  for (const event of snapshot.events) {
    const kind = asText(event.kind);
    const taskId = asText(event.task_id);
    const msg = asText(event.message);
    if (kind === 'role_invoked' || kind === 'role_completed') {
      const payload = readEventPayload(event);
      const callId = asText(payload.call_id);
      const known = callId ? callsById.get(callId) : undefined;
      const purpose = readCallPurpose(payload) ?? known?.purpose;
      if (purpose) {
        if (callId && kind === 'role_invoked' && callsById.has(callId)) continue;
        const target = kind === 'role_completed' && known
          ? known.node
          : purposeNodeTarget(event, payload, purpose);
        if (!target) continue;
        const seat = kind === 'role_completed' && known
          ? known.seat
          : REVIEW_PURPOSES.has(purpose) ? 'reviewer' : 'executor';
        const parsedCall = parseRoleCall(event, payload);
        const assignment = parsedCall?.assignment ?? known?.assignment;
        const role = parsedCall?.role || known?.role || '';
        if (!assignment) continue;
        if (callId && !known) {
          callsById.set(callId, { node: target, seat, assignment, role, purpose });
        }
        const seatKey = `${nodeKey(target.kind, target.id)}:${seat}`;
        if (kind === 'role_completed' && callId) {
          const latest = latestCallBySeat.get(seatKey);
          if (latest && latest !== callId) continue;
          if (!latest) latestCallBySeat.set(seatKey, callId);
        } else if (kind === 'role_invoked' && callId) {
          latestCallBySeat.set(seatKey, callId);
        }
        if (role) byRole.set(role, assignment);
        if (target.kind === 'task') {
          if (seat === 'reviewer') {
            const previous = reviewByTaskId.get(target.id);
            const status = asText(payload.status);
            const failed = kind === 'role_completed' && status !== '' && status !== 'ok';
            const state: ReviewState = kind === 'role_invoked'
              ? 'running'
              : failed
                ? null
                : (previous ? previous.state : 'running');
            reviewByTaskId.set(target.id, { ...assignment, state });
          } else {
            recordExecution(target.id, assignment);
          }
        }
        continue;
      }
      const match = /^(?:Invoking|Completed)\s+([a-z0-9_]+)\s*\(([^)]+)\)/i.exec(msg);
      if (match) {
        const [, role, target] = match;
        const parsed = parseProviderModel(target);
        if (parsed.provider || parsed.model) {
          byRole.set(role, parsed);
          if (!taskId) continue;
          if (TASK_REVIEW_ROLES.has(role)) {
            const previous = reviewByTaskId.get(taskId);
            const state = kind === 'role_invoked' || !previous ? 'running' : previous.state;
            reviewByTaskId.set(taskId, { ...parsed, state });
          } else {
            recordExecution(taskId, parsed);
          }
        }
      }
    } else if (kind === 'task_allocated' && taskId) {
      const match = /^Allocated\s+\S+\s+to\s+(\S+)$/.exec(msg);
      const parsed = match ? parseProviderModel(match[1]) : {};
      if (parsed.provider || parsed.model) byTaskId.set(taskId, parsed);
    } else if (kind === 'review_issues_updated') {
      const payload = readEventPayload(event);
      const target = eventNodeTarget(event, payload);
      if (target?.kind === 'task') {
        const review = reviewByTaskId.get(target.id);
        const verdict = asText(payload.verdict).toLowerCase();
        const state: ReviewState = verdict === 'pass' ? 'passed' : verdict ? 'rejected' : null;
        if (review) reviewByTaskId.set(target.id, { ...review, state });
      }
    } else if (kind === 'review_invalid') {
      const payload = readEventPayload(event);
      const target = eventNodeTarget(event, payload);
      if (target?.kind === 'task') {
        const review = reviewByTaskId.get(target.id);
        if (review) reviewByTaskId.set(target.id, { ...review, state: null });
      }
    } else if (kind === 'task_passed') {
      if (taskId && isNewTask(taskId)) {
        const review = reviewByTaskId.get(taskId);
        if (review) reviewByTaskId.set(taskId, { ...review, state: 'passed' });
      }
    } else if (kind === 'task_failed') {
      if (taskId && isNewTask(taskId)) {
        const review = reviewByTaskId.get(taskId);
        if (review && review.state === 'running') reviewByTaskId.set(taskId, { ...review, state: null });
      }
    } else if (kind === 'repair_routing') {
      const payload = readEventPayload(event);
      const target = eventNodeTarget(event, payload);
      if (target?.kind === 'task' && asText(payload.phase) === 'result') {
        const actualRaw = asRecord(payload.actual_target);
        const assignment = repairTargetAssignment(actualRaw);
        if (assignment) {
          recordExecution(target.id, assignment);
          const role = asText(actualRaw.role);
          if (role) byRole.set(role, assignment);
        }
      }
    } else if ((kind === 'task_review_passed' || kind === 'task_review_rejected' || kind === 'task_scene_review_unresolved') && taskId) {
      const review = reviewByTaskId.get(taskId);
      if (review) reviewByTaskId.set(taskId, { ...review, state: kind === 'task_review_passed' ? 'passed' : 'rejected' });
    } else if (kind === 'task_model_allocated' || kind === 'task_step_up' || kind === 'task_escalated') {
      let parsedJson: Record<string, unknown> | null = null;
      if ((kind === 'task_model_allocated' || kind === 'task_step_up') && msg.startsWith('{')) {
        try {
          parsedJson = JSON.parse(msg) as Record<string, unknown>;
        } catch {
          // Ignore unparseable audit JSON messages.
        }
      }
      if (!parsedJson) {
        const payload = readEventPayload(event);
        if (asText(payload.call_id)) parsedJson = payload;
      }
      if (parsedJson && taskId) {
        const target = asText(parsedJson.assigned_model ?? parsedJson.target ?? parsedJson.to_target ?? parsedJson.to);
        const provider = asText(parsedJson.provider);
        const model = asText(parsedJson.model);
        const parsed = target ? parseProviderModel(target) : { provider: provider || undefined, model: model || undefined };
        if (parsed.provider || parsed.model) byTaskId.set(taskId, parsed);
      }
    }
  }

  for (const modelRow of snapshot.telemetry?.models ?? []) {
    if (!byRole.has(modelRow.role) && (modelRow.provider || modelRow.model)) {
      byRole.set(modelRow.role, {
        provider: modelRow.provider || undefined,
        model: modelRow.model || undefined,
      });
    }
  }

  return { byTaskId, executed, byRole, reviewByTaskId };
}

export interface LiveRunGraphOptions {
  /** `max_concurrency` per provider, for the parallel-workers badge on task cards. */
  providerConcurrency?: Record<string, number>;
  /** Saved choices by canvas node and slot, used before a call is recorded for that slot. */
  manual?: Record<string, Partial<Record<'execute_model' | 'review_model' | 'fix_model', Assignment>>>;
}

/** Static renders may pass nowEpochSec to advance active durations past telemetry.server_now. */
export function buildLiveRunGraph(
  snapshot: LiveRunSnapshot,
  locale: Locale,
  nowEpochSec?: number,
  options: LiveRunGraphOptions = {},
): LiveRunGraphView {
  const run = snapshot.run ?? {};
  const runId = asText(run.id) || 'run-live';
  const runStatus = asText(run.status).toUpperCase();
  const repairView = extractRepairEventView(snapshot.events);
  const { byTaskId, executed, byRole, reviewByTaskId } = extractActorAssignments(snapshot, repairView);
  const milestoneRemediation = extractMilestoneRemediation(snapshot.events);
  const { telemetry } = snapshot;
  const stages = telemetry?.stages ?? [];

  function nodeConfig(
    assignment: { provider?: string; model?: string } | undefined,
    timing: StageTelemetry | TaskTiming | undefined,
  ): WorkflowNode['config'] {
    const config = assignment?.provider || assignment?.model
      ? { provider: assignment.provider, model: assignment.model }
      : undefined;
    if (!timing) return config;

    const baseSec = 'wall_sec' in timing ? timing.wall_sec : timing.duration_sec;
    const { started_at, is_active } = timing;
    // The backend durations can include in-flight work up to the snapshot time.
    const snapshotAnchor = started_at != null && Number.isFinite(started_at)
      ? telemetry?.server_now
      : undefined;
    const durationSec = nowEpochSec === undefined
      ? baseSec
      : computeLiveSeconds(baseSec, snapshotAnchor, is_active, nowEpochSec);
    return { ...config, duration_sec: durationSec, started_at, is_timing_active: is_active };
  }

  const nodes: WorkflowNode[] = [];
  const edges: WorkflowEdge[] = [];
  const nodeStates: Record<string, ExecutionState> = {};
  // A failed task or milestone waiting for a person shows as escalated, so its own status is kept here.
  const failedStatusNodeIds = new Set<string>();
  // Reviews still waiting for tasks: a passed task has already handed over to them.
  const awaitingReviewerIds = new Set<string>();

  const plannerId = 'live-planner';

  const panelEvents = snapshot.events.filter((event) => PANEL_EVENT_KINDS.has(asText(event.kind)));
  const panelStage = stages.find((stage) => stage.id === PANEL_STAGE);
  if (panelStage || panelEvents.length > 0) {
    const panelLabels = MESSAGES[locale].inspector.liveGraphNodes;
    const members = new Map<string, {
      id: string;
      perspective: string;
      ok: boolean;
      provider?: string;
      model?: string;
    }>();
    for (const event of panelEvents) {
      if (asText(event.kind) !== 'panel_member_completed') continue;
      const payload = readEventPayload(event);
      const memberId = asText(payload.member_id);
      if (!memberId) continue;
      members.set(memberId, {
        id: memberId,
        perspective: asText(payload.perspective) || memberId,
        ok: payload.ok === true,
        provider: asText(payload.provider) || undefined,
        model: asText(payload.model) || undefined,
      });
    }

    const memberList = [...members.values()];
    memberList.forEach((member, index) => {
      const nodeId = `${PANEL_SPECIALIST_NODE_PREFIX}${member.id}`;
      nodes.push({
        id: nodeId,
        type: 'worker_node',
        label: truncateLabel(`${panelLabels.specialist} · ${member.perspective}`),
        position: { x: -600, y: 120 + (index - (memberList.length - 1) / 2) * LIVE_ROW_GAP },
        config: nodeConfig({ provider: member.provider, model: member.model }, undefined),
      });
      nodeStates[nodeId] = member.ok ? 'passed' : 'failed';
      edges.push({
        id: `live-edge-${nodeId}-to-${PANEL_SYNTHESIZER_NODE_ID}`,
        source: nodeId,
        target: PANEL_SYNTHESIZER_NODE_ID,
        sourceHandle: 'out',
        targetHandle: 'in',
      });
    });

    const synthesized = panelEvents.some((event) => asText(event.kind) === 'panel_synthesized');
    nodes.push({
      id: PANEL_SYNTHESIZER_NODE_ID,
      type: 'merge_node',
      label: panelLabels.synthesizer,
      position: { x: -300, y: 120 },
      config: nodeConfig(undefined, panelStage),
    });
    nodeStates[PANEL_SYNTHESIZER_NODE_ID] = synthesized
      ? 'passed'
      : panelStage
        ? mapRunStatusToExecutionState(panelStage.status)
        : mapRunStatusToExecutionState(runStatus);
    edges.push({
      id: `live-edge-${PANEL_SYNTHESIZER_NODE_ID}-to-${plannerId}`,
      source: PANEL_SYNTHESIZER_NODE_ID,
      target: plannerId,
      sourceHandle: 'out',
      targetHandle: 'in',
    });
  }

  const hasPlan = snapshot.milestones.length > 0
    || snapshot.tasks.length > 0
    || snapshot.events.some((event) => {
      const k = asText(event.kind);
      return k === 'plan_generated' || k === 'plan_registered';
    });
  const plannerAssign = byRole.get('tactical_planner');
  const plannerTiming = stages.find((stage) => stage.kind === 'planning' && stage.id === 'PLANNING');
  nodes.push({
    id: plannerId,
    type: 'planner_node',
    label: locale === 'en' ? '01_PLAN · Tactical Plan' : '01_PLAN · 战术规划',
    role: 'tactical_planner',
    position: { x: 0, y: 120 },
    config: nodeConfig(plannerAssign, plannerTiming),
  });
  nodeStates[plannerId] = hasPlan
    ? 'passed'
    : runStatus === 'PLANNING' || runStatus === 'RUNNING'
      ? 'active'
      : mapRunStatusToExecutionState(runStatus);

  const rawMilestones = snapshot.milestones.length > 0
    ? snapshot.milestones
    : snapshot.tasks.length > 0
      ? [{ id: 'M1', title: locale === 'en' ? 'Execution Stage' : '执行阶段', status: runStatus }]
      : [];

  const milestoneIds = new Set(rawMilestones.map((m, idx) => asText(m.id) || `M${idx + 1}`));
  const fallbackMilestoneId = rawMilestones.length > 0
    ? asText(rawMilestones[rawMilestones.length - 1].id) || `M${rawMilestones.length}`
    : '';
  const tasksByMilestone = new Map<string, Record<string, unknown>[]>();
  for (const msId of milestoneIds) tasksByMilestone.set(msId, []);

  for (const task of snapshot.tasks) {
    const msId = asText(task.milestone_id);
    const bucketId = milestoneIds.has(msId) ? msId : fallbackMilestoneId;
    if (bucketId) {
      tasksByMilestone.get(bucketId)?.push(task);
    }
  }

  let prevReviewerId = plannerId;
  let prevSourceHandle = 'dag';
  let milestoneX = 340;

  rawMilestones.forEach((ms, msIndex) => {
    const msId = asText(ms.id) || `M${msIndex + 1}`;
    const msTitle = asText(ms.title) || msId;
    const msTasks = tasksByMilestone.get(msId) ?? [];
    const baseX = milestoneX;
    const reviewerId = `live-ms-${msId}`;
    const taskIds = msTasks.map((task, taskIndex) => asText(task.id) || `${msId}-T${taskIndex + 1}`);
    const inMilestone = new Set(taskIds);
    const depsById = new Map(taskIds.map((id, taskIndex) => [
      id, [...new Set(taskDependencies(msTasks[taskIndex]).filter((dep) => inMilestone.has(dep) && dep !== id))],
    ]));
    const columnOf = dependencyColumns(taskIds, depsById);
    const columnSizes = new Map<number, number>();
    for (const id of taskIds) columnSizes.set(columnOf.get(id) ?? 0, (columnSizes.get(columnOf.get(id) ?? 0) ?? 0) + 1);
    const tallest = Math.max(1, ...columnSizes.values());
    const lastColumn = Math.max(0, ...columnOf.values());
    const hasDependents = new Set([...depsById.values()].flat());
    const rowInColumn = new Map<number, number>();

    msTasks.forEach((task, taskIndex) => {
      const taskId = taskIds[taskIndex];
      const col = columnOf.get(taskId) ?? 0;
      const row = rowInColumn.get(col) ?? 0;
      rowInColumn.set(col, row + 1);
      // Center each column on the tallest one, so a single column keeps rows 0, 1, 2, ...
      const rowY = (row + (tallest - (columnSizes.get(col) ?? 1)) / 2) * LIVE_ROW_GAP;
      const taskTitle = asText(task.title) || taskId;
      const role = asText(task.current_role) || asText(task.assignee_role) || 'bulk_worker';
      const assignedTarget = asText(task.assigned_model);
      const newContractTask = repairView.contractRun || repairView.newContract.has(nodeKey('task', taskId));
      const defaultAssign = newContractTask
        ? (byTaskId.get(taskId) ?? (assignedTarget ? parseProviderModel(assignedTarget) : byRole.get(role)))
        : (assignedTarget
          ? parseProviderModel(assignedTarget)
          : byTaskId.get(taskId) ?? byRole.get(role));

      const nodeId = `live-task-${taskId}`;
      const choice = options.manual?.[nodeId];
      const taskAssign = choice?.execute_model ? executed.get(taskId) ?? choice.execute_model : defaultAssign;
      const concurrency = taskAssign?.provider ? options.providerConcurrency?.[taskAssign.provider] : undefined;
      const review = reviewByTaskId.get(taskId) ?? (choice?.review_model && { ...choice.review_model, state: null });
      const repairPhase = repairView.phases.get(nodeKey('task', taskId))?.phase;
      const domain = taskDomain(task);
      nodes.push({
        id: nodeId,
        type: 'worker_node',
        label: truncateLabel(`${taskId} · ${taskTitle}`, 40),
        role,
        position: { x: baseX + col * LIVE_COLUMN_GAP, y: rowY },
        config: {
          ...nodeConfig(taskAssign, telemetry?.task_timings?.[taskId]),
          ...(domain ? { domain } : {}),
          ...(concurrency !== undefined && concurrency > 1 ? { concurrency } : {}),
          ...(review
            ? {
              reviewer_provider: review.provider,
              reviewer_model: review.model,
              ...(review.state !== null ? { review_state: review.state } : {}),
            }
            : {}),
          ...(repairPhase ? { repair_phase: repairPhase } : {}),
        },
      });
      nodeStates[nodeId] = repairPhase
        ? repairPhaseToExecutionState(repairPhase)
        : mapRunStatusToExecutionState(task.status);
      if (mapRunStatusToExecutionState(task.status) === 'failed') failedStatusNodeIds.add(nodeId);

      const deps = depsById.get(taskId) ?? [];
      if (deps.length === 0) {
        edges.push({
          id: `live-edge-${prevReviewerId}-to-${nodeId}`,
          source: prevReviewerId,
          target: nodeId,
          sourceHandle: prevSourceHandle,
          targetHandle: 'in',
        });
      }
      for (const dep of deps) {
        edges.push({
          id: `live-edge-live-task-${dep}-to-${nodeId}`,
          source: `live-task-${dep}`,
          target: nodeId,
          sourceHandle: 'out',
          targetHandle: 'in',
        });
      }
      if (!hasDependents.has(taskId)) {
        edges.push({
          id: `live-edge-${nodeId}-to-${reviewerId}`,
          source: nodeId,
          target: reviewerId,
          sourceHandle: 'out',
          targetHandle: 'in',
        });
      }
    });

    if (msTasks.length === 0) {
      edges.push({
        id: `live-edge-${prevReviewerId}-to-${reviewerId}`,
        source: prevReviewerId,
        target: reviewerId,
        sourceHandle: prevSourceHandle,
        targetHandle: 'in',
      });
    }

    const remediation = milestoneRemediation.get(msId);
    const baseMsState = mapRunStatusToExecutionState(ms.status);
    const isFixing = Boolean(remediation?.fixing && baseMsState === 'active');
    // A milestone is RUNNING from its first task and FAILED with any of them, but its review only starts once every task has passed.
    const taskStates = msTasks.map((task) => mapRunStatusToExecutionState(task.status));
    const awaitingTasks = !isFixing && (baseMsState === 'active'
      ? taskStates.some((state) => state !== 'passed')
      : baseMsState === 'failed' && taskStates.includes('failed'));
    if (awaitingTasks) awaitingReviewerIds.add(reviewerId);
    const activeMsRole = isFixing ? (remediation?.fixRole ?? 'critical_executor') : 'milestone_reviewer';
    const choice = options.manual?.[reviewerId];
    const reviewerAssign = isFixing
      ? (remediation?.fixAssign ?? choice?.fix_model ?? byRole.get(activeMsRole))
      : (remediation?.reviewerAssign ?? choice?.review_model ?? byRole.get('milestone_reviewer'));
    const reviewerTiming = awaitingTasks ? undefined : stages.find((stage) => stage.kind === 'milestone' && stage.id === msId);
    const centerY = msTasks.length > 0 ? ((tallest - 1) * LIVE_ROW_GAP) / 2 : 120;
    const reviewerX = baseX + (lastColumn + 1) * LIVE_COLUMN_GAP;
    milestoneX = reviewerX + LIVE_COLUMN_GAP;
    const fixRound = remediation?.round ?? 1;
    const fixSuffix = isFixing
      ? (locale === 'en' ? ` (Fix #${fixRound})` : `（第 ${fixRound} 轮修复）`)
      : '';
    const msLabel = isFixing
      ? `${truncateLabel(`${msId} · ${msTitle}`, Math.max(12, 38 - fixSuffix.length))}${fixSuffix}`
      : truncateLabel(`${msId} · ${msTitle}`, 38);
    const msConfig = nodeConfig(reviewerAssign, reviewerTiming);
    const msPhase = repairView.phases.get(nodeKey('milestone', msId))?.phase;
    const baseConfig = isFixing ? { ...msConfig, fix_round: fixRound } : msConfig;
    nodes.push({
      id: reviewerId,
      type: 'reviewer_node',
      label: msLabel,
      role: activeMsRole,
      position: { x: reviewerX, y: centerY },
      config: msPhase ? { ...(baseConfig ?? {}), repair_phase: msPhase } : baseConfig,
    });
    nodeStates[reviewerId] = isFixing
      ? 'retrying'
      : msPhase === 'human' || msPhase === 'upgrade_restricted'
        ? 'escalated'
        : msPhase === 'review_correction' || msPhase === 'repairing'
          ? 'retrying'
          : msPhase === 'passed'
            ? 'passed'
            : awaitingTasks
              ? 'idle'
              : baseMsState;
    if (baseMsState === 'failed' && !awaitingTasks) failedStatusNodeIds.add(reviewerId);

    prevReviewerId = reviewerId;
    prevSourceHandle = 'approve';
  });

  const gateId = 'live-final-gate';
  const gateAssign = byRole.get('brainstorm_and_final_gate') ?? { provider: 'host_native', model: 'L0' };
  nodes.push({
    id: gateId,
    type: 'human_gate_node',
    label: locale === 'en' ? 'L0 Final Gate' : 'L0 验收并合并',
    role: 'brainstorm_and_final_gate',
    position: { x: milestoneX, y: 120 },
    config: { provider: gateAssign.provider, model: gateAssign.model },
  });
  // A run that waits, pauses or fails during the build has not reached the final gate.
  const atFinalGate = nodeStates[prevReviewerId] === 'passed';
  const failedEarlier = failedStatusNodeIds.size > 0 || Object.values(nodeStates).includes('failed');
  nodeStates[gateId] = runStatus === 'COMPLETED'
    ? 'passed'
    : runStatus === 'READY_FOR_FINAL_GATE' || (runStatus === 'WAITING_HUMAN' && atFinalGate)
      ? 'active'
      : runStatus === 'REJECTED' || (runStatus === 'FAILED' && !failedEarlier)
        ? 'failed'
        : runStatus === 'PAUSED' && atFinalGate
          ? 'retrying'
          : 'idle';

  edges.push({
    id: `live-edge-${prevReviewerId}-to-${gateId}`,
    source: prevReviewerId,
    target: gateId,
    sourceHandle: prevSourceHandle,
    targetHandle: 'in',
  });

  const activeEdgeIds = new Set<string>();
  const traversedEdgeIds = new Set<string>();
  const runState = mapRunStatusToCanvasRunState(runStatus);
  const failedEdgeIds = new Set<string>();
  for (const edge of edges) {
    const src = nodeStates[edge.source] ?? 'idle';
    const tgt = nodeStates[edge.target] ?? 'idle';
    if (src === 'passed' && (tgt !== 'idle' || awaitingReviewerIds.has(edge.target))) {
      traversedEdgeIds.add(edge.id);
    }
    if ((src === 'active' || tgt === 'active' || tgt === 'retrying') && src !== 'idle') {
      activeEdgeIds.add(edge.id);
    }
    if (runState === 'failed' && (tgt === 'failed' || (tgt !== 'passed' && failedStatusNodeIds.has(edge.target)))) {
      failedEdgeIds.add(edge.id);
    }
  }

  return {
    graph: {
      schema_version: '1.0',
      id: LIVE_GRAPH_ID,
      name: locale === 'en' ? `Live Run · ${runId}` : `实时运行 · ${runId}`,
      difficulty: 'live',
      description: locale === 'en'
        ? `Live execution workflow for ${runId} (${runStatus || 'UNKNOWN'}).`
        : `运行 ${runId} 的实时执行工作流图（状态：${runStatus || 'UNKNOWN'}）。`,
      nodes,
      edges,
    },
    nodeStates,
    activeEdgeIds,
    traversedEdgeIds,
    runState,
    failedEdgeIds,
  };
}

export function deriveLiveRoleStates(
  graph: WorkflowGraph,
  snapshot: LiveRunSnapshot | null | undefined,
): Record<string, ExecutionState> {
  const states: Record<string, ExecutionState> = Object.fromEntries(
    graph.nodes.map(({ id }) => [id, 'idle'] as const),
  );
  const run = snapshot?.run;
  if (!snapshot || !run) return states;

  const runStatus = asText(run.status).toUpperCase();
  const isLive = runStatus === 'PLANNING'
    || runStatus === 'RUNNING'
    || runStatus === 'PAUSED'
    || runStatus === 'WAITING_HUMAN'
    || runStatus === 'READY_FOR_FINAL_GATE';
  if (!isLive) return states;

  const activeRoles = new Set<string>();
  const passedRoles = new Set<string>();
  const retryingRoles = new Set<string>();
  let hasActiveTask = false;
  let hasPassedTask = false;

  if (runStatus === 'PLANNING') {
    activeRoles.add('tactical_planner');
  } else if (snapshot.milestones.length > 0 || snapshot.tasks.length > 0) {
    passedRoles.add('tactical_planner');
  }

  for (const task of snapshot.tasks) {
    const role = asText(task.current_role) || asText(task.assignee_role);
    const taskState = mapRunStatusToExecutionState(task.status);
    if (taskState === 'active') {
      hasActiveTask = true;
      if (role) activeRoles.add(role);
    } else if (taskState === 'retrying') {
      hasActiveTask = true;
      if (role) retryingRoles.add(role);
    } else if (taskState === 'passed') {
      hasPassedTask = true;
      if (role) passedRoles.add(role);
    }
  }

  const milestoneRemediation = extractMilestoneRemediation(snapshot.events);
  for (const rem of milestoneRemediation.values()) {
    for (const completedRole of rem.completedFixRoles) {
      passedRoles.add(completedRole);
    }
  }
  snapshot.milestones.forEach((ms, idx) => {
    const msId = asText(ms.id) || `M${idx + 1}`;
    const msState = mapRunStatusToExecutionState(ms.status);
    const rem = milestoneRemediation.get(msId);
    if (msState === 'active') {
      if (rem?.fixing) retryingRoles.add(rem.fixRole ?? 'critical_executor');
      else activeRoles.add('milestone_reviewer');
    } else if (msState === 'passed') {
      passedRoles.add('milestone_reviewer');
    }
  });

  if (runStatus === 'READY_FOR_FINAL_GATE' || runStatus === 'WAITING_HUMAN') {
    activeRoles.add('brainstorm_and_final_gate');
  }

  for (const node of graph.nodes) {
    const role = asText(node.role);
    if (role && activeRoles.has(role)) {
      states[node.id] = 'active';
    } else if (role && retryingRoles.has(role)) {
      states[node.id] = 'retrying';
    } else if (role && passedRoles.has(role)) {
      states[node.id] = 'passed';
    } else if (node.type === 'human_gate_node' && (runStatus === 'READY_FOR_FINAL_GATE' || runStatus === 'WAITING_HUMAN')) {
      states[node.id] = 'active';
    } else if (node.type === 'gate_node' && hasPassedTask && !hasActiveTask) {
      states[node.id] = 'passed';
    } else if (node.type === 'gate_node' && hasActiveTask) {
      states[node.id] = 'active';
    } else if (node.type === 'merge_node' && (runStatus === 'READY_FOR_FINAL_GATE' || runStatus === 'WAITING_HUMAN')) {
      states[node.id] = 'passed';
    }
  }

  return states;
}
