import { hasActiveOverlay } from '../../lib/overlay';
import './GuidedWorkbench.css';
import { openDecisionInbox } from './DecisionInbox';
import { recoveryCopy } from './recoveryCopy';
import { lazy, Suspense, useCallback, useEffect, useId, useImperativeHandle, useLayoutEffect, useMemo, useReducer, useRef, useState } from 'react';
import { useNodesState } from '@xyflow/react';
import {
  ApiError, cliEntryReady, CrossReviewPlanChangedError, type RepairPreviewRequest, type ApiMode, type ApprovalPolicySummary, type BatonApiClient, type CrossReviewSnapshot,
  type FinalizeAction, type PhaseMetric, type GateReceipt, type GuidedSession, type GuidedSessionPatch, type GuidedSessionSnapshot,
  type OpenDecision, type RecommendedLineup, type RoleFallbackWarning, type RunHandoff, type RunLineageFields,
  type RunPanelTraceResponse, type RunSnapshot, type SceneModeResponse, type SceneTable, type StopAndReplanResult, type UpdateRunApprovalPolicyResult,
  type WorkflowLineup, type WorkspaceInfo,
  type NodeModelsResponse, type PutNodeModelRequest,
} from '../../api/client';
import { graphToFlow } from '../../engine/flowAdapter';
import { useLiveClock } from '../../engine/liveClock';
import {
  buildLiveRunGraph, PANEL_SPECIALIST_NODE_PREFIX, projectLiveRunCanvas, type LiveRunGraphView,
} from '../../engine/liveRunGraph';
import { handoffForEdge, relayEdges } from '../../engine/relayHandoffs';
import { MESSAGES, type Locale } from '../../i18n/messages';
import { isRunLimitKey, limitPauseNotice, resumeAllowanceLabel } from '../../i18n/runLimits';
import type { RunAction, RunSyncStatus } from '../../state/runStore';
import type { ExecutionState, LiveRunSnapshot, ProviderQuotaEntry, RunLimits, RunListItem } from '../../types/graph';
import { formatRoute, locationOf, type Route, type RunRoute } from '../../lib/hashRoute';
import {
  hasLandingParams, highlightElement, landingParentLabel, notifyLandingData, registerLanding, resolveDecisionLanding, stripLocationParams,
  type LandingContext, type LandingResult, type ReasonCode,
} from '../../lib/locationLanding';
import { gatesForPreset, isPolicyGateKind, normalizeGates } from '../../policy/approvalPolicy';
import type { LabLineupHandoff } from '../lab/labLineup';
import {
  carryRfcDraft, CrossReviewLaunchContext, crossReviewLaunchReducer, initialCrossReviewLaunch,
  needsCrossReviewConfirmation, useRfcCheckHints,
} from '../inspector/launchWizard';
import { dispatchWorkspaceChanged, sameWorkspace, subscribeWorkspaceChanged, type WorkspaceIdentity } from '../../lib/workspaceEvents';
import { cn } from '../../lib/utils';
import { CanvasWorkspace } from '../CanvasWorkspace';
import type { BatonFlowNode } from '../nodes/BatonNode';
import { TermHost } from '../term/TermHost';
import { BottomDock, type DockAction } from './BottomDock';
import {
  ContextDrawer, DrawerPanel, FailedRunDecisionPanel, NodeHandoffs, RelayNodePanel, RunDecisionPanel, RunHistorySelect, RunOverviewPanel, shortRunId, ShortRunId,
  TaskDecisionPolicyEditor, type DrawerOwner,
} from './ContextDrawer';
import { clearBrainstorm, GuidedBrainstormStep, type GuidedBrainstormApi, type GuidedBrainstormStepProps, type LaunchPayload, type LineupDraft } from './GuidedBrainstormStep';
import { BlueprintReview } from './BlueprintReview';
import { GuidedDecisionDrawer } from './GuidedDecisionDrawer';
import {
  cleanHumanPrompt,
  decisionErrorText,
  decisionReasonNotice,
  hasExplicitOptions,
  optionsFromEvent,
  PLAN_AMENDMENT_OPTIONS,
  toResolveRunRequest,
  type GuidedDecisionContext,
  type GuidedDecisionIssue,
  type GuidedDecisionOption,
} from './GuidedDecisionModal';
import { GuidedFailedBanner } from './GuidedFailedBanner';
import { InspectorPanel } from '../ui/InspectorPanel';
import { Sheet } from '../ui/Sheet';
import { launchReadiness } from './launchReadiness';
import { type LaunchShellSlots, fallbackWarningText, LaunchApprovalContext, type LaunchApprovalFields } from './GuidedLaunchBar';
import { GuidedSetupStep, workspaceReadiness, type SetupReadinessInput, type SetupReadinessReport } from './GuidedSetupStep';
import type { SignOffDeliverable, SignOffSummary } from './GuidedSignOffPanel';
import { useRepairSummary } from './FailureRecoverySection';
import { isCompletedTask, loadSignOffLineage } from './signOffLineage';
import { isStaleRunError, localizeGuidedError } from './guidedErrors';
import { HandoffCard } from './HandoffCard';
import { GateActivity } from './GateActivity';
import { LiveCallOutput } from './LiveCallOutput';
import { NodeDetailDrawer, taskCostReported } from './NodeDetailDrawer';
import { converge, type ReviewSettings } from './reviewSeparation';
import type { LaunchPolicySlotProps } from './LaunchPolicySlot';
import type { ReviewSeparationPreview } from '../../api/client';
import { manualModelDisplay, nodeModelChoice, NodeModelEditor } from './NodeModelEditor';
import { ReadinessCapsule, readinessReasonTexts } from './ReadinessCapsule';
import { activeProviderQuotas, QuotaStatusSection } from './QuotaStatus';
import { isPanelNodeId, readPanelTraceResponse } from './panelTrace';
import { useGuidedSession, type BlueprintDraft, type GuidedSessionSwitchLock } from './useGuidedSession';
import { Badge } from '../ui/badge';
import { MarkdownInline } from '../ui/MarkdownView';

export const GUIDED_STEPS = ['setup', 'brainstorm', 'live', 'signoff'] as const;
export type GuidedStep = (typeof GUIDED_STEPS)[number];
/** The numbered stages on the rail; `setup` is the readiness capsule and its wizard, not a stage. */
export const RAIL_STEPS = ['brainstorm', 'live', 'signoff'] as const satisfies readonly GuidedStep[];

const STAGE_TERMS = {
  blueprint: ['rfc', 'blueprint-card', 'plan-dag', 'specialist-panel', 'budget-profile'],
  live: ['milestone', 'gate', 'waiting-human', 'worktree', 'mechanical-gate', 'ai-review'],
  signoff: ['sign-off', 'final-gate', 'acceptance-criteria', 'battle-report', 'merge', 'rollback'],
} as const;

/** Sign-off is only actionable once the backend accepts `/finalize` (or the run already landed). */
const SIGNOFF_RUN_STATUSES = new Set(['READY_FOR_FINAL_GATE', 'COMPLETED']);
const NO_EVENTS: readonly Record<string, unknown>[] = [];
/** Matches the task node ids produced by `buildLiveRunGraph`. */
const LIVE_TASK_NODE_PREFIX = 'live-task-';
const LIVE_MILESTONE_NODE_PREFIX = 'live-ms-';

/** The step after `step`; sign-off is the last step and stays put. */
export function nextStep(step: GuidedStep): GuidedStep {
  return GUIDED_STEPS[Math.min(GUIDED_STEPS.indexOf(step) + 1, GUIDED_STEPS.length - 1)];
}

/** Step a launched run belongs on, or null while there is no run status yet. */
export function stepFromRun(runStatus: unknown): GuidedStep | null {
  if (typeof runStatus !== 'string' || !runStatus.trim()) return null;
  return SIGNOFF_RUN_STATUSES.has(runStatus.trim().toUpperCase()) ? 'signoff' : 'live';
}

type DockOffer = Omit<DockAction, 'primary'>;

/** The dock's action on Build. A paused or failed run without an offer cannot be moved on from here. */
export function dockActionFor(status: unknown, locale: Locale,
  offers: { resume?: DockOffer; retry?: DockOffer; enterSignOff(): void }): DockOffer | null {
  const { enterSignOff: label, signOffNotReady: disabledReason } = MESSAGES[locale].guided.dock;
  if (stepFromRun(status) === 'signoff') return { label, onAct: offers.enterSignOff };
  switch (status) {
    case 'PENDING': case 'PLANNING': case 'RUNNING': case 'WAITING_HUMAN': return { label, disabledReason, onAct: () => {} };
    case 'PAUSED': return offers.resume ?? null;
    case 'FAILED': return offers.retry ?? null;
    default: return null;
  }
}

/** Task id behind a live canvas node id; milestone, planner and gate nodes return null. */
function findInFlightReview(events: readonly Record<string, unknown>[] | undefined): string | null {
  if (!events?.length) return null;
  const completed = new Set<string>();
  for (const ev of events) {
    if (ev.kind !== 'role_completed') continue;
    const p = ev.payload as Record<string, unknown> | undefined;
    if (typeof p?.call_id === 'string' && p.call_id) completed.add(p.call_id);
  }
  for (let i = events.length - 1; i >= 0; i -= 1) {
    const ev = events[i];
    if (ev.kind !== 'role_invoked') continue;
    const p = ev.payload as Record<string, unknown> | undefined;
    const role = p?.role;
    const cid = p?.call_id;
    if (role !== 'milestone_reviewer' && role !== 'micro_orchestrator' && p?.purpose !== 'review') continue;
    if (typeof cid === 'string' && cid && completed.has(cid)) continue;
    return String(ev.task_id ?? ev.milestone_id ?? p?.target_id ?? 'review');
  }
  return null;
}

export function taskIdFromNodeId(nodeId: string): string | null {
  return nodeId.startsWith(LIVE_TASK_NODE_PREFIX) && nodeId.length > LIVE_TASK_NODE_PREFIX.length
    ? nodeId.slice(LIVE_TASK_NODE_PREFIX.length)
    : null;
}

export const LANDING_IDS = [
  'run.build.overview',
  'run.build.setup',
  'run.build.decision',
  'run.build.failure',
  'run.build.task',
  'run.build.milestone',
  'run.build.export-case',
  'run.signoff.task',
] as const;

/** The page stage a run belongs to, or null until the run reports a status. */
export function landingStageForRun(runStatus: unknown): RunRoute['stage'] | null {
  const step = stepFromRun(runStatus);
  return step === null ? null : step === 'signoff' ? 'signoff' : 'build';
}

/** Addresses are compared without their one-shot sub-location parameters. */
export function landingRouteKey(route: Route | null | undefined): string | null {
  if (!route) return null;
  if (route.view === 'none') return 'none';
  return formatRoute(stripLocationParams(route));
}

interface StageMismatch {
  route: RunRoute;
  dropped: string[];
  reason: 'stage_mismatch';
}

/** Move a run address to the stage the run is really on, keeping only its dock and overlay. */
export function canonicalLandingRoute(route: Route, stage: RunRoute['stage'] | null): StageMismatch | null {
  if (route.view !== 'run' || !stage || route.stage === stage) return null;
  const { dock, overlay, term } = route.params ?? {};
  const canonical: RunRoute = { ...route, stage };
  delete canonical.location;
  delete canonical.params;
  delete canonical.invalidParams;
  if (dock || overlay) {
    canonical.params = { ...(dock && { dock }), ...(overlay && { overlay }),
      ...(overlay === 'glossary' && term && { term }) };
    canonical.location = locationOf(canonical).slice(1).at(-1);
  }
  const dropped = locationOf(route).slice(1).filter((id) =>
    id.startsWith(`run.${route.stage}.`) && !id.startsWith(`run.${route.stage}.dock.`));
  return { route: canonical, dropped, reason: 'stage_mismatch' };
}

export type PanelLanding =
  | { kind: 'overview' }
  | { kind: 'setup' }
  | { kind: 'decision' }
  | { kind: 'failure' }
  | { kind: 'export-case' }
  | { kind: 'unavailable'; reason?: ReasonCode };

/** Resolve a panel against the run: on a FAILED run the decision panel is the failure panel. */
export function panelLandingFor(
  panel: string | undefined,
  runStatus: unknown,
  state: { decisionPending: boolean; failedDecidable: boolean },
): PanelLanding | null {
  switch (panel) {
    case 'overview': return { kind: 'overview' };
    case 'setup': return { kind: 'setup' };
    case 'export-case': return { kind: 'export-case' };
    case 'decision':
    case 'failure': {
      const failed = typeof runStatus === 'string' && runStatus.trim().toUpperCase() === 'FAILED';
      if (failed) return state.failedDecidable
        ? { kind: 'failure' }
        : { kind: 'unavailable', reason: 'only_latest_failure' };
      if (panel === 'failure') return { kind: 'unavailable' };
      return state.decisionPending ? { kind: 'decision' } : { kind: 'unavailable', reason: 'no_decision' };
    }
    default: return null;
  }
}

function asRecord(value: unknown): Record<string, unknown> | null {
  if (typeof value === 'string') {
    try {
      return asRecord(JSON.parse(value));
    } catch {
      return null;
    }
  }
  return typeof value === 'object' && value !== null && !Array.isArray(value)
    ? value as Record<string, unknown>
    : null;
}

function pendingCrossReview(session: GuidedSession | null) {
  const pending = asRecord(session?.workflow.guided_pending_launch);
  if (pending?.mode !== 'panel' || pending.cross_review !== true || typeof pending.launch_request_id !== 'string') return null;
  return { id: pending.launch_request_id, snapshot: pending.cross_review_snapshot as CrossReviewSnapshot | undefined };
}

function pendingApproval(session: GuidedSession | null) {
  const pending = asRecord(session?.workflow.guided_pending_launch);
  if (typeof pending?.launch_request_id !== 'string') return null;
  const raw = pending.approval_policy;
  const id = pending.launch_request_id;
  try {
    const fields: LaunchApprovalFields = raw === undefined ? {} : {
      approval_policy: typeof raw === 'string' ? gatesForPreset(raw) : normalizeGates(raw),
    };
    if (pending.unattended !== undefined) {
      const budget = asRecord(pending.unattended);
      if (typeof budget?.confirmation !== 'string' || !budget.confirmation.trim()) return { id, fields, invalid: true };
      fields.unattended = { ...budget, confirmation: budget.confirmation };
    }
    return { id, fields };
  } catch { return { id, fields: {}, invalid: true }; }
}

function eventPayload(event: Record<string, unknown>): Record<string, unknown> | null {
  return asRecord(event.payload) ?? asRecord(event.payload_json);
}

export interface WaitingDecision {
  /** Changes whenever the backend raises a new decision, so a resolved one does not reopen. */
  key: string;
  taskId: string;
  question: string;
  options: GuidedDecisionOption[];
  context?: GuidedDecisionContext;
  record?: OpenDecision;
}

function buildTaskDecisionContext(snapshot: LiveRunSnapshot, taskId: string): GuidedDecisionContext | undefined {
  const task = snapshot.tasks.find((item) => item.id === taskId);
  const taskEvents = snapshot.events.filter((ev) => ev.task_id === taskId);
  const spec = asRecord(task?.spec_json);
  const review = asRecord(task?.last_review_json);
  const taskTitle = typeof task?.title === 'string' && task.title.trim() ? task.title.trim() : undefined;
  const milestoneId = typeof task?.milestone_id === 'string' && task.milestone_id.trim() ? task.milestone_id.trim() : '';
  const milestone = milestoneId ? snapshot.milestones.find((item) => item.id === milestoneId) : undefined;
  const milestoneTitle = typeof milestone?.title === 'string' && milestone.title.trim() ? milestone.title.trim() : '';
  const milestoneLabel = milestoneId ? (milestoneTitle ? `${milestoneId} · ${milestoneTitle}` : milestoneId) : undefined;

  let gateStatus: 'passed' | 'failed' | null = null;
  let sawPlanAmendment = review?.verdict === 'PLAN_AMENDMENT';
  let sawMergeConflict = false;
  for (const ev of taskEvents) {
    if (ev.kind === 'gate_receipt') {
      const payload = eventPayload(ev);
      if (typeof payload?.passed === 'boolean') gateStatus = payload.passed ? 'passed' : 'failed';
    } else if (ev.kind === 'plan_amendment_requested') {
      sawPlanAmendment = true;
    } else if (ev.kind === 'git_error') {
      sawMergeConflict = true;
    }
  }
  const kind: GuidedDecisionContext['kind'] = sawPlanAmendment
    ? 'plan_amendment'
    : sawMergeConflict
      ? 'merge_conflict'
      : 'general';
  const allowedPaths = Array.isArray(spec?.allowed_paths)
    ? spec.allowed_paths.filter((p): p is string => typeof p === 'string' && p.trim().length > 0)
    : undefined;
  const summary = typeof review?.summary === 'string' && review.summary.trim() ? review.summary.trim() : undefined;
  const issues: GuidedDecisionIssue[] = Array.isArray(review?.blocking_issues)
    ? review.blocking_issues.flatMap((raw) => {
        const row = asRecord(raw);
        const message = typeof row?.message === 'string' ? row.message.trim() : '';
        if (!message) return [];
        const file = typeof row?.file === 'string' && row.file.trim() ? row.file.trim() : undefined;
        const suggestedFix = typeof row?.suggested_fix === 'string' && row.suggested_fix.trim() ? row.suggested_fix.trim() : undefined;
        return [{ ...(file ? { file } : {}), message, ...(suggestedFix ? { suggestedFix } : {}) }];
      })
    : [];

  if (!taskTitle && !milestoneLabel && gateStatus === null && !allowedPaths?.length && !summary && !issues.length && kind === 'general') {
    return undefined;
  }
  return {
    kind,
    ...(taskTitle ? { taskTitle } : {}),
    ...(milestoneLabel ? { milestoneLabel } : {}),
    ...(gateStatus !== null ? { gateStatus } : {}),
    ...(allowedPaths?.length ? { allowedPaths } : {}),
    ...(summary ? { summary } : {}),
    ...(issues.length ? { issues } : {}),
  };
}

/** The latest `waiting_human` attention event after the last human decision. */
function latestWaitingEvent(snapshot: LiveRunSnapshot): Record<string, unknown> | undefined {
  let lastDecisionIdx = -1;
  for (let i = snapshot.events.length - 1; i >= 0; i -= 1) {
    if (snapshot.events[i]?.kind === 'human_decision') {
      lastDecisionIdx = i;
      break;
    }
  }
  return snapshot.events
    .slice(lastDecisionIdx + 1)
    .reverse()
    .find((row) => row.kind === 'human_attention_required' && eventPayload(row)?.category === 'waiting_human');
}

function preferredDecision(snapshot: RunSnapshot, exemptIds?: readonly string[]): OpenDecision | undefined {
  const decisions = snapshot.open_decisions;
  return decisions?.find(({ decision_id }) => exemptIds?.includes(decision_id))
    ?? decisions?.find(({ task_id }) => task_id !== null) ?? decisions?.[0];
}

function typedWaitingEvent(snapshot: RunSnapshot, decision: OpenDecision): Record<string, unknown> | undefined {
  return [...snapshot.events].reverse().find((event) => event.kind === 'waiting_human_decision'
    && eventPayload(event)?.decision_id === decision.decision_id);
}

/**
 * The open human decision of a WAITING_HUMAN run: the latest `waiting_human` attention event,
 * falling back to any task the backend marked WAITING_HUMAN. The resolve endpoint needs a task id,
 * so a decision without one returns null.
 */
export function waitingDecision(snapshot: RunSnapshot | null, selected?: OpenDecision): WaitingDecision | null {
  const run = snapshot?.run;
  if (!snapshot || !run || run.status !== 'WAITING_HUMAN') return null;
  const record = selected ?? preferredDecision(snapshot);
  if (record?.task_id === null) return null;
  const event = record ? typedWaitingEvent(snapshot, record) : latestWaitingEvent(snapshot);
  const waitingTask = snapshot.tasks.find((task) => record ? task.id === record.task_id : task.status === 'WAITING_HUMAN');
  const taskId = record?.task_id ?? (typeof waitingTask?.id === 'string' && waitingTask.id
    ? waitingTask.id
    : typeof event?.task_id === 'string' && event.task_id ? event.task_id : '');
  if (!taskId) return null;
  const prompt = typeof run.human_prompt === 'string' ? run.human_prompt.trim() : '';
  const message = typeof event?.message === 'string' ? event.message.trim() : '';
  const taskError = typeof waitingTask?.last_error === 'string' ? waitingTask.last_error.trim() : '';
  const rawQuestion = record ? message || taskError || prompt : taskError || prompt || message;
  const context = buildTaskDecisionContext(snapshot, taskId);
  const planAmendment = record ? record.decision_kind === 'task_scope_amendment' : context?.kind === 'plan_amendment';
  const options = !hasExplicitOptions(event) && planAmendment
    ? PLAN_AMENDMENT_OPTIONS.map((opt) => ({ ...opt }))
    : optionsFromEvent(event);
  return {
    key: `${String(run.id)}|${taskId}|${record?.decision_id ?? String(event?.id ?? run.updated_at ?? '')}`,
    taskId,
    question: cleanHumanPrompt(rawQuestion, taskId),
    options,
    ...(context ? { context } : {}),
    ...(record ? { record } : {}),
  };
}

export interface RunLevelDecision {
  key: string;
  question: string;
  /** The milestone whose review asks, when the attention event names one. */
  milestoneId: string | null;
  record?: OpenDecision;
}

