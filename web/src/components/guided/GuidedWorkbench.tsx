import { hasActiveOverlay } from '../../lib/overlay';
import './GuidedWorkbench.css';
import { openDecisionInbox } from './DecisionInbox';
import { recoveryCopy } from './recoveryCopy';
import { useMounted } from '../settings/SettingsLayout';
import { lazy, Suspense, useCallback, useEffect, useId, useImperativeHandle, useLayoutEffect, useMemo, useReducer, useRef, useState } from 'react';
import {
  ApiError, cliEntryReady, CrossReviewPlanChangedError, type RepairPreviewRequest, type ApiMode, type ApprovalPolicySummary, type BatonApiClient, type CrossReviewSnapshot,
  type FinalizeAction, type PhaseMetric, type GateReceipt, type GuidedSession, type GuidedSessionSnapshot,
  type OpenDecision, type RecommendedLineup, type RoleFallbackWarning, type RunHandoff, type RunLineageFields,
  type RunPanelTraceResponse, type RunSnapshot, type SceneModeResponse, type SceneTable, type StopAndReplanResult, type UpdateRunApprovalPolicyResult,
  type WorkflowLineup, type WorkspaceInfo,
  type NodeModelsResponse, type PutNodeModelRequest,
} from '../../api/client';
import { useLiveClock } from '../../engine/liveClock';
import { buildLiveRunGraph, PANEL_SPECIALIST_NODE_PREFIX } from '../../engine/liveRunGraph';
import { handoffForEdge } from '../../engine/relayHandoffs';
import { MESSAGES, type Locale } from '../../i18n/messages';
import { isRunLimitKey, limitPauseNotice, resumeAllowanceLabel } from '../../i18n/runLimits';
import { isRunArchived, type RunAction, type RunSyncStatus } from '../../state/runStore';
import type { ExecutionState, LiveRunSnapshot, ProviderQuotaEntry, RunLimits, RunListItem } from '../../types/graph';
import { formatRoute, locationOf, type Route, type RunRoute } from '../../lib/hashRoute';
import {
  hasLandingParams, highlightElement, landingParentLabel, notifyLandingData, registerLanding, resolveDecisionLanding, stripLocationParams,
  type LandingContext, type LandingResult, type ReasonCode,
} from '../../lib/locationLanding';
import { gatesForPreset, isPolicyGateKind, normalizeGates } from '../../policy/approvalPolicy';
import type { LabLineupHandoff } from '../lab/labLineup';
import type { ToastOptions } from '../types';
import {
  carryRfcDraft, CrossReviewLaunchContext, crossReviewLaunchReducer, initialCrossReviewLaunch,
  needsCrossReviewConfirmation, useRfcCheckHints,
} from '../inspector/launchWizard';
import { dispatchWorkspaceChanged, isWorkspaceIdentity, sameWorkspace, subscribeWorkspaceChanged, type WorkspaceIdentity } from '../../lib/workspaceEvents';
import { cn } from '../../lib/utils';
import { TermHost } from '../term/TermHost';
import { BottomDock, type DockAction } from './BottomDock';
import {
  ContextDrawer, DrawerPanel, FailedRunDecisionPanel, NodeHandoffs, RelayNodePanel, RunDecisionPanel, RunHistorySelect, RunOverviewPanel, shortRunId, ShortRunId,
  TaskDecisionPolicyEditor, type DrawerOwner,
} from './ContextDrawer';
import { clearBrainstorm, formatReplanDetails, GuidedBrainstormStep, type GuidedBrainstormApi, type GuidedBrainstormStepProps, type LaunchPayload, type LineupDraft } from './GuidedBrainstormStep';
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
import type { GuidedLiveCanvasProps } from './GuidedLiveCanvas';
import { BrandMark } from '../ui/BrandMark';
import { InspectorPanel } from '../ui/InspectorPanel';
import { Sheet } from '../ui/Sheet';
import { launchReadiness } from './launchReadiness';
import { type LaunchShellSlots, fallbackWarningText, LaunchApprovalContext, type LaunchApprovalFields } from './GuidedLaunchBar';
import { GuidedSetupStep, workspaceReadiness, type SetupReadinessInput, type SetupReadinessReport } from './GuidedSetupStep';
import type { SignOffDeliverable, SignOffSummary } from './GuidedSignOffPanel';
import { useRepairSummary } from './FailureRecoverySection';
import { eventPayload as asRecord, isCompletedTask, loadSignOffLineage } from './signOffLineage';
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
import { blueprintEdits, openRfcEditor, useGuidedSession, type BlueprintDraft, type GuidedSessionSwitchLock } from './useGuidedSession';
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
/** Event kinds that `derive_handoffs` and `gate_receipts` in evidence.py never read. Any other kind reads them again. */
const HANDOFF_PROGRESS = new Set<unknown>(['progress', 'gate_command_claimed', 'gate_started']);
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
  for (let i = snapshot.events.length - 1; i >= 0; i -= 1) {
    const row = snapshot.events[i];
    if (row.kind === 'human_decision') break;
    if (row.kind === 'human_attention_required' && eventPayload(row)?.category === 'waiting_human') return row;
  }
}

function preferredDecision(snapshot: RunSnapshot, exemptIds?: readonly string[]): OpenDecision | undefined {
  const decisions = snapshot.open_decisions;
  return decisions?.find(({ decision_id }) => exemptIds?.includes(decision_id))
    ?? decisions?.find(({ task_id }) => task_id !== null) ?? decisions?.[0];
}

function typedWaitingEvent(snapshot: RunSnapshot, decision: OpenDecision): Record<string, unknown> | undefined {
  // A snapshot keeps only recent events, so an older decision brings its question itself.
  return [...snapshot.events].reverse().find((event) => event.kind === 'waiting_human_decision'
    && eventPayload(event)?.decision_id === decision.decision_id)
    ?? (decision.prompt ? { ...decision, message: decision.prompt } : undefined);
}

/**
 * The open human decision of a WAITING_HUMAN run: the latest `waiting_human` attention event,
 * falling back to any task the backend marked WAITING_HUMAN. The resolve endpoint needs a task id,
 * so a decision without one returns null. A paused run can hold an open one too, and cannot resume before it is answered.
 */