/**
 * A WAITING_HUMAN run whose decision names no task, for example a milestone review asking to change the plan.
 * It is answered for the whole run (approve lets it continue, reject pauses it).
 */
export function runLevelDecision(snapshot: RunSnapshot | null, selected?: OpenDecision): RunLevelDecision | null {
  const run = snapshot?.run;
  if (!snapshot || !run || run.status !== 'WAITING_HUMAN') return null;
  const record = selected ?? preferredDecision(snapshot);
  if (record ? record.task_id !== null : waitingDecision(snapshot)) return null;
  const event = record ? typedWaitingEvent(snapshot, record) : latestWaitingEvent(snapshot);
  const prompt = typeof run.human_prompt === 'string' ? run.human_prompt.trim() : '';
  const message = typeof event?.message === 'string' ? event.message.trim() : '';
  return {
    key: `${String(run.id)}|run|${record?.decision_id ?? String(event?.id ?? run.updated_at ?? '')}`,
    question: record ? message || prompt : prompt || message,
    milestoneId: record ? record.milestone_id : typeof event?.milestone_id === 'string' ? event.milestone_id : null,
    ...(record ? { record } : {}),
  };
}

/**
 * Sign-off figures from the live snapshot. A task only reaches PASSED after its mechanical
 * verification gate, so passed tasks stand in for passed checks; changed files are the union
 * reported by task events.
 */
export function signOffSummaryFromSnapshot(snapshot: LiveRunSnapshot): SignOffSummary {
  const changed = new Set<string>();
  for (const event of snapshot.events) {
    const files = eventPayload(event)?.changed_files;
    if (Array.isArray(files)) for (const file of files) changed.add(String(file));
  }
  return {
    testsPassed: snapshot.tasks.filter((task) => isCompletedTask(task.status)).length,
    testsTotal: snapshot.tasks.length,
    changedFiles: [...changed],
    reportUrl: '',
  };
}

const MECHANICAL_TASK_LOG = /^(?:Task\s+\S+\s+merged\s+into\s+|Invoking\s+|Completed\s+|\d+\s+file\(s\)\s+changed\b|Gate\s+`|Mechanical\s+(?:verification\s+)?gate\b)/i;
const LEAN_TASK_DESC_PREFIX = /^Implement everything the Master RFC below asks for/i;

function parseJsonObject(value: unknown): Record<string, unknown> | null {
  if (typeof value === 'string') {
    try { return parseJsonObject(JSON.parse(value)); } catch { return null; }
  }
  return typeof value === 'object' && value !== null && !Array.isArray(value)
    ? value as Record<string, unknown> : null;
}

function isLeanFlowRun(events: readonly Record<string, unknown>[]): boolean {
  for (let i = events.length - 1; i >= 0; i -= 1) {
    if (events[i]?.kind !== 'plan_flow_selected') continue;
    return eventPayload(events[i])?.flow === 'lean';
  }
  return false;
}

function cleanDeliverableNote(value: unknown, maxLen = 500): string | null {
  if (typeof value !== 'string') return null;
  const trimmed = value.trim();
  if (!trimmed || MECHANICAL_TASK_LOG.test(trimmed)) return null;
  return trimmed.length <= maxLen ? trimmed : `${trimmed.slice(0, maxLen - 3).trimEnd()}...`;
}

/** Extract concise task deliverable rows from a live run snapshot for beginner-friendly sign-off review. */
export function signOffDeliverablesFromSnapshot(snapshot: LiveRunSnapshot): SignOffDeliverable[] {
  const passedSummaries = new Map<string, string>();
  const eventSummaries = new Map<string, string>();
  for (const event of snapshot.events) {
    const taskId = typeof event.task_id === 'string' ? event.task_id : '';
    if (!taskId) continue;
    const payload = eventPayload(event);
    if (event.kind === 'task_passed') {
      const fromPassed = cleanDeliverableNote(payload?.summary);
      if (fromPassed) passedSummaries.set(taskId, fromPassed);
      continue;
    }
    const note = cleanDeliverableNote(payload?.summary)
      ?? cleanDeliverableNote(payload?.result)
      ?? cleanDeliverableNote(event.message);
    if (note) eventSummaries.set(taskId, note);
  }

  const tasksPerMilestone = new Map<string, number>();
  for (const task of snapshot.tasks) {
    const mid = typeof task.milestone_id === 'string' ? task.milestone_id : '';
    if (mid) tasksPerMilestone.set(mid, (tasksPerMilestone.get(mid) ?? 0) + 1);
  }
  const milestoneReviewSummary = new Map<string, string>();
  for (const ms of snapshot.milestones) {
    const mid = typeof ms.id === 'string' ? ms.id : '';
    const review = parseJsonObject(ms.review_json);
    const note = cleanDeliverableNote(review?.summary);
    if (mid && note) milestoneReviewSummary.set(mid, note);
  }

  return snapshot.tasks.map((task, idx) => {
    const id = typeof task.id === 'string' && task.id ? task.id : `task-${idx + 1}`;
    const title = typeof task.title === 'string' && task.title.trim() ? task.title.trim() : id;
    const status = typeof task.status === 'string' && task.status ? task.status : 'PENDING';
    const mid = typeof task.milestone_id === 'string' ? task.milestone_id : '';
    const taskReview = parseJsonObject(task.last_review_json);
    const spec = parseJsonObject(task.spec_json);
    const rawDesc = typeof spec?.description === 'string' ? spec.description.trim() : '';
    const specDesc = rawDesc && !LEAN_TASK_DESC_PREFIX.test(rawDesc)
      ? cleanDeliverableNote(rawDesc.split(/\n\s*\n/)[0], 260) : null;
    const singleTaskMilestoneNote = mid && tasksPerMilestone.get(mid) === 1
      ? milestoneReviewSummary.get(mid) ?? null : null;

    const rawSummary = cleanDeliverableNote(task.summary)
      ?? passedSummaries.get(id)
      ?? cleanDeliverableNote(taskReview?.summary)
      ?? singleTaskMilestoneNote
      ?? specDesc
      ?? eventSummaries.get(id)
      ?? null;
    const role = typeof task.assignee_role === 'string' ? task.assignee_role : undefined;
    return { id, title, status, ...(role && { role }), ...(rawSummary && { summary: rawSummary }) };
  });
}

function runIdOf(snapshot: LiveRunSnapshot | null): string | null {
  const id = snapshot?.run?.id;
  return typeof id === 'string' ? id : null;
}

/** The server retains extra session fields, so the complete stop result survives a refresh. */
export function replanContextFromSession(session: GuidedSession | null): StopAndReplanResult | null {
  if (!session?.active_run_id) return null;
  const contexts = asRecord(session.brainstorm.replan_contexts);
  const result = readReplanResult(contexts?.[session.active_run_id]);
  return result?.run_id === session.active_run_id ? result : null;
}

function readReplanResult(value: unknown): StopAndReplanResult | null {
  const context = asRecord(value);
  const errors = asRecord(context?.last_errors);
  if (!context || context.ok !== true || context.status !== 'SUPERSEDED'
    || typeof context.run_id !== 'string' || !Array.isArray(context.failed_tasks)
    || !context.failed_tasks.every((task) => typeof task === 'object' && task !== null && !Array.isArray(task))
    || !errors || !Object.values(errors).every((error) => typeof error === 'string') || typeof context.current_sha !== 'string'
    || typeof context.run_summary !== 'string') return null;
  return context as unknown as StopAndReplanResult;
}

function pendingReplanFromSession(session: GuidedSession): { runId: string; result: StopAndReplanResult | null } | null {
  const runId = session.active_run_id;
  if (!runId) return null;
  const pending = asRecord(asRecord(session.replan_pending)?.[runId]);
  if (!pending || pending.run_id !== runId) return null;
  const result = readReplanResult(pending.result);
  return { runId: pending.run_id, result: result?.run_id === pending.run_id ? result : null };
}

/** Launch a stopped parent's revision; recover an already created child after an uncertain response. */
export async function startReplannedRevision(client: BatonApiClient, parentId: string,
  payload: LaunchPayload & LaunchApprovalFields, expectedWorkspace?: WorkspaceIdentity,
  onWarnings?: (warnings: readonly RoleFallbackWarning[]) => void): Promise<string> {
  const pendingKey = (session: GuidedSession) => asRecord(session.workflow.guided_pending_launch)?.launch_request_id;
  const revisionNote = (session: GuidedSession) => {
    const revision = asRecord(session.brainstorm.guided_revision);
    const requested = revision?.run_id === parentId && typeof revision.requested_changes === 'string'
      ? revision.requested_changes.trim() : '';
    // The sign-off page's line notes go last and as compiled, so no rewrite of the blueprint changes them.
    const annotations = revision?.run_id === parentId && typeof revision.line_annotations === 'string'
      ? revision.line_annotations : '';
    return [requested, `Revised blueprint:\n\n${payload.rfc_markdown}`, annotations].filter(Boolean).join('\n\n');
  };
  const latest = await client.getGuidedSession();
  const workspace = latest.workspace;
  if (expectedWorkspace && !sameWorkspace(workspace ?? null, expectedWorkspace)) {
    throw new ApiError(409, 'The workspace changed before the revision could start.', { code: 'WORKSPACE_CHANGED' });
  }
  const revisionClient = workspace ? client.withRunWorkspace(workspace) : client;

  async function recover(session: GuidedSessionSnapshot, candidate?: string): Promise<string | null> {
    if (pendingKey(session) !== payload.launch_request_id) return null;
    if (session.active_run_id !== parentId && session.active_run_id !== candidate) return null;
    const children = candidate ? [candidate] : (await revisionClient.listLineageRuns())
      .filter((run) => run.parent_run_id === parentId).map((run) => run.id);
    if (children.length !== 1) return null;
    const childId = children[0];
    const child = await revisionClient.getLineageRun(childId);
    if (child.run?.id !== childId || child.run.parent_run_id !== parentId) return null;
    const parent = await revisionClient.getLineageRun(parentId);
    const matchingRequest = parent.events.some((event) => event.kind === 'revision_requested'
      && event.message === revisionNote(session) && eventPayload(event)?.revision_run_id === childId);
    if (!matchingRequest) return null;
    if (session.active_run_id === parentId) {
      await client.saveGuidedSession({ active_run_id: childId, active_stage: 'build', open_human_gate: null, open_drawer: null },
        workspace);
    }
    return childId;
  }
  if (latest.active_run_id !== parentId) {
    const child = latest.active_run_id && await recover(latest, latest.active_run_id);
    if (child) return child;
    throw new ApiError(409, 'The active run changed. Refresh the session before continuing.', { code: 'RUN_STALE' });
  }
  if (latest.active_stage !== 'blueprint' || pendingKey(latest) !== payload.launch_request_id
    || replanContextFromSession(latest)?.run_id !== parentId) {
    throw new ApiError(409, 'The revision session changed. Refresh before continuing.', { code: 'RUN_STALE' });
  }
  const note = revisionNote(latest);
  try {
    const result = await (payload.unattended
      ? revisionClient.requestChanges(parentId, note, payload.criterion_bindings, payload.approval_policy,
        { confirmation: payload.unattended.confirmation })
      : payload.approval_policy !== undefined
      ? revisionClient.requestChanges(parentId, note, payload.criterion_bindings, payload.approval_policy)
      : payload.criterion_bindings !== undefined
      ? revisionClient.requestChanges(parentId, note, payload.criterion_bindings)
      : revisionClient.requestChanges(parentId, note));
    if (result.run_id !== parentId || result.status !== 'SUPERSEDED' || !result.revision_run_id) {
      throw new ApiError(409, 'The revision response did not identify the parent and child runs.', { code: 'RUN_STALE' });
    }
    onWarnings?.(result.warnings ?? []);
    return result.revision_run_id;
  } catch (failure) {
    if (failure instanceof ApiError && (failure.code === 'WORKSPACE_CHANGED' || failure.code === 'LAUNCH_PREFLIGHT'
      || failure.unattendedChange === 'UNATTENDED_PREVIEW_CHANGED')) {
      throw failure;
    }
    try {
      const current = await client.getGuidedSession();
      if (workspace && !sameWorkspace(workspace, current.workspace ?? null)) {
        throw new ApiError(409, 'The workspace changed during revision recovery.', { code: 'WORKSPACE_CHANGED' });
      }
      const candidate = failure instanceof ApiError && typeof failure.data?.run_id === 'string'
        ? failure.data.run_id : current.active_run_id !== parentId ? current.active_run_id ?? undefined : undefined;
      const child = await recover(current, candidate);
      if (child) return child;
    } catch (recoveryFailure) {
      if (recoveryFailure instanceof ApiError && recoveryFailure.code === 'WORKSPACE_CHANGED') throw recoveryFailure;
      // Keep the original failure and the saved intent available for retry.
    }
    throw failure;
  }
}

/** Provider ids whose tool is ready but whose scan did not confirm a sign-in. */
export function unverifiedProviderIds(input: SetupReadinessInput | null | undefined): string[] {
  if (!input?.scan) return [];
  const entries = new Map(input.scan.drivers.map((entry) => [entry.id, entry]));
  return [...new Set(input.drivers.flatMap((driver) => {
    const entry = entries.get(driver.id);
    return cliEntryReady(entry) && !(entry?.auth_verified ?? false) ? driver.provider_ids : [];
  }))];
}

/** Non-blocking fallback warnings from a successful launch or revision launch. */
export function LaunchWarningsNotice({ warnings, locale }: {
  warnings: readonly RoleFallbackWarning[]; locale: Locale;
}) {
  if (!warnings.length) return null;
  return (
    <div className="guided-workbench__notice" role="status">
      <div className="min-w-0 break-words">
        <strong>{MESSAGES[locale].guided.m3.launch.fallbackTitle}</strong>
        {warnings.map((entry) => (
          <p key={`${entry.role}|${entry.provider}|${entry.fallback}`}>{fallbackWarningText(entry, locale)}</p>
        ))}
      </div>
    </div>
  );
}

export function formatReplanContext(context: StopAndReplanResult): string {
  const tasks = context.failed_tasks.map((task) => {
    const id = typeof task.id === 'string' ? task.id : '';
    const title = typeof task.title === 'string' ? task.title : '';
    return [id, title].filter(Boolean).join(' — ');
  }).filter(Boolean);
  const errors = Object.entries(context.last_errors).map(([id, error]) => `${id}: ${error}`);
  return [context.run_summary, ...tasks, ...errors, context.current_sha ? `SHA: ${context.current_sha}` : '']
    .filter(Boolean).join('\n');
}

function lineupFromSession(session: GuidedSession): RecommendedLineup | null {
  const saved = asRecord(session.workflow.guided_selected_lineup);
  const savedRoles = asRecord(saved?.roles);
  const savedOverrides = saved?.model_overrides === undefined ? {} : asRecord(saved.model_overrides);
  if ((session.active_run_id === null || session.workflow.guided_selected_run_id === session.active_run_id)
    && saved && typeof saved.ready === 'boolean' && savedRoles && savedOverrides
    && Object.values(savedRoles).every((value) => typeof value === 'string')
    && Object.values(savedOverrides).every((value) => typeof value === 'string')
    && (saved.source === 'cli' || saved.source === 'http' || saved.source === 'mixed')
    && typeof saved.notes_en === 'string' && typeof saved.notes_zh === 'string') {
    return { ...(saved as unknown as RecommendedLineup), ready: false };
  }
  const roles = session.workflow.lineup.roles;
  if (!Object.keys(roles).length && session.active_stage === 'setup') return null;
  // A stored run's team has not been rechecked on this visit; require Setup before launching.
  return { ready: false, roles, model_overrides: session.workflow.lineup.model_overrides, source: 'mixed', notes_en: '', notes_zh: '' };
}

function failureDetail(snapshot: LiveRunSnapshot | null): string | null {
  const summary = snapshot?.run?.summary;
  // Only failed tasks: a passed task can keep the error of an earlier attempt it has since recovered from.
  const errors = snapshot?.tasks.filter((task) => task.status === 'FAILED')
    .map((task) => typeof task.last_error === 'string' ? task.last_error : '').filter(Boolean) ?? [];
  return [typeof summary === 'string' ? summary : '', ...errors].filter(Boolean).join('\n') || null;
}

const noop = () => {};

/** What the Build relay graph has selected; it lives in the workbench only, never in the Pro view. */
export type RelaySelection = { kind: 'node' | 'edge'; id: string };

/** The drawer's one owner: a pending decision, then the selected object, then the run overview. */
export function drawerOwner(decisionPending: boolean, selection: RelaySelection | null): DrawerOwner {
  if (decisionPending) return 'decision';
  if (!selection) return 'overview';
  if (selection.kind === 'edge') return 'handoff';
  return taskIdFromNodeId(selection.id) ? 'task' : 'node';
}

/** Changes only when the steps or lines of the relay graph change, never with their status. */
export function relayStructureKey(view: LiveRunGraphView): string {
  return [...view.graph.nodes.map((node) => node.id), ...view.graph.edges.map((edge) => edge.id)].join('|');
}

/** A milestone in one of these can no longer change its models. */
const CLOSED_MILESTONE_STATUSES = new Set(['PASSED', 'FAILED', 'SKIPPED']);

/** The canvas nodes whose models were chosen by hand, each with what its "Manual" mark says. */
function manualModelMarks(data: NodeModelsResponse, locale: Locale) {
  const marks: Record<string, string> = {};
  const assignments: Record<string, NonNullable<ReturnType<typeof manualModelDisplay>>['models']> = {};
  for (const [prefix, rows] of [[LIVE_TASK_NODE_PREFIX, data.tasks], [LIVE_MILESTONE_NODE_PREFIX, data.milestones]] as const) {
    for (const row of rows) {
      const display = manualModelDisplay(nodeModelChoice(row), data.options, locale);
      if (!display) continue;
      marks[prefix + row.id] = display.title;
      assignments[prefix + row.id] = display.models;
    }
  }
  return { marks, assignments };
}

/**
 * The steps the graph keeps readable: those waiting for the user, then failed ones, then running ones, then the next
 * one to start. Tasks go before the milestone or gate that only mirrors them.
 */
export function canvasFocusIds(view: LiveRunGraphView, waitingNodeIds: readonly string[] = []): string[] {
  const ids = view.graph.nodes.map((node) => node.id);
  const waiting = waitingNodeIds.filter((id) => ids.includes(id));
  if (waiting.length) return waiting;
  const inState = (...states: ExecutionState[]) => {
    const found = ids.filter((id) => states.includes(view.nodeStates[id] ?? 'idle'));
    const tasks = found.filter((id) => taskIdFromNodeId(id));
    return tasks.length ? tasks : found;
  };
  for (const found of [inState('failed'), inState('active', 'retrying', 'escalated')]) if (found.length) return found;
  const next = ids.find((id) => view.nodeStates[id] !== 'passed') ?? ids.at(-1);
  return next ? [next] : [];
}

/** The read-only live relay graph of Build: clicking only selects; nothing here edits the graph. */
export function GuidedLiveCanvas({
  view,
  handoffs,
  selection,
  locale,
  manualModels,
  waitingNodeIds,
  onSelect,
}: {
  view: LiveRunGraphView;
  /** The server's handoff list; null until it has been read. */
  handoffs: readonly RunHandoff[] | null;
  selection: RelaySelection | null;
  locale: Locale;
  /** Node ID to the models chosen by hand for it; those nodes show a "Manual" mark. */
  manualModels?: Readonly<Record<string, string>>;
  /** Nodes with an open human decision, the one shown in the drawer first. */
  waitingNodeIds?: readonly string[];
  onSelect(selection: RelaySelection | null): void;
}) {
  const copy = MESSAGES[locale].guided.relay;
  const flow = useMemo(() => {
    const { nodes, edges } = graphToFlow(projectLiveRunCanvas(view.graph).graph, view.nodeStates);
    const labels = new Map(nodes.map((node) => [node.id, node.data.label]));
    const marked = nodes.map((node): BatonFlowNode => ({
      ...node,
      ariaRole: 'button',
      ariaLabel: `${node.data.label} · ${waitingNodeIds?.includes(node.id) ? copy.waitingForYou : copy.node.states[node.data.state]}`,
      domAttributes: { 'aria-roledescription': copy.nodeRole },
      ...(waitingNodeIds?.includes(node.id) ? { className: 'guided-relay__node--waiting' } : {}),
      data: {
        ...node.data,
        ...(waitingNodeIds?.includes(node.id) ? { waiting_for_user: true } : {}),
        ...(manualModels?.[node.id] ? { manual_models: manualModels[node.id] } : {}),
      },
    }))
      // React Flow renders in array order, so this is also the Tab order: column by column, top to bottom.
      .sort((a, b) => a.position.x - b.position.x || a.position.y - b.position.y);
    const named = edges.map((edge) => ({
      ...edge, ariaLabel: copy.handoffAria(labels.get(edge.source) ?? edge.source, labels.get(edge.target) ?? edge.target),
      domAttributes: { 'aria-roledescription': undefined },
    }));
    return { nodes: marked, ...relayEdges(named, handoffs, view.activeEdgeIds, view.traversedEdgeIds, view.failedEdgeIds) };
  }, [view, handoffs, manualModels, waitingNodeIds, copy]);
  const [nodes, setNodes, onNodesChange] = useNodesState<BatonFlowNode>(flow.nodes);

  useEffect(() => {
    setNodes(flow.nodes);
  }, [setNodes, flow.nodes]);

  const shownNodes = useMemo(() => nodes.map((node) => selection?.kind === 'node' && node.id === selection.id
    ? { ...node, className: cn(node.className, 'guided-relay__node--selected') } : node), [nodes, selection]);
  const shownEdges = useMemo(() => flow.edges.map((edge) => selection?.kind === 'edge' && edge.id === selection.id
    ? { ...edge, className: cn(edge.className, 'guided-relay__edge--selected') } : edge), [flow.edges, selection]);

  return (
    <>
      <CanvasWorkspace
        // The graph grows when the plan arrives; a new set of steps is brought into view again.
        key={relayStructureKey(view)}
        nodes={shownNodes}
        edges={shownEdges}
        onNodesChange={onNodesChange}
        onEdgesChange={noop}
        onConnect={noop}
        onSelectionChange={noop}
        activeEdgeIds={flow.activeEdgeIds}
        traversedEdgeIds={flow.traversedEdgeIds}
        runState={view.runState}
        failedEdgeIds={flow.failedEdgeIds}
        readOnly
        focus={{
          nodeIds: canvasFocusIds(view, waitingNodeIds),
          selectedIds: !selection ? [] : selection.kind === 'node' ? [selection.id]
            : flow.edges.filter((edge) => edge.id === selection.id).flatMap((edge) => [edge.source, edge.target]),
          locateLabel: copy.locate,
        }}
        waitingNodeIds={new Set(waitingNodeIds)}
        onNodeClick={(id) => onSelect({ kind: 'node', id })}
        onEdgeClick={(id) => onSelect({ kind: 'edge', id })}
        onPaneClick={() => onSelect(null)}
      />
      <div className="guided-relay__legend" role="note" aria-label={copy.legendAria}>
        <span className="guided-relay__legend-item">
          <span className="guided-relay__swatch" aria-hidden="true" />{copy.legendRecorded}
        </span>
        <span className="guided-relay__legend-item">
          <span className="guided-relay__swatch guided-relay__swatch--planned" aria-hidden="true" />{copy.legendPlanned}
        </span>
      </div>
    </>
  );
}

/** Owned by the current Studio session. Never serialize these flags into GuidedSession. */
export type FirstUseState = 'loading' | 'first' | 'configured' | 'failed' | 'accepted';

export interface ModelUpgradeSession {
  skipped: ReadonlySet<string>;
  failedDismissals?: ReadonlySet<string>;
  onDismissFailed?(fingerprints: readonly string[]): void;
  onSkip(fingerprints: readonly string[]): void;
}

type PolicyControls = Omit<LaunchPolicySlotProps, 'locale' | 'onToggle'>;

function ReviewConfirmation({ settings, client, slot, render, apply, locale }: {
  settings: ReviewSettings; client: BatonApiClient; slot: PolicyControls; locale: Locale;
  render: (props: PolicyControls) => React.ReactNode; apply: (changes: Record<string, string>) => void;
}) {
  const { policy, workspace, roles } = settings;
  const { subscriptionOnly, disabled } = slot;
  const targets = Object.fromEntries(slot.summary.roles.filter(row => roles.includes(row.role)).map(row => [row.role, row.primary]));
  const key = JSON.stringify([targets, policy, subscriptionOnly, workspace]);
  const [result, setResult] = useState<{ key: string; preview: ReviewSeparationPreview | null }>();
  useEffect(() => {
    if (disabled) return;
    let current = true;
    const lineup: WorkflowLineup = { roles: {}, model_overrides: {} };
    for (const [role, spec] of Object.entries(targets)) {
      lineup.roles[role] = spec.split(':')[0];
      if (spec.includes(':')) lineup.model_overrides[role] = spec;
    }
    void client.previewLaunchReview(lineup, policy, subscriptionOnly, workspace).then(
      preview => { if (current) setResult({ key, preview }); },
      () => { if (current) setResult({ key, preview: null }); },
    );
    return () => { current = false; };
  }, [key, client, disabled]);
  const preview = !disabled && result?.key === key ? result.preview : undefined;
  const next = preview && converge(targets, preview);
  const changes = Object.fromEntries(Object.entries(next ?? {}).filter(([role, spec]) => spec !== targets[role]));
  return <>
    {render({ ...slot, preview, reviewSeparation: policy, legacyProject: settings.legacyProject,
      onConverge: () => apply(changes), convergeDisabledReason: Object.keys(changes).length
        ? null : MESSAGES[locale].launch.reviewSeparation.unresolved })}
    {preview === null && <p role="alert">{MESSAGES[locale].nodeModel.reviewSeparation.previewFailed}</p>}
  </>;
}

export interface GuidedWorkbenchProps extends Omit<LaunchShellSlots, 'policySlot'> {
  policySlot?: GuidedBrainstormStepProps['policySlot'];
  reviewSeparation?: ReviewSettings;
  setReviewSeparation?: React.Dispatch<React.SetStateAction<ReviewSettings | undefined>>;
  subscriptionOnly?: boolean;
  onResetSubscriptionOnly?: () => void;
  /** The app keeps the workbench mounted while the Lab is open. */
  active?: boolean;
  route?: Exclude<Route, { view: 'settings' }> | null;
  /** The address still has a one-shot landing, including on another surface. */
  landingPending?: boolean;
  onRouteChange?: (next: Exclude<Route, { view: 'none' | 'settings' }>, opts: { replace: boolean; state?: unknown }) => void;
  /** The requested run and stage are shown, so this address can be dispatched. */
  onRunLandingReady?: (route: RunRoute) => void;
  labLineup?: (LabLineupHandoff & { token: number }) | null;
  onLabLineupDone?: () => void;
  defaultsVersion?: number;
  providersVersion?: number;
  upgradeSession?: ModelUpgradeSession;
  onOpenProviders?: () => void;
  onOpenExpressionStyle?: () => void;
  resetActionRef?: React.RefObject<(() => Promise<boolean>) | null>;
  lockGuidedSessionRef?: React.RefObject<(() => GuidedSessionSwitchLock) | null>;
  lineupDraftRef?: React.RefObject<LineupDraft | null>;
  followedRunRef?: React.RefObject<{ runId: string; stage: 'build' | 'signoff' } | null>;
  onPaletteTargetsChange?: () => void;
  locale: Locale;
  /** The app's local API client; every guided step talks to the Studio server through it. */
  client: BatonApiClient;
  /** Run reads opened from an assistant link use the verified workspace. */
  runClient?: BatonApiClient;
  runWorkspace?: WorkspaceIdentity & Pick<WorkspaceInfo, 'workspace_key'>;
  /** Resolved client mode (`null` while `/api/health` initialization is still running). */
  apiMode?: ApiMode | null;
  /** Reports the identity captured with the workbench's session snapshot. */
  onWorkspaceLoaded?(workspace: WorkspaceIdentity): void;
  /** The app's live run snapshot (SSE-driven). Only the run launched here is shown. */
  liveSnapshot: RunSnapshot | null;
  /** Asks the app to follow (and refetch) this run: after launch and after a sign-off action. */
  onFollowRun(runId: string): void;
  /** Dismisses stale app-level alerts when the user starts a fresh guided session. */
  onResetSession?: () => void;
  /** Opens the place where the project budget is changed (linked from the launch confirmation). */
  onOpenBudget?: () => void;
  /** Model pricing lives with the per-device data in Settings. */
  onOpenPricing?: () => void;
  sceneTable?: SceneTable | null;
  onSceneModeUpdated?(sceneMode: SceneModeResponse): void;
  onOpenSceneSettings?: () => void;
  /** From the run store; each control below shows only when its value or callback is given. */
  recentRuns?: readonly (RunListItem & Partial<Pick<RunLineageFields, 'parent_run_id'>>)[];
  syncStatus?: RunSyncStatus;
  reconnecting?: boolean;
  /** The ticking clock of an active run (seconds, server time). */
  liveNowSec?: number;
  controlsBusy?: boolean;
  /** Opens another run from the run history without following it and without touching the session. */
  onSelectRun?: (runId: string) => void;
  /** Controlled notification whenever the selected task node changes (null when cleared). */
  onSelectedTaskChange?: (runId: string | null, taskId: string | null) => void;
  /** Pause, resume, approve or reject the named run; resolves true once the server took it. */
  onChangeRun?: (runId: string, action: RunAction, note?: string) => Promise<boolean>;
  onRunArchivedChange?: () => void;
  onToast?: (message: string, kind?: 'ok' | 'err') => void;
}

/** Guided Mode shell: Workspace → Blueprint → Build (live canvas) → Sign-Off. */
const GuidedSignOffPanel = lazy(() => import('./GuidedSignOffPanel').then(({ GuidedSignOffPanel }) => ({ default: GuidedSignOffPanel })));
const RecoveryDialog = lazy(() => import('./RecoveryDialog'));
const ExportCaseModal = lazy(() => import('../transfer/ExportCaseModal').then(({ ExportCaseModal }) => ({ default: ExportCaseModal })));

/** Retries a pending landing once the lazy content beside it is on screen. */
function LandingReady() {
  useEffect(() => { queueMicrotask(notifyLandingData); }, []);
  return null;
}

export function useGuidedWorkbenchView({ sceneOffer, policySlot, reviewSeparation, setReviewSeparation, subscriptionOnly, onResetSubscriptionOnly, active = true, locale, client, runClient = client, runWorkspace, apiMode, liveSnapshot, onFollowRun, onResetSession,
  onOpenBudget, onOpenPricing, sceneTable, onSceneModeUpdated, onOpenSceneSettings, recentRuns, syncStatus, reconnecting, liveNowSec, controlsBusy, onSelectRun, onChangeRun,
  onRunArchivedChange, onToast, route, landingPending = Boolean(route && hasLandingParams(route)), onRouteChange, onRunLandingReady,
  labLineup, onLabLineupDone, defaultsVersion, providersVersion = 0,
  onOpenProviders, onOpenExpressionStyle, resetActionRef, lockGuidedSessionRef, lineupDraftRef, followedRunRef,
  onPaletteTargetsChange, onWorkspaceLoaded, onSelectedTaskChange }: GuidedWorkbenchProps, draftRecovery?: Map<string, BlueprintDraft>,
  upgradeSession?: ModelUpgradeSession) {
  const copy = MESSAGES[locale].guided;
  const [step, setStep] = useState<GuidedStep>('setup');
  const [firstUse, setFirstUse] = useState<FirstUseState>('loading');
  const [editorRequested, setEditorRequested] = useState(false);
  const reportFirstUse = useCallback((state: 'first' | 'configured' | 'failed') => {
    setFirstUse(previous => previous === 'accepted' ? previous : state);
  }, []);
  const [lineup, setLineup] = useState<RecommendedLineup | null>(null);
  const [runId, setRunId] = useState<string | null>(null);
  // An older run opened from the run history; the current run stays the session's `active_run_id` (runId).
  const [viewedRunId, setViewedRunId] = useState<string | null>(null);
  const pendingRouteRunRef = useRef<string | null>(null);
  const handledRouteKey = useRef<string | null>(null);
  const workbenchRef = useRef<HTMLDivElement>(null);
  const landingHandler = useRef<(context: LandingContext) => LandingResult>(() => 'pending');
  // Undefined until the first hydrated route. A later launch from Blueprint (null) pushes a history entry.
  const prevShownRunIdRef = useRef<string | null | undefined>(undefined);
  const [caseExportRunId, setCaseExportRunId] = useState<string | null>(null);
  // An earlier stage of the shown run opened from the rail (or by the Blueprint address): looking only.
  const [lookBack, setLookBack] = useState<{ runId: string; step: 'brainstorm' | 'live' } | null>(null);
  const viewingOther = viewedRunId !== null;
  const shownRunId = viewedRunId ?? runId;
  const [signOffTask, setSignOffTask] = useState<{ runId: string; taskId: string } | null>(null);
  const signOffTaskId = signOffTask && signOffTask.runId === shownRunId ? signOffTask.taskId : null;
  const [selection, setSelection] = useState<RelaySelection | null>(null);
  const [focusProposalId, setFocusProposalId] = useState<string | null>(null);
  const [panelTrace, setPanelTrace] = useState<{
    key: string;
    status: 'loading' | 'ready' | 'error';
    data?: RunPanelTraceResponse;
  } | null>(null);
  const panelTraceCache = useRef(new Map<string, {
    key: string;
    status: 'ready' | 'error';
    data?: RunPanelTraceResponse;
  }>());
  const detailTaskId = selection?.kind === 'node' ? taskIdFromNodeId(selection.id) : null;
  useEffect(() => {
    onSelectedTaskChange?.(shownRunId ?? null, detailTaskId);
  }, [detailTaskId, shownRunId, onSelectedTaskChange]);
  const [handoffs, setHandoffs] = useState<{ runId: string; list: RunHandoff[]; receipts: GateReceipt[] } | null>(null);
  const [handoffsFailed, setHandoffsFailed] = useState(false);
  const [handoffsAttempt, setHandoffsAttempt] = useState(0);
  const [resolvedDecisionKey, setResolvedDecisionKey] = useState<string | null>(null);
  const [approvalUpdate, setApprovalUpdate] = useState<{ runId: string; result: UpdateRunApprovalPolicyResult }>();
  const [lastSignOff, setLastSignOff] = useState<{ runId: string; action: FinalizeAction } | null>(null);
  const [resumeBusy, setResumeBusy] = useState(false);
  // The workbench is keyed by workspace: once unmounted, a pending request must not
  // follow its old run in the App-level run store, which now serves another workspace.
  const mounted = useRef(true);
  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; };
  }, []);
  const [resumeError, setResumeError] = useState<string | null>(null);
  const [projectLimits, setProjectLimits] = useState<RunLimits | null>(null);
  const [projectPolicy, setProjectPolicy] = useState<Pick<GuidedBrainstormStepProps, 'subscriptionOnly' | 'fallbacks' | 'billingKinds'>>({});
  const [projectApprovalPolicy, setProjectApprovalPolicy] = useState<ApprovalPolicySummary | null>(null);
  const [workspacePath, setWorkspacePath] = useState<string | null>(null);
  /** The workspace info read behind `workspacePath`; its `config_is_default` reaches the launch bar. */
  const [workspaceInfo, setWorkspaceInfo] = useState<WorkspaceInfo | null>(null);
  const [workspaceGeneration, setWorkspaceGeneration] = useState(0);
  const [blueprintPanel, setBlueprintPanel] = useState<HTMLDivElement | null>(null);
  const [restoredDraftVersion, setRestoredDraftVersion] = useState(0);
  const [carriedDraft, setCarriedDraft] = useState<ReturnType<typeof carryRfcDraft>>();
  const mode = apiMode === undefined ? client.mode : apiMode;
  const hints = useRfcCheckHints(client, workspacePath, active && mode !== null && mode !== 'demo' ? blueprintPanel : null);
  const [sessionAttempt, setSessionAttempt] = useState(0);
  // The shared client starts in demo mode until App's health check finishes.
  // Recreate the session adapter when that mode changes so an early failed read is retried.
  const sessionApi = useMemo(() => ({
    getGuidedSession: () => client.getGuidedSession(),
    saveGuidedSession: (...args: Parameters<BatonApiClient['saveGuidedSession']>) => client.saveGuidedSession(...args),
    resetGuidedSession: (workspace?: WorkspaceIdentity) => client.resetGuidedSession(workspace),
  }), [client, apiMode, sessionAttempt]);
  const preserveDraft = useCallback(({ path }: WorkspaceIdentity, draft: BlueprintDraft) => {
    draftRecovery?.set(path, { ...draftRecovery.get(path), ...draft });
  }, [draftRecovery]);
  const guidedSession = useGuidedSession(sessionApi, undefined, preserveDraft);
  const { session, workspace: loadedWorkspace, save: rawSaveSession, flush: flushSession } = guidedSession;
  const recoveredDraft = loadedWorkspace && draftRecovery?.get(loadedWorkspace.path);
  const canRestoreDraft = recoveredDraft && session
    && Object.entries(recoveredDraft).some(([key, value]) => session.brainstorm[key] !== value);
  useEffect(() => {
    if (loadedWorkspace && recoveredDraft && session && !canRestoreDraft) draftRecovery?.delete(loadedWorkspace.path);
  }, [canRestoreDraft, draftRecovery, loadedWorkspace, recoveredDraft, session]);
  useEffect(() => {
    if (loadedWorkspace) onWorkspaceLoaded?.(loadedWorkspace);
  }, [loadedWorkspace, onWorkspaceLoaded]);
  const switchingWorkspace = useRef(false);
  const [workspaceSwitchPending, setWorkspaceSwitchPending] = useState(false);
  const [crossReview, dispatchCrossReview] = useReducer(crossReviewLaunchReducer, initialCrossReviewLaunch);
  const acceptedCrossReview = crossReview.confirmation.enabled ? crossReview.confirmation.snapshot : null;
  const awaitingCrossReview = needsCrossReviewConfirmation(crossReview);
  const launchApproval = useRef<LaunchApprovalFields | undefined>(undefined);
  const [previewConflict, setPreviewConflict] = useState<ApiError>();
  const localDraft = useRef<LineupDraft | null>(null);
  const draft = lineupDraftRef ?? localDraft;
  const [labApplied, setLabApplied] = useState(false);
  const [adjustment, setAdjustment] = useState<GuidedWorkbenchProps['labLineup']>();
  const review = reviewSeparation && (!loadedWorkspace || sameWorkspace(reviewSeparation.workspace, loadedWorkspace))
    ? reviewSeparation : undefined;
  const saveBlueprint = useCallback((patch: GuidedSessionPatch) => {
    if (switchingWorkspace.current) return;
    const pending = asRecord(patch.workflow?.guided_pending_launch);
    if (!pending) { rawSaveSession(patch); return; }
    // Freeze the confirmed choices in the existing idempotent launch record before dispatch.
    rawSaveSession({ ...patch, workflow: { ...patch.workflow, guided_pending_launch: JSON.stringify({
      ...pending, ...launchApproval.current, locale,
      ...(review && { review_separation: review.policy }),
      ...(pending.mode === 'panel' && acceptedCrossReview ? {
        cross_review: true, cross_review_snapshot: acceptedCrossReview,
      } : {}),
    }) } });
    launchApproval.current = undefined;
  }, [rawSaveSession, acceptedCrossReview, locale, review]);
  const appliedCarryToken = session?.brainstorm.guided_carried_draft_token;
  useEffect(() => {
    if (carriedDraft && carriedDraft.token === appliedCarryToken) setCarriedDraft(undefined);
  }, [appliedCarryToken, carriedDraft]);
  const restoredSession = useRef(false);
  const stopInFlight = useRef(false);
  const resetInFlight = useRef(false);
  const [confirmingStop, setConfirmingStop] = useState(false);
  const [stopBusy, setStopBusy] = useState(false);
  const [stopPending, setStopPending] = useState(false);
  const [stopError, setStopError] = useState<string | null>(null);
  const [launchWarnings, setLaunchWarnings] = useState<{ runId: string; entries: readonly RoleFallbackWarning[] } | null>(null);
  const [staleRunId, setStaleRunId] = useState<string | null>(null);
  const [settling, setSettling] = useState<StopAndReplanResult | null>(null);
  const [findingCurrent, setFindingCurrent] = useState(false);
  const [confirmReset, setConfirmReset] = useState(false);
  const [resetBusy, setResetBusy] = useState(false);
  const saveSession = useCallback((patch: Parameters<typeof rawSaveSession>[0]) => {
    if (switchingWorkspace.current || resetInFlight.current || guidedSession.canSave === false) return;
    rawSaveSession(patch);
  }, [rawSaveSession, guidedSession.canSave]);
  const [resetError, setResetError] = useState<string | null>(null);
  const [childBusy, setChildBusy] = useState(false);
  const [archiveBusy, setArchiveBusy] = useState(false);
  const archiveInFlight = useRef(false);
  const hasSession = session !== null;
  useImperativeHandle(lockGuidedSessionRef, () => () => {
    if (switchingWorkspace.current || resetInFlight.current || stopInFlight.current || childBusy) {
      throw new Error('A workbench operation is already in progress');
    }
    switchingWorkspace.current = true;
    setWorkspaceSwitchPending(true);
    return {
      async flush() { if (hasSession) await flushSession(); },
      release: () => {
        switchingWorkspace.current = false;
        setWorkspaceSwitchPending(false);
      },
    };
  }, [childBusy, flushSession, hasSession]);
  const [setupReport, setSetupReport] = useState<SetupReadinessReport | null>(null);
  const [setupOpen, setSetupOpen] = useState(false);
  const [recheckFailed, setRecheckFailed] = useState(false);
  const entryChecked = useRef(false);
  // Older hosts may still return a workspace without a generation.
  const handleWorkspaceChanged = useCallback((path: string) => {
    restoredSession.current = false;
    entryChecked.current = false;
    setSetupOpen(false);
    setWorkspacePath(path);
    setWorkspaceInfo(null);
    setWorkspaceGeneration((generation) => generation + 1);
    setCarriedDraft(undefined);
    setLineup(null);
    setFirstUse('loading');
    setEditorRequested(false);
    setRunId(null);
    setLaunchWarnings(null);
    setViewedRunId(null);
    setStep('setup');
  }, []);
  const checkedVersion = useRef(providersVersion);
  useEffect(() => {
    if (!setupReport || checkedVersion.current === providersVersion) return;
    checkedVersion.current = providersVersion;
    void setupReport.recheck().then((fresh) => setRecheckFailed(fresh === null));
  }, [providersVersion, setupReport]);
  const reportSetup = useCallback((report: SetupReadinessReport) => setSetupReport(report), []);
  const [healthQuotas, setHealthQuotas] = useState<ProviderQuotaEntry[]>(() => (
    apiMode !== 'demo' && typeof client?.cachedQuotas === 'function' ? client.cachedQuotas() : []
  ));
  useEffect(() => {
    if (apiMode === 'demo') {
      setHealthQuotas([]);
      return;
    }
    if (typeof client?.cachedQuotas === 'function') {
      setHealthQuotas(client.cachedQuotas());
    }
  }, [apiMode, client, workspaceGeneration]);

  // Only the shown run's own snapshot is shown; another run's snapshot never stands in for it.
  const snapshot = shownRunId && runIdOf(liveSnapshot) === shownRunId ? liveSnapshot : null;
  const repairSummary = useRepairSummary(shownRunId, snapshot?.events ?? NO_EVENTS, runClient);
  const topQuotas = snapshot ? snapshot.quotas : healthQuotas;
  const hasActiveTopQuotas = activeProviderQuotas(topQuotas, Math.floor(Date.now() / 1000)).length > 0;
  const localQuotaClock = useLiveClock(liveNowSec === undefined && hasActiveTopQuotas, snapshot?.telemetry?.server_now);
  const quotaNowSec = liveNowSec ?? localQuotaClock;
  const limitPause = snapshot?.telemetry?.limit_state?.limit_pause ?? null;
  const limitsCopy = copy.limits;
  const phase = snapshot?.run?.status === 'PAUSED' && limitPause ? snapshot.unattended : undefined;
  const reached = phase ? (Object.keys(phase.limits) as PhaseMetric[]).filter(key => phase.remaining[key] === 0) : [];
  const limitNotice = limitPause ? limitPauseNotice(limitPause, locale) ?? limitPause.message : null;
  const resumeLabel = limitPause && isRunLimitKey(limitPause.limit)
    ? resumeAllowanceLabel(limitPause, projectLimits, locale)
    : copy.workbench.resumeRun;


  const stale = Boolean(!viewingOther && runId
    && (staleRunId === runId || (snapshot?.run?.status === 'SUPERSEDED' && !stopBusy && !stopPending)));
  // Once a run exists its status decides between Build and Sign-Off (a revision re-enters Build).
  const shownStatus = snapshot?.run?.status ?? recentRuns?.find((item) => item.id === shownRunId)?.status;
  const shownArchivedAt = snapshot?.run?.archived_at ?? recentRuns?.find((item) => item.id === shownRunId)?.archived_at ?? null;
  const isArchived = shownArchivedAt != null;
  const archiveReason = typeof snapshot?.run?.archive_reason === 'string' && snapshot.run.archive_reason.trim()
    ? snapshot.run.archive_reason.trim() : null;
  const canArchive = Boolean(
    !isArchived && !stale && shownRunId && snapshot?.run
    && ['WAITING_HUMAN', 'PAUSED', 'READY_FOR_FINAL_GATE', 'FAILED'].includes(String(shownStatus ?? ''))
    && typeof runClient.archiveRun === 'function',
  );
  const actualStage = landingStageForRun(shownStatus);
  const shownRunRoute = route?.view === 'run' && route.runId === shownRunId ? route : null;
  const runLandingRequested = Boolean(shownRunRoute && !shownRunRoute.invalidParams && hasLandingParams(shownRunRoute));
  // A paused final gate still has its resume page on a plain Sign-Off address.
  const pausedAtSignOff = shownStatus === 'PAUSED' && (shownRunRoute
    ? shownRunRoute.stage === 'signoff' && !runLandingRequested
    : !viewingOther && session?.active_stage === 'signoff');
  const statusStep = pausedAtSignOff ? 'signoff' : stepFromRun(shownStatus);
  const runStep: GuidedStep = viewingOther
    ? statusStep ?? 'live'
    : runId ? (stopBusy || stopPending || stale ? 'live'
      : statusStep ?? (session?.active_stage === 'signoff' ? 'signoff' : 'live')) : step;
  const lookBackStep = lookBack && lookBack.runId === shownRunId
    && GUIDED_STEPS.indexOf(lookBack.step) < GUIDED_STEPS.indexOf(runStep) ? lookBack.step : null;
  // The blueprint covers the run's own stage, which stays mounted under it with whatever was typed there.
  const blueprintReview = lookBackStep === 'brainstorm';
  const shownStep = lookBackStep === 'live' ? 'live' : runStep;
  const launchNotice = launchWarnings?.runId === shownRunId
    ? <LaunchWarningsNotice warnings={launchWarnings.entries} locale={locale} /> : null;
  const hasSnapshot = snapshot !== null;
  const stageMismatch = useMemo(() => hasSnapshot && runLandingRequested && shownRunRoute
    ? canonicalLandingRoute(shownRunRoute, actualStage) : null,
  [hasSnapshot, runLandingRequested, shownRunRoute, actualStage]);
  useEffect(() => {
    if (!active || shownStep !== 'brainstorm' || mode !== 'local' || typeof client.getRolesConfig !== 'function') return;
    let current = true;
    void client.getRolesConfig().then(
      (config) => {
        if (!current) return;
        const workspace = config.workspace ?? loadedWorkspace;
        const policy = config.policies?.review_separation;
        setReviewSeparation?.(workspace && policy ? {
          workspace, policy, legacyProject: config.policies?.review_separation_defaulted === true,
          roles: Object.keys(config.roles),
        } : undefined);
        setProjectApprovalPolicy(config.policies?.approval_policy ?? null);
        setProjectPolicy({
          subscriptionOnly: config.policies?.subscription_only,
          billingKinds: Object.fromEntries(Object.entries(config.providers ?? {}).flatMap(([name, provider]) => {
            const kind = 'billing_kind' in provider ? provider.billing_kind : undefined;
            return kind === 'metered' || kind === 'subscription' ? [[name, kind] as const] : [];
          })),
          fallbacks: Object.fromEntries(Object.entries(config.roles ?? {}).map(([role, entry]) => [role, entry.fallback])),
        });
      },
      () => { if (current) { setProjectApprovalPolicy(null); setProjectPolicy({}); } },
    );
    return () => { current = false; };
  }, [active, client, defaultsVersion, mode, shownStep, workspaceGeneration, loadedWorkspace, setReviewSeparation]);
  const followedStatus = recentRuns?.find((item) => item.id === runId)?.status;
  const followedStep = viewingOther && runId !== null
    ? (followedStatus === 'PAUSED' && session?.active_stage === 'signoff'
      ? 'signoff'
      : stepFromRun(followedStatus) ?? (session?.active_stage === 'signoff' ? 'signoff' : 'live'))
    : runStep;
  const followedStage = followedStep === 'signoff' ? 'signoff' : 'build';
  useLayoutEffect(() => {
    if (followedRunRef) followedRunRef.current = runId === null ? null : { runId, stage: followedStage };
  }, [followedRunRef, runId, followedStage]);
  const liveHintId = useId();
  const hasDock = (shownStep === 'live' || shownStep === 'signoff') && !!shownRunId && !!snapshot;
  // An already-open palette must also see changes that arrive after App rendered.
  useEffect(() => { onPaletteTargetsChange?.(); }, [runId, followedStage, hasDock, onPaletteTargetsChange]);
  // Readiness is shown on the capsule and only ever blocks launching; it never changes the stage.
  const [effectiveLaunchState, setEffectiveLaunchState] = useState<{
    providers: readonly string[]; customized: boolean; hasPendingLaunch: boolean;
  } | null>(null);
  const team = session && Object.keys(session.workflow.lineup.roles).length ? session.workflow.lineup.roles : lineup?.roles ?? null;
  // A ready tool without an auth check still counts as ready, but its sign-in is unverified.
  const setupInput = setupReport?.input;
  const authUnverified = useMemo(() => unverifiedProviderIds(setupInput), [setupInput]);
  const readiness = setupReport ? workspaceReadiness(setupReport.input, team) : null;
  const checkFailed = recheckFailed || (setupReport !== null && readiness === null && !setupReport.checking);
  const requiredProviders = effectiveLaunchState
    ? effectiveLaunchState.providers
    : Object.values(team && Object.keys(team).length ? team : setupInput?.recommended?.roles ?? {});
  const blueprintCustomized = shownStep === 'brainstorm' && session?.workflow.lineup.customized === true;
  const firstUseLaunchBlocked = shownStep === 'brainstorm'
    && firstUse === 'first'
    && !(effectiveLaunchState?.customized ?? blueprintCustomized)
    && !effectiveLaunchState?.hasPendingLaunch;
  const launchResult = launchReadiness({
    readiness, failed: checkFailed, checking: setupReport?.checking ?? true,
    quotas: topQuotas, nowSec: quotaNowSec,
    requiredProviders,
    blockingReasons: firstUseLaunchBlocked ? [copy.m3.lineup.firstUse.blocked] : undefined,
  });
  const setupMounted = Boolean(session || apiMode === 'demo' || (apiMode === undefined && !guidedSession.loading));
  // A ready workspace still needs the wizard while the first team awaits consent.
  const advancing = readiness?.state === 'ready' && !checkFailed && Boolean(session) && !guidedSession.error;
  const needsSetup = shownStep === 'setup' && (readiness !== null || checkFailed) && (!advancing || firstUse === 'first');
  const setupShown = active && setupOpen;
  const launchActive = active && shownStep === 'brainstorm' && !setupShown;
  // Capture the visit before preflight and persistence, even if startRun is called after a page switch.
  const launchVisit = useMemo(() => ({ launchActive, workspaceGeneration }), [launchActive, workspaceGeneration]);
  const currentVisit = useRef(launchVisit);
  useLayoutEffect(() => { currentVisit.current = launchVisit; }, [launchVisit]);
  const launchBlock = checkFailed || readiness?.state === 'blocked'
    ? readinessReasonTexts(readiness, checkFailed, locale).join(locale === 'zh' ? '；' : '; ') : null;
  const checkBeforeLaunch = setupReport ? async (launchTeam: WorkflowLineup): Promise<boolean> => {
    const fresh = await setupReport.recheck();
    setRecheckFailed(fresh === null);
    const verdict = fresh ? workspaceReadiness(fresh, launchTeam.roles) : null;
    return verdict !== null && verdict.state !== 'blocked';
  } : undefined;

  const hydratingSession = Boolean(session && !restoredSession.current);
  useEffect(() => {
    if (!session) { restoredSession.current = false; return; }
    if (restoredSession.current) return;
    restoredSession.current = true;
    const restoredLineup = lineupFromSession(session);
    if (restoredLineup) setLineup(restoredLineup);
    const loadedPath = loadedWorkspace?.path ?? session.workspace_path;
    if (loadedPath) setWorkspacePath(loadedPath);
    const pending = pendingReplanFromSession(session);
    if (pending && pending.runId === session.active_run_id) {
      setRunId(pending.runId);
      setStopPending(true);
      if (pending.result) {
        stopInFlight.current = true;
        setStopBusy(true);
        setSettling(pending.result);
      }
      if (route?.view !== 'run' || !onSelectRun) onFollowRun(pending.runId);
    } else if ((session.active_stage === 'build' || session.active_stage === 'signoff') && session.active_run_id) {
      setRunId(session.active_run_id);
      if (session.open_drawer?.run_id === session.active_run_id) {
        setSelection({ kind: 'node', id: `${LIVE_TASK_NODE_PREFIX}${session.open_drawer.task_id}` });
      }
      if (route?.view !== 'run' || !onSelectRun) onFollowRun(session.active_run_id);
    } else {
      setStep(session.active_stage === 'blueprint' && restoredLineup ? 'brainstorm' : 'setup');
    }
  }, [session, loadedWorkspace, onFollowRun, workspaceGeneration]);

  useEffect(() => {
    // The session's workspace identity carries the path only, and the launch bar also needs to know
    // whether the project still runs on the default config, so this read also serves modern hosts.
    if ((shownStep !== 'signoff' && shownStep !== 'brainstorm') || typeof client.getWorkspaceInfo !== 'function') return;
    let active = true;
    client.getWorkspaceInfo()
      .then((info) => {
        if (!active || !info?.path) return;
        setWorkspaceInfo(info);
        setWorkspacePath(info.path);
      })
      .catch(() => {});
    return () => { active = false; };
  }, [client, loadedWorkspace, shownStep]);

  // A scan or folder read that came back clears an earlier failed check.
  useEffect(() => { setRecheckFailed(false); }, [setupReport?.input.scan, setupReport?.input.workspace]);

  useLayoutEffect(() => {
    setSetupOpen(false);
    setConfirmReset(false);
    if (!active) entryChecked.current = true;
  }, [active, shownStep, workspaceGeneration]);
  useEffect(() => {
    if (entryChecked.current || (readiness === null && !checkFailed)) return;
    entryChecked.current = true;
    const workspaceIssue = readiness?.reasons.some(({ code }) => code === 'no_git' || code === 'no_commits');
    if (active && !runId && shownStep === 'brainstorm' && (checkFailed || workspaceIssue)
      && !landingPending && !hasActiveOverlay()) setSetupOpen(true);
  }, [active, readiness, checkFailed, runId, shownStep]);
  // Only a new setup requirement opens the wizard. Returning to the page does not.
  useEffect(() => {
    if (needsSetup && active && !landingPending && !hasActiveOverlay()) setSetupOpen(true);
  }, [needsSetup]);
  useLayoutEffect(() => {
    if (!launchActive && crossReview.confirmation.status === 'confirming') dispatchCrossReview({ type: 'cancel' });
  }, [launchActive, crossReview.confirmation.status]);
  const savedPolicy = approvalUpdate?.runId === shownRunId ? approvalUpdate.result : undefined;
  const snapshotVersion = snapshot?.approval_policy?.version ?? 0;
  const newerPolicy = savedPolicy && savedPolicy.version > snapshotVersion ? savedPolicy : undefined;
  const policySnapshot = snapshot && newerPolicy
    ? { ...snapshot, approval_policy: newerPolicy, open_decisions: newerPolicy.open_decisions } : snapshot;
  const policy = policySnapshot?.approval_policy;
  const target = resolveDecisionLanding(shownRunRoute, {
    workspaceKey: runWorkspace?.workspace_key ?? workspaceInfo?.workspace_key ?? '',
    generation: runWorkspace?.generation ?? workspaceInfo?.generation,
    runId: shownRunId ?? '', decisions: policySnapshot?.open_decisions ?? [], policyVersion: policy?.version,
  });
  const openDecisions = target ? target.status === 'ok' ? [target.decision] : [] : policySnapshot?.open_decisions;
  // A reloaded tab can recover exemptions from the current gates and still-open decisions.
  const previewIds = savedPolicy?.version === policy?.version ? savedPolicy?.newly_exempt_decision_ids : undefined;
  const exemptIds = policy && openDecisions?.filter(({ decision_kind }) =>
    isPolicyGateKind(decision_kind) && !policy.gates.some((gate) => gate === decision_kind)).map(({ decision_id }) => decision_id);
  const newlyExemptDecisionIds = previewIds
    ? [...new Set([...previewIds.filter((id) => exemptIds?.includes(id)), ...(exemptIds || [])])]
    : exemptIds || undefined;
  const selectedDecision = target ? target.status === 'ok' ? target.decision : undefined
    : policySnapshot ? preferredDecision(policySnapshot, newlyExemptDecisionIds) : undefined;
  const decision = target?.status === 'stale' ? null : waitingDecision(policySnapshot, selectedDecision);
  const decisionOpen = Boolean(shownRunId && decision && decision.key !== resolvedDecisionKey && !stale && !stopBusy && !stopPending);
  const runDecision = target?.status === 'stale' ? null : runLevelDecision(policySnapshot, selectedDecision);
  const runDecisionOpen = Boolean(shownRunId && runDecision && (runDecision.record || onChangeRun) && runDecision.key !== resolvedDecisionKey
    && !stale && !stopBusy && !stopPending);
  const reasonNotice = decisionOpen || runDecisionOpen ? decisionReasonNotice(selectedDecision, locale) : null;
  // A failed run asks for a decision in the drawer, like a waiting one; "later" leaves only the banner. That is the
  // session's run, or the repository's latest run when it was launched elsewhere (over MCP, say); older runs only show.
  // One key per failure: a run that fails again after a retry gets a new finished_at, while the diagnosis and chat
  // events of the same failure only move updated_at and must not remount the panel (its dialog and confirmation).
  const failedDecisionKey = shownRunId && snapshot?.run?.status === 'FAILED'
    ? `${shownRunId}|failed|${String(snapshot.run.finished_at ?? snapshot.run.updated_at ?? '')}` : null;
  const failedDecidable = !viewingOther || (shownRunId !== null && recentRuns?.[0]?.id === shownRunId);
  const failedDecisionOpen = Boolean(failedDecisionKey && onChangeRun && failedDecidable
    && failedDecisionKey !== resolvedDecisionKey && !stale && !stopBusy && !stopPending);
  const recoveryWorkspace = runWorkspace ?? loadedWorkspace;
  const supportsRecovery = typeof runClient.getRecovery === 'function';
  const recoveryClient = useMemo(() => {
    if (!supportsRecovery || !recoveryWorkspace) return null;
    if (runWorkspace && loadedWorkspace && !sameWorkspace(runWorkspace, loadedWorkspace)) return null;
    return runWorkspace ? runClient : runClient.withRunWorkspace(recoveryWorkspace);
  }, [runClient, supportsRecovery, recoveryWorkspace, runWorkspace, loadedWorkspace]);
  const recoveryKey = JSON.stringify([shownRunId, recoveryWorkspace?.path, recoveryWorkspace?.generation]);
  const [recovery, setRecovery] = useState<{ key: string; open: boolean }>();
  const openRecovery = () => setRecovery({ key: recoveryKey, open: true });
  const closeRecovery = () => setRecovery({ key: recoveryKey, open: false });
  const recoveryOpen = active && shownStep === 'live' && recovery?.key === recoveryKey && recovery.open && !stale && !isArchived && !workspaceSwitchPending;
  useEffect(() => { setRecovery(undefined); }, [recoveryKey, active]);
  const [providerConcurrency, setProviderConcurrency] = useState<Record<string, number> | undefined>();
  const showsLiveCanvas = shownStep === 'live';
  // One roles read serves both the limit-pause resume label and the canvas parallel-workers badge.
  useEffect(() => {
    let active = true;
    setProjectLimits(null);
    if ((!limitPause && !showsLiveCanvas) || typeof client.getRolesConfig !== 'function') return () => { active = false; };
    void client.getRolesConfig().then(
      (config) => {
        if (!active) return;
        if (limitPause) setProjectLimits(config.limits ?? null);
        setProviderConcurrency(Object.fromEntries(
          Object.entries(config.providers ?? {}).map(([name, provider]) => [name, provider.max_concurrency]),
        ));
      },
      () => { if (active) setProjectLimits(null); },
    );
    return () => { active = false; };
  }, [client, limitPause?.event_id, showsLiveCanvas, defaultsVersion]);
  const [nodeModels, setNodeModels] = useState<{ runId: string; data: NodeModelsResponse } | null>(null);
  const shownNodeModels = nodeModels?.runId === shownRunId ? nodeModels.data : null;
  const manualModels = useMemo(() => shownNodeModels ? manualModelMarks(shownNodeModels, locale) : undefined,
    [shownNodeModels, locale]);
  const relayView = useMemo(() => shownStep === 'live' && snapshot
    ? buildLiveRunGraph(snapshot, locale, undefined, { providerConcurrency, manual: manualModels?.assignments }) : null,
    [shownStep, snapshot, locale, providerConcurrency, manualModels]);
  const waitingKey = [...new Set([
    decisionOpen && decision ? `${LIVE_TASK_NODE_PREFIX}${decision.taskId}` : '',
    runDecisionOpen && runDecision?.milestoneId ? `${LIVE_MILESTONE_NODE_PREFIX}${runDecision.milestoneId}` : '',
    ...(openDecisions ?? []).map(({ task_id, milestone_id }) => task_id ? `${LIVE_TASK_NODE_PREFIX}${task_id}`
      : milestone_id ? `${LIVE_MILESTONE_NODE_PREFIX}${milestone_id}` : ''),
  ])].filter(Boolean).join('|');
  const waitingNodeIds = useMemo(() => waitingKey ? waitingKey.split('|') : [], [waitingKey]);
  const selectedEdge = selection?.kind === 'edge' ? relayView?.graph.edges.find((edge) => edge.id === selection.id) : undefined;
  const selectedNode = selection?.kind === 'node' ? relayView?.graph.nodes.find((node) => node.id === selection.id) : undefined;
  const selectedMilestoneId = selectedNode?.id.startsWith(LIVE_MILESTONE_NODE_PREFIX)
    ? selectedNode.id.slice(LIVE_MILESTONE_NODE_PREFIX.length) || null : null;
  const loadGateLog = typeof runClient.getRunGateLog === 'function'
    ? (id: string, key: string) => runClient.getRunGateLog(id, key) : undefined;
  // An older client has no live output; the drawers and the dock then stay as they were.
  const loadLiveOutput = typeof runClient.getRunLiveOutput === 'function'
    ? (id: string, query: { target?: string; call?: number; offset: number; raw: boolean }) => runClient.getRunLiveOutput(id, query)
    : undefined;
  const relaySelection = selectedEdge || selectedNode ? selection : null;
  // The stop after planning exists to change node models: a selected node opens in front of its card,
  // and clearing the selection shows the card again. Every other decision keeps the drawer.
  const planSignoffAside = runDecision?.record?.decision_kind === 'plan_signoff' && Boolean(selectedNode);
  const owner = drawerOwner(decisionOpen || (runDecisionOpen && !planSignoffAside) || failedDecisionOpen, relaySelection);
  const nodeLabel = (id: string) => relayView?.graph.nodes.find((node) => node.id === id)?.label ?? id;
  const handoffList = handoffs?.runId === shownRunId ? handoffs.list : null;
  const receipts = handoffs?.runId === shownRunId ? handoffs.receipts : null;
  const lastEventId = snapshot?.events[snapshot.events.length - 1]?.id;
  const runStatus = snapshot?.run?.status;
  const panelEventCount = snapshot?.events.reduce(
    (count, event) => count + (typeof event.kind === 'string' && event.kind.startsWith('panel_') ? 1 : 0),
    0,
  ) ?? 0;
  const panelTraceKey = shownRunId ? `${shownRunId}:${panelEventCount}` : null;
  const runSynced = (syncStatus ?? 'synced') === 'synced';
  const loadRelayTimeline = useMemo(
    () => shownRunId ? () => runClient.getRelayTimeline(shownRunId) : undefined,
    [runClient, shownRunId],
  );

  const liveSnapshotRunId = runIdOf(liveSnapshot);
  useEffect(() => {
    if (!shownRunId || !liveSnapshotRunId || liveSnapshotRunId === shownRunId) return;
    if (syncStatus === 'loading' || syncStatus === 'error' || pendingRouteRunRef.current !== null) return;
    onSelectRun?.(shownRunId);
  }, [shownRunId, liveSnapshotRunId, syncStatus, onSelectRun]);

  // Read the handoffs (and with them the run's gate receipts for the dock) again whenever the run, its latest
  // event or its status changes; late answers are dropped.
  useEffect(() => {
    if ((shownStep !== 'live' && shownStep !== 'signoff') || !shownRunId || !hasSnapshot
      || typeof runClient.getRunHandoffs !== 'function') return;
    let active = true;
    runClient.getRunHandoffs(shownRunId).then((response) => {
      if (!active) return;
      // An older server lists no receipts; that is shown as none, never as passed.
      setHandoffs({ runId: shownRunId, list: response.handoffs, receipts: response.receipts ?? [] });
      setHandoffsFailed(false);
    }, () => { if (active) setHandoffsFailed(true); });
    return () => { active = false; };
  }, [runClient, shownRunId, shownStep, hasSnapshot, lastEventId, runStatus, handoffsAttempt]);

  // The models chosen by hand, read again on a node_model_updated event, after a save and when the run status
  // moves; late answers are dropped. Without the call, or after a failed read, there is no editor and no mark.
  const [nodeModelsAttempt, setNodeModelsAttempt] = useState(0);
  const lastNodeModelEventId = snapshot?.events.reduce<unknown>(
    (last, event) => event.kind === 'node_model_updated' ? event.id : last, undefined);
  useEffect(() => {
    if (shownStep !== 'live' || !shownRunId || !hasSnapshot || typeof runClient.getNodeModels !== 'function') return;
    let active = true;
    runClient.getNodeModels(shownRunId).then(
      (data) => { if (active) setNodeModels({ runId: shownRunId, data }); },
      () => { if (active) setNodeModels(null); },
    );
    return () => { active = false; };
  }, [runClient, shownRunId, shownStep, hasSnapshot, lastNodeModelEventId, runStatus, nodeModelsAttempt]);

  const previewSequence = useRef(0);
  const [nodePreview, setNodePreview] = useState<{ key: string; data: ReviewSeparationPreview }>();

  async function saveNodeModel(id: string, body: PutNodeModelRequest) {
    try {
      const saved = await runClient.putNodeModel(id, body);
      // An answer that arrives after another run is shown must not replace that run's models.
      if (shownRun.current.id !== id) return;
      setNodeModels({ runId: id, data: saved });
      setNodeModelsAttempt((attempt) => attempt + 1);
    } catch (failure) {
      // The node started since the last read: read again, and the editor turns read-only.
      if (failure instanceof ApiError && failure.code === 'NODE_NOT_EDITABLE') setNodeModelsAttempt((attempt) => attempt + 1);
      throw failure;
    }
  }

  /** The model editor beside a task's details or a milestone's panel, when the server reported that node. */
  function nodeModelEditor(kind: 'task' | 'milestone', id: string) {
    const row = kind === 'task' ? shownNodeModels?.tasks.find((item) => item.id === id)
      : shownNodeModels?.milestones.find((item) => item.id === id);
    if (!shownNodeModels || !row || !shownRunId) return null;
    // A dispatch moves neither the run status nor the events, so the server's answer can be stale: the live status decides too.
    const live = (kind === 'task' ? snapshot?.tasks : snapshot?.milestones)?.find((item) => item.id === id)?.status;
    const liveEditable = kind === 'task'
      ? (live === 'PENDING' || live === 'COOLDOWN')
      : typeof live === 'string' && !CLOSED_MILESTONE_STATUSES.has(live);
    const runId = shownRunId;
    const key = JSON.stringify([runId, kind, id, recoveryWorkspace]);
    return (
      <NodeModelEditor key={key} locale={locale} current={nodeModelChoice(row)} options={shownNodeModels.options}
        reviewSeparationPreview={nodePreview?.key === key ? nodePreview.data : null}
        onClearPreview={() => {
          previewSequence.current += 1;
          setNodePreview((prev) => (prev?.key === key ? undefined : prev));
        }}
        onRequestPreview={async changes => {
          if (!recoveryWorkspace || mode !== 'local') return;
          const ticket = ++previewSequence.current;
          try {
            const data = await runClient.previewNodeModels(runId, changes, recoveryWorkspace);
            if (ticket === previewSequence.current) setNodePreview({ key, data });
          } catch {
            if (ticket === previewSequence.current) setNodePreview(undefined);
          }
        }}
        quotas={topQuotas} editable={shownNodeModels.editable && row.editable && liveEditable} onSave={(body) => saveNodeModel(runId, body)} />
    );
  }

  /** Opens another run from the run history: shown here only, the session and the current run stay as they are. */
  function viewRun(id: string) {
    if (!id || id === shownRunId) return;
    if (id === runId) { backToCurrent(); return; }
    setViewedRunId(id);
    setSelection(null);
    onSelectRun?.(id);
  }

  function backToCurrent() {
    setViewedRunId(null);
    setSelection(null);
    if (runId) onFollowRun(runId);
  }

  const routeKey = landingRouteKey(route);
  useEffect(() => {
    if (!route || route.view === 'lab') {
      handledRouteKey.current = null;
      pendingRouteRunRef.current = null;
      return;
    }
    if (!restoredSession.current && apiMode !== 'demo') return;
    // Restoration schedules setRunId. Wait for its render before comparing an incoming URL with the session.
    if (hydratingSession && session?.active_run_id &&
      (session.active_stage !== 'blueprint' || pendingReplanFromSession(session))) return;

    if (handledRouteKey.current !== routeKey) {
      handledRouteKey.current = routeKey;
      pendingRouteRunRef.current = null;
      // A run address opens the run's own stage, unless it is the one looking back at Build has just set.
      const leaveLookBack = route.view === 'run' && lookBackStep !== null
        && !(lookBackStep === 'live' && route.runId === shownRunId && route.stage === 'build');
      if (leaveLookBack) setLookBack(null);
      // With a run under way the Blueprint address shows what that run was built from.
      const toBlueprint = route.view === 'blueprint' && runId !== null;
      if (toBlueprint) setLookBack({ runId, step: 'brainstorm' });
      if (route.view === 'run' && route.runId !== runId && route.runId !== viewedRunId) {
        pendingRouteRunRef.current = route.runId;
        setViewedRunId(route.runId);
        // Landings run after this render, so nothing of the previous run survives into them.
        setSelection(null);
        onSelectRun?.(route.runId);
        return;
      }
      if (viewedRunId && (route.view === 'blueprint' || (route.view === 'run' && route.runId === runId))) {
        if (route.view === 'run') pendingRouteRunRef.current = route.runId;
        backToCurrent();
        return;
      }
      // The render after this one compares the address with the stage it then shows.
      if (toBlueprint || leaveLookBack) return;
      if (route.view === 'run' && route.runId === runId && prevShownRunIdRef.current === undefined) {
        onSelectRun?.(route.runId);
      }
    }
    if (pendingRouteRunRef.current === shownRunId) pendingRouteRunRef.current = null;
    if (!restoredSession.current || pendingRouteRunRef.current !== null) return;

    const prevShownRunId = prevShownRunIdRef.current;
    const initial = prevShownRunId === undefined;
    if (onRouteChange) prevShownRunIdRef.current = shownRunId;

    if (hasLandingParams(route) && !(route.view === 'run' && route.decisionId && !shownRunRoute)) {
      if (stageMismatch && onRouteChange) {
        if (onToast) {
          const messages = MESSAGES[locale].landing;
          const parent = landingParentLabel(stageMismatch.route, undefined, locale);
          onToast(messages.unavailable.replace('{reason}', () => messages[stageMismatch.reason])
            .replace('{parent}', () => parent), 'err');
        }
        onRouteChange(stageMismatch.route, { replace: true, state: window.history?.state });
      } else if (!stageMismatch && runLandingRequested && shownRunRoute && snapshot && actualStage) {
        onRunLandingReady?.(shownRunRoute);
      }
      return;
    }
    if (!onRouteChange) return;

    // Another run has no Blueprint address of its own, so looking back at it keeps the run's address.
    const desired: Exclude<Route, { view: 'lab' | 'none' | 'settings' }> = shownRunId && !(blueprintReview && !viewingOther) && (shownStep === 'live' || shownStep === 'signoff')
      ? { view: 'run', runId: shownRunId, stage: shownStep === 'signoff' ? 'signoff' : 'build',
        ...(route.view === 'run' && route.runId === shownRunId ? { workspaceKey: route.workspaceKey } : {}) }
      : { view: 'blueprint' };
    if (routeKey === landingRouteKey(desired)) return;
    const sameRun = route.view === 'run' && desired.view === 'run' && route.runId === desired.runId;
    // A loading or missing run has no stage to normalize yet.
    if (sameRun && !snapshot && !recentRuns?.some((item) => item.id === shownRunId)) return;
    // Going to the read-only blueprint and back are steps the browser's Back button should undo.
    const lookBackMove = shownRunId !== null && prevShownRunId === shownRunId && route.view !== 'none' && route.view !== desired.view;
    const replace = !lookBackMove && (route.view === 'none'
      || sameRun
      || prevShownRunId === shownRunId
      || (initial && route.view === 'blueprint' && desired.view === 'run'));
    onRouteChange(desired, { replace });
  }, [route, routeKey, actualStage, stageMismatch, runLandingRequested, shownRunRoute, locale, onToast, onRouteChange,
    onRunLandingReady, apiMode, hydratingSession, session, runId, viewedRunId, shownRunId, shownStep, snapshot,
    recentRuns, onSelectRun, onFollowRun, lookBackStep]);
  // A link into the run (a task, a decision) needs the run's own stage in front.
  useEffect(() => { if (runLandingRequested) setLookBack(null); }, [runLandingRequested]);

  const shownRun = useRef({ id: shownRunId, viewingOther, onSelectRun, onFollowRun });
  useLayoutEffect(() => {
    shownRun.current = { id: shownRunId, viewingOther, onSelectRun, onFollowRun };
  }, [shownRunId, viewingOther, onSelectRun, onFollowRun]);

  /** A late response may refresh only its own run, while that run is still shown. */
  function refreshShownRun(id: string) {
    const current = shownRun.current;
    if (id !== current.id) return;
    if (current.viewingOther) current.onSelectRun?.(id);
    else current.onFollowRun(id);
  }

  function onPolicyUpdated(id: string, result: UpdateRunApprovalPolicyResult) {
    if (shownRun.current.id !== id) return;
    setApprovalUpdate({ runId: id, result });
    refreshShownRun(id);
  }

  /** Selection only changes the drawer; the session remembers a selected task, as it always has. */
  function selectRelay(next: RelaySelection | null) {
    setFocusProposalId(null);
    setSelection(next);
    const taskId = next?.kind === 'node' ? taskIdFromNodeId(next.id) : null;
    const saved = session?.open_drawer ?? null;
    if (viewingOther || !runId || session?.active_run_id !== runId || resetBusy || resetInFlight.current) return;
    if (taskId ? saved?.run_id === runId && saved.task_id === taskId : !saved) return;
    saveSession({ open_drawer: taskId ? { run_id: runId, task_id: taskId } : null });
  }
  function selectProposal(memberId: string, proposalId: string) {
    selectRelay({ kind: 'node', id: `${PANEL_SPECIALIST_NODE_PREFIX}${memberId}` });
    setFocusProposalId(proposalId);
  }

  function highlightTarget(selector: string): void {
    const target = workbenchRef.current?.querySelector(selector);
    if (target) highlightElement(target);
  }

  function landRunLocation(context: LandingContext): LandingResult {
    const requested = context.route;
    // The route effect clears the prior run's selection before any landing can select a new item.
    if (!active || requested.view !== 'run' || requested.runId !== shownRunId || !snapshot || !actualStage
      || pendingRouteRunRef.current !== null || landingRouteKey(requested) !== handledRouteKey.current) return 'pending';
    if (requested.stage !== actualStage) {
      if (onRouteChange) return 'pending';
      context.reason('stage_mismatch');
      return 'unavailable';
    }
    if (shownStep !== (actualStage === 'signoff' ? 'signoff' : 'live')) return 'pending';

    if (target?.status === 'stale') {
      context.reason(target.reason);
      return 'unavailable';
    }
    const isTask = context.locationId === 'run.build.task' || context.locationId === 'run.signoff.task';
    if (isTask || context.locationId === 'run.build.milestone') {
      const id = isTask ? context.params.task : context.params.milestone;
      const items = isTask ? snapshot.tasks : snapshot.milestones;
      if (!id || !items.some((item) => item.id === id)) {
        context.reason('item_missing');
        return 'unavailable';
      }
      if (requested.stage === 'signoff') {
        if (signOffTaskId !== id) {
          setSignOffTask({ runId: requested.runId, taskId: id });
          return 'pending';
        }
        highlightTarget('.node-detail-drawer');
        return 'done';
      }
      const nodeId = `${isTask ? LIVE_TASK_NODE_PREFIX : LIVE_MILESTONE_NODE_PREFIX}${id}`;
      selectRelay({ kind: 'node', id: nodeId });
      const nodes = workbenchRef.current?.querySelectorAll('.react-flow__node');
      const node = Array.from(nodes ?? []).find((element) => element.getAttribute('data-id') === nodeId);
      if (node) highlightElement(node);
      else highlightTarget('.guided-workbench__canvas');
      return 'done';
    }

    const panel = panelLandingFor(
      context.locationId.slice('run.build.'.length),
      shownStatus,
      { decisionPending: Boolean(decisionOpen || runDecisionOpen), failedDecidable: failedDecidable || supportsRecovery },
    );
    if (!panel) return 'unavailable';
    switch (panel.kind) {
      case 'overview':
        selectRelay(null);
        if (selection) return 'pending';
        highlightTarget('.context-drawer__panel[data-panel="overview"]');
        return 'done';
      case 'setup':
        if (!setupMounted) return 'pending';
        if (!setupShown) {
          setSetupOpen(true);
          return 'pending';
        }
        highlightTarget('.guided-workbench__setup');
        return 'done';
      case 'decision':
        if (planSignoffAside) {
          selectRelay(null);
          return 'pending';
        }
        highlightTarget('.context-drawer__panel[data-panel="decision"]');
        return 'done';
      case 'failure':
        if (supportsRecovery && !isArchived && !stale) {
          openRecovery();
          return 'done';
        }
        if (failedDecisionOpen) highlightTarget('.failure-diagnosis');
        else if (failedDecisionKey === resolvedDecisionKey || !onChangeRun) highlightTarget('.guided-failed-banner');
        else return 'pending';
        return 'done';
      case 'export-case':
        if (caseExportRunId !== requested.runId) {
          setCaseExportRunId(requested.runId);
          return 'pending';
        }
        if (!workbenchRef.current?.querySelector('.transfer-export-case-body')) return 'pending';
        highlightTarget('.transfer-export-case-body');
        return 'done';
      case 'unavailable':
        if (panel.reason === 'no_decision') selectRelay(null);
        if (panel.reason) context.reason(panel.reason);
        return 'unavailable';
    }
  }

  // The registered wrapper survives renders; this keeps the handler seeing the current run and drawer.
  useLayoutEffect(() => {
    landingHandler.current = landRunLocation;
  });
  useEffect(() => {
    const unregister = LANDING_IDS.map((id) => registerLanding(id, (context) => landingHandler.current(context)));
    return () => { for (const off of unregister) off(); };
  }, []);
  useEffect(() => {
    queueMicrotask(notifyLandingData);
  }, [active, route, hydratingSession, shownStep, shownRunId, snapshot, stageMismatch, selection, setupMounted,
    setupShown, caseExportRunId, signOffTaskId, decisionOpen, runDecisionOpen, failedDecisionOpen, failedDecidable,
    failedDecisionKey, resolvedDecisionKey]);

  const replanContext = replanContextFromSession(session);
  const manualRevision = replanContext && asRecord(session?.brainstorm.guided_revision)?.run_id === replanContext.run_id;
  const replanText = replanContext ? formatReplanContext(replanContext) : '';
  const signOffWorkspace = recoveryWorkspace;
  const signOffClient = useMemo(() => runStep === 'signoff' && signOffWorkspace
    ? runClient.withRunWorkspace(signOffWorkspace) : runClient, [runClient, runStep, signOffWorkspace]);
  const lineageLoader = useCallback((id: string) => loadSignOffLineage(runClient, id, signOffWorkspace),
    [runClient, signOffWorkspace, snapshot?.unattended?.merge_sha]);
  const evidenceLoader = useMemo(() => typeof runClient.getRunEvidence === 'function'
    ? (id: string) => runClient.getRunEvidence(id) : undefined, [runClient]);
  const translationLoader = useMemo(() => typeof runClient.translateRunTexts === 'function'
    ? (id: string, lang: Locale, texts: string[], mode?: 'plain') => runClient.translateRunTexts(id, lang, texts, mode)
    : undefined, [runClient]);
  const approvalLoader = useMemo(() => typeof signOffClient.getRunApproval === 'function'
    ? (id: string) => signOffClient.getRunApproval(id) : undefined, [signOffClient]);
  const panelTraceLoader = useMemo(() => typeof runClient.getRunPanelTrace === 'function'
    ? (id: string) => runClient.getRunPanelTrace(id) : undefined, [runClient]);
  const panelNodeSelected = Boolean(selectedNode && isPanelNodeId(selectedNode.id));
  useEffect(() => {
    if (!panelNodeSelected || !shownRunId || !panelTraceKey || !panelTraceLoader) return;
    const cached = panelTraceCache.current.get(panelTraceKey);
    if (cached) {
      setPanelTrace(cached);
      return;
    }
    let active = true;
    setPanelTrace({ key: panelTraceKey, status: 'loading' });
    void panelTraceLoader(shownRunId).then(
      (raw) => {
        if (!active) return;
        const ready = {
          key: panelTraceKey,
          status: 'ready' as const,
          data: readPanelTraceResponse(raw, shownRunId),
        };
        panelTraceCache.current.set(panelTraceKey, ready);
        setPanelTrace(ready);
      },
      () => {
        if (!active) return;
        const failed = { key: panelTraceKey, status: 'error' as const };
        panelTraceCache.current.set(panelTraceKey, failed);
        setPanelTrace(failed);
      },
    );
    return () => { active = false; };
  }, [panelNodeSelected, panelTraceKey, panelTraceLoader, shownRunId]);
  const selectedPanelTrace = panelTraceLoader && panelTrace?.key === panelTraceKey ? panelTrace : undefined;
  const frozenPolicy = asRecord(session?.workflow.guided_pending_launch)?.review_separation;
  const launchPolicySlot: GuidedWorkbenchProps['policySlot'] = review && typeof policySlot === 'function'
    ? slot => <ReviewConfirmation client={client} locale={locale} render={policySlot}
        settings={slot.disabled && (frozenPolicy === 'relaxed' || frozenPolicy === 'default' || frozenPolicy === 'strict')
          ? { ...review, policy: frozenPolicy, legacyProject: false } : review}
        slot={{ ...slot, disabled: slot.disabled || review.saving, onReviewSeparationChange: async policy => {
          if (!setReviewSeparation || review.saving) return;
          const saving = { ...review, saving: true };
          setReviewSeparation(saving);
          try {
            await client.putConfigReviewSeparation(policy, review.workspace);
            setReviewSeparation(current => current === saving ? { ...review, policy, legacyProject: false } : current);
          } catch {
            setReviewSeparation(current => current === saving ? review : current);
            onToast?.(MESSAGES[locale].launch.reviewSeparation.saveFailed, 'err');
          }
        } }}
        apply={changes => setAdjustment({
          token: Date.now(), mode: slot.summary.roles.some(row => !review.roles.includes(row.role)) ? 'panel' : 'overnight',
          roles: Object.fromEntries(Object.entries(changes).map(([role, spec]) => [role, spec.split(':')[0]])),
          model_overrides: changes,
        })} />
    : policySlot;

  function lineupApplied() {
    if (adjustment) { setAdjustment(null); return; }
    setLabApplied(true);
    onLabLineupDone?.();
  }

  // The child publishes the accepted draft after filtering unavailable Lab models.
  useEffect(() => {
    if (!labApplied || !review || !draft.current) return;
    setLabApplied(false);
    const { roles, model_overrides } = draft.current;
    void client.previewLaunchReview({ roles, model_overrides }, review.policy,
      subscriptionOnly ?? projectPolicy.subscriptionOnly ?? false, review.workspace).then(
      result => {
        if (mounted.current && result.conflicts.length) onToast?.(MESSAGES[locale].launch.reviewSeparation.unresolved, 'err');
      },
      () => { if (mounted.current) onToast?.(MESSAGES[locale].nodeModel.reviewSeparation.previewFailed, 'err'); },
    );
  }, [labApplied, review, draft, client, subscriptionOnly, projectPolicy, onToast, locale]);

  const brainstormApi = useMemo<GuidedBrainstormApi>(() => ({
    brainstormChat: async (payload) => {
      const request = loadedWorkspace ? { ...payload, expected_workspace: loadedWorkspace } : payload;
      if (!replanContext) return client.brainstormChat(request);
      // The brainstorm endpoint updates the draft independently of this hook after every turn.
      const latest = await client.getGuidedSession();
      if (loadedWorkspace && !sameWorkspace(loadedWorkspace, latest.workspace ?? null)) {
        throw new ApiError(409, 'The workspace changed before the brainstorm could start', { code: 'WORKSPACE_CHANGED' });
      }
      const context = replanContextFromSession(latest);
      if (!context || context.run_id !== replanContext.run_id || latest.active_run_id !== context.run_id
        || latest.active_stage !== 'blueprint') throw new Error(copy.m3.brainstorm.stale);
      if (asRecord(latest.brainstorm.guided_revision)?.run_id === context.run_id) return client.brainstormChat(request);
      const failureText = formatReplanContext(context);
      const prior = latest.brainstorm.latest_rfc_draft.trim();
      const requested = [...payload.messages].reverse().find((message) => message.role === 'user')?.content.trim() ?? '';
      if (!failureText) return client.brainstormChat(request);
      if (prior && requested) {
        return client.brainstormChat({ ...request, revision_context: { prior_rfc: prior, requested_changes: requested },
          failure_context: failureText, previous_lineup: latest.workflow.lineup });
      }
      // Older sessions may lack an RFC draft; still deliver the failure details with the user's turn.
      return client.brainstormChat({ ...request, messages: payload.messages.map((message, index) =>
        index === payload.messages.length - 1 && message.role === 'user'
          ? { ...message, content: `${message.content}\n\n${failureText}` } : message) });
    },
    startRun: async (payload) => {
      function handlePreviewChange(failure: unknown): never {
        if (!(failure instanceof ApiError) || failure.unattendedChange !== 'UNATTENDED_PREVIEW_CHANGED') throw failure;
        setPreviewConflict(failure);
        // Blueprint drops the frozen attempt on preflight refusal. A new confirmation also needs a new key.
        rawSaveSession({ workflow: { launch_request_id: null } });
        throw new ApiError(409, failure.message, { code: 'LAUNCH_PREFLIGHT' });
      }
      const saved = await flushSession();
      const pendingPolicy = pendingApproval(saved);
      if (pendingPolicy?.id === payload.launch_request_id && pendingPolicy.invalid) {
        throw new ApiError(409, MESSAGES[locale].approvalPolicy.unavailable, { code: 'LAUNCH_PREFLIGHT' });
      }
      const approval = pendingPolicy?.id === payload.launch_request_id ? pendingPolicy.fields : {};
      if (!replanContext) {
        if (payload.mode === 'panel' && awaitingCrossReview) {
          throw new ApiError(409, copy.crossReview.planChanged, { code: 'LAUNCH_PREFLIGHT' });
        }
        const pending = pendingCrossReview(saved);
        const request = pending?.id === payload.launch_request_id ? {
          ...payload, cross_review: true, cross_review_snapshot: pending.snapshot,
        } : payload;
        const launchClient = loadedWorkspace ? client.withRunWorkspace(loadedWorkspace) : client;
        const savedIntent = asRecord(saved.workflow.guided_pending_launch);
        const recordedLocale = savedIntent?.launch_request_id === payload.launch_request_id ? savedIntent.locale : locale;
        // Older launch records have no locale. Replaying them keeps their original request shape.
        const launchLocale = recordedLocale === 'en' || recordedLocale === 'zh' ? { locale: recordedLocale } as const : {};
        try {
          const policy = savedIntent?.launch_request_id === payload.launch_request_id && savedIntent.review_separation;
          const result = await launchClient.startRun({ ...request, ...approval, ...launchLocale,
            ...((policy === 'relaxed' || policy === 'default' || policy === 'strict') && { review_separation: policy }) });
          if (result.recommendation_not_saved) onToast?.(MESSAGES[locale].unattended.notSaved, 'err');
          return result;
        } catch (failure) {
          if (!(failure instanceof CrossReviewPlanChangedError)) handlePreviewChange(failure);
          if (failure.code === 'ineligible' || !failure.snapshot) {
            dispatchCrossReview({ type: 'ineligible', reason: 'ineligible' });
          } else {
            dispatchCrossReview({ type: 'serverPlanChanged', snapshot: failure.snapshot });
            if (launchVisit !== currentVisit.current) dispatchCrossReview({ type: 'cancel' });
          }
          // Blueprint already clears the saved attempt and closes its launch confirmation on preflight refusal.
          throw new ApiError(failure.status, failure.message, { code: 'LAUNCH_PREFLIGHT' });
        }
      }
      if (!payload.launch_request_id || !payload.lineup || !payload.rfc_markdown || !payload.mode) {
        throw new ApiError(409, 'The revision launch is missing its saved intent.', { code: 'RUN_STALE' });
      }
      const revisionPayload: LaunchPayload & LaunchApprovalFields = { launch_request_id: payload.launch_request_id, lineup: payload.lineup,
        rfc_markdown: payload.rfc_markdown, mode: payload.mode, preset: payload.preset,
        criterion_bindings: payload.criterion_bindings, ...approval };
      let warnings: readonly RoleFallbackWarning[] = [];
      const runId = await startReplannedRevision(client, replanContext.run_id, revisionPayload, loadedWorkspace,
        (next) => { warnings = next; }).catch(handlePreviewChange);
      return warnings.length ? { run_id: runId, warnings: [...warnings] } : { run_id: runId };
    },
    // A revision inherits its parent's choices and has no repair confirmation of its own.
    ...(replanContext ? {} : {
      previewRepair: (body: RepairPreviewRequest, signal: AbortSignal) =>
        (loadedWorkspace ? client.withRunWorkspace(loadedWorkspace) : client).previewRepair(body, signal),
    }),
  }), [client, replanContext, copy.crossReview.planChanged, copy.m3.brainstorm.stale, flushSession, awaitingCrossReview, locale,
    loadedWorkspace, rawSaveSession, onToast, launchVisit]);

  // Viewing an older run never writes the session: these two effects only follow the current run.
  useEffect(() => {
    if (viewingOther || !session || !runId || session.active_run_id !== runId || !snapshot || resetBusy || resetInFlight.current
      || stopBusy || stopPending || stale) return;
    const desired = decisionOpen && decision ? { run_id: runId, task_id: decision.taskId } : null;
    if (session.open_human_gate?.run_id !== desired?.run_id || session.open_human_gate?.task_id !== desired?.task_id) {
      saveSession({ open_human_gate: desired });
    }
  }, [viewingOther, session, runId, snapshot, resetBusy, stopBusy, stopPending, stale, decisionOpen, decision?.taskId, saveSession]);

  useEffect(() => {
    if (!viewingOther && runId && snapshot && session?.active_run_id === runId && session.active_stage === 'build'
      && stepFromRun(snapshot.run?.status) === 'signoff' && !resetBusy && !resetInFlight.current && !stopBusy && !stopPending && !stale) {
      saveSession({ active_stage: 'signoff' });
    }
  }, [viewingOther, runId, snapshot, session, resetBusy, stopBusy, stopPending, stale, saveSession]);

  // The POST's success context is retained while the authoritative run read catches up.
  useEffect(() => {
    if (!settling || !runId || settling.run_id !== runId) return;
    let active = true;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const check = async () => {
      try {
        const current = await runClient.getRun(runId);
        if (!active) return;
        if (runIdOf(current) === runId && current.run?.status === 'SUPERSEDED') {
          // The stop endpoint itself moved this session to Blueprint. Never put an old run
          // back in the session if another client has already selected a newer one.
          const latestSession = await client.getGuidedSession();
          if (!active) return;
          if (latestSession.active_run_id !== runId || latestSession.active_stage !== 'blueprint') {
            setStaleRunId(runId);
            setSettling(null);
            setStopBusy(false);
            setStopPending(false);
            stopInFlight.current = false;
            return;
          }
          // Run-keyed values cannot overwrite another run's pending stop or context.
          saveSession({ replan_pending: { [runId]: null },
            brainstorm: { replan_contexts: { [runId]: JSON.stringify(settling) } } });
          const saved = await flushSession();
          if (!active) return;
          if (saved.active_run_id !== runId || saved.active_stage !== 'blueprint') {
            setStaleRunId(runId);
            setSettling(null);
            setStopBusy(false);
            setStopPending(false);
            stopInFlight.current = false;
            return;
          }
          setSelection(null);
          setRunId(null);
          setStep('brainstorm');
          setSettling(null);
          setStopBusy(false);
          setStopPending(false);
          setStopError(null);
          stopInFlight.current = false;
          return;
        }
        setStopError(null);
      } catch (failure) {
        if (active) setStopError(localizeGuidedError(failure, locale));
      }
      if (active) timer = setTimeout(() => void check(), 1500);
    };
    void check();
    return () => { active = false; clearTimeout(timer); };
  }, [settling, runId, client, saveSession, flushSession, locale]);
  // Getting the folder and tools ready is part of the Blueprint page.
  const reachedIndex = Math.max(0, (RAIL_STEPS as readonly GuidedStep[]).indexOf(runStep));
  const railIndex = lookBackStep ? (RAIL_STEPS as readonly GuidedStep[]).indexOf(lookBackStep) : reachedIndex;
  const executorRecovered = snapshot?.run?.status === 'PAUSED'
    && (snapshot.run.summary === 'Recovered after unexpected executor exit'
      || [...snapshot.events].reverse().find((event) =>
        event.kind === 'executor_recovered' || event.kind === 'run_resumed' || event.kind === 'run_paused'
      )?.kind === 'executor_recovered');
  const pausedBannerText = snapshot?.run?.status === 'PAUSED'
    ? (limitNotice ?? (executorRecovered
      ? copy.workbench.executorRecoveredBanner
      : lastSignOff?.runId === runId && lastSignOff.action === 'rollback'
        ? copy.m3.rollback.paused
        : lastSignOff?.runId === runId && lastSignOff.action === 'revise'
          ? copy.signOff.revisedDone
          : copy.workbench.pausedBanner))
    : null;

  const pausedBusy = resumeBusy || (shownStep === 'signoff' && childBusy);
  const repairExit = executorRecovered && !limitPause && supportsRecovery && shownStep === 'live';
  const recoveryOffer = { label: recoveryCopy[locale].title, onAct: openRecovery };
  const dockBusy = pausedBusy || controlsBusy || !runSynced ? copy.dock.actionBusy : undefined;
  // Sign-Off has its own main action, and only the current run can be moved on from here.
  const dockOffer = shownStep === 'live' && !blueprintReview && hasDock && !viewingOther && !isArchived && !stale && !stopBusy && !stopPending
    ? dockActionFor(shownStatus, locale, {
      // A stop limit that was reached is raised in the banner's form first.
      resume: reached.length ? undefined : repairExit ? recoveryOffer
        : { label: resumeLabel, disabledReason: dockBusy, onAct: () => void handlePauseAction() },
      retry: !onChangeRun ? undefined : supportsRecovery ? recoveryOffer
        : { label: copy.m3.failed.retry, disabledReason: dockBusy, onAct: () => void onChangeRun(shownRunId, 'retry') },
      // Looking back from Sign-Off, the run is already there: only the view has to return.
      enterSignOff: () => lookBackStep ? setLookBack(null) : saveSession({ active_stage: 'signoff' }),
    }) : null;
  const dockKey = JSON.stringify([shownRunId, shownStatus, limitPause?.event_id, failedDecisionKey, dockOffer]);
  const currentDockKey = useRef<string | null>(null);
  useLayoutEffect(() => {
    currentDockKey.current = dockKey;
    return () => { currentDockKey.current = null; };
  }, [dockKey]);

  // Setup and drawer panels can stay mounted when hidden, so only the active action gets the marker.
  // It goes to what the run needs next: a decision, then a repair, then the sign-off. Going back, pausing and
  // opening details never get it, and a page with nothing to do has none.
  let primaryTarget: 'export_case' | 'setup' | 'open_setup' | 'brainstorm' | 'confirm_stop'
    | 'retry_stop' | 'task_decision' | 'run_decision' | 'failed_decision' | 'resume_banner' | 'failed_banner'
    | 'dock' | 'overview' | 'signoff' | 'signoff_resume' | null = null;
  if (!active || recoveryOpen) primaryTarget = null;
  else if (route !== null && caseExportRunId !== null) primaryTarget = 'export_case';
  else if (setupShown) primaryTarget = 'setup';
  else if (needsSetup) primaryTarget = 'open_setup';
  else if (blueprintReview) primaryTarget = null;
  else if (shownStep === 'brainstorm') primaryTarget = 'brainstorm';
  else if (shownStep === 'live') {
    if (stale) primaryTarget = null;
    else if (confirmingStop && !stopBusy && !viewingOther) primaryTarget = 'confirm_stop';
    else if (stopPending && !stopBusy && !viewingOther) primaryTarget = 'retry_stop';
    else if (owner === 'decision' && decision && decisionOpen) primaryTarget = 'task_decision';
    else if (owner === 'decision' && runDecision && runDecisionOpen) primaryTarget = 'run_decision';
    else if (owner === 'decision' && failedDecisionOpen) primaryTarget = 'failed_decision';
    else if (pausedBannerText && !viewingOther && !stopBusy && !stopPending) primaryTarget = 'resume_banner';
    else if (snapshot?.run?.status === 'FAILED' && session && failedDecidable && (!stopPending || stopBusy)) primaryTarget = 'failed_banner';
    else if (dockOffer && !dockOffer.disabledReason) primaryTarget = 'dock';
    else if (snapshot && relayView && owner === 'overview') primaryTarget = 'overview';
  } else if (shownStep === 'signoff') {
    if (!viewingOther && snapshot?.run?.status === 'PAUSED' && !stale && !stopBusy && !stopPending) primaryTarget = 'signoff_resume';
    else if (snapshot) primaryTarget = 'signoff';
  }

  const dockAction: DockAction | null = dockOffer && {
    ...dockOffer,
    primary: primaryTarget === 'dock',
    // A click on what was offered before the run, its state or the workspace changed does nothing.
    onAct: () => { if (currentDockKey.current === dockKey && !switchingWorkspace.current) dockOffer.onAct(); },
  };

  async function archiveShownRun() {
    if (!shownRunId || archiveInFlight.current || typeof runClient.archiveRun !== 'function') return;
    archiveInFlight.current = true;
    setArchiveBusy(true);
    try {
      await runClient.archiveRun(shownRunId);
      if (!mounted.current) return;
      refreshShownRun(shownRunId);
      onRunArchivedChange?.();
      onToast?.(copy.inbox.archivedToast, 'ok');
    } catch (failure) {
      if (mounted.current) onToast?.(localizeGuidedError(failure, locale), 'err');
    } finally {
      archiveInFlight.current = false;
      if (mounted.current) setArchiveBusy(false);
    }
  }

  async function unarchiveShownRun() {
    if (!shownRunId || archiveInFlight.current || typeof runClient.unarchiveRun !== 'function') return;
    archiveInFlight.current = true;
    setArchiveBusy(true);
    try {
      await runClient.unarchiveRun(shownRunId);
      if (!mounted.current) return;
      refreshShownRun(shownRunId);
      onRunArchivedChange?.();
      onToast?.(copy.inbox.unarchivedToast, 'ok');
    } catch (failure) {
      if (mounted.current) onToast?.(localizeGuidedError(failure, locale), 'err');
    } finally {
      archiveInFlight.current = false;
      if (mounted.current) setArchiveBusy(false);
    }
  }

  const pauseKey = JSON.stringify([shownRunId, signOffWorkspace, limitPause?.event_id]);
  const currentPause = useRef(pauseKey);
  useLayoutEffect(() => {
    currentPause.current = pauseKey;
    setResumeBusy(false);
    setResumeError(null);
  }, [pauseKey]);

  async function handlePauseAction(form?: HTMLFormElement) {
    const current = () => mounted.current && currentPause.current === pauseKey && !switchingWorkspace.current;
    if (!runId || resumeBusy || !current()) return;
    setResumeBusy(true);
    setResumeError(null);
    try {
      if (form) {
        if (!phase || !signOffWorkspace || !runClient.updatePhaseLimits || !runSynced || controlsBusy) return;
        const patch = Object.fromEntries(reached.map(key => [key, {
          warn: phase.limits[key].warn, stop: (form.elements.namedItem(key) as HTMLInputElement).valueAsNumber,
        }]));
        await runClient.updatePhaseLimits(runId, patch, signOffWorkspace);
        if (current()) onToast?.(limitsCopy.saved, 'ok');
      } else {
        await runClient.controlRun(runId, 'resume');
        if (current()) setLastSignOff(null);
      }
      if (current()) refreshShownRun(runId);
    } catch (failure) {
      if (!current()) return;
      if (isStaleRunError(failure)) setStaleRunId(runId);
      else setResumeError(localizeGuidedError(failure, locale));
    } finally {
      if (mounted.current && currentPause.current === pauseKey) setResumeBusy(false);
    }
  }

  async function stopAndReplan(revision?: { prior_rfc: string; requested_changes: string; line_annotations?: string }) {
    if (!runId || stopInFlight.current || resetBusy || resetInFlight.current || stale || !session) return;
    stopInFlight.current = true;
    setConfirmingStop(false);
    setStopBusy(true);
    setStopError(null);
    let requested = false;
    try {
      // Finish queued view writes before the server changes the session stage.
      const latestSession = await client.getGuidedSession();
      if (latestSession.active_run_id !== runId) {
        setStaleRunId(runId);
        setStopBusy(false);
        stopInFlight.current = false;
        return;
      }
      saveSession({ replan_pending: { [runId]: JSON.stringify({ run_id: runId, result: null }) },
        workflow: { guided_pending_launch: null, launch_request_id: null, guided_launch_parent: null },
        // Blueprint shows the line notes under the overall note; the revision keeps them apart for its note.
        ...(revision ? { brainstorm: { guided_revision: JSON.stringify({ run_id: runId, ...revision }),
          guided_input: revision.line_annotations
            ? `${revision.requested_changes}\n\n${revision.line_annotations}` : revision.requested_changes,
          guided_draft_parent_run_id: null } } : {}) });
      const saved = await flushSession();
      if (saved.active_run_id !== runId) {
        setStaleRunId(runId);
        setStopBusy(false);
        stopInFlight.current = false;
        return;
      }
      setStopPending(true);
      requested = true;
      const result = await runClient.stopAndReplan(runId);
      if (result.run_id !== runId || result.status !== 'SUPERSEDED') throw new Error('Unexpected stop result');
      saveSession({ replan_pending: { [runId]: JSON.stringify({ run_id: runId, result }) } });
      setSettling(result);
      void flushSession().catch((failure: unknown) => setStopError(localizeGuidedError(failure, locale)));
      onFollowRun(runId);
      return result;
    } catch (failure) {
      if (isStaleRunError(failure)) {
        setStaleRunId(runId);
        setStopPending(false);
        saveSession({ replan_pending: { [runId]: null } });
        void flushSession().catch(() => {});
      }
      else setStopError(localizeGuidedError(failure, locale));
      if (!requested) setStopPending(false);
      stopInFlight.current = false;
      setStopBusy(false);
      if (revision) throw failure;
    }
  }

  useImperativeHandle(resetActionRef, () => resetSession);

  async function resetSession() {
    if (!session || switchingWorkspace.current || resetBusy || resetInFlight.current || childBusy || stopBusy || stopPending) return false;
    resetInFlight.current = true;
    setResetBusy(true);
    setResetError(null);
    try {
      await guidedSession.reset();
      if (loadedWorkspace) draftRecovery?.delete(loadedWorkspace.path);
      if (workspacePath && typeof window !== 'undefined') {
        try { clearBrainstorm(window.localStorage, workspacePath); } catch { /* Storage may be unavailable. */ }
      }
      setCarriedDraft(undefined);
      setRunId(null);
      setViewedRunId(null);
      setLineup(null);
      setFirstUse('loading');
      setEditorRequested(false);
      setSelection(null);
      setResolvedDecisionKey(null);
      setLastSignOff(null);
      setStaleRunId(null);
      setLaunchWarnings(null);
      setStep('setup');
      setSetupOpen(false);
      setConfirmReset(false);
      onResetSession?.();
      return true;
    } catch (failure) {
      setResetError(localizeGuidedError(failure, locale));
      return false;
    } finally {
      resetInFlight.current = false;
      setResetBusy(false);
    }
  }

  async function followCurrentRun() {
    if (!runId || findingCurrent || resetBusy || resetInFlight.current) return;
    setFindingCurrent(true);
    setStopError(null);
    try {
      const latestSession = await client.getGuidedSession();
      const selected = latestSession.active_run_id;
      let current = selected && selected !== runId ? await runClient.getRun(selected) : null;
      if (!current || current.run?.status === 'SUPERSEDED') current = await runClient.getLatestRun();
      const currentId = runIdOf(current);
      if (!mounted.current) return;
      if (!currentId || currentId === runId || current.run?.status === 'SUPERSEDED') {
        throw new Error(locale === 'zh' ? '没有找到更新的运行。' : 'No newer run was found.');
      }
      setStaleRunId(null);
      setResolvedDecisionKey(null);
      setSelection(null);
      setRunId(currentId);
      if (session && latestSession.active_run_id !== currentId) saveSession({ active_run_id: currentId,
        active_stage: stepFromRun(current.run?.status) === 'signoff' ? 'signoff' : 'build',
        open_human_gate: null, open_drawer: null });
      onFollowRun(currentId);
    } catch (failure) {
      setStopError(localizeGuidedError(failure, locale));
    } finally {
      setFindingCurrent(false);
    }
  }

  const stopConfirmation = !viewingOther && confirmingStop && !stale && !stopBusy ? (
    <div className={shownStep === 'live' ? 'guided-workbench__notice' : undefined} role="group" data-confirm-open="true" aria-label={copy.m3.failed.replan}>
      <span>{locale === 'zh' ? '停止当前运行并返回蓝图？返回后将附上本次运行摘要及失败任务，供重新规划。' : 'Stop this run and return to the blueprint? The blueprint step will show this run\'s summary and failed tasks for replanning.'}</span>
      <button type="button" className={cn('guided-workbench__button', shownStep === 'live' && 'guided-workbench__button--primary')}
        data-primary={primaryTarget === 'confirm_stop' ? 'true' : undefined} onClick={() => void stopAndReplan()}>
        {copy.m3.failed.replan}
      </button>
      <button type="button" className="guided-workbench__button" onClick={() => setConfirmingStop(false)}>
        {copy.m3.lineup.cancel}
      </button>
    </div>
  ) : null;
  const primaryPause = primaryTarget === 'resume_banner' || primaryTarget === 'signoff_resume';
  const phaseCopy = MESSAGES[locale].unattended;
  const labels = { ...phaseCopy, invocations: limitsCopy.fields.max_invocations, model_minutes: limitsCopy.fields.max_model_minutes };
  const pausedInFlight = snapshot?.run?.status === 'PAUSED' ? findInFlightReview(snapshot.events) : null;
  const pausedBanner = !viewingOther && !isArchived && pausedBannerText && !stale && !stopBusy && !stopPending ? (
    <div className="guided-workbench__paused" role="status">
      {limitPause && limitNotice ? (
        <span data-limit-pause={limitPause.limit}>
          <Badge variant="waiting">{limitsCopy.badge}</Badge> {phase ? phaseCopy.limits : limitNotice}
        </span>
      ) : <span>{pausedBannerText}</span>}
      {pausedInFlight && (
        <span data-in-flight-review={pausedInFlight}>
          {copy.briefing.inFlightReview(pausedInFlight)}
        </span>
      )}
      <div className="guided-workbench__paused-actions">
        {phase && reached.length ? (
          <form key={pauseKey} aria-label={phaseCopy.limits} className="guided-workbench__paused-actions"
            onSubmit={event => { event.preventDefault(); void handlePauseAction(event.currentTarget); }}>
            {reached.map(key => <label key={key}>
              {labels[key]} · {phaseCopy.stop} &gt; {phase.usage[key]}{' '}
              <input type="number" name={key} required min={Math.floor(phase.usage[key]) + 1}
                disabled={pausedBusy} style={{ width: '7em' }} />
            </label>)}
            <button type="submit" className="guided-workbench__button guided-workbench__button--primary"
              data-primary={primaryPause ? 'true' : undefined}
              disabled={pausedBusy || controlsBusy || !runSynced || !signOffWorkspace || !runClient.updatePhaseLimits}>
              {limitsCopy.save}
            </button>
          </form>
        ) : <button type="button" className="guided-workbench__button guided-workbench__button--primary"
          data-primary={primaryPause ? 'true' : undefined} disabled={pausedBusy}
          onClick={repairExit ? openRecovery : () => void handlePauseAction()}>
          {repairExit ? recoveryCopy[locale].title : resumeLabel}</button>}
        <button type="button" className="guided-workbench__button" disabled={pausedBusy}
          onClick={() => { setResumeError(null); setConfirmingStop(true); }}>{copy.m3.failed.replan}</button>
      </div>
      {shownStep === 'signoff' && stopConfirmation}
      {resumeError ? <p className="guided-workbench__error" role="alert">{resumeError}</p> : null}
    </div>
  ) : null;

  const archivedBanner = isArchived && shownRunId ? (
    <div className="guided-workbench__notice" role="status" data-archived-banner="true">
      <span>{archiveReason ? `${copy.workbench.archivedNotice} · ${archiveReason}` : copy.workbench.archivedNotice}</span>
      {typeof runClient.unarchiveRun === 'function' ? (
        <button type="button" className="guided-workbench__button" data-unarchive-run={shownRunId}
          disabled={archiveBusy} onClick={() => void unarchiveShownRun()}>{copy.inbox.unarchive}</button>
      ) : null}
    </div>
  ) : null;

  const nodeHandoffs = (nodeId: string) => (
    <NodeHandoffs nodeId={nodeId} edges={relayView?.graph.edges ?? []} labelOf={nodeLabel} locale={locale}
      onSelect={(id) => selectRelay({ kind: 'edge', id })} />
  );
  const backToOverview = (
    <button type="button" className="context-drawer__button context-drawer__back" onClick={() => selectRelay(null)}>
      {copy.nodeDetail.backToOverview}
    </button>
  );
  const decisionClient = recoveryOpen && recoveryClient ? recoveryClient : runClient;
  const humanDecision = snapshot && shownRunId && (decisionOpen || runDecisionOpen) ? (
    <>
      {/* Every decision goes to the shown run, the same ID its heading names. */}
      {decision && decisionOpen && (
        <>
          <TaskDecisionPolicyEditor
            runId={shownRunId}
            locale={locale}
            policy={policy}
            decisions={openDecisions}
            disabled={!runSynced || Boolean(controlsBusy) || isArchived}
            client={decisionClient}
            onPolicyUpdated={onPolicyUpdated}
            onApprovalRefresh={refreshShownRun}
          />
          <GuidedDecisionDrawer
            key={decision.key}
            open
            primary={primaryTarget === 'task_decision'}
            runId={shownRunId}
            taskId={decision.taskId}
            decisionId={decision.record?.decision_id}
            openDecisions={openDecisions}
            decisionBlocking={snapshot.decision_blocking}
            approvalPolicy={policy}
            newlyExemptDecisionIds={newlyExemptDecisionIds}
            disabled={!runSynced || Boolean(controlsBusy) || isArchived}
            question={decision.question}
            options={decision.options}
            context={decision.context}
            locale={locale}
            title={copy.relay.decisionTitle(decision.taskId)}
            subtitle={<>{copy.relay.inRun} <ShortRunId runId={shownRunId} /></>}
            submitLabel={copy.relay.replyToTask(decision.taskId)}
            resolver={(payload) => payload.decisionId !== undefined
              ? decisionClient.resolveRun(payload.runId, toResolveRunRequest(payload))
              : decisionClient.resolveRunTask(payload.runId, { taskId: payload.taskId, choice: payload.choice, note: payload.note })}
            onConflict={() => refreshShownRun(shownRunId)}
            onStale={viewingOther ? undefined : () => setStaleRunId(shownRunId)}
            onResolved={() => {
              setResolvedDecisionKey(decision.key);
              if (!viewingOther && session?.active_run_id === shownRunId) saveSession({ open_human_gate: null });
              refreshShownRun(shownRunId);
            }}
          />
        </>
      )}
      {runDecision && runDecisionOpen ? (
        <RunDecisionPanel
          key={runDecision.key}
          primary={primaryTarget === 'run_decision'}
          runId={shownRunId}
          question={reasonNotice?.text ?? runDecision.question}
          milestoneId={runDecision.milestoneId}
          decisionId={runDecision.record?.decision_id}
          decisionKind={runDecision.record?.decision_kind}
          approvalPolicy={policy}
          openDecisions={openDecisions}
          decisionBlocking={snapshot.decision_blocking}
          newlyExemptDecisionIds={newlyExemptDecisionIds}
          client={decisionClient}
          onPolicyUpdated={onPolicyUpdated}
          onApprovalRefresh={refreshShownRun}
          locale={locale}
          busy={Boolean(controlsBusy)}
          disabled={!runSynced || isArchived}
          onDecide={async (id, action, note, options) => {
            try {
              const answered = options
                ? Boolean(await decisionClient.resolveRun(id, { decision: action, note, ...options }))
                : await onChangeRun?.(id, action, note) ?? false;
              if (answered) setResolvedDecisionKey(runDecision.key);
              if (options && answered) refreshShownRun(id);
              return answered;
            } catch (failure) {
              const message = decisionErrorText(failure, locale);
              throw message ? new Error(message) : failure;
            }
          }}
        />
      ) : null}
    </>
  ) : null;
  const failurePanel = snapshot && shownRunId && onChangeRun && (failedDecisionKey || recovery?.key === recoveryKey) ? {
    runId: shownRunId, locale, detail: failureDetail(snapshot), busy: Boolean(controlsBusy),
    disabled: !runSynced || isArchived || !failedDecidable || stopBusy || stopPending,
    onRetry: (id: string) => void onChangeRun(id, 'retry'),
    onStopAndReplan: session && !viewingOther ? () => {
      if (recoveryOpen) closeRecovery();
      setConfirmingStop(true);
    } : undefined,
    onLater: () => setResolvedDecisionKey(failedDecisionKey),
    diagnosis: { client: recoveryClient ?? runClient, refreshKey: lastEventId, onRetried: () => refreshShownRun(shownRunId) },
    repair: repairSummary,
  } : null;

  return (
    <div className="guided-workbench" ref={workbenchRef} inert={workspaceSwitchPending}>
      <ol className="guided-workbench__rail" aria-label={copy.workbench.stepsAria}>
        {copy.steps.map(({ title, hint }, index) => (
          <li
            key={RAIL_STEPS[index]}
            className={cn(
              'guided-workbench__step',
              index === railIndex && 'guided-workbench__step--current',
              index < reachedIndex && index !== railIndex && 'guided-workbench__step--done',
            )}
            aria-current={index === railIndex ? 'step' : undefined}
          >
            <button type="button" className="guided-workbench__step-button" disabled={index > reachedIndex}
              title={index > reachedIndex ? copy.workbench.stageNotReached : index === railIndex ? undefined
                : index === reachedIndex ? copy.workbench.stageReturn : copy.workbench.stageLookBack}
              onClick={() => {
                const target = RAIL_STEPS[index];
                setLookBack(shownRunId && index < reachedIndex && target !== 'signoff' ? { runId: shownRunId, step: target } : null);
              }}>
              <span className="guided-workbench__step-index" aria-hidden="true">{index + 1}</span>
              <span className="guided-workbench__step-text">
                <span className="guided-workbench__step-title">{title}</span>
                <span className="guided-workbench__step-hint">{hint}</span>
                {index > reachedIndex ? <span className="sr-only">{copy.workbench.stageNotReached}</span> : null}
              </span>
            </button>
          </li>
        ))}
      </ol>

      <section className="guided-workbench__body" data-step={shownStep}>
        <TermHost className="guided-workbench__terms" stageTerms={STAGE_TERMS[blueprintReview || shownStep === 'setup' || shownStep === 'brainstorm' ? 'blueprint' : shownStep]}>
        {setupMounted || labLineup || (canArchive && (shownStep === 'live' || shownStep === 'signoff')) || (shownStep === 'live' && (snapshot || !viewingOther)) ? <div className="guided-workbench__notice guided-workbench__session-bar">
          {shownStep === 'live' && !blueprintReview && (snapshot || !viewingOther) ? (
            <p id={liveHintId} className="guided-workbench__bar-hint" role={snapshot ? undefined : 'status'}>
              {snapshot ? copy.workbench.nodeHint : copy.workbench.waitingForRun}
            </p>
          ) : null}
          {labLineup && (shownStep !== 'brainstorm' || !lineup) && (
            <div role="status">{copy.labLineup.waiting}{' '}
              <button type="button" className="guided-workbench__button" onClick={onLabLineupDone}>{copy.labLineup.discard}</button>
            </div>
          )}
          {viewedRunId ? (
            <div className="guided-workbench__viewing" data-viewing-run={viewedRunId}>
              <span>{copy.relay.viewingRun}</span>
              <button type="button" className="guided-workbench__button" onClick={backToCurrent}>
                {runId ? copy.relay.backToCurrent : copy.relay.backToBlueprint}
              </button>
            </div>
          ) : null}
          {/* In Build the run history sits in the run overview; the other stages have no drawer, so it sits here. */}
          {recentRuns && recentRuns.length > 0 && onSelectRun && !(shownStep === 'live' && snapshot) ? (
            <div className="guided-workbench__history">
              <RunHistorySelect runs={recentRuns} value={shownRunId ?? ''} locale={locale} onSelect={viewRun} />
            </div>
          ) : null}
          {canArchive && shownRunId && (shownStep === 'live' || shownStep === 'signoff') ? (
            <button type="button" className="guided-workbench__button" data-archive-run={shownRunId}
              disabled={archiveBusy || Boolean(controlsBusy) || stopBusy || childBusy}
              onClick={() => void archiveShownRun()}>
              {copy.inbox.archive}
            </button>
          ) : null}
          <ReadinessCapsule launchResult={launchResult} locale={locale} readiness={readiness} failed={checkFailed} checking={setupReport?.checking ?? true}
            workspacePath={setupReport?.input.workspace?.path ?? workspacePath} expanded={setupShown}
            quotas={topQuotas} nowSec={quotaNowSec}
            onToggle={() => setSetupOpen((open) => !open)}
            onRefresh={() => {
              if (setupReport) void setupReport.recheck().then((fresh) => setRecheckFailed(fresh === null));
              if (apiMode !== 'demo' && typeof client?.refreshQuotas === 'function') {
                void client.refreshQuotas().then(setHealthQuotas);
              }
            }} />
          {session ? (confirmReset ? <div role="group" data-confirm-open="true" aria-label={copy.m3.session.reset}>
            <span>{copy.m3.session.resetConfirm}</span>{' '}
            <button type="button" className="guided-workbench__button" disabled={resetBusy || childBusy || stopBusy || stopPending}
              onClick={() => void resetSession()}>{copy.m3.session.confirmReset}</button>{' '}
            <button type="button" className="guided-workbench__button" disabled={resetBusy}
              onClick={() => setConfirmReset(false)}>{copy.m3.session.cancel}</button>
          </div> : <button type="button" className="guided-workbench__button" disabled={childBusy || stopBusy || stopPending}
            onClick={() => setConfirmReset(true)}>{copy.m3.session.reset}</button>) : null}
          {resetError ? <p className="guided-workbench__error" role="alert">{resetError}</p> : null}
        </div> : null}
        {viewedRunId && !snapshot ? (syncStatus === 'error' ? (
          <div className="guided-workbench__notice" role="alert">
            <span className="guided-workbench__error">{recentRuns && !recentRuns.some((item) => item.id === viewedRunId)
              ? copy.route.unknownRun(shortRunId(viewedRunId)) : copy.relay.loadRunFailed(shortRunId(viewedRunId))}</span>
            <button type="button" className="guided-workbench__button" onClick={() => onSelectRun?.(viewedRunId)}>
              {copy.relay.retry}
            </button>
          </div>
        ) : <p className="guided-workbench__notice" role="status">{copy.relay.loadingRun(shortRunId(viewedRunId))}</p>) : null}
        {session && guidedSession.error ? <div className="guided-workbench__notice" role="alert">
          <span className="guided-workbench__error">{localizeGuidedError(guidedSession.error, locale)}</span>{' '}
          <button type="button" className="guided-workbench__button" onClick={() => void flushSession().catch(() => {})}>
            {copy.m3.session.retrySave}
          </button>
        </div> : null}
        {canRestoreDraft && loadedWorkspace ? <div className="guided-workbench__notice" role="status">
          <span>{copy.m3.session.unsavedDraft}</span>{' '}
          <button type="button" className="guided-workbench__button" disabled={workspaceSwitchPending || resetBusy || childBusy}
            onClick={() => {
              if (switchingWorkspace.current || resetInFlight.current || guidedSession.canSave === false) return;
              saveSession({ brainstorm: recoveredDraft });
              draftRecovery?.delete(loadedWorkspace.path);
              setRestoredDraftVersion((value) => value + 1);
              void flushSession().catch(() => {});
            }}>
            {copy.m3.session.restoreDraft}
          </button>
        </div> : null}
        {apiMode !== null && apiMode !== 'demo' && !guidedSession.loading && !session && guidedSession.error ? (
          <div className="guided-workbench__notice" role="alert">
            <span className="guided-workbench__error">{localizeGuidedError(guidedSession.error, locale)}</span>
            <button type="button" className="guided-workbench__button" onClick={() => setSessionAttempt((attempt) => attempt + 1)}>
              {copy.m3.brainstorm.reload}
            </button>
          </div>
        ) : null}
        {shownStep === 'setup' && !session && (guidedSession.loading || apiMode === null) ? (
          <p className="guided-workbench__hint" role="status">{locale === 'zh' ? '正在加载会话…' : 'Loading session…'}</p>
        ) : null}
        {shownStep === 'setup' && setupMounted && !setupShown ? (
          needsSetup ? (
            <section className="guided-workbench__start" aria-label={copy.m3.readiness.setupNeededTitle}>
              <h2>{copy.m3.readiness.setupNeededTitle}</h2>
              <ul>
                {[...readinessReasonTexts(readiness, checkFailed, locale),
                  ...(firstUse === 'first' ? [copy.m3.readiness.teamNotAccepted] : [])].map((reason) => <li key={reason}>{reason}</li>)}
              </ul>
              <button type="button" className="guided-workbench__button" data-primary={primaryTarget === 'open_setup' ? 'true' : undefined}
                onClick={() => setSetupOpen(true)}>{copy.m3.readiness.openSetup}</button>
            </section>
          ) : <p className="guided-workbench__hint" role="status">{copy.m3.readiness.checkingHint}</p>
        ) : null}
        {/* The wizard stays mounted: it owns what readiness is read from, and only shows when needed or asked for. */}
        {setupMounted ? (
          <Sheet open={setupShown} title={copy.m3.readiness.panelTitle} onClose={() => setSetupOpen(false)}>
            <div className="guided-workbench__setup" hidden={!setupShown}>
              {shownStep !== 'setup' && <button type="button" className="guided-workbench__button"
                onClick={() => setSetupOpen(false)}>{copy.m3.readiness.hide}</button>}
              <GuidedSetupStep
                locale={locale}
                activePrimary={primaryTarget === 'setup'}
                api={client}
                apiMode={apiMode}
                onToast={onToast}
                guidedSession={session && !resetBusy ? guidedSession : undefined}
                onWorkspaceChanged={({ path, generation }, saveError) => {
                  if (saveError) onToast?.(saveError, 'err');
                  if (generation === undefined) handleWorkspaceChanged(path);
                  else dispatchWorkspaceChanged({ path, generation });
                }}
                blueprintCustomized={blueprintCustomized}
                firstUse={firstUse}
                onFirstUseRead={reportFirstUse}
                onAcceptRecommendation={async (selected) => {
                  await client.saveLastUsedLineup({
                    roles: selected.roles, model_overrides: selected.model_overrides ?? {},
                    profile_id: null, profile_name: null,
                  });
                  setFirstUse('accepted');
                }}
                onConfigureManually={() => setEditorRequested(true)}
                initialRoles={lineup?.roles ?? null}
                initialModelOverrides={lineup?.model_overrides ?? null}
                onReadiness={reportSetup}
                deferInitialScan={landingPending}
                autoContinue={!landingPending && shownStep === 'setup' && advancing && !setupOpen && !resetBusy && !workspaceSwitchPending}
                continueLabel={shownStep === 'setup' ? undefined : copy.m3.readiness.done}
                onReady={(ready) => {
                  if (switchingWorkspace.current) return;
                  setSetupOpen(false);
                  // During a run the wizard only fixes the folder and tools; the stage stays with the run.
                  if (runId || resetBusy || resetInFlight.current) return;
                  if (blueprintCustomized) return;
                  setLineup(ready);
                  // A serialized value replaces the previous selection instead of recursively merging role maps.
                  if (session && guidedSession.canSave !== false) {
                    saveSession({ active_stage: 'blueprint', workflow: {
                      guided_selected_lineup: JSON.stringify(ready), guided_selected_run_id: session.active_run_id,
                    } });
                    void flushSession().then(() => setStep(nextStep('setup'))).catch(() => {});
                  } else setStep(nextStep('setup'));
                }}
              />
            </div>
          </Sheet>
        ) : null}

        {shownStep === 'brainstorm' && lineup && (
          <div ref={setBlueprintPanel} className="guided-workbench__panel guided-workbench__panel--wide">
            <LaunchApprovalContext.Provider value={{
              budget: loadedWorkspace && mode === 'local' ? {
                client, workspace: loadedWorkspace, parentRunId: replanContext?.run_id, conflict: previewConflict,
              } : undefined,
              policy: replanContext ? replanContext.approval_policy ?? null : projectApprovalPolicy,
              inherited: replanContext !== null,
              saved: pendingApproval(session)?.fields ?? null,
              prepare: (fields) => { launchApproval.current = fields; },
            }}>
              <CrossReviewLaunchContext.Provider value={{
                ...crossReview, dispatch: dispatchCrossReview, pendingSnapshot: pendingCrossReview(session)?.snapshot ?? null,
              }}>
                <GuidedBrainstormStep
                  key={restoredDraftVersion}
                  locale={locale}
                  active={launchActive} launchResult={launchResult} sceneOffer={sceneOffer} policySlot={launchPolicySlot}
                  {...projectPolicy} subscriptionOnly={subscriptionOnly ?? projectPolicy.subscriptionOnly}
                  onResetSubscriptionOnly={onResetSubscriptionOnly} quotas={topQuotas}
                  onLaunchStateChange={setEffectiveLaunchState}
                  suppressPrimary={!active || primaryTarget !== 'brainstorm'}
                  lineup={lineup}
                  api={brainstormApi}
                  services={client}
                  firstUse={firstUse}
                  onLastUsedSaved={() => reportFirstUse('configured')}
                  lineupEditorRequested={editorRequested}
                  onLineupEditorOpened={() => setEditorRequested(false)}
                  upgradeSession={upgradeSession}
                  upgradeClient={mode === 'local' ? client : undefined}
                  guidedSession={{ ...guidedSession, save: saveBlueprint }}
                  workspaceSwitchPending={workspaceSwitchPending}
                  hints={hints}
                  carriedDraft={carriedDraft}
                  onCarryDraft={(text) => setCarriedDraft(carryRfcDraft(text))}
                  onBusyChange={setChildBusy}
                  allowReplanLaunch
                  labLineup={adjustment ?? labLineup}
                  onLabLineupApplied={lineupApplied}
                  defaultsVersion={defaultsVersion}
                  providersVersion={providersVersion}
                  configIsDefault={workspaceInfo?.config_is_default === true}
                  onOpenBudget={onOpenBudget}
                  sceneTable={sceneTable}
                  onSceneModeUpdated={onSceneModeUpdated}
                  onOpenSceneSettings={onOpenSceneSettings}
                  lineupDraftRef={draft}
                  onOpenProviders={onOpenProviders}
                  launchBlockCode={readiness?.reasons[0]?.code}
                  projectPath={workspacePath}
                  launchBlock={review?.saving ? MESSAGES[locale].launch.reviewSeparation.saving : launchBlock}
                  onOpenSetup={() => setSetupOpen(true)}
                  checkReadiness={checkBeforeLaunch}
                  authUnverified={authUnverified}
                  onLaunched={(launchedRunId, warnings) => {
                    setPreviewConflict(undefined);
                    setStaleRunId(null);
                    setResolvedDecisionKey(null);
                    if (replanContext && onToast) {
                      onToast(copy.m3.revision.created, 'ok');
                      if (warnings?.length) onToast(warnings.map((entry) => fallbackWarningText(entry, locale)).join(' '), 'ok');
                      setLaunchWarnings(null);
                    } else {
                      setLaunchWarnings(warnings?.length ? { runId: launchedRunId, entries: warnings } : null);
                    }
                    setRunId(launchedRunId);
                    setStep(nextStep('brainstorm'));
                    onFollowRun(launchedRunId);
                  }}
                />
              </CrossReviewLaunchContext.Provider>
            </LaunchApprovalContext.Provider>
            {replanContext && !manualRevision && (
              <section className="guided-workbench__replan-context" aria-label={copy.m3.failed.details}>
                <h2>{copy.m3.failed.details}</h2>
                <pre>{replanText || copy.m3.failed.noDetails}</pre>
              </section>
            )}
          </div>
        )}

        {lookBackStep && shownRunId ? (
          <div className="guided-workbench__notice" role="status" data-look-back={lookBackStep}>
            <span>{runStep === 'live' ? copy.workbench.lookBack.building : copy.workbench.lookBack.built}</span>
            <button type="button" className="guided-workbench__button" onClick={() => setLookBack(null)}>
              {runStep === 'live' ? copy.workbench.lookBack.backToBuild : copy.workbench.lookBack.backToSignoff}
            </button>
          </div>
        ) : null}
        {blueprintReview && shownRunId ? (
          <div className="guided-workbench__stage">
            <BlueprintReview runId={shownRunId} client={runClient} snapshot={snapshot} locale={locale}
              lineup={session?.active_run_id === shownRunId ? session.workflow.lineup : null} />
          </div>
        ) : null}

        {shownStep === 'live' && shownRunId && (
          <div className="guided-workbench__live" hidden={blueprintReview}>
            {launchNotice}
            {/* The banners below belong to the current run; an older run only offers the way back above. */}
            {stale ? (
              <div className="guided-workbench__notice" role="status">
                <span>{locale === 'zh' ? '此运行已被替代或已过期，只能查看。' : 'This run has been superseded or is stale and is read-only.'}</span>
                <button type="button" className="guided-workbench__button"
                  disabled={findingCurrent} onClick={() => void followCurrentRun()}>
                  {locale === 'zh' ? '返回当前运行' : 'Go to current run'}
                </button>
              </div>
            ) : null}
            {reasonNotice ? (
              <div className="guided-workbench__notice" role="status"
                data-auth-expired={reasonNotice.reason === 'auth_expired' ? 'true' : undefined}
                data-gate-environment-error={reasonNotice.reason === 'gate_environment_error' ? 'true' : undefined}>
                <span><MarkdownInline text={reasonNotice.text} /></span>
              </div>
            ) : null}
            {archivedBanner}
            {recoveryOpen && failurePanel && (
              <Suspense fallback={<p role="status">{recoveryCopy[locale].loading}</p>}>
                <RecoveryDialog key={recoveryKey} {...failurePanel} client={recoveryClient} workspacePath={recoveryWorkspace?.path}
                  onLater={closeRecovery}>
                  {humanDecision || (limitPause && pausedBanner)}
                </RecoveryDialog>
              </Suspense>
            )}
            {!stale && !isArchived && (supportsRecovery
              ? failurePanel && !stopPending && !failedDecisionOpen && !repairExit
              : failedDecidable && snapshot?.run?.status === 'FAILED' && (!stopPending || stopBusy)) ? (
              <GuidedFailedBanner detail={failureDetail(snapshot)} busy={stopBusy || Boolean(controlsBusy)}
                primary={primaryTarget === 'failed_banner'}
                recovery={supportsRecovery ? { status: copy.relay.overview.statuses[String(shownStatus)], onOpen: openRecovery } : undefined}
                onRetry={onChangeRun ? () => void onChangeRun(shownRunId, 'retry') : undefined}
                onStopAndReplan={session && !viewingOther ? () => setConfirmingStop(true) : undefined} />
            ) : null}
            {!viewingOther && stopBusy && (snapshot?.run?.status !== 'FAILED' || stopPending) ? (
              <p className="guided-workbench__notice" role="status">{copy.m3.failed.stopping}</p>
            ) : null}
            {!viewingOther && stopPending && !stopBusy && !stale ? (
              <div className="guided-workbench__notice" role="status">
                <span>{locale === 'zh' ? '停止请求已提交，请确认运行已完全停止后再重新规划。' : 'The stop was requested. Confirm it has settled before replanning.'}</span>
                <button type="button" className="guided-workbench__button" data-primary={primaryTarget === 'retry_stop' ? 'true' : undefined}
                  onClick={() => void stopAndReplan()}>
                  {locale === 'zh' ? '重新确认停止' : 'Retry stop'}
                </button>
              </div>
            ) : null}
            {stopConfirmation}
            {!viewingOther && stopError ? <p className="guided-workbench__error" role="alert">{stopError}</p> : null}
            {target?.status === 'stale' && !viewingOther && (
              <div className="guided-workbench__notice" role="status" data-decision-stale={target.reason}>
                <span>
                  {target.reason === 'workspace_changed'
                    ? copy.briefing.staleWorkspace
                    : target.reason === 'policy_changed'
                      ? copy.briefing.stalePolicy
                      : copy.briefing.staleHandled}
                </span>
                <button type="button" className="guided-workbench__button" onClick={() => openDecisionInbox()}>
                  {copy.briefing.backToInbox}
                </button>
              </div>
            )}
            {!(recoveryOpen && limitPause) && pausedBanner}
            {snapshot && relayView && (
              <div className="guided-workbench__live-main">
                <div className="guided-workbench__canvas" aria-describedby={liveHintId}>
                  <GuidedLiveCanvas view={relayView} handoffs={handoffList} selection={relaySelection} locale={locale}
                    manualModels={manualModels?.marks} waitingNodeIds={waitingNodeIds} onSelect={selectRelay} />
                </div>
                <ContextDrawer locale={locale} owner={owner}
                  pendingSelectionNotice={owner === 'decision' && Boolean(selectedNode && (detailTaskId || selectedMilestoneId))}>
                  {handoffsFailed ? (
                    <p className="context-drawer__notice" role="status">
                      <span>{copy.relay.handoffsFailed}</span>
                      <button type="button" className="context-drawer__button"
                        onClick={() => setHandoffsAttempt((attempt) => attempt + 1)}>{copy.relay.retry}</button>
                    </p>
                  ) : null}
                  <DrawerPanel panel="decision" owner={owner}>
                    {!recoveryOpen && humanDecision}
                    {failedDecisionKey && failedDecisionOpen && failurePanel && (
                      <FailedRunDecisionPanel key={failedDecisionKey} {...failurePanel}
                        primary={primaryTarget === 'failed_decision'} onOpenRecovery={supportsRecovery ? openRecovery : undefined} />
                    )}
                  </DrawerPanel>
                  <DrawerPanel panel="task" owner={owner}>
                    <NodeDetailDrawer
                      runId={shownRunId}
                      taskId={detailTaskId}
                      locale={locale}
                      costReported={detailTaskId ? taskCostReported(snapshot.events, detailTaskId) : undefined}
                      fetcher={(id, taskId) => runClient.getRunTaskDetail(id, taskId, locale)}
                      onBack={() => selectRelay(null)}
                      backLabel={planSignoffAside ? MESSAGES[locale].guided.decision.planSignoff.back : undefined}
                      audit={detailTaskId ? {
                        task: snapshot.tasks.find((task) => task.id === detailTaskId) ?? null,
                        events: snapshot.events.filter((event) => event.task_id === detailTaskId),
                      } : undefined}
                    />
                    {selectedNode && detailTaskId ? nodeHandoffs(selectedNode.id) : null}
                    {detailTaskId ? nodeModelEditor('task', detailTaskId) : null}
                    {detailTaskId && String(snapshot.tasks.find((task) => task.id === detailTaskId)?.status) === 'COOLDOWN' ? (
                      <QuotaStatusSection locale={locale} quotas={snapshot.quotas} nowSec={quotaNowSec} />
                    ) : null}
                    {detailTaskId && loadLiveOutput
                      && ['RUNNING', 'REVIEWING'].includes(String(snapshot.tasks.find((task) => task.id === detailTaskId)?.status)) ? (
                      <LiveCallOutput key={`${shownRunId}:${detailTaskId}`} mode="target" enabled={owner === 'task'} locale={locale}
                        load={(offset, raw) => loadLiveOutput(shownRunId, { target: detailTaskId, offset, raw })} />
                    ) : null}
                    {detailTaskId ? (
                      <GateActivity runId={shownRunId} scope="task" targetId={detailTaskId} locale={locale}
                        events={snapshot.events} receipts={receipts} nowSec={liveNowSec} loadLog={loadGateLog}
                        active={snapshot.tasks.find((task) => task.id === detailTaskId)?.status === 'GATE_CHECKING'} />
                    ) : null}
                  </DrawerPanel>
                  {owner === 'node' && selectedNode ? (
                    <DrawerPanel panel="node" owner={owner}>
                      {backToOverview}
                      <RelayNodePanel
                        node={selectedNode}
                        state={relayView.nodeStates[selectedNode.id] ?? 'idle'}
                        locale={locale}
                        models={snapshot.telemetry?.models}
                        leanFlow={isLeanFlowRun(snapshot.events)}
                        panelTrace={selectedPanelTrace}
                        focusProposalId={focusProposalId}
                        onSelectProposal={selectProposal}
                      />
                      {nodeHandoffs(selectedNode.id)}
                      {selectedMilestoneId ? nodeModelEditor('milestone', selectedMilestoneId) : null}
                      {selectedMilestoneId && loadLiveOutput
                        && snapshot.milestones.find((ms) => ms.id === selectedMilestoneId)?.status === 'RUNNING' ? (
                        <LiveCallOutput key={`${shownRunId}:${selectedMilestoneId}`} mode="target" enabled locale={locale}
                          load={(offset, raw) => loadLiveOutput(shownRunId, { target: selectedMilestoneId, offset, raw })} />
                      ) : null}
                      {selectedMilestoneId ? (
                        <GateActivity runId={shownRunId} scope="milestone" targetId={selectedMilestoneId} locale={locale}
                          events={snapshot.events} receipts={receipts} nowSec={liveNowSec} loadLog={loadGateLog}
                          active={snapshot.milestones.find((ms) => ms.id === selectedMilestoneId)?.status === 'RUNNING'} />
                      ) : null}
                    </DrawerPanel>
                  ) : null}
                  {owner === 'handoff' && selectedEdge ? (
                    <DrawerPanel panel="handoff" owner={owner}>
                      {backToOverview}
                      <HandoffCard key={selectedEdge.id} runId={shownRunId} handoff={handoffForEdge(selectedEdge, handoffList)}
                        fromLabel={nodeLabel(selectedEdge.source)} toLabel={nodeLabel(selectedEdge.target)} locale={locale}
                        loadArtifact={(key) => runClient.getRunArtifact(shownRunId, key)} />
                    </DrawerPanel>
                  ) : null}
                  {owner === 'overview' ? (
                    <DrawerPanel panel="overview" owner={owner}>
                      <RunOverviewPanel onOpenPricing={onOpenPricing}
                        primaryAction={primaryTarget === 'overview'}
                        onExportCase={(id) => setCaseExportRunId(id)}
                        snapshot={target ? { ...snapshot, approval_policy: policy, open_decisions: openDecisions } : policySnapshot ?? snapshot}
                        view={relayView}
                        locale={locale}
                        projectLimits={projectLimits}
                        liveNowSec={liveNowSec}
                        controls={onChangeRun && !reached.length && !repairExit ? {
                          busy: Boolean(controlsBusy),
                          synced: runSynced,
                          changeRun: (id, action) => void onChangeRun(id, action),
                        } : undefined}
                        // The existing stop and replan flow, only where it already allows stopping the current run.
                        onStop={!viewingOther && session && !stale && !stopBusy && !stopPending
                          && ((!supportsRecovery && snapshot.run?.status === 'FAILED') || snapshot.run?.status === 'PAUSED')
                          ? () => { setResumeError(null); setConfirmingStop(true); } : undefined}
                        client={runClient}
                        onToast={onToast}
                        newlyExemptDecisionIds={newlyExemptDecisionIds}
                        onPolicyUpdated={onPolicyUpdated}
                        onApprovalRefresh={refreshShownRun}
                        history={recentRuns && onSelectRun ? { runs: recentRuns, onSelect: viewRun } : undefined}
                        onSelectTask={(taskId) => selectRelay({ kind: 'node', id: `${LIVE_TASK_NODE_PREFIX}${taskId}` })}
                      />
                    </DrawerPanel>
                  ) : null}
                </ContextDrawer>
              </div>
            )}
          </div>
        )}

        {runStep === 'signoff' && shownRunId && snapshot && (
          <div className="guided-workbench__stage" hidden={lookBackStep !== null}>
            {launchNotice}
            {archivedBanner}
            <div className="guided-workbench__panel">
              <Suspense fallback={<p role="status">{copy.relay.loadingRun(shortRunId(shownRunId))}</p>}>
                <GuidedSignOffPanel
                  runId={shownRunId}
                  client={runClient}
                  archived={isArchived}
                  primary={primaryTarget === 'signoff'}
                  repair={repairSummary}
                  runStatus={typeof snapshot.run?.status === 'string' ? snapshot.run.status : undefined}
                  summary={{
                    ...signOffSummaryFromSnapshot(snapshot),
                    reportUrl: typeof runClient.runReportUrl === 'function' ? runClient.runReportUrl(shownRunId) : '',
                    totalCostUsd: snapshot.telemetry?.billing?.total_cost_usd ?? null,
                    usage: snapshot.telemetry?.billing ?? null,
                    workspacePath,
                    deliverables: signOffDeliverablesFromSnapshot(snapshot),
                  }}
                  locale={locale}
                  priorRfc={session?.brainstorm.latest_rfc_draft}
                  lineageLoader={lineageLoader}
                  rollbacker={(id, mode) => runClient.rollbackRun(id, mode)}
                  rfcLoader={typeof runClient.getRunRfc === 'function' ? (id) => runClient.getRunRfc(id).then((r) => r.rfc) : undefined}
                  diffLoader={typeof runClient.getRunDiff === 'function' ? (id, file) => runClient.getRunDiff(id, file) : undefined}
                  childRunIds={recentRuns?.filter((r) => r.parent_run_id === shownRunId).map((r) => r.id)}
                  onBusyChange={setChildBusy}
                  onRequestRevision={async ({ runId: id, prior_rfc, requested_changes, line_annotations }) => {
                    // Only the current run can be revised; an older run shown here gets no new abilities.
                    if (id !== runId) throw new Error(copy.m3.errors.RUN_STALE);
                    const result = await stopAndReplan({ prior_rfc, requested_changes,
                      ...(line_annotations ? { line_annotations } : {}) });
                    if (!result) throw new Error(copy.m3.errors.RUN_STALE);
                    return result;
                  }}
                  finalizer={async (id, payload) => {
                    try { return await signOffClient.finalizeRun(id, payload); }
                    catch (failure) { if (isStaleRunError(failure)) setStaleRunId(id); throw failure; }
                  }}
                  reportFetcher={typeof runClient.getRunReport === 'function' ? (id, lang) => runClient.getRunReport(id, lang) : undefined}
                  evidenceLoader={evidenceLoader}
                  gateReceipts={receipts}
                  translationLoader={translationLoader}
                  landingPending={landingPending}
                  onOpenExpressionStyle={onOpenExpressionStyle}
                  onConfirmBinding={(body) => runClient.confirmCriterionBinding(shownRunId, body).then(() => {})}
                  onOpenTask={(taskId) => setSignOffTask({ runId: shownRunId, taskId })}
                  onOpenPath={typeof runClient.openWorkspacePath === 'function' ? (opts) => runClient.openWorkspacePath(opts) : undefined}
                  stashRestorer={typeof runClient.restoreWorkspaceStash === 'function' ? (sha) => runClient.restoreWorkspaceStash(sha) : undefined}
                  approvalLoader={approvalLoader}
                  gateLogLoader={loadGateLog}
                  onFinalized={(result) => {
                    setLastSignOff({ runId: shownRunId, action: result.action });
                    refreshShownRun(shownRunId);
                  }}
                />
                <LandingReady />
              </Suspense>
              {signOffTaskId ? (
                <InspectorPanel modal title={copy.nodeDetail.title} onClose={() => setSignOffTask(null)}>
                  <NodeDetailDrawer runId={shownRunId} taskId={signOffTaskId} locale={locale}
                    costReported={taskCostReported(snapshot.events, signOffTaskId)}
                    fetcher={(id, tid) => runClient.getRunTaskDetail(id, tid, locale)} />
                </InspectorPanel>
              ) : null}
              {pausedBanner}
            </div>
          </div>
        )}

        {route !== null && caseExportRunId !== null && (
          <Suspense fallback={null}>
            <ExportCaseModal open onClose={() => setCaseExportRunId(null)}
              client={runClient} runId={caseExportRunId} anonymizeRunIdByDefault defaultTitle={MESSAGES[locale].transfer.exportCaseModal.defaultTitle}
              onToast={onToast} />
            <LandingReady />
          </Suspense>
        )}

        {/* The dock belongs to Build and Sign-Off only, under the stage. */}
        {hasDock ? (
          <BottomDock
            key={shownRunId}
            signOff={shownStep === 'signoff'}
            runId={shownRunId}
            snapshot={snapshot}
            receipts={receipts}
            receiptsFailed={handoffsFailed && receipts === null}
            locale={locale}
            syncStatus={syncStatus}
            reconnecting={reconnecting}
            loadArtifact={(key) => runClient.getRunArtifact(shownRunId, key)}
            loadRelayTimeline={loadRelayTimeline}
            loadLiveOutput={loadLiveOutput && ((call, offset, raw) => loadLiveOutput(shownRunId, { call, offset, raw }))}
            loadGateLog={loadGateLog}
            nowSec={liveNowSec}
            action={dockAction}
          />
        ) : null}
        </TermHost>
      </section>
    </div>
  );
}

function WorkspaceWorkbench({ draftRecovery, upgradeSession, ...props }: GuidedWorkbenchProps & {
  draftRecovery: Map<string, BlueprintDraft>;
  upgradeSession: ModelUpgradeSession;
}) {
  return useGuidedWorkbenchView(props, draftRecovery, upgradeSession);
}

export function GuidedWorkbench(props: GuidedWorkbenchProps) {
  const [workspace, setWorkspace] = useState<WorkspaceIdentity | null>(null);
  const [skipped, setSkipped] = useState<ReadonlySet<string>>(() => new Set());
  const [failedDismissals, setFailedDismissals] = useState<ReadonlySet<string>>(() => new Set());
  const localUpgradeSession: ModelUpgradeSession = {
    failedDismissals,
    onDismissFailed: ids => setFailedDismissals(new Set(ids)),
    skipped,
    onSkip: fingerprints => setSkipped(previous => new Set([...previous, ...fingerprints])),
  };
  const [draftRecovery] = useState(() => new Map<string, BlueprintDraft>());
  useEffect(() => subscribeWorkspaceChanged(setWorkspace), []);
  // A new workspace starts with its own session, readiness and run selection.
  return <WorkspaceWorkbench key={workspace ? `${workspace.generation}:${workspace.path}` : undefined}
    {...props} draftRecovery={draftRecovery} upgradeSession={props.upgradeSession ?? localUpgradeSession} />;
}