export function waitingDecision(snapshot: RunSnapshot | null, selected?: OpenDecision): WaitingDecision | null {
  const run = snapshot?.run;
  if (!snapshot || !run) return null;
  const record = selected ?? preferredDecision(snapshot);
  if (run.status !== 'WAITING_HUMAN' && !(record && run.status === 'PAUSED')) return null;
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
  const options = record?.options ? optionsFromEvent(record) : !hasExplicitOptions(event) && planAmendment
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
  if (!snapshot || !run) return null;
  const record = selected ?? preferredDecision(snapshot);
  if (run.status !== 'WAITING_HUMAN' && !(record && run.status === 'PAUSED')) return null;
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
    const review = asRecord(ms.review_json);
    const note = cleanDeliverableNote(review?.summary);
    if (mid && note) milestoneReviewSummary.set(mid, note);
  }

  return snapshot.tasks.map((task, idx) => {
    const id = typeof task.id === 'string' && task.id ? task.id : `task-${idx + 1}`;
    const title = typeof task.title === 'string' && task.title.trim() ? task.title.trim() : id;
    const status = typeof task.status === 'string' && task.status ? task.status : 'PENDING';
    const mid = typeof task.milestone_id === 'string' ? task.milestone_id : '';
    const taskReview = asRecord(task.last_review_json);
    const spec = asRecord(task.spec_json);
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
    // The server takes what follows the first marker as the blueprint, and any device can save these words.
    const words = revision?.run_id === parentId ? [revision.requested_changes, revision.line_annotations] : [];
    const marker = /Revised blueprint:(?=$|(?:\r\n|\r(?!\n)|\n){2})/g;
    return [...words.map((text) => typeof text === 'string' ? text.trim().replace(marker, '$& ') : ''),
      `Revised blueprint:\n\n${payload.rfc_markdown}`].filter(Boolean).join('\n\n');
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
        workspace, ...(session.revision === undefined ? [] as const : [session.revision] as const));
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
    // The parent's team stays, unless one from the Lab was taken for this revision.
    const result = await revisionClient.requestChanges(parentId, note, payload.criterion_bindings, payload.approval_policy,
      payload.unattended && { confirmation: payload.unattended.confirmation },
      latest.workflow.lineup.remembered === false ? payload.lineup : undefined);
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
      if (recoveryFailure instanceof ApiError && ['WORKSPACE_CHANGED', 'SESSION_CONFLICT'].includes(recoveryFailure.code ?? '')) throw recoveryFailure;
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
  return formatReplanDetails(context, 'workbench');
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

/** What the Build relay graph has selected; it lives in the workbench only, never in the Pro view. */
export type RelaySelection = { kind: 'node' | 'edge'; id: string };

/** The drawer's one owner: a pending decision, then the selected object, then the run overview. */
export function drawerOwner(decisionPending: boolean, selection: RelaySelection | null): DrawerOwner {
  if (decisionPending) return 'decision';
  if (!selection) return 'overview';
  if (selection.kind === 'edge') return 'handoff';
  return taskIdFromNodeId(selection.id) ? 'task' : 'node';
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
  draftRecovery?: Map<string, BlueprintDraft>;
  onBlueprintPending?(pending: boolean): void;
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
  onToast?: (message: string, kind?: 'ok' | 'warn' | 'err', options?: ToastOptions) => void;
}

type OptionalRunCall = 'getRunGateLog' | 'getRunLiveOutput' | 'getRunEvidence' | 'translateRunTexts' | 'getRunApproval' | 'getRunPanelTrace';
/** One run call of this client; undefined when an older client does not have it. */
function optionalCall<K extends OptionalRunCall>(client: BatonApiClient, name: K) {
  return typeof client[name] === 'function' ? client[name].bind(client) as BatonApiClient[K] : undefined;
}

/** Guided Mode shell: Workspace → Blueprint → Build (live canvas) → Sign-Off. */
const GuidedSignOffPanel = lazy(() => import('./GuidedSignOffPanel').then(({ GuidedSignOffPanel }) => ({ default: GuidedSignOffPanel })));
// A canvas that cannot load must not take the drawer, the dock and the pending decision down with it.
const GuidedLiveCanvas = lazy(() => import('./GuidedLiveCanvas').then(({ GuidedLiveCanvas }) => ({ default: GuidedLiveCanvas }),
  () => ({ default: CanvasLoadFailed })));
const RecoveryDialog = lazy(() => import('./RecoveryDialog'));
const ExportCaseModal = lazy(() => import('../transfer/ExportCaseModal').then(({ ExportCaseModal }) => ({ default: ExportCaseModal })));

function CanvasLoadFailed({ locale }: GuidedLiveCanvasProps) {
  return <p className="guided-workbench__hint" role="alert">{locale === 'zh' ? '画布加载失败，请刷新页面重试。' : 'Could not load the canvas. Reload the page to try again.'}</p>;
}

/** Retries a pending landing once the lazy content beside it is on screen. */
function LandingReady() {
  useEffect(() => { queueMicrotask(notifyLandingData); }, []);
  return null;
}

export function useGuidedWorkbenchView({ sceneOffer, policySlot, reviewSeparation, setReviewSeparation, subscriptionOnly, onResetSubscriptionOnly, active = true, locale, client, runClient = client, runWorkspace, apiMode, liveSnapshot, onFollowRun, onResetSession,
  onOpenBudget, onOpenPricing, sceneTable, onSceneModeUpdated, onOpenSceneSettings, recentRuns, syncStatus, reconnecting, liveNowSec, controlsBusy: storeBusy, onSelectRun, onChangeRun,
  onRunArchivedChange, onToast, route, landingPending = Boolean(route && hasLandingParams(route)), onRouteChange, onRunLandingReady,
  labLineup, onLabLineupDone, defaultsVersion, providersVersion = 0,
  onOpenProviders, onOpenExpressionStyle, lockGuidedSessionRef, lineupDraftRef, followedRunRef,
  onPaletteTargetsChange, onWorkspaceLoaded, onBlueprintPending, onSelectedTaskChange }: GuidedWorkbenchProps, draftRecovery?: Map<string, BlueprintDraft>,
  upgradeSession?: ModelUpgradeSession,
  /** Only from the keyed host: the workspace this mount was opened for, null before any switch. */
  selectedWorkspace?: WorkspaceIdentity | null, recent?: RecentFolders) {
  const copy = MESSAGES[locale].guided;
  const [step, setStep] = useState<GuidedStep>('setup');
  const [firstUse, setFirstUse] = useState<FirstUseState>('loading');
  const [editorRequested, setEditorRequested] = useState(false);
  const reportFirstUse = useCallback((state: 'first' | 'configured' | 'failed') => {
    // A retried load that cannot read the profiles must not waive a consent already known to be needed.
    setFirstUse(previous => previous === 'accepted' || (previous === 'first' && state === 'failed') ? previous : state);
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
  const [lookBack, setLookBack] = useState<{ runId: string; step: 'brainstorm' | 'live'; fromSignOff?: boolean } | null>(null);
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
  const [handoffs, setHandoffs] = useState<{ client: BatonApiClient; runId: string; list: RunHandoff[]; receipts: GateReceipt[] } | null>(null);
  const handoffsRead = useRef<{ client: BatonApiClient; scope: string; eventId: number } | null>(null);
  const [handoffsFailed, setHandoffsFailed] = useState(false);
  const [handoffsAttempt, setHandoffsAttempt] = useState(0);
  const [resolvedDecisionKey, setResolvedDecisionKey] = useState<string | null>(null);
  const [approvalUpdate, setApprovalUpdate] = useState<{ runId: string; result: UpdateRunApprovalPolicyResult }>();
  const [lastSignOff, setLastSignOff] = useState<{ runId: string; action: FinalizeAction } | null>(null);
  const [resumeBusy, setResumeBusy] = useState(false);
  const mounted = useMounted();
  const [resumeError, setResumeError] = useState<string | null>(null);
  const [projectLimits, setProjectLimits] = useState<RunLimits | null>(null);
  const [projectPolicy, setProjectPolicy] = useState<Pick<GuidedBrainstormStepProps, 'subscriptionOnly' | 'fallbacks' | 'billingKinds'>>({});
  const [policyAttempt, setPolicyAttempt] = useState(0);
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
  const [sessionAttempt, retrySessionRead] = useReducer(attempt => attempt + 1, 0);
  const [pathWrite, setPathWrite] = useState<WorkspaceIdentity>();
  // The shared client starts in demo mode until App's health check finishes.
  // Recreate the session adapter when that mode changes so an early failed read is retried.
  const sessionApi = useMemo(() => ({
    getGuidedSession: (signal?: AbortSignal) => client.getGuidedSession(signal),
    saveGuidedSession: (...args: Parameters<BatonApiClient['saveGuidedSession']>) => {
      const [patch, workspace] = args;
      const write = client.saveGuidedSession(...args);
      // The queue reuses the loaded identity on retry. A reload gets its own object even for the same path.
      if (patch.workspace_path) void write.then(() => setPathWrite(owner => owner === workspace ? undefined : owner), () => {});
      return write;
    },
    resetGuidedSession: (...args: Parameters<BatonApiClient['resetGuidedSession']>) => client.resetGuidedSession(...args),
  }), [client, apiMode, sessionAttempt, workspaceGeneration]);
  const preserveDraft = useCallback(({ path }: WorkspaceIdentity, draft: BlueprintDraft) => {
    draftRecovery?.set(path, { ...draftRecovery.get(path), ...draft });
  }, [draftRecovery]);
  const guidedSession = useGuidedSession(sessionApi, undefined, preserveDraft);
  const { session, workspace: loadedWorkspace, save: rawSaveSession, flush: flushSession, error, needsLaunchCheck } = guidedSession;
  const recoveredDraft = loadedWorkspace && draftRecovery?.get(loadedWorkspace.path);
  const recoveredFields = Object.entries(recoveredDraft ?? {}) as [keyof BlueprintDraft, string | null][];
  // A carry marker travels with the unsent input. It cannot prompt for recovery on its own.
  const unsaved = session ? recoveredFields.filter(([key, value]) => key !== 'guided_carried_draft_token' &&
    session.brainstorm[key] !== (key === 'guided_entry' && value === 'saved-editor' ? 'paste' : value)) : [];
  const restoreModel = unsaved.some(([key]) => key === 'selected_l0_model');
  const restoreText = unsaved.some(([key]) => key !== 'selected_l0_model');
  const canRestoreDraft = restoreModel || restoreText;
  useEffect(() => {
    if (loadedWorkspace && recoveredDraft && session && !canRestoreDraft && !guidedSession.sessionConflict) {
      draftRecovery?.delete(loadedWorkspace.path);
    }
  }, [canRestoreDraft, draftRecovery, guidedSession.sessionConflict, loadedWorkspace, recoveredDraft, session]);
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
  async function resetBlueprint(visible?: GuidedSession) {
    if (!loadedWorkspace) return guidedSession.reset(visible);
    // A workspace change can arrive with the reset response, before React unmounts this session.
    let switched = false;
    const unsubscribe = subscribeWorkspaceChanged(next => { switched ||= !sameWorkspace(next, loadedWorkspace); });
    try {
      const fresh = await guidedSession.reset(visible);
      if (switched) throw new ApiError(409, 'The workspace changed during reset.', { code: 'WORKSPACE_CHANGED' });
      if (recoveredDraft && draftRecovery?.get(loadedWorkspace.path) === recoveredDraft) {
        for (const [key, value] of recoveredFields) {
          if (recoveredDraft[key] === value && !(visible && key === 'selected_l0_model')) delete recoveredDraft[key];
        }
      }
      return fresh;
    } finally { unsubscribe(); }
  }
  const saveBlueprint = useCallback<typeof rawSaveSession>((patch, source) => {
    if (switchingWorkspace.current) return;
    const pending = asRecord(patch.workflow?.guided_pending_launch);
    if (!pending) {
      rawSaveSession(patch, source);
      // A second model choice can be queued behind the first write. Null explicitly selects Automatic.
      if (patch.brainstorm?.selected_l0_model !== undefined) onBlueprintPending?.(true);
      // A newer edit, including an explicit clear, supersedes only that part of the recovery draft.
      const kept = loadedWorkspace && draftRecovery?.get(loadedWorkspace.path);
      if (kept && patch.brainstorm) {
        for (const field of Object.keys(blueprintEdits(patch, source)) as (keyof BlueprintDraft)[]) delete kept[field];
        if (kept.guided_input === undefined) delete kept.guided_carried_draft_token;
      }
      return;
    }
    // Freeze the confirmed choices in the existing idempotent launch record before dispatch.
    rawSaveSession({ ...patch, workflow: { ...patch.workflow, guided_pending_launch: JSON.stringify({
      ...pending, ...launchApproval.current, locale,
      ...(review && { review_separation: review.policy }),
      ...(pending.mode === 'panel' && acceptedCrossReview ? {
        cross_review: true, cross_review_snapshot: acceptedCrossReview,
      } : {}),
    }) } });
    launchApproval.current = undefined;
  }, [rawSaveSession, acceptedCrossReview, locale, review, loadedWorkspace, draftRecovery, onBlueprintPending]);
  const appliedCarryToken = session?.brainstorm.guided_carried_draft_token;
  useEffect(() => {
    if (carriedDraft && carriedDraft.token === appliedCarryToken) setCarriedDraft(undefined);
  }, [appliedCarryToken, carriedDraft]);
  const restoredSession = useRef(false);
  const stopInFlight = useRef(false);
  const resetInFlight = useRef(false);
  const setupEpoch = useRef(0);
  const setupOwner = setupEpoch.current;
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
  const saveSession = useCallback<typeof rawSaveSession>((patch, source) => {
    if (switchingWorkspace.current || resetInFlight.current || guidedSession.canSave === false) return;
    rawSaveSession(patch, source);
  }, [rawSaveSession, guidedSession.canSave]);
  const [resetError, setResetError] = useState<string | null>(null);
  const [childBusy, setChildBusy] = useState(false);
  const [retainFormat, setRetainFormat] = useState(false);
  const reportFormatRetention = useCallback((retain: boolean) => {
    // The first resize can arrive before the formatting state has rendered.
    if (retain) onBlueprintPending?.(true);
    setRetainFormat(retain);
  }, [onBlueprintPending]);
  const [archiveBusy, setArchiveBusy] = useState(false);
  const archiveInFlight = useRef(new Set<string>());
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
  const reportSetup = useCallback((report: SetupReadinessReport) => {
    if (setupOwner === setupEpoch.current) setSetupReport(report);
  }, [setupOwner]);
  const [setupOpen, setSetupOpen] = useState(false);
  const [toolChecks, setToolChecks] = useState(0);
  const [recheckFailed, setRecheckFailed] = useState(false);
  const recheckRound = useRef<AbortController | null>(null);
  /** Only the newest check reports a failure or reloads the tools; the wizard's own retries can replace it too (undefined). */
  const recheckSetup = useCallback(async (report: SetupReadinessReport | null, mode?: 'reload' | 'launch') => {
    recheckRound.current?.abort();
    const round = new AbortController();
    recheckRound.current = round;
    const fresh = await report?.recheck(mode === 'launch' ? mode : undefined);
    if (!mounted.current || round.signal.aborted || fresh === undefined) return;
    setRecheckFailed(fresh === null);
    if (fresh && mode === 'reload') setToolChecks(count => count + 1);
    return fresh;
  }, []);
  const entryChecked = useRef(false);
  const returnToSetup = useCallback(() => {
    setWarm(undefined);
    recheckRound.current?.abort();
    setRecheckFailed(false);
    setPathWrite(undefined);
    setSetupOpen(false);
    setCarriedDraft(undefined);
    setLineup(null);
    setFirstUse('loading');
    setEditorRequested(false);
    setRunId(null);
    setLaunchWarnings(null);
    setViewedRunId(null);
    setStep('setup');
  }, []);
  const workspaceChanged = useCallback(({ path, generation }: WorkspaceInfo, saveError?: string) => {
    if (saveError) onToast?.(saveError, 'err');
    if (generation !== undefined) return dispatchWorkspaceChanged({ path, generation });
    // Older hosts may still return a workspace without a generation.
    entryChecked.current = false;
    setWorkspacePath(path);
    setWorkspaceInfo(null);
    setSetupReport(null);
    setWorkspaceGeneration((generation) => generation + 1);
    returnToSetup();
  }, [onToast, returnToSetup]);
  const checkedVersion = useRef(providersVersion);
  useEffect(() => {
    if (!setupReport || checkedVersion.current === providersVersion) return;
    checkedVersion.current = providersVersion;
    void recheckSetup(setupReport);
  }, [providersVersion, recheckSetup, setupReport]);
  useLayoutEffect(() => {
    setFirstUse(previous => previous === 'first' ? previous : 'loading');
    setSetupReport(null);
    setRecheckFailed(false);
    setLineup(null);
    return () => { setupEpoch.current += 1; };
  }, [sessionApi, preserveDraft]);
  useLayoutEffect(() => () => recheckRound.current?.abort(), [sessionApi, preserveDraft]);
  const cachedQuotas = useCallback(() => apiMode === 'demo' ? [] : client?.cachedQuotas?.() ?? [], [apiMode, client]);
  const [healthQuotas, setHealthQuotas] = useState<ProviderQuotaEntry[]>(cachedQuotas);
  useEffect(() => setHealthQuotas(cachedQuotas()), [cachedQuotas, workspaceGeneration]);

  // Only the shown run's own snapshot is shown; another run's snapshot never stands in for it.
  const snapshot = shownRunId && runIdOf(liveSnapshot) === shownRunId ? liveSnapshot : null;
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
  const isArchived = isRunArchived(snapshot?.run, recentRuns, shownRunId);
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
  const pausedAtSignOff = shownStatus === 'PAUSED' && ((lookBack?.runId === shownRunId && lookBack?.fromSignOff) || (shownRunRoute
    ? shownRunRoute.stage === 'signoff' && !runLandingRequested
    : !viewingOther && session?.active_stage === 'signoff'));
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
    void client.getRolesConfig('defaults').then(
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
  }, [active, client, defaultsVersion, mode, shownStep, workspaceGeneration, loadedWorkspace, setReviewSeparation, policyAttempt]);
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
  const folder = setupInput?.workspace;
  const bound = isWorkspaceIdentity(folder) && sameWorkspace(folder, loadedWorkspace ?? null)
    && (!selectedWorkspace || sameWorkspace(folder, selectedWorkspace));
  const matched = bound && session && !guidedSession.loading
    && (session.workspace_path === folder.path || (!selectedWorkspace && session.workspace_path === null));
  const confirmed = matched && sameWorkspace(recent?.history?.confirmed ?? null, folder);
  const recentInvalid = (!confirmed && guidedSession.error) || guidedSession.sessionConflict || (folder ? !bound : setupReport?.checking === false)
    || (selectedWorkspace && loadedWorkspace && !sameWorkspace(selectedWorkspace, loadedWorkspace));
  useEffect(() => {
    if (!recent) return;
    const { history, remember } = recent;
    if (recentInvalid) return remember(undefined);
    if (!reconnecting && matched && folder.path && !confirmed && guidedSession.canSave && !guidedSession.saving) {
      const previous = history?.paths.filter(path => path !== folder.path) ?? [];
      const { path, generation } = folder;
      remember({ confirmed: { path, generation }, paths: [path, ...previous].slice(0, 3) });
    }
  }, [matched, confirmed, folder, recent, reconnecting, recentInvalid, guidedSession.canSave, guidedSession.saving]);
  const authUnverified = useMemo(() => unverifiedProviderIds(setupInput), [setupInput]);
  const readiness = setupReport ? workspaceReadiness(setupReport.input, team) : null;
  const checking = setupReport?.checking ?? true;
  const checkFailed = recheckFailed || (setupReport !== null && readiness === null && !setupReport.checking);
  const requiredProviders = effectiveLaunchState?.providers ??
    Object.values(team && Object.keys(team).length ? team : setupInput?.recommended?.roles ?? {});
  const blueprintCustomized = shownStep === 'brainstorm' && session?.workflow.lineup.customized === true;
  const firstUseLaunchBlocked = shownStep === 'brainstorm'
    && firstUse === 'first'
    && !(effectiveLaunchState?.customized ?? blueprintCustomized)
    && !effectiveLaunchState?.hasPendingLaunch;
  const launchResult = launchReadiness({
    readiness, failed: checkFailed, checking,
    quotas: topQuotas, nowSec: quotaNowSec,
    requiredProviders,
    blockingReasons: firstUseLaunchBlocked ? [copy.m3.lineup.firstUse.blocked] : undefined,
  });
  const setupMounted = Boolean(session || apiMode === 'demo' || (apiMode === undefined && !guidedSession.loading));
  // A ready workspace still needs the wizard while the first team awaits consent.
  const setupConflict = shownStep === 'setup' && guidedSession.sessionConflict === true;
  const setupReady = readiness?.state === 'ready' && !checkFailed && Boolean(session);
  // The local view already names the next stage, but its write is still queued, in flight or waiting for a retry.
  const enteringBlueprint = step === 'setup' && !runId && session?.active_stage === 'blueprint';
  const needsSetup = setupMounted && shownStep === 'setup' && !setupConflict && (readiness !== null || checkFailed)
    && (!setupReady || (firstUse === 'first' && !enteringBlueprint));
  const [warm, setWarm] = useState<'visible' | 'editing' | 'entering' | 'restoring' | 'restored'>();
  const goalId = useId();
  const text = session?.brainstorm;
  const path = loadedWorkspace?.path;
  const goal = typeof text?.guided_input === 'string' ? text.guided_input : '';
  const ownsFolder = isWorkspaceIdentity(loadedWorkspace) && path?.trim() && (!selectedWorkspace || sameWorkspace(selectedWorkspace, loadedWorkspace))
    && (!setupInput?.workspace || (isWorkspaceIdentity(setupInput.workspace) && sameWorkspace(setupInput.workspace, loadedWorkspace)));
  const canStartDraft = active && shownStep === 'setup' && mode === 'local' && !client.remoteAuthInfo?.is_remote && ownsFolder && guidedSession.canSave
    && session?.active_stage === 'setup' && Number.isSafeInteger(session.revision)
    && (!session.workspace_path || session.workspace_path === path)
    && !session.active_run_id && !runId && !session.kept_draft && !canRestoreDraft && !carriedDraft && !labLineup
    && !session.workflow.guided_pending_launch && !session.workflow.launch_request_id && !text?.guided_draft_parent_run_id
    && !text?.checklist.length && !text?.messages.length && !text?.has_online_draft && !text?.latest_rfc_draft && !text?.guided_pasted_rfc
    && !text?.guided_turn_snapshot && !text?.guided_revision && text?.guided_entry !== 'paste'
    && !landingPending && (!route || route.view === 'none' || route.view === 'blueprint') && !setupOpen && !workspaceSwitchPending && !resetBusy
    && !guidedSession.error && !guidedSession.saving && setupReport?.draftAllowed && checking && !readiness;
  useLayoutEffect(() => setWarm(undefined), [sessionApi, loadedWorkspace, workspaceGeneration]);
  useEffect(() => {
    if (!canStartDraft || warm) return;
    const timer = setTimeout(() => setWarm(current => current ?? 'visible'), 700);
    return () => clearTimeout(timer);
  }, [canStartDraft, warm, sessionApi, loadedWorkspace]);
  // A check can veto the click while the draft is still flushing. A later success needs a new click.
  if (warm === 'entering' && !enteringBlueprint && !setupReady && (!checking || readiness || checkFailed)) setWarm('editing');
  if (warm === 'restoring' && !guidedSession.pendingInput) setWarm(setupConflict ? undefined : 'restored');
  const engaged = warm === 'editing' || warm === 'entering' || warm === 'restored';
  const locked = warm === 'restoring' || warm === 'entering' || enteringBlueprint || workspaceSwitchPending || resetBusy || setupConflict;
  const editable = ownsFolder && setupReport?.draftAllowed;
  const toolsNeeded = needsSetup || !editable;
  const deferAutoSetup = !!pathWrite && pathWrite === loadedWorkspace;
  const autoSetup = needsSetup && !deferAutoSetup;
  function toggleSetup() {
    setPathWrite(undefined);
    setSetupOpen(open => !open);
  }
  const setupShown = active && setupOpen;
  const launchActive = active && shownStep === 'brainstorm' && !setupShown;
  const waiting = mode !== 'local' || !active || landingPending || workspaceSwitchPending || setupConflict
    || resetBusy || childBusy || guidedSession.saving ? undefined
    : session ? setupReport?.waiting : guidedSession.loading && shownStep === 'setup' ? 'session' : undefined;
  const attempt = useMemo(() => ({ waiting }), [waiting, sessionApi, setupReport?.signal, workspaceGeneration]);
  const [slow, setSlow] = useState<typeof attempt>();
  const [retryHeight, setRetryHeight] = useState(0);
  if (!setupShown && retryHeight) setRetryHeight(0);
  useEffect(() => {
    if (!attempt.waiting) return;
    const timer = setTimeout(() => setSlow(attempt), 4000);
    return () => clearTimeout(timer);
  }, [attempt]);
  const retry = slow === attempt && waiting !== 'session' ? waiting : undefined;
  const status = waiting === 'tools' ? copy.m3.cliSummary.scanning : waiting && copy.m3.readiness[waiting];
  const setupHint = !setupMounted || setupShown || setupConflict || error ? null
    : deferAutoSetup ? locale === 'zh' ? '正在保存项目路径…' : 'Saving project path…'
    : needsSetup || engaged || warm === 'restoring' || (warm && canStartDraft) ? null : status || copy.m3.readiness.checkingHint;
  function reloadSession() {
    setSetupReport(null);
    setPathWrite(undefined);
    retrySessionRead();
  }
  function refreshSetup(event?: { detail: number }) {
    if ((event?.detail ?? 0) > 1 || (retry && setupReport?.signal?.aborted)) return;
    void recheckSetup(setupReport, 'reload');
    if (!retry && apiMode !== 'demo' && typeof client?.refreshQuotas === 'function') {
      const signal = recheckRound.current!.signal;
      void client.refreshQuotas(signal).then(rows => {
        if (!signal.aborted && mounted.current) setHealthQuotas(rows);
      });
    }
  }
  // A history visit or resize must retain the next input for a pending reply and the undo snapshot for a preview.
  const retainEditor = resetBusy || engaged || ((childBusy || retainFormat) && blueprintPanel !== null);
  const inputGuard = useCallback(() => {
    const away = draftRecovery?.size && Array.from(draftRecovery).some(([folder, draft]) => folder !== path && draft.guided_input !== undefined);
    const protect = away || restoreText || !!guidedSession.pendingInput
      || (path !== undefined && (!hasSession || !!guidedSession.sessionConflict) && draftRecovery?.get(path)?.guided_input !== undefined);
    return { protect, pending: retainEditor || away || (step === 'setup' && protect) };
  }, [restoreText, guidedSession.pendingInput, draftRecovery, path, hasSession, guidedSession.sessionConflict, retainEditor, step]);
  const keepBlueprintInHistory = viewingOther && !runId && step === 'brainstorm' && (retainEditor || inputGuard().protect);
  useLayoutEffect(() => {
    const { protect, pending } = inputGuard();
    if (pending || !guidedSession.saving) onBlueprintPending?.(pending);
    if (!protect) return;
    const warn = (event: BeforeUnloadEvent) => event.preventDefault();
    window.addEventListener?.('beforeunload', warn);
    return () => window.removeEventListener?.('beforeunload', warn);
  }, [inputGuard, guidedSession.saving, session, onBlueprintPending]);
  useLayoutEffect(() => () => onBlueprintPending?.(false), [onBlueprintPending]);
  // Capture the visit before preflight and persistence, even if startRun is called after a page switch.
  const launchVisit = useMemo(() => ({ launchActive, workspaceGeneration }), [launchActive, workspaceGeneration]);
  const currentVisit = useRef(launchVisit);
  useLayoutEffect(() => { currentVisit.current = launchVisit; }, [launchVisit]);
  const launchBlock = checkFailed || readiness?.state === 'blocked'
    ? readinessReasonTexts(readiness, checkFailed, locale).join(locale === 'zh' ? '；' : '; ') : null;
  const checkBeforeLaunch = setupReport ? async (launchTeam: WorkflowLineup): Promise<boolean> => {
    const fresh = await recheckSetup(setupReport, 'launch');
    const verdict = fresh && !switchingWorkspace.current ? workspaceReadiness(fresh, launchTeam.roles) : null;
    return verdict !== null && verdict.state !== 'blocked';
  } : undefined;

  const hydratingSession = Boolean(session && !restoredSession.current);
  useEffect(() => {
    if (restoredSession.current === Boolean(session)) return;
    restoredSession.current = Boolean(session);
    if (!session) {
      setRecheckFailed(false);
      setSetupReport(null);
      return;
    }
    const restoredLineup = lineupFromSession(session);
    if (restoredLineup) setLineup(restoredLineup);
    const loadedPath = loadedWorkspace?.path ?? session.workspace_path;
    if (loadedPath) setWorkspacePath(loadedPath);
    if (selectedWorkspace && sameWorkspace(selectedWorkspace, loadedWorkspace ?? null)
      && session.workspace_path !== selectedWorkspace.path) {
      // The panel that asked for this workspace is gone. Its path goes ahead of every edit made here.
      if (session.active_stage === 'setup') setPathWrite(loadedWorkspace);
      rawSaveSession({ workspace_path: selectedWorkspace.path });
      void flushSession().catch(() => {});
    }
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
  }, [session, loadedWorkspace, onFollowRun]);

  useEffect(() => {
    // The session's workspace identity cannot tell the launch bar whether the project runs on the default config.
    if ((shownStep !== 'signoff' && shownStep !== 'brainstorm') || typeof client.getWorkspaceInfo !== 'function') return;
    let active = true;
    client.getWorkspaceInfo().then((info) => {
      if (!active || !info?.path) return;
      // Another window may have moved the server on. Older hosts omit the generation; then the path decides.
      if (loadedWorkspace && !sameWorkspace(loadedWorkspace,
        { path: info.path, generation: info.generation ?? loadedWorkspace.generation })) return;
      setWorkspaceInfo(info);
      setWorkspacePath(info.path);
    }).catch(() => {});
    return () => { active = false; };
  }, [client, loadedWorkspace, shownStep, defaultsVersion]);

  useLayoutEffect(() => {
    setSetupOpen(false);
    setConfirmReset(false);
    if (!active) entryChecked.current = true;
  }, [active, shownStep, workspaceGeneration, sessionApi, preserveDraft]);
  useEffect(() => {
    if (entryChecked.current || (readiness === null && !checkFailed)) return;
    entryChecked.current = true;
    const workspaceIssue = readiness?.reasons.some(({ code }) => code === 'no_git' || code === 'no_commits');
    if (active && !runId && shownStep === 'brainstorm' && (checkFailed || workspaceIssue)
      && !landingPending && !hasActiveOverlay()) setSetupOpen(true);
  }, [active, readiness, checkFailed, runId, shownStep]);
  // Only a new setup requirement opens the wizard. Returning to the page does not. The reload notice is behind it.
  useEffect(() => {
    if (setupConflict) setSetupOpen(false);
    else if (!engaged && autoSetup && active && !landingPending && !hasActiveOverlay()) setSetupOpen(true);
  }, [autoSetup, setupConflict]);
  // A delayed receipt must not dismiss a tool panel the user opened during the save.
  const confirmEntry = enteringBlueprint && !setupReport?.workspacePending && !setupReport?.checking
    && readiness && readiness.state !== 'blocked' && !checkFailed
    && !setupOpen && !setupConflict && !hydratingSession && !workspaceSwitchPending && !resetBusy
    && guidedSession.canSave !== false && !guidedSession.saving && !guidedSession.error;
  useLayoutEffect(() => {
    if (!confirmEntry) return;
    const round = recheckRound.current;
    let current = true;
    void flushSession().then(saved => {
      if (current && round === recheckRound.current && saved.active_stage === 'blueprint') {
        setWarm(undefined);
        setStep(nextStep('setup'));
      }
    }).catch(() => {});
    return () => { current = false; };
  }, [confirmEntry, flushSession, setupReport]);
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
  // The server lists its own answers when no model is eligible; the form offers them for a whole run as for a task.
  const decisionForm = decisionOpen ? decision : runDecisionOpen && runDecision?.record?.options
    ? { ...runDecision, taskId: '', options: optionsFromEvent(runDecision.record), context: undefined } : null;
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
  useLayoutEffect(() => {
    setArchiveBusy(archiveInFlight.current.has(recoveryKey));
  }, [recoveryKey]);
  useLayoutEffect(() => { setConfirmingStop(false); }, [recoveryKey, isArchived]);
  const [recovery, setRecovery] = useState<{ key: string; open: boolean }>();
  const openRecovery = () => setRecovery({ key: recoveryKey, open: true });
  const closeRecovery = () => setRecovery({ key: recoveryKey, open: false });
  const recoveryOpen = active && shownStep === 'live' && recovery?.key === recoveryKey && recovery.open && !stale && !isArchived && !workspaceSwitchPending;
  useEffect(() => { setRecovery(undefined); }, [recoveryKey, active, isArchived]);
  // Sign-off stays mounted while it looks back on an earlier stage.
  const repairSummary = useRepairSummary(shownRunId, snapshot?.events ?? NO_EVENTS, runClient,
    failedDecisionOpen || recoveryOpen || runStep === 'signoff');
  const [providerConcurrency, setProviderConcurrency] = useState<Record<string, number> | undefined>();
  const showsLiveCanvas = shownStep === 'live';
  // One roles read serves both the limit-pause resume label and the canvas parallel-workers badge.
  useEffect(() => {
    let active = true;
    setProjectLimits(null);
    if ((!limitPause && !showsLiveCanvas) || typeof client.getRolesConfig !== 'function') return () => { active = false; };
    void client.getRolesConfig('defaults').then(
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
  const loadGateLog = useMemo(() => optionalCall(runClient, 'getRunGateLog'), [runClient]);
  // An older client has no live output; the drawers and the dock then stay as they were.
  const loadLiveOutput = useMemo(() => optionalCall(runClient, 'getRunLiveOutput'), [runClient]);
  const loadArtifact = useCallback(
    (key: string) => runClient.getRunArtifact(shownRunId ?? '', key),
    [runClient, shownRunId],
  );
  const loadDockLiveOutput = useMemo(
    () => loadLiveOutput && shownRunId
      ? (call: number, offset: number, raw: boolean) => loadLiveOutput(shownRunId, { call, offset, raw })
      : undefined,
    [loadLiveOutput, shownRunId],
  );
  const relaySelection = selectedEdge || selectedNode ? selection : null;
  // The stop after planning exists to change node models: a selected node or handoff opens in front of its card,
  // and clearing the selection shows the card again. Every other decision keeps the drawer.
  const planSignoffAside = runDecision?.record?.decision_kind === 'plan_signoff' && relaySelection !== null;
  const owner = drawerOwner(decisionOpen || (runDecisionOpen && !planSignoffAside) || failedDecisionOpen, relaySelection);
  const nodeLabel = (id: string) => relayView?.graph.nodes.find((node) => node.id === id)?.label ?? id;
  const shownHandoffs = handoffs?.client === runClient && handoffs.runId === shownRunId ? handoffs : null;
  const handoffList = shownHandoffs?.list ?? null;
  const receipts = shownHandoffs?.receipts ?? null;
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
  const routeKey = landingRouteKey(route);
  const linkedRunId = runWorkspace && route?.view === 'run' && (route.workspaceKey || route.workspacePath)
    ? route.runId : null;
  useEffect(() => {
    if (!shownRunId || !liveSnapshotRunId || liveSnapshotRunId === shownRunId) return;
    if (syncStatus === 'loading' || syncStatus === 'error' || pendingRouteRunRef.current !== null) return;
    if (linkedRunId === liveSnapshotRunId && handledRouteKey.current !== routeKey) return;
    onSelectRun?.(shownRunId);
  }, [shownRunId, liveSnapshotRunId, syncStatus, onSelectRun, linkedRunId, routeKey]);

  // Read the handoffs (and with them the run's gate receipts for the dock) again whenever the run, its latest
  // event or its status changes; late answers are dropped. A finished read also covers plain progress after it.
  useEffect(() => {
    const last = handoffsRead.current;
    handoffsRead.current = null;
    if ((shownStep !== 'live' && shownStep !== 'signoff') || !shownRunId || !snapshot
      || typeof runClient.getRunHandoffs !== 'function') return;
    // Handoffs also carry task and milestone fields, which can change without an event.
    const read = { client: runClient, eventId: Number(lastEventId), scope: JSON.stringify(
      [shownRunId, shownStep, runStatus, handoffsAttempt, snapshot.tasks, snapshot.milestones]) };
    if (last?.client === runClient && last.scope === read.scope
      && snapshot.events.some(({ id }) => id === last.eventId)
      && snapshot.events.every(({ id, kind }) => Number(id) <= last.eventId || HANDOFF_PROGRESS.has(kind))) {
      handoffsRead.current = read;
      return;
    }
    let active = true;
    runClient.getRunHandoffs(shownRunId).then((response) => {
      if (!active) return;
      // An older server lists no receipts; that is shown as none, never as passed.
      handoffsRead.current = read;
      setHandoffs({ client: runClient, runId: shownRunId, list: response.handoffs, receipts: response.receipts ?? [] });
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
  }, [runClient, shownRunId, shownStep, hasSnapshot, lastNodeModelEventId, runStatus, isArchived, nodeModelsAttempt]);

  const previewSequence = useRef(0);
  const [nodePreview, setNodePreview] = useState<{ key: string; data: ReviewSeparationPreview }>();

  async function saveNodeModel(id: string, body: PutNodeModelRequest) {
    try {
      const saved = await runClient.putNodeModel(id, body);
      // An answer that arrives after another run is shown must not replace that run's models.
      if (!isShownRun(id)) return;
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
    const liveEditable = !isArchived && (kind === 'task'
      ? (live === 'PENDING' || live === 'COOLDOWN')
      : typeof live === 'string' && !CLOSED_MILESTONE_STATUSES.has(live));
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
        viewRun(route.runId);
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

  const refreshRun = viewingOther ? onSelectRun : onFollowRun;
  const shownRun = useRef({ key: recoveryKey, refreshRun });
  useLayoutEffect(() => {
    shownRun.current = { key: recoveryKey, refreshRun };
  }, [recoveryKey, refreshRun]);

  /** A late response belongs to a run in a particular workspace generation. */
  function isShownRun(id: string) {
    return mounted.current && id === shownRunId && shownRun.current.key === recoveryKey;
  }

  function refreshShownRun(id: string) {
    if (!isShownRun(id)) return;
    setResumeError(null); // it can name a question that was just answered
    shownRun.current.refreshRun?.(id);
  }

  function onPolicyUpdated(id: string, result: UpdateRunApprovalPolicyResult) {
    if (!isShownRun(id)) return;
    setApprovalUpdate({ runId: id, result });
    refreshShownRun(id);
  }

  /** Selection only changes the drawer; the session remembers a selected task, as it always has. */
  const savedOpenDrawer = session?.open_drawer ?? null;
  const sessionActiveRunId = session?.active_run_id;
  const selectRelay = useCallback((next: RelaySelection | null) => {
    setFocusProposalId(null);
    setSelection(next);
    const taskId = next?.kind === 'node' ? taskIdFromNodeId(next.id) : null;
    if (viewingOther || !runId || sessionActiveRunId !== runId || resetBusy || resetInFlight.current) return;
    if (taskId ? savedOpenDrawer?.run_id === runId && savedOpenDrawer.task_id === taskId : !savedOpenDrawer) return;
    saveSession({ open_drawer: taskId ? { run_id: runId, task_id: taskId } : null });
  }, [savedOpenDrawer, sessionActiveRunId, viewingOther, runId, resetBusy, saveSession]);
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
      // Selected once: a landing waiting for the canvas comes back here after every render.
      if (selection?.id !== nodeId) selectRelay({ kind: 'node', id: nodeId });
      const nodes = workbenchRef.current?.querySelectorAll('.react-flow__node');
      const node = Array.from(nodes ?? []).find((element) => element.getAttribute('data-id') === nodeId);
      if (!node && workbenchRef.current?.querySelector('[data-canvas-loading]')) return 'pending';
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
  const evidenceLoader = useMemo(() => optionalCall(runClient, 'getRunEvidence'), [runClient]);
  const translationLoader = useMemo(() => optionalCall(runClient, 'translateRunTexts'), [runClient]);
  const approvalLoader = useMemo(() => optionalCall(signOffClient, 'getRunApproval'), [signOffClient]);
  const panelTraceLoader = useMemo(() => optionalCall(runClient, 'getRunPanelTrace'), [runClient]);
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
    const settle = (status: 'ready' | 'error', data?: RunPanelTraceResponse) => {
      if (!active) return;
      const settled = { key: panelTraceKey, status, data };
      panelTraceCache.current.set(panelTraceKey, settled);
      setPanelTrace(settled);
    };
    void panelTraceLoader(shownRunId).then(
      (raw) => settle('ready', readPanelTraceResponse(raw, shownRunId)),
      () => settle('error'),
    );
    return () => { active = false; };
  }, [panelNodeSelected, panelTraceKey, panelTraceLoader, shownRunId]);
  const selectedPanelTrace = panelTraceLoader && panelTrace?.key === panelTraceKey ? panelTrace : undefined;
  const frozenPolicy = asRecord(session?.workflow.guided_pending_launch)?.review_separation;
  const launchPolicySlot: GuidedWorkbenchProps['policySlot'] = review && typeof policySlot === 'function'
    ? slot => <ReviewConfirmation client={client} locale={locale} render={policySlot}
        settings={slot.disabled && (frozenPolicy === 'relaxed' || frozenPolicy === 'default' || frozenPolicy === 'strict')
          ? { ...review, policy: frozenPolicy, legacyProject: false } : review}
        // Panel members are listed too, but only the roles of the project config have an order to save.
        slot={{ ...slot, reorder: role => !slot.disabled && review.roles.includes(role) && {
          onToast, onStale: () => setPolicyAttempt(attempt => attempt + 1),
          onChange: fallback => client.updateRole(role, { fallback }, review.workspace).then(saved => setProjectPolicy(current => (
            { ...current, fallbacks: { ...current.fallbacks, [role]: saved.fallback } }))),
        }, disabled: slot.disabled || review.saving, onReviewSeparationChange: async policy => {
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

  const launchClient = useMemo(() => loadedWorkspace ? client.withRunWorkspace(loadedWorkspace) : client,
    [client, loadedWorkspace]);
  const { canSave } = guidedSession;
  const savedPath = session?.workspace_path;
  const setupSession = useMemo(() => hasSession ? {
    session: { workspace_path: savedPath ?? null }, workspace: loadedWorkspace, save: rawSaveSession, flush: flushSession, error,
  } : undefined, [hasSession, savedPath, loadedWorkspace, rawSaveSession, flushSession, error]);
  const handoffPaused = useCallback(() => workspaceSwitchPending || switchingWorkspace.current
    || setupOwner !== setupEpoch.current || checkedVersion.current !== providersVersion,
  [workspaceSwitchPending, setupOwner, providersVersion]);
  const retryCheck = useMemo(() => checkFailed && setupReport ? () => recheckSetup(setupReport, 'reload') : undefined,
    [checkFailed, setupReport, recheckSetup]);
  const acceptRecommendation = useCallback(async ({ roles, model_overrides = {} }: RecommendedLineup) => {
    await launchClient.saveLastUsedLineup({ roles, model_overrides, profile_id: null, profile_name: null });
    if (setupOwner === setupEpoch.current) setFirstUse('accepted');
  }, [launchClient, setupOwner]);
  const configureManually = useCallback(() => setEditorRequested(true), []);
  const selectedLineup = session?.workflow.guided_selected_lineup;
  const activeRun = session?.active_run_id;
  const warmInput = useRef<{ guided_input: string } | undefined>(undefined);
  useLayoutEffect(() => {
    warmInput.current = engaged && typeof text?.guided_input === 'string' ? { guided_input: goal } : undefined;
  }, [engaged, text?.guided_input, goal]);
  const setupComplete = useCallback((ready: RecommendedLineup) => {
    if (switchingWorkspace.current || setupOwner !== setupEpoch.current) return;
    setSetupOpen(false);
    setToolChecks((count) => count + 1);  // a tool that signed in here can bring in a role chosen in Settings
    // During a run the wizard only fixes the folder and tools; the stage stays with the run.
    if (runId || setupConflict || blueprintCustomized) return;
    setLineup(ready);
    // A serialized value replaces the previous selection instead of recursively merging role maps.
    if (hasSession && canSave !== false) {
      const selected = JSON.stringify(ready);
      // Continuing again with the same team waits for the write already under way.
      if (!enteringBlueprint || selectedLineup !== selected) {
        saveSession({ active_stage: 'blueprint', workflow: {
          guided_selected_lineup: selected, guided_selected_run_id: activeRun,
        } }, warmInput.current);
      }
      void flushSession().catch(() => {});
    } else setStep(nextStep('setup'));
  }, [setupOwner, runId, setupConflict, blueprintCustomized, hasSession, canSave, enteringBlueprint,
    selectedLineup, activeRun, saveSession, flushSession]);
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
        launchClient.previewRepair(body, signal),
      ...(apiMode === 'demo' ? {} : { getLaunchBase: () => client.getLaunchBase() }),
    }),
  // Repairs follow the saved fallback order: a new one makes the shown repair path stale, and a new object loads it again.
  }), [client, apiMode, replanContext, copy.crossReview.planChanged, copy.m3.brainstorm.stale, flushSession, awaitingCrossReview, locale,
    loadedWorkspace, launchClient, rawSaveSession, onToast, launchVisit, projectPolicy.fallbacks]);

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
    const settle = (replaced: boolean) => {
      if (replaced) setStaleRunId(runId);
      setSettling(null);
      setStopBusy(false);
      setStopPending(false);
      stopInFlight.current = false;
    };
    const check = async () => {
      try {
        const current = await runClient.getRun(runId);
        if (!active) return;
        if (runIdOf(current) === runId && current.run?.status === 'SUPERSEDED') {
          // The stop endpoint itself moved this session to Blueprint. Never put an old run
          // back in the session if another client has already selected a newer one.
          const latestSession = await client.getGuidedSession();
          guidedSession.syncRevision?.(latestSession.revision);
          if (!active) return;
          if (latestSession.active_run_id !== runId || latestSession.active_stage !== 'blueprint') return settle(true);
          // Run-keyed values cannot overwrite another run's pending stop or context.
          saveSession({ replan_pending: { [runId]: null },
            brainstorm: { replan_contexts: { [runId]: JSON.stringify(settling) } } });
          const saved = await flushSession();
          if (!active) return;
          if (saved.active_run_id !== runId || saved.active_stage !== 'blueprint') return settle(true);
          setSelection(null);
          setRunId(null);
          setStep('brainstorm');
          setStopError(null);
          return settle(false);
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
          : decisionOpen || runDecisionOpen ? copy.errors.openDecision : copy.workbench.pausedBanner))
    : null;

  // The banner and dock resume directly. The overview sends the same request through the run store.
  const controlsBusy = resumeBusy || Boolean(storeBusy);
  const pausedBusy = controlsBusy || !runSynced || (shownStep === 'signoff' && childBusy);
  const repairExit = executorRecovered && !limitPause && supportsRecovery && shownStep === 'live';
  const recoveryOffer = { label: recoveryCopy[locale].title, onAct: openRecovery };
  const dockBusy = pausedBusy ? copy.dock.actionBusy : undefined;
  // Sign-Off has its own main action, and only the current run can be moved on from here.
  const dockOffer = shownStep === 'live' && !blueprintReview && hasDock && !viewingOther && !isArchived && !stale && !stopBusy && !stopPending
    ? dockActionFor(shownStatus, locale, {
      // A stop limit that was reached is raised in the banner's form first.
      resume: reached.length ? undefined : repairExit ? recoveryOffer
        : { label: resumeLabel, disabledReason: dockBusy, onAct: () => void handlePauseAction() },
      retry: !onChangeRun ? undefined : supportsRecovery ? recoveryOffer
        : { label: copy.m3.failed.retry, disabledReason: dockBusy, onAct: () => void onChangeRun(shownRunId, 'retry') },
      // Looking back from Sign-Off, the run is already there: only the view has to return.
      enterSignOff: () => lookBackStep ? leaveLookBack() : saveSession({ active_stage: 'signoff' }),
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
    if (stale || isArchived) primaryTarget = null;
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

  const dockActRef = useRef<() => void>(() => {});
  dockActRef.current = () => {
    if (currentDockKey.current === dockKey && !switchingWorkspace.current) dockOffer?.onAct();
  };
  const dockActionLabel = dockOffer?.label ?? null;
  const dockActionDisabledReason = dockOffer?.disabledReason;
  const dockActionPrimary = primaryTarget === 'dock';
  const dockAction = useMemo<DockAction | null>(() => (
    dockActionLabel === null ? null : {
      label: dockActionLabel,
      disabledReason: dockActionDisabledReason,
      primary: dockActionPrimary,
      // A click on what was offered before the run, its state or the workspace changed does nothing.
      onAct: () => dockActRef.current(),
    }
  ), [dockActionLabel, dockActionDisabledReason, dockActionPrimary]);

  const signOffSummary = useMemo<SignOffSummary | null>(() => {
    if (runStep !== 'signoff' || !shownRunId || !snapshot) return null;
    return {
      ...signOffSummaryFromSnapshot(snapshot),
      reportUrl: signOffClient.runReportUrl?.(shownRunId, locale) ?? '',
      totalCostUsd: snapshot.telemetry?.billing?.total_cost_usd ?? null,
      usage: snapshot.telemetry?.billing ?? null,
      workspacePath,
      deliverables: signOffDeliverablesFromSnapshot(snapshot),
    };
  }, [runStep, shownRunId, snapshot, signOffClient, locale, workspacePath]);

  /** Back from an earlier stage. The status of a paused run does not say it stood at Sign-Off, so its address has to. */
  function leaveLookBack() {
    setLookBack(null);
    if (lookBack?.fromSignOff && shownRunId && shownStatus === 'PAUSED') {
      onRouteChange?.({ view: 'run', runId: shownRunId, stage: 'signoff', ...(shownRunRoute ? { workspaceKey: shownRunRoute.workspaceKey } : {}) }, { replace: false });
    }
  }

  async function setArchived(archived: boolean) {
    const method = archived ? 'archiveRun' : 'unarchiveRun';
    if (!shownRunId || !isShownRun(shownRunId) || archiveInFlight.current.has(recoveryKey) || typeof runClient[method] !== 'function') return;
    archiveInFlight.current.add(recoveryKey);
    setArchiveBusy(true);
    try {
      await runClient[method](shownRunId);
      if (!mounted.current) return;
      onRunArchivedChange?.();
      if (!isShownRun(shownRunId)) return;
      refreshShownRun(shownRunId);
      onToast?.(archived ? copy.inbox.archivedToast : copy.inbox.unarchivedToast, 'ok');
    } catch (failure) {
      if (isShownRun(shownRunId)) onToast?.(localizeGuidedError(failure, locale), 'err');
    } finally {
      archiveInFlight.current.delete(recoveryKey);
      if (isShownRun(shownRunId)) setArchiveBusy(false);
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
    if (!runId || pausedBusy || !current()) return;
    setResumeBusy(true);
    setResumeError(null);
    try {
      if (form) {
        if (!phase || !signOffWorkspace || !runClient.updatePhaseLimits) return;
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
    if (!runId || stopInFlight.current || resetBusy || resetInFlight.current || stale || isArchived || !session) return;
    stopInFlight.current = true;
    setConfirmingStop(false);
    setStopBusy(true);
    setStopError(null);
    let requested = false;
    try {
      // Finish queued view writes before the server changes the session stage.
      const latestSession = await client.getGuidedSession();
      if (!mounted.current) return;
      guidedSession.syncRevision?.(latestSession.revision);
      if (latestSession.active_run_id !== runId) {
        setStaleRunId(runId);
        setStopBusy(false);
        stopInFlight.current = false;
        return;
      }
      saveSession({ replan_pending: { [runId]: JSON.stringify({ run_id: runId, result: null }) },
        workflow: { guided_pending_launch: null, launch_request_id: null, guided_launch_parent: null },
        // The server puts the request into the chat box when the run goes back.
        ...(revision ? { brainstorm: { guided_revision: JSON.stringify({ run_id: runId, ...revision }),
          guided_draft_parent_run_id: null } } : {}) });
      const saved = await flushSession();
      if (!mounted.current) return;
      if (saved.active_run_id !== runId) {
        setStaleRunId(runId);
        setStopBusy(false);
        stopInFlight.current = false;
        return;
      }
      setStopPending(true);
      requested = true;
      const result = await runClient.stopAndReplan(runId);
      if (!mounted.current) return;
      if (result.run_id !== runId || result.status !== 'SUPERSEDED') throw new Error('Unexpected stop result');
      saveSession({ replan_pending: { [runId]: JSON.stringify({ run_id: runId, result }) } });
      setSettling(result);
      void flushSession().catch((failure: unknown) => {
        if (mounted.current) setStopError(localizeGuidedError(failure, locale));
      });
      onFollowRun(runId);
      return result;
    } catch (failure) {
      if (!mounted.current) return;
      const replaced = isStaleRunError(failure);
      if (replaced) setStaleRunId(runId);
      else setStopError(localizeGuidedError(failure, locale));
      if (replaced || (failure instanceof ApiError && failure.status === 403)) {
        requested = false; // nothing was stopped
        saveSession({ replan_pending: { [runId]: null } });
        void flushSession().catch(() => {});
      }
      if (!requested) setStopPending(false);
      stopInFlight.current = false;
      setStopBusy(false);
      if (revision) throw failure;
    }
  }

  async function resetSession() {
    if (!session || switchingWorkspace.current || resetBusy || resetInFlight.current || childBusy || stopBusy || stopPending) return false;
    recheckRound.current?.abort();
    resetInFlight.current = true;
    setupEpoch.current += 1;
    // Keep the desktop from this click, including the time spent waiting for an earlier save.
    onBlueprintPending?.(true);
    setResetBusy(true);
    setResetError(null);
    try {
      await resetBlueprint();
      if (workspacePath && typeof window !== 'undefined') {
        try { clearBrainstorm(window.localStorage, workspacePath); } catch { /* Storage may be unavailable. */ }
      }
      returnToSetup();
      setSelection(null);
      setResolvedDecisionKey(null);
      setLastSignOff(null);
      setStaleRunId(null);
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
      guidedSession.syncRevision?.(latestSession.revision);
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

  const stopConfirmation = !viewingOther && confirmingStop && !stale && !isArchived && !stopBusy ? (
    <div className={shownStep === 'live' ? 'guided-workbench__notice' : undefined} role="group" data-confirm-open="true" aria-label={copy.m3.failed.replan}>
      <span>{locale === 'zh'
        ? '停止运行并返回蓝图？蓝图会显示运行摘要和失败任务。接手目录中未提交的改动会丢失，请先提交要保留的内容。'
        : 'Return to the blueprint with the run summary and failed tasks? Stopping discards uncommitted changes in the takeover worktree. Commit any work you want to keep first.'}</span>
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
              disabled={pausedBusy || !signOffWorkspace || !runClient.updatePhaseLimits}>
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
          disabled={archiveBusy} onClick={() => void setArchived(false)}>{copy.inbox.unarchive}</button>
      ) : null}
    </div>
  ) : null;

  // On both pages: a send-back that failed or was refused brings Sign-Off back.
  const stopFailure = !viewingOther && stopError ? <div className="guided-workbench__notice">
    <span className="guided-workbench__error" role="alert">{stopError}</span>
  </div> : null;

  function actionNotice(message: string, label: string, onClick: () => void,
    { disabled, primary, staleReason, status }: { disabled?: boolean; primary?: boolean; staleReason?: string; status?: boolean } = {}) {
    return <div className="guided-workbench__notice" role={status ? 'status' : 'alert'} data-decision-stale={staleReason}>
      <span className={status ? undefined : 'guided-workbench__error'}>{message}</span>{' '}
      <button type="button" className="guided-workbench__button" disabled={disabled} data-primary={primary ? 'true' : undefined}
        onClick={onClick}>{label}</button>
    </div>;
  }
  function nodeActivity(scope: 'task' | 'milestone', target: string, status: unknown) {
    if (!snapshot || !shownRunId) return null;
    const running = scope === 'task' ? ['RUNNING', 'REVIEWING'].includes(String(status)) : status === 'RUNNING';
    return <>
      {running && loadLiveOutput && <LiveCallOutput key={`${shownRunId}:${target}`} mode="target" locale={locale}
        enabled={scope === 'milestone' || owner === 'task'} load={(offset, raw) => loadLiveOutput(shownRunId, { target, offset, raw })} />}
      <GateActivity runId={shownRunId} scope={scope} targetId={target} locale={locale}
        run={snapshot.run} events={snapshot.events} receipts={receipts} nowSec={liveNowSec} loadLog={loadGateLog}
        active={scope === 'task' ? status === 'GATE_CHECKING' : running} />
    </>;
  }
  const detailTask = detailTaskId ? snapshot?.tasks.find(task => task.id === detailTaskId) : null;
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
  const policyActions = { client: decisionClient, onPolicyUpdated, onApprovalRefresh: refreshShownRun };
  const decisionProps = {
    locale, openDecisions, approvalPolicy: policy, newlyExemptDecisionIds,
    decisionBlocking: snapshot?.decision_blocking,
  };
  const humanDecision = snapshot && shownRunId && (decisionOpen || runDecisionOpen) ? (
    <>
      {/* Every decision goes to the shown run, the same ID its heading names. */}
      {decisionForm && (
        <>
          {decisionForm.taskId && <TaskDecisionPolicyEditor
            runId={shownRunId}
            locale={locale}
            policy={policy}
            decisions={openDecisions}
            disabled={!runSynced || controlsBusy || isArchived}
            {...policyActions}
          />}
          <GuidedDecisionDrawer
            key={decisionForm.key}
            open
            primary={primaryTarget === 'task_decision' || primaryTarget === 'run_decision'}
            runId={shownRunId}
            taskId={decisionForm.taskId}
            decisionId={decisionForm.record?.decision_id}
            {...decisionProps}
            disabled={!runSynced || controlsBusy || isArchived}
            question={decisionForm.question}
            options={decisionForm.options}
            context={decisionForm.context}
            title={decisionForm.taskId ? copy.relay.decisionTitle(decisionForm.taskId) : copy.relay.runDecisionTitle(shortRunId(shownRunId))}
            subtitle={!decisionForm.taskId && runDecision?.milestoneId ? copy.relay.runDecisionMilestone(runDecision.milestoneId)
              : <>{copy.relay.inRun} <ShortRunId runId={shownRunId} /></>}
            submitLabel={decisionForm.taskId ? copy.relay.replyToTask(decisionForm.taskId) : undefined}
            loadReviewModels={() => decisionClient.getNodeModels(shownRunId).then(({ options }) => options.review)}
            resolver={(payload) => payload.decisionId !== undefined
              ? decisionClient.resolveRun(payload.runId, toResolveRunRequest(payload))
              : decisionClient.resolveRunTask(payload.runId, { taskId: payload.taskId, choice: payload.choice, note: payload.note })}
            onConflict={() => refreshShownRun(shownRunId)}
            onStale={viewingOther ? undefined : () => setStaleRunId(shownRunId)}
            onResolved={() => {
              setResolvedDecisionKey(decisionForm.key);
              if (!viewingOther && session?.active_run_id === shownRunId) saveSession({ open_human_gate: null });
              refreshShownRun(shownRunId);
            }}
          />
        </>
      )}
      {runDecision && runDecisionOpen && !decisionForm ? (
        <RunDecisionPanel
          key={runDecision.key}
          primary={primaryTarget === 'run_decision'}
          runId={shownRunId}
          question={reasonNotice?.text ?? runDecision.question}
          milestoneId={runDecision.milestoneId}
          decisionId={runDecision.record?.decision_id}
          decisionKind={runDecision.record?.decision_kind}
          {...decisionProps}
          {...policyActions}
          busy={controlsBusy}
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
  const failurePanel = (snapshot || recoveryOpen) && shownRunId && onChangeRun && (failedDecisionKey || recovery?.key === recoveryKey) ? {
    runId: shownRunId, locale, detail: failureDetail(snapshot), busy: controlsBusy,
    disabled: !runSynced || isArchived || !failedDecidable || stopBusy || stopPending,
    onRetry: (id: string) => void onChangeRun(id, 'retry'),
    onStopAndReplan: session && !viewingOther && !isArchived ? () => {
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
              index < reachedIndex && 'guided-workbench__step--done',
            )}
            aria-current={index === railIndex ? 'step' : undefined}
          >
            <button type="button" className="guided-workbench__step-button" disabled={index > reachedIndex}
              title={index > reachedIndex ? copy.workbench.stageNotReached : index === railIndex ? undefined
                : index === reachedIndex ? copy.workbench.stageReturn : copy.workbench.stageLookBack}
              onClick={() => {
                const target = RAIL_STEPS[index];
                if (shownRunId && index < reachedIndex && target !== 'signoff') {
                  setLookBack({ runId: shownRunId, step: target, fromSignOff: runStep === 'signoff' });
                } else leaveLookBack();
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
              <RunHistorySelect runs={recentRuns} value={shownRunId ?? ''} locale={locale} onSelect={viewRun}
                current={{ archived: isArchived }} />
            </div>
          ) : null}
          {canArchive && shownRunId && (shownStep === 'live' || shownStep === 'signoff') ? (
            <button type="button" className="guided-workbench__button" data-archive-run={shownRunId}
              disabled={archiveBusy || controlsBusy || stopBusy || childBusy}
              onClick={() => void setArchived(true)}>
              {copy.inbox.archive}
            </button>
          ) : null}
          <ReadinessCapsule launchResult={launchResult} locale={locale} readiness={readiness} failed={checkFailed} checking={checking}
            workspacePath={setupReport?.input.workspace?.path ?? workspacePath} expanded={setupShown}
            quotas={topQuotas} nowSec={quotaNowSec}
            onToggle={toggleSetup}
            retry={setupShown ? undefined : retry} status={status} onRefresh={refreshSetup} />
          {session?.kept_draft ? copy.m3.session.keptDraft : null}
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
        {viewedRunId && !snapshot && (syncStatus === 'error' ? actionNotice(
          recentRuns && !recentRuns.some(item => item.id === viewedRunId)
            ? copy.route.unknownRun(shortRunId(viewedRunId)) : copy.relay.loadRunFailed(shortRunId(viewedRunId)),
          copy.relay.retry, () => onSelectRun?.(viewedRunId),
        ) : <p className="guided-workbench__notice" role="status">{copy.relay.loadingRun(shortRunId(viewedRunId))}</p>)}
        {session && error ? actionNotice(
          needsLaunchCheck ? copy.m3.session.checkLaunch : localizeGuidedError(error, locale),
          needsLaunchCheck ? copy.m3.session.recheck : copy.m3.session.retrySave,
          () => void flushSession().catch(() => {}), { disabled: guidedSession.saving },
        ) : null}
        {canRestoreDraft && loadedWorkspace ? <div className="guided-workbench__notice" role="status">
          {restoreText && <span>{copy.m3.session.unsavedDraft}</span>}
          {restoreModel && <span>{copy.m3.session.unsavedModel(recoveredDraft?.selected_l0_model ?? copy.m3.l0Model.auto)}</span>}
          <button type="button" className="guided-workbench__button" disabled={workspaceSwitchPending || resetBusy || childBusy}
            onClick={() => {
              if (switchingWorkspace.current || resetInFlight.current || guidedSession.canSave === false) return;
              const changes = Object.fromEntries(unsaved);
              if (shownStep === 'setup' && ownsFolder && mode === 'local' && !client.remoteAuthInfo?.is_remote
                && typeof changes.guided_input === 'string' && !changes.guided_entry && !changes.guided_pasted_rfc) setWarm('restoring');
              if (changes.guided_input !== undefined && recoveredDraft?.guided_carried_draft_token !== undefined) {
                changes.guided_carried_draft_token = recoveredDraft.guided_carried_draft_token;
              }
              if (session && changes.guided_entry === 'paste' && recoveredDraft?.guided_pasted_rfc === undefined) {
                openRfcEditor(saveBlueprint, session.brainstorm, session.brainstorm.latest_rfc_draft, changes);
              } else if (changes.guided_entry === 'saved-editor') {
                saveBlueprint({ brainstorm: { ...changes, guided_entry: 'paste' } });
              } else saveBlueprint({ brainstorm: changes });
              draftRecovery?.delete(loadedWorkspace.path);
              setRestoredDraftVersion((value) => value + 1);
              void flushSession().catch(() => {});
            }}>
            {!restoreModel ? copy.m3.session.restoreDraft
              : restoreText ? copy.m3.session.restoreDraftAndModel : copy.m3.session.restoreModel}
          </button>
        </div> : null}
        {apiMode !== null && apiMode !== 'demo' && !guidedSession.loading && (setupConflict || (!session && error)) ? actionNotice(
          setupConflict ? copy.m3.launch.sessionConflict : localizeGuidedError(error, locale),
          copy.m3.brainstorm.reload, reloadSession,
        ) : null}
        {shownStep === 'setup' && !session && (guidedSession.loading || apiMode === null) ? (
          slow === attempt && waiting === 'session' ? <section className="guided-workbench__start">
            <h2 role="status">{status}</h2>
            <button type="button" className="guided-workbench__button" data-retry-wait={waiting}
              onClick={reloadSession}>{copy.m3.brainstorm.reload}</button>
          </section> : <p className="guided-workbench__hint" role="status">{copy.m3.readiness.session}</p>
        ) : null}
        {shownStep === 'setup' && setupHint && <p className="guided-workbench__hint" role="status">{setupHint}</p>}
        {shownStep === 'setup' && setupMounted && !setupShown && (!setupConflict || engaged) ? (
          engaged || warm === 'restoring' || (warm && canStartDraft) ? (
            <section className="guided-workbench__start grid-cols-1 wrap-anywhere">
              <label className="col-span-full grid w-full min-w-0 grid-cols-[minmax(0,max-content)_fit-content(70%)] gap-1" htmlFor={goalId} title={path}>
                <strong className="truncate">{path?.split(/[\\/]/).filter(Boolean).at(-1) || path}</strong> · {locale === 'zh' ? '先写下你想做的事' : 'What do you want to build?'}
              </label>
              <textarea id={goalId} data-warm-draft="true" className="guided-setup__input col-span-full w-full resize-y overflow-auto" rows={4} value={goal}
                readOnly={locked || !editable}
                onFocus={() => { if (!locked) setWarm('editing'); }}
                onChange={event => {
                  if (locked || !editable) return;
                  onBlueprintPending?.(true);
                  setWarm('editing');
                  saveBlueprint({ brainstorm: { guided_input: event.target.value } });
                }} />
              <small>{locale === 'zh' ? '这里只保存草稿。进入蓝图后，由你发送。' : 'Draft only. You can send it later in Blueprint.'}</small>
              {checking && !locked ? <span role="status">{status || copy.m3.readiness.checkingHint}</span> : null}
              {!locked && !checking && <button type="button" className="guided-workbench__button justify-self-end" data-warm-continue="true"
                data-primary={active ? 'true' : undefined} disabled={!toolsNeeded && (!setupReady || !!guidedSession.error || firstUse === 'loading')}
                onClick={() => toolsNeeded ? toggleSetup() : setWarm('entering')}>
                {toolsNeeded ? copy.m3.readiness.openSetup : locale === 'zh' ? '进入蓝图' : 'Open Blueprint'}
              </button>}
            </section>
          ) : needsSetup ? (
            <section className="guided-workbench__start" aria-label={copy.workbench.setupNeededTitle}>
              <BrandMark size={44} />
              <h2>{copy.workbench.setupNeededTitle}</h2>
              <ul>
                {[...readinessReasonTexts(readiness, checkFailed, locale),
                  ...(firstUse === 'first' ? [copy.workbench.teamNotAccepted] : [])].map((reason) => <li key={reason}>{reason}</li>)}
              </ul>
              <button type="button" className="guided-workbench__button" data-primary={primaryTarget === 'open_setup' ? 'true' : undefined}
                onClick={toggleSetup}>{copy.m3.readiness.openSetup}</button>
            </section>
          ) : null
        ) : null}
        {/* The wizard stays mounted: it owns what readiness is read from, and only shows when needed or asked for. */}
        {setupMounted && !resetBusy ? (
          <Sheet open={setupShown} title={copy.m3.readiness.panelTitle} onClose={() => setSetupOpen(false)}>
            <div className="guided-workbench__setup" hidden={!setupShown}>
              {shownStep !== 'setup' && <button type="button" className="guided-workbench__button"
                onClick={() => setSetupOpen(false)}>{copy.m3.readiness.hide}</button>}
              {setupShown && (retry || retryHeight > 0) && (
                <div className="guided-workbench__retry" style={{ minHeight: retryHeight }}>
                  {retry ? <button type="button" className="guided-workbench__button" data-retry-wait={retry}
                    onClick={event => {
                      // Keep the folder picker out of a second click, even after an instant response.
                      setRetryHeight(event.currentTarget.offsetHeight);
                      refreshSetup(event);
                    }}>{status} {copy.m3.readiness.refresh}</button>
                    : <span role="status">{status || copy.m3.readiness[launchResult.state]}</span>}
                </div>
              )}
              <GuidedSetupStep
                locale={locale}
                activePrimary={primaryTarget === 'setup'}
                api={client}
                apiMode={apiMode}
                onToast={onToast}
                key={setupOwner}
                guidedSession={setupSession}
                handoffPaused={handoffPaused}
                recentPaths={!reconnecting && confirmed ? recent?.history?.paths : undefined}
                workspaceHandoff={selectedWorkspace !== undefined}
                onWorkspaceChanged={workspaceChanged}
                blueprintCustomized={blueprintCustomized}
                firstUse={firstUse}
                onFirstUseRead={reportFirstUse}
                onAcceptRecommendation={acceptRecommendation}
                onConfigureManually={configureManually}
                initialRoles={lineup?.roles ?? null}
                initialModelOverrides={lineup?.model_overrides ?? null}
                onReadiness={reportSetup}
                retryCheck={retryCheck}
                deferInitialScan={landingPending}
                autoContinue={warm !== 'restoring' && warm !== 'editing' && (!engaged || !toolsNeeded) && !landingPending && shownStep === 'setup' && setupReady && !guidedSession.error && !setupConflict
                  && !enteringBlueprint && !setupOpen && !resetBusy && !workspaceSwitchPending}
                continueLabel={shownStep === 'setup' ? undefined : copy.m3.readiness.done}
                onReady={setupComplete}
              />
            </div>
          </Sheet>
        ) : null}

        {(shownStep === 'brainstorm' || keepBlueprintInHistory) && lineup && (
          <div ref={setBlueprintPanel} hidden={shownStep !== 'brainstorm'} className="guided-workbench__panel guided-workbench__panel--wide">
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
                  services={launchClient}
                  firstUse={firstUse}
                  onLastUsedSaved={() => reportFirstUse('configured')}
                  lineupEditorRequested={editorRequested}
                  onLineupEditorOpened={() => setEditorRequested(false)}
                  upgradeSession={upgradeSession}
                  upgradeClient={mode === 'local' ? client : undefined}
                  guidedSession={{ ...guidedSession, save: saveBlueprint, reset: resetBlueprint }}
                  workspaceSwitchPending={workspaceSwitchPending}
                  hints={hints}
                  carriedDraft={carriedDraft}
                  onCarryDraft={(text) => setCarriedDraft(carryRfcDraft(text))}
                  onBusyChange={setChildBusy}
                  formatRetention={{ retained: retainFormat, onChange: reportFormatRetention }}
                  allowReplanLaunch
                  labLineup={adjustment ?? labLineup}
                  onLabLineupApplied={lineupApplied}
                  defaultsVersion={defaultsVersion === undefined ? undefined : defaultsVersion + toolChecks}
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
                    if (!mounted.current) return;
                    setPreviewConflict(undefined);
                    setStaleRunId(null);
                    setResolvedDecisionKey(null);
                    if (replanContext && onToast) {
                      onToast(copy.m3.revision.created, 'ok');
                      if (warnings?.length) onToast(warnings.map((entry) => fallbackWarningText(entry, locale)).join(' '), 'warn');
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
            <button type="button" className="guided-workbench__button" onClick={leaveLookBack}>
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
            {stale && actionNotice(
              locale === 'zh' ? '此运行已被替代或已过期，只能查看。' : 'This run has been superseded or is stale and is read-only.',
              locale === 'zh' ? '返回当前运行' : 'Go to current run', () => void followCurrentRun(), { disabled: findingCurrent, status: true },
            )}
            {reasonNotice && !decisionForm?.record?.options ? (
              <div className="guided-workbench__notice" role="status"
                data-auth-expired={reasonNotice.reason === 'auth_expired' ? 'true' : undefined}
                data-gate-environment-error={reasonNotice.reason === 'gate_environment_error' ? 'true' : undefined}>
                <span><MarkdownInline text={reasonNotice.text} /></span>
              </div>
            ) : null}
            {archivedBanner}
            {recoveryOpen && failurePanel && (
              <Suspense fallback={<p role="status">{recoveryCopy[locale].loading}</p>}>
                <RecoveryDialog key={recoveryKey} {...failurePanel} readingRun={!snapshot} client={recoveryClient} workspacePath={recoveryWorkspace?.path}
                  onLater={closeRecovery}>
                  {humanDecision || (limitPause && pausedBanner)}
                </RecoveryDialog>
              </Suspense>
            )}
            {!stale && !isArchived && (supportsRecovery
              ? failurePanel && !stopPending && !failedDecisionOpen && !repairExit
              : failedDecidable && snapshot?.run?.status === 'FAILED' && (!stopPending || stopBusy)) ? (
              <GuidedFailedBanner detail={failureDetail(snapshot)} busy={stopBusy || controlsBusy}
                primary={primaryTarget === 'failed_banner'}
                recovery={supportsRecovery ? { status: copy.relay.overview.statuses[String(shownStatus)], onOpen: openRecovery } : undefined}
                onRetry={onChangeRun ? () => void onChangeRun(shownRunId, 'retry') : undefined}
                onStopAndReplan={session && !viewingOther ? () => setConfirmingStop(true) : undefined} />
            ) : null}
            {!viewingOther && stopBusy && (snapshot?.run?.status !== 'FAILED' || stopPending) ? (
              <p className="guided-workbench__notice" role="status">{copy.m3.failed.stopping}</p>
            ) : null}
            {!viewingOther && stopPending && !stopBusy && !stale && !isArchived && actionNotice(
              locale === 'zh' ? '停止请求已提交，请确认运行已完全停止后再重新规划。' : 'The stop was requested. Confirm it has settled before replanning.',
              locale === 'zh' ? '重新确认停止' : 'Retry stop', () => void stopAndReplan(),
              { status: true, primary: primaryTarget === 'retry_stop' },
            )}
            {stopConfirmation}
            {stopFailure}
            {target?.status === 'stale' && !viewingOther && actionNotice(
              target.reason === 'workspace_changed' ? copy.briefing.staleWorkspace
                : target.reason === 'policy_changed' ? copy.briefing.stalePolicy : copy.briefing.staleHandled,
              copy.briefing.backToInbox, () => openDecisionInbox(), { status: true, staleReason: target.reason },
            )}
            {!(recoveryOpen && limitPause) && pausedBanner}
            {snapshot && relayView && (
              <div className="guided-workbench__live-main">
                <div className="guided-workbench__canvas" aria-describedby={liveHintId}>
                  <Suspense fallback={<p className="guided-workbench__hint" role="status" data-canvas-loading="true">{copy.relay.loadingRun(shortRunId(shownRunId))}</p>}>
                    <GuidedLiveCanvas view={relayView} handoffs={handoffList} selection={relaySelection} locale={locale}
                      manualModels={manualModels?.marks} waitingNodeIds={waitingNodeIds} onSelect={selectRelay} />
                    <LandingReady />
                  </Suspense>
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
                        task: detailTask ?? null,
                        events: snapshot.events.filter((event) => event.task_id === detailTaskId),
                      } : undefined}
                    />
                    {selectedNode && detailTaskId ? nodeHandoffs(selectedNode.id) : null}
                    {detailTaskId ? nodeModelEditor('task', detailTaskId) : null}
                    {detailTaskId && String(detailTask?.status) === 'COOLDOWN' ? (
                      <QuotaStatusSection locale={locale} quotas={snapshot.quotas} nowSec={quotaNowSec} />
                    ) : null}
                    {detailTaskId && nodeActivity('task', detailTaskId, detailTask?.status)}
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
                      {selectedMilestoneId && nodeActivity('milestone', selectedMilestoneId,
                        snapshot.milestones.find(ms => ms.id === selectedMilestoneId)?.status)}
                    </DrawerPanel>
                  ) : null}
                  {owner === 'handoff' && selectedEdge ? (
                    <DrawerPanel panel="handoff" owner={owner}>
                      {backToOverview}
                      <HandoffCard key={selectedEdge.id} runId={shownRunId} handoff={handoffForEdge(selectedEdge, handoffList)}
                        fromLabel={nodeLabel(selectedEdge.source)} toLabel={nodeLabel(selectedEdge.target)} locale={locale}
                        loadArtifact={loadArtifact} />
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
                          busy: controlsBusy,
                          synced: runSynced,
                          changeRun: (id, action) => void onChangeRun(id, action),
                        } : undefined}
                        // The existing stop and replan flow, only where it already allows stopping the current run.
                        onStop={!viewingOther && session && !stale && !isArchived && !stopBusy && !stopPending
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

        {runStep === 'signoff' && shownRunId && snapshot && signOffSummary && (
          <div className="guided-workbench__stage" hidden={lookBackStep !== null}>
            {launchNotice}
            {archivedBanner}
            {stopFailure}
            <div className="guided-workbench__panel">
              <Suspense fallback={<p role="status">{copy.relay.loadingRun(shortRunId(shownRunId))}</p>}>
                <GuidedSignOffPanel
                  runId={shownRunId}
                  client={runClient}
                  archived={isArchived}
                  primary={primaryTarget === 'signoff'}
                  repair={repairSummary}
                  runStatus={typeof snapshot.run?.status === 'string' ? snapshot.run.status : undefined}
                  summary={signOffSummary}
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
                  reportFetcher={typeof signOffClient.getRunReport === 'function' ? (id, lang) => signOffClient.getRunReport(id, lang) : undefined}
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
                    if (result.revision_run_id) void followCurrentRun();
                    else refreshShownRun(shownRunId);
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
            loadArtifact={loadArtifact}
            loadRelayTimeline={loadRelayTimeline}
            loadLiveOutput={loadDockLiveOutput}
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

const recentFolderHosts = new Set(['127.0.0.1', 'localhost', '[::1]', '::1']);
type FolderHistory = { confirmed: WorkspaceIdentity; paths: string[]; offline?: boolean };
type RecentFolders = { history?: FolderHistory; remember(value: FolderHistory | undefined): void };

function WorkspaceWorkbench({ recent, draftRecovery, upgradeSession, selectedWorkspace, ...props }: GuidedWorkbenchProps & {
  draftRecovery: Map<string, BlueprintDraft>;
  upgradeSession: ModelUpgradeSession;
  selectedWorkspace: WorkspaceIdentity | null;
  recent?: RecentFolders;
}) {
  return useGuidedWorkbenchView(props, draftRecovery, upgradeSession, selectedWorkspace, recent);
}

export function GuidedWorkbench(props: GuidedWorkbenchProps) {
  const { client, apiMode, reconnecting, syncStatus } = props;
  const [, refreshHealth] = useReducer(n => n + 1, 0);
  const trusted = () => client.mode === 'local'
    && client.health?.trusted_local === true && !client.authRequired && !client.remoteAuthInfo?.is_remote
    && !client.health.auth_required && !client.health.is_remote && !client.health.remote_auth;
  const local = trusted() && (apiMode === undefined || apiMode === 'local') && syncStatus !== 'error'
    && typeof window !== 'undefined' && recentFolderHosts.has((window.location?.hostname ?? '').replace(/\.+$/, ''));
  const [source, setSource] = useState({ client, id: 0 });
  const [history, remember] = useState<FolderHistory>();
  const [workspace, setWorkspace] = useState<WorkspaceIdentity | null>(null);
  useLayoutEffect(() => client.subscribeHealth?.(() => {
    if (!trusted()) remember(undefined);
    refreshHealth();
  }), [client]);
  if (source.client !== client) {
    setSource({ client, id: source.id + 1 });
    setWorkspace(null);
  }
  // Keep the source private while the old stream closes, whichever event arrives first.
  if (history && (!local || source.client !== client)) remember(undefined);
  else if (history && reconnecting && !history.offline) remember({ ...history, offline: true });
  else if (history?.offline && !reconnecting && (!workspace || workspace.generation <= history.confirmed.generation)) {
    remember(undefined);
  }
  const [skipped, setSkipped] = useState<ReadonlySet<string>>(() => new Set());
  const [failedDismissals, setFailedDismissals] = useState<ReadonlySet<string>>(() => new Set());
  const localUpgradeSession: ModelUpgradeSession = {
    failedDismissals,
    onDismissFailed: ids => setFailedDismissals(new Set(ids)),
    skipped,
    onSkip: fingerprints => setSkipped(previous => new Set([...previous, ...fingerprints])),
  };
  const draftRecovery = useMemo(() => props.draftRecovery ?? new Map<string, BlueprintDraft>(),
    [props.client, props.apiMode, props.draftRecovery]);
  useLayoutEffect(() => subscribeWorkspaceChanged(next => {
    if (workspace && !sameWorkspace(workspace, next) && !sameWorkspace(workspace, history?.confirmed ?? null)) {
      remember(undefined);
    }
    setWorkspace(next);
  }), [workspace, history]);
  // A new workspace starts with its own session, readiness and run selection.
  return <WorkspaceWorkbench key={workspace ? `${workspace.generation}:${workspace.path}` : source.id}
    {...props} recent={local ? { history, remember } : undefined} selectedWorkspace={workspace}
    draftRecovery={draftRecovery} upgradeSession={props.upgradeSession ?? localUpgradeSession} />;
}
