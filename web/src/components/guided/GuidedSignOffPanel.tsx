import { gateResult, receiptHistory, unconfirmed, verdict, type Verdict } from './gateReceipt';
import { Term } from '../term/Term';
import './GuidedSignOffPanel.css';
import { useCallback, useEffect, useRef, useState } from 'react';
import { ExternalLink, FolderOpen } from 'lucide-react';
import {
  ApiError,
  BatonApiClient,
  type ArtifactText,
  type ApprovalSuccessResult,
  type ApproveAndMergeResult,
  type DirtyWorktreeEntry,
  type FinalizeAction,
  type FinalizeRequest,
  type FinalizeAccepted,
  type FinalizeResult,
  type GateLiveLog,
  type GateReceipt,
  isFinalizeAccepted,
  type RunApproval,
  type RunApprovalGate,
  type RunApprovalResponse,
  type GateCommandResult,
  type HumanInterventions,
  type RestoreStashResult,
  type RollbackMode,
  type RollbackResult,
  type RunLineageFields,
  type RunDiffResponse,
  type RunEvidenceResponse,
  type RunTranslationsResponse,
  type UnattendedChecklist,
  type OutlierResult,
  type PhaseLimits,
} from '../../api/client';
import type { WorkspaceIdentity } from '../../lib/workspaceEvents';
import { translateEventKind } from '../../i18n/liveEvents';
import { MESSAGES, type Locale } from '../../i18n/messages';
import { useExpressionStyle } from '../../lib/expressionStyle';
import {
  highlightElement,
  notifyLandingData,
  registerLanding,
  type LandingResult,
  type ReasonCode,
} from '../../lib/locationLanding';
import type { BillingTelemetry } from '../../types/graph';
import { formatReportedUsd, usageCoverage } from '../inspector/billingFormat';
import { Button } from '../ui/button';
import { Textarea } from '../ui/input';
import { MarkdownAuto } from '../ui/MarkdownAuto';
import { MarkdownInline, MarkdownView } from '../ui/MarkdownView';
import { ApprovalActivity, type ApprovalActivityCounts } from './BriefingRunBlock';
import { criteriaChangeNote, criteriaTally, EvidenceMatrix, type ConfirmBinding, type EvidenceLoader } from './EvidenceMatrix';
import { isStaleRunError, localizeGuidedError } from './guidedErrors';
import type { LineageSummaryProps } from './LineageSummary';
import { LineageTimeMachine, type RfcSide } from './LineageTimeMachine';
import { OutcomeSummary, SignOffOutcomeCard } from './SignOffOutcomeCard';
import { isCrossLanguage, needsTranslation } from './engineeringText';
import { buildSignOffOutcome } from './signOffOutcome';
import { LiveGate, type GateStart } from './GateActivity';
import { lineageTargets, rollbackPreview, type LineageRevision, type LineageTargetInput, type TimeMachineTarget } from './lineageTargets';
import { SignoffDiffViewer } from './SignoffDiffViewer';
import { RepairOpenItems, type RepairFailureSummary } from './FailureRecoverySection';
import {
  MAX_COMPILED_CHARS,
  compileLineAnnotations,
  compiledAnnotationsTooLong,
  useSignoffAnnotations,
  waivedAnnotations,
  type LineAnnotation,
  type WaivedAnnotation,
} from './signoffAnnotations';

/** One finished deliverable/task summary shown clearly to users at sign-off. */
export interface SignOffDeliverable {
  id: string;
  role?: string;
  title: string;
  status: string;
  summary?: string;
}

/** Everything the final verification card needs to render one run. */
export interface SignOffSummary {
  testsPassed: number;
  testsTotal: number;
  changedFiles: string[];
  reportUrl: string;
  totalCostUsd?: number | null;
  /** How many of the run's calls reported usage, stated next to the total. */
  usage?: Pick<BillingTelemetry, 'reported_calls' | 'total_calls'> | null;
  workspacePath?: string | null;
  deliverables?: SignOffDeliverable[];
}

/** Localized, render-ready view of a sign-off summary. */
export interface SignOffDigest {
  /** Pass count plus the localized headline; claims success only when every test passed. */
  tests: string;
  /** Localized changed-files heading with the number of files. */
  changedFiles: string;
  /** Battle Report URL supplied by the caller; '' means the panel derives it from the run id. */
  reportUrl: string;
  /** True only when there is at least one test and every test passed. */
  allPassed: boolean;
}

export type VerificationState = Verdict | 'not_configured' | 'not_returned';

/** What the checks of a merge step showed. An empty list is "not configured" and never counts as passed. */
export function verificationState(gates: unknown): VerificationState {
  if (!Array.isArray(gates)) return 'not_returned';
  if (gates.length === 0) return 'not_configured';
  return gateResult(gates);
}

/** Map a sign-off action and note to the exact payload the finalize endpoint expects. */
export function buildFinalizePayload(
  action: FinalizeAction,
  note: string,
  options?: { stash_dirty?: boolean; background?: boolean },
): FinalizeRequest {
  const trimmed = note.trim();
  return {
    action,
    ...(trimmed ? { note: trimmed } : {}),
    ...(options?.stash_dirty ? { stash_dirty: true } : {}),
    ...(options?.background ? { background: true } : {}),
  };
}

/** Accept only same-origin root-relative paths (not protocol-relative) or http/https URLs. */
export function sanitizeReportUrl(raw: string): string {
  const trimmed = raw.trim();
  if (!trimmed) return '';
  if (trimmed.startsWith('/') && !trimmed.startsWith('//') && !trimmed.startsWith('/\\')) {
    return trimmed;
  }
  try {
    const parsed = new URL(trimmed);
    return parsed.protocol === 'https:' || parsed.protocol === 'http:' ? trimmed : '';
  } catch {
    return '';
  }
}

/** Localize the test result and file count without claiming more than the data supports. */
export function summarizeSignOff(summary: SignOffSummary, locale: Locale): SignOffDigest {
  const copy = MESSAGES[locale].guided.signOff;
  const allPassed = summary.testsTotal > 0 && summary.testsPassed === summary.testsTotal;
  const testCount = `${summary.testsPassed}/${summary.testsTotal}`;
  return {
    tests: allPassed ? `${testCount} · ${copy.testsPassed}` : copy.testsSummary(summary.testsPassed, summary.testsTotal),
    changedFiles: `${copy.changedFiles} (${summary.changedFiles.length})`,
    reportUrl: sanitizeReportUrl(summary.reportUrl),
    allPassed,
  };
}

/** Name the non-zero categories in a fixed order (or say none were needed), then the sign-offs and what the count leaves out. */
function humanInterventionNote(interventions: HumanInterventions, locale: Locale): string {
  const copy = MESSAGES[locale].guided.signOff;
  const zh = locale === 'zh';
  const categories: [count: number, label: string][] = [
    [interventions.by_category.decision, copy.interventionDecision],
    [interventions.by_category.failure_action, copy.interventionFailureAction],
    [interventions.by_category.run_control, copy.interventionRunControl],
    [interventions.by_category.outcome, copy.interventionOutcome],
    [interventions.by_category.policy, copy.interventionPolicy],
    [interventions.by_category.scope_extension, copy.interventionScopeExtension],
  ];
  const breakdown = categories.filter(([count]) => count > 0).map(([count, label]) => `${label} ${count}`).join(' · ')
    || (interventions.total === 0 ? copy.interventionNone : '');
  const signoffs = interventions.required_signoffs > 0
    ? copy.interventionRequiredSignoffs(interventions.required_signoffs) : '';
  const head = [breakdown, signoffs].filter(Boolean).join(zh ? '；' : '; ');
  return head ? `${head}${zh ? '。' : '. '}${copy.interventionExcludesNote}` : copy.interventionExcludesNote;
}

export type SignOffFinalizer = (
  runId: string,
  payload: FinalizeRequest,
) => Promise<FinalizeResult | FinalizeAccepted>;
export type SignOffApprovalLoader = (runId: string) => Promise<RunApprovalResponse>;
export type SignOffGateLogLoader = (runId: string, logKey: string) => Promise<GateLiveLog>;

/** Default finalizer for the same-origin Studio API. Callers may inject their own client call. */
async function finalizeRun(runId: string, payload: FinalizeRequest): Promise<FinalizeResult | FinalizeAccepted> {
  const client = new BatonApiClient();
  await client.init();
  return client.finalizeRun(runId, payload);
}

/** The current base SHA must come from an API response, not the historical approval event. */
export interface SignOffLineage {
  unattended?: UnattendedChecklist;
  markOutlier?: () => Promise<OutlierResult>;
  reportFor?: (id: string) => string;
  status: string;
  lineage: RunLineageFields;
  rootStartSha: string | null;
  currentBaseSha: string | null;
  mergedSha: string | null;
  preMergeSha: string | null;
  chain?: LineageRevision[];
  approvalActivity?: ApprovalActivityCounts;
  waivedAnnotations?: WaivedAnnotation[];
  human_interventions?: HumanInterventions;
  /** A backend response may provide these when the base has advanced. */
  guidance?: string;
  revertCommand?: string;
}

export interface SignOffRevisionContext {
  runId: string;
  prior_rfc: string;
  requested_changes: string;
  /** The compiled line notes (`compileLineAnnotations`); the key is absent when there are none. */
  line_annotations?: string;
}

/** The overall note sent when the user wrote only line notes; a model reads it, so it stays in English. */
const ONLY_LINE_ANNOTATIONS = 'Apply the line annotations below.';
const NO_LINE_ANNOTATIONS: readonly LineAnnotation[] = [];

/** Why the run's code changes are not shown, said above the file list; the standalone demo says nothing. */
function diffFailureNotice(failure: unknown, locale: Locale): string | null {
  const copy = MESSAGES[locale].guided.signOff.diff;
  if (failure instanceof ApiError && failure.code === 'DIFF_UNAVAILABLE') {
    const reason = failure.data?.reason;
    if (reason === 'demo') return null;
    if (reason === 'legacy_run' || reason === 'no_result' || reason === 'commits_missing') return copy.unavailable[reason];
  }
  return copy.loadError;
}

/** The host must supersede the run and navigate to Step 2 with this context. */
export type SignOffRevisionHandler = (context: SignOffRevisionContext) => Promise<{ run_id: string; status: 'SUPERSEDED' }>;
export type SignOffLineageLoader = (runId: string) => Promise<SignOffLineage>;
export type TranslationLoader = (runId: string, locale: Locale, texts: string[], mode?: 'plain') => Promise<RunTranslationsResponse>;
export type SignOffRollback = (runId: string, mode: RollbackMode) => Promise<RollbackResult>;

function stringField(value: unknown): string | null {
  return typeof value === 'string' && value.trim() ? value.trim() : null;
}

function eventPayload(value: unknown): Record<string, unknown> | null {
  if (typeof value === 'string') {
    try { return eventPayload(JSON.parse(value)); } catch { return null; }
  }
  return typeof value === 'object' && value !== null && !Array.isArray(value)
    ? value as Record<string, unknown> : null;
}

export function signOffApprovalActivity(events: readonly Record<string, unknown>[]): ApprovalActivityCounts | undefined {
  const policy = { auto_approved: 0, policy_updated: 0, scope_deferred: 0, scope_deferred_resolved: 0 };
  let humanApprovals = 0;
  let policyApplied = 0;
  for (const event of events) {
    switch (event.kind) {
      case 'approval_policy_updated': policy.policy_updated += 1; break;
      case 'scope_deferred': policy.scope_deferred += 1; break;
      case 'scope_deferred_resolved': policy.scope_deferred_resolved += 1; break;
      case 'auto_approved': policy.auto_approved += 1; break;
      case 'final_gate_approved':
        if (event.actor === 'human') humanApprovals += 1;
        break;
      case 'human_decision':
      case 'human_resolved': {
        const payload = eventPayload(event.payload) ?? eventPayload(event.payload_json);
        if (payload?.decision !== 'approve') break;
        if (payload.source === 'policy_apply' || payload.source === 'policy') policyApplied += 1;
        else if (event.actor === 'human') humanApprovals += 1;
        break;
      }
    }
  }
  const policyHandled = policy.auto_approved + policy.scope_deferred + policyApplied;
  if (policyHandled || Object.values(policy).some((count) => count > 0)) {
    return { ...policy, human_approvals: humanApprovals, policy_auto_handled: policyHandled };
  }
  return humanApprovals ? { human_approvals: humanApprovals } : undefined;
}

/** Read the complete chain; a revision's start SHA is not the root start SHA. */
async function loadLineage(runId: string): Promise<SignOffLineage> {
  const client = new BatonApiClient();
  await client.init();
  return loadSignOffLineage(client, runId);
}

export async function loadSignOffLineage(
  source: Pick<BatonApiClient, 'getLineageRun'> & Partial<Pick<BatonApiClient, 'withRunWorkspace' | 'runReportUrl'>>,
  runId: string, workspace?: WorkspaceIdentity,
): Promise<SignOffLineage> {
  const scoped = workspace && source.withRunWorkspace?.(workspace);
  if (workspace && !scoped) throw new Error('Cannot verify the sign-off workspace.');
  const client = scoped ?? source;
  const snapshot = await client.getLineageRun(runId);
  const run = snapshot.run;
  if (!run || run.id !== runId) throw new Error('Run lineage is unavailable.');
  const lineage: RunLineageFields = {
    parent_run_id: stringField(run.parent_run_id), base_ref: stringField(run.base_ref),
    start_sha: stringField(run.start_sha), result_sha: stringField(run.result_sha),
  };
  const status = stringField(run.status) ?? '';
  const chain: LineageRevision[] = [{ runId, status, startSha: lineage.start_sha, resultSha: lineage.result_sha }];
  let rootStartSha = lineage.start_sha;
  let parentId = lineage.parent_run_id;
  let childStart = lineage.start_sha;
  const seen = new Set([runId]);
  while (parentId) {
    if (seen.has(parentId)) throw new Error('Run lineage contains a cycle.');
    seen.add(parentId);
    const parent = (await client.getLineageRun(parentId)).run;
    if (!parent || parent.id !== parentId || stringField(parent.result_sha) !== childStart
      || stringField(parent.base_ref) !== lineage.base_ref) {
      throw new Error('Run lineage does not match its parent.');
    }
    rootStartSha = stringField(parent.start_sha);
    chain.push({ runId: parentId, status: stringField(parent.status) ?? '', startSha: rootStartSha, resultSha: childStart });
    childStart = rootStartSha;
    parentId = stringField(parent.parent_run_id);
  }
  const approval = [...snapshot.events].reverse().find((event) =>
    event.kind === 'final_gate_approved' || event.kind === 'final_gate_rolled_back');
  const payload = approval?.kind === 'final_gate_approved'
    ? eventPayload(approval.payload) ?? eventPayload(approval.payload_json) : null;
  const approvalActivity = signOffApprovalActivity(snapshot.events);
  const waived = waivedAnnotations(snapshot.events);
  const { unattended } = snapshot;
  if (unattended?.actions.some(action => !seen.has(action.run_id))
    || (!unattended && snapshot.events.some(event => event.kind === 'unattended_snapshot'))) {
    throw new Error('Missing or unrelated sign-off evidence.');
  }
  return {
    status, lineage, rootStartSha, chain: chain.reverse(),
    ...(unattended && {
      unattended, reportFor: client.runReportUrl?.bind(client),
      markOutlier: workspace && scoped?.markOutlier?.bind(scoped, runId, workspace),
    }),
    // GET /runs/{id} contains historical events, but does not report the live base head.
    currentBaseSha: null,
    mergedSha: stringField(payload?.merged_commit),
    preMergeSha: stringField(payload?.pre_merge_head),
    ...(approvalActivity ? { approvalActivity } : {}),
    ...(waived.length > 0 ? { waivedAnnotations: waived } : {}),
    ...(snapshot.human_interventions !== undefined
      ? { human_interventions: snapshot.human_interventions }
      : {}),
  };
}

async function rollbackRun(runId: string, mode: RollbackMode): Promise<RollbackResult> {
  const client = new BatonApiClient();
  await client.init();
  return client.rollbackRun(runId, mode);
}

async function restoreWorkspaceStash(stashSha: string): Promise<RestoreStashResult> {
  const client = new BatonApiClient();
  await client.init();
  return client.restoreWorkspaceStash(stashSha);
}

/** A background approval's number: `a3` is newer than `a2`. */
function approvalNumber(approvalId: string): number {
  const match = /^a(\d+)$/.exec(approvalId);
  return match ? Number(match[1]) : 0;
}

/** A failed background approval as the error the synchronous request would have thrown. */
function approvalError(approval: Extract<RunApproval, { state: 'failed' }>): ApiError {
  return new ApiError(409, approval.error, { ...(approval.details ?? {}), code: approval.code });
}

/** The approval outcome and the local changes can require different actions. */
function approvalStash(runId: string, value: unknown, failure?: Record<string, unknown>) {
  const info = eventPayload(value);
  const sha = stringField(info?.stash_sha);
  const error = stringField(failure?.stash_restore_error);
  // Failed approvals also record the stash when automatic restoration succeeded.
  if (failure ? !error : !sha) return null;
  return {
    runId, sha, error,
    fileCount: Array.isArray(info?.files) ? info.files.length : 0,
    blocked: Boolean(error) || info?.restore_allowed === false,
    guidance: stringField(failure?.stash_restore_guidance) ?? stringField(info?.restore_guidance),
  };
}

function gateStart(gate: RunApprovalGate): GateStart {
  return {
    event_id: gate.event_id, index: gate.index, total: gate.total, command: gate.command,
    timeout_sec: gate.timeout_sec, log_key: gate.log_key, created_at: gate.started_at,
  };
}

/** Keep recoverable approval failures separate from transport/lifecycle errors. */
function approvalFailure(error: unknown): ApproveAndMergeResult | null {
  if (!(error instanceof ApiError) || error.status !== 409) return null;
  const data = error.data;
  if (error.code === 'INTEGRATION_CONFLICT' && Array.isArray(data?.conflicts)
    && data.conflicts.every((path) => typeof path === 'string') && typeof data.base_head === 'string') {
    return { kind: 'conflict', error, conflicts: data.conflicts, base_head: data.base_head };
  }
  if ((error.code === 'GATE_FAILED' || error.code === 'GATE_EXECUTION_FAILED') && Array.isArray(data?.gates)) {
    return { kind: 'gate_failed', error, gates: data.gates };
  }
  if (error.code === 'DIRTY_WORKTREE') {
    const rawFiles = Array.isArray(data?.dirty_files)
      ? data.dirty_files.filter((path): path is string => typeof path === 'string' && path.trim().length > 0)
      : [];
    const dirtyFiles = rawFiles.length > 0 ? rawFiles
      : (error.message.includes(': ')
        ? error.message.slice(error.message.indexOf(': ') + 2).split(',').map((s) => s.trim()).filter(Boolean)
        : []);
    const dirtyEntries = Array.isArray(data?.dirty_entries)
      ? data.dirty_entries.filter((entry): entry is DirtyWorktreeEntry =>
        typeof entry === 'object' && entry !== null
        && typeof (entry as { path?: unknown }).path === 'string'
        && ((entry as { status?: unknown }).status === 'modified' || (entry as { status?: unknown }).status === 'untracked'))
      : dirtyFiles.map((path) => ({ path, status: 'modified' as const }));
    return { kind: 'dirty_worktree', error, dirty_files: dirtyFiles, dirty_entries: dirtyEntries };
  }
  return null;
}

/** Route landings of the Sign-Off page, in the order its sections are rendered. */
export const LANDING_IDS = [
  'run.signoff.kpis',
  'run.signoff.approvals',
  'run.signoff.evidence',
  'run.signoff.files',
  'run.signoff.lineage',
  'run.signoff.criterion',
] as const;

const LANDING_SECTION_IDS: Readonly<Record<string, string>> = {
  'run.signoff.lineage': 'signoff-lineage',
  'run.signoff.kpis': 'signoff-kpis',
  'run.signoff.approvals': 'signoff-approvals',
  'run.signoff.evidence': 'signoff-evidence',
  'run.signoff.files': 'signoff-files',
};

type SignOffLandingState = {
  /** The run's lineage is still being read, so the page's sections are not final yet. */
  loading: boolean;
  /** The run recorded approval activity, so the approvals section is rendered. */
  approvals: boolean;
  /** The panel renders an evidence matrix for this run. */
  evidence: boolean;
  /** The evidence request is still in flight, so criterion rows are not final yet. */
  evidenceLoading: boolean;
};

/**
 * Move to one sign-off section or criterion, or say why it cannot be reached.
 * A section the run's data does not render is missing; only loading data is worth waiting for.
 */
export function landSignOffSection(
  dom: Document | null,
  locationId: string,
  params: Record<string, string>,
  state: SignOffLandingState,
  reason: (code: ReasonCode) => void,
): LandingResult {
  if (locationId === 'run.signoff.criterion') {
    if (!state.evidence) {
      reason('section_missing');
      return 'unavailable';
    }
    const matrix = dom?.getElementById('signoff-evidence') ?? null;
    const criterion = Number(params.criterion);
    const row = Number.isSafeInteger(criterion) && criterion > 0
      ? dom?.querySelector(`[data-criterion="${criterion}"]`) ?? null : null;
    if (row) {
      highlightElement(row);
      return 'done';
    }
    if (state.evidenceLoading) return 'pending';
    if (!matrix) {
      reason('section_missing');
      return 'unavailable';
    }
    // Stay on the matrix: the criterion may appear when the blueprint is revised.
    highlightElement(matrix);
    reason('item_missing');
    return 'unavailable';
  }

  // Only the other sections need the run detail; a criterion needs the evidence matrix, not history.
  if (state.loading) return 'pending';

  if (locationId === 'run.signoff.approvals' && !state.approvals) {
    reason('section_missing');
    return 'unavailable';
  }
  if (locationId === 'run.signoff.evidence' && !state.evidence) {
    reason('section_missing');
    return 'unavailable';
  }

  const sectionId = LANDING_SECTION_IDS[locationId];
  const target = sectionId ? dom?.getElementById(sectionId) ?? null : null;
  if (!target) {
    reason('section_missing');
    return 'unavailable';
  }
  revealElement(target);
  return 'done';
}

/** Highlight a section, opening it first when it is folded. */
function revealElement(target: Element) {
  if (target.tagName === 'DETAILS') (target as HTMLDetailsElement).open = true;
  highlightElement(target);
}

/** Go to the evidence rows (or block) matching the selector and move keyboard focus to the first one. */
function jumpToEvidence(selector: string) {
  const targets = [...document.querySelectorAll<HTMLElement>(`#signoff-evidence :is(${selector})`)];
  for (const target of targets) highlightElement(target);
  if (!targets[0]) return;
  targets[0].scrollIntoView({ block: 'center' });
  targets[0].tabIndex = -1;
  targets[0].focus({ preventScroll: true });
}

export interface GuidedSignOffPanelProps {
  runId: string;
  /** Current run status (e.g. READY_FOR_FINAL_GATE or COMPLETED) so actions track backend rules. */
  runStatus?: string;
  summary: SignOffSummary;
  onFinalized: (result: FinalizeResult) => void;
  locale: Locale;
  /** Optional API client used for loading scope-deferral activity on sign-off. */
  client?: BatonApiClient;
  /** Overrides the default same-origin `finalizeRun` call, primarily for embedding and tests. */
  finalizer?: SignOffFinalizer;
  /** Optional authoritative snapshot; otherwise the panel reads the run and its ancestors. */
  lineage?: SignOffLineage;
  lineageLoader?: SignOffLineageLoader;
  rollbacker?: SignOffRollback;
  rfcLoader?: (runId: string) => Promise<ArtifactText | null>;
  /**
   * Reads the run's code changes, or with `file` one changed file in full; rejects when it cannot.
   * Without it the page lists the changed files only and never reads line-note drafts.
   */
  diffLoader?: (runId: string, file?: string) => Promise<RunDiffResponse>;
  childRunIds?: readonly string[];
  /** The RFC for this run and a host-provided Step 2 transition are both required for revision. */
  priorRfc?: string | null;
  onRequestRevision?: SignOffRevisionHandler;
  stale?: boolean;
  archived?: boolean;
  primary?: boolean;
  /** Fetches markdown Battle Report inline so users can read it directly inside Guided Mode. */
  reportFetcher?: (runId: string, locale: Locale) => Promise<string>;
  /** Opens the project folder or a changed file / reveals it in Explorer/Finder. */
  onOpenPath?: (options: { path?: string; reveal?: boolean }) => Promise<unknown>;
  /** Optional pre-loaded battle report markdown (primarily for tests or offline views). */
  initialReportMarkdown?: string | null;
  onBusyChange?(busy: boolean): void;
  /** Reads the run's evidence table; the matrix of criteria against gate receipts shows only when given. */
  evidenceLoader?: EvidenceLoader;
  gateReceipts?: readonly GateReceipt[] | null;
  /** Translates task and criterion text the built-in dictionary cannot; without it the originals show. */
  translationLoader?: TranslationLoader;
  landingPending?: boolean;
  onConfirmBinding?: ConfirmBinding;
  onOpenTask?(taskId: string): void;
  onOpenExpressionStyle?(): void;
  stashRestorer?: (stashSha: string) => Promise<RestoreStashResult>;
  /** Reads the run's background approval; without it approvals stay synchronous and no state is read. */
  approvalLoader?: SignOffApprovalLoader;
  gateLogLoader?: SignOffGateLogLoader;
  approvalPollMs?: number;
  /** The run's repair state (`useRepairSummary`); open review issues and repair stops show above the files. */
  repair?: RepairFailureSummary | null;
}

/**
 * Guided Mode step 4: show the verification result, changed files and Battle Report, then let the
 * user approve, request revisions or (after an inline confirmation) restore the pre-run snapshot.
 */
export function useGuidedSignOffView({
  runId,
  runStatus,
  summary,
  onFinalized,
  locale,
  finalizer = finalizeRun,
  lineage: suppliedLineage,
  lineageLoader = loadLineage,
  rollbacker = rollbackRun,
  rfcLoader,
  diffLoader,
  childRunIds = [],
  priorRfc,
  onRequestRevision,
  stale = false,
  archived = false,
  primary = true,
  reportFetcher,
  evidenceLoader,
  gateReceipts,
  translationLoader,
  landingPending = false,
  onConfirmBinding,
  onOpenTask,
  onOpenExpressionStyle,
  onOpenPath,
  initialReportMarkdown = null,
  onBusyChange,
  stashRestorer = restoreWorkspaceStash,
  approvalLoader,
  gateLogLoader,
  approvalPollMs = 3000,
  repair,
  client,
}: GuidedSignOffPanelProps) {
  const copy = MESSAGES[locale].guided.signOff;
  const m3 = MESSAGES[locale].guided.m3;
  const waivedCopy = MESSAGES[locale].signoff.reviewSeparation.waived;
  const waiverLabels = locale === 'zh'
    ? { node: '节点', round: '轮次', model: '模型', actor: '操作者' }
    : { node: 'Node', round: 'Round', model: 'Model', actor: 'Actor' };
  const bar = copy.bar;
  const digest = summarizeSignOff(summary, locale);
  const expressionStyle = useExpressionStyle();
  const [note, setNote] = useState('');
  const [reviseOpen, setReviseOpen] = useState(false);
  const [pendingConfirmation, setConfirmation] = useState<{ runId: string; mode: RollbackMode; target: string } | null>(null);
  const [rfcByRun, setRfcByRun] = useState(() => new Map<string, RfcSide>());
  const requestedRfcs = useRef(new Set<string>());
  // Operations are tracked per run: the user can switch runs while one is still running.
  const [busyRuns, setBusyRuns] = useState<ReadonlySet<string>>(() => new Set());
  // A background approval in progress, tracked per run and approval.
  const [tracked, setTracked] = useState<{
    runId: string; approvalId: string; phase: 'integrating' | 'gating'; gate: RunApprovalGate | null;
  } | null>(null);
  const [pollTrouble, setPollTrouble] = useState<string | null>(null);
  const [lastApproval, setLastApproval] = useState<{
    runId: string; kind: 'failed' | 'interrupted'; startedAt: number | null;
  } | null>(null);
  const [nowSec, setNowSec] = useState(() => Date.now() / 1000);
  const trackedRun = tracked?.runId === runId ? tracked : null;
  const [completed, setCompleted] = useState<{ runId: string; result: FinalizeResult } | null>(null);
  const [outcome, setOutcome] = useState<{ runId: string; result: ApproveAndMergeResult } | null>(null);
  const [stashed, setStashed] = useState<ReturnType<typeof approvalStash>>(null);
  const [showAllDirty, setShowAllDirty] = useState(false);
  const [copiedStashCmd, setCopiedStashCmd] = useState(false);
  const [stashRestoreState, setStashRestoreState] = useState<{
    runId: string;
    status: 'restoring' | 'restored' | 'conflict' | 'not_found' | 'blocked' | 'error';
    conflicts?: string[];
    errorMessage?: string;
  } | null>(null);
  const [loaded, setLoaded] = useState<{ runId: string; value: SignOffLineage } | null>(null);
  const [rejected, setRejected] = useState<{ runId: string; sha?: string | null }>();
  const [lineageError, setLineageError] = useState<string | null>(null);
  const [staleRun, setStaleRun] = useState<{ runId: string; superseded: boolean } | null>(null);
  const [guidance, setGuidance] = useState<{ runId: string; text: string; command: string | null } | null>(null);
  const [copiedCommand, setCopiedCommand] = useState(false);
  const [failure, setError] = useState<{ cause: unknown } | null>(null);
  const cause = failure?.cause;
  const error = failure && (cause instanceof ApiError && cause.code && cause.code in m3.errors
    ? m3.errors[cause.code as keyof typeof m3.errors] : localizeGuidedError(cause, locale));
  const [openError, setOpenError] = useState(false);
  const [openingKey, setOpeningKey] = useState<string | null>(null);
  const [reportMarkdown, setReportMarkdown] = useState<string | null>(initialReportMarkdown);
  const [reportLoading, setReportLoading] = useState(Boolean(reportFetcher && initialReportMarkdown === null));
  const [reportError, setReportError] = useState(false);
  const [reportChoice, setReportExpanded] = useState<boolean | null>(null);
  const reportExpanded = reportChoice ?? !isCrossLanguage(reportMarkdown ?? '', locale);
  const [originalsOpen, setOriginalsOpen] = useState(false);
  const [copiedReport, setCopiedReport] = useState(false);
  const [evidenceState, setEvidenceState] = useState<{ runId: string; value: RunEvidenceResponse | null } | null>(null);
  const handleEvidenceLoaded = useCallback((value: RunEvidenceResponse) => {
    if (value.run_id === runId) setEvidenceState({ runId, value });
  }, [runId]);
  const handleEvidenceError = useCallback(() => setEvidenceState({ runId, value: null }), [runId]);
  const inFlight = useRef(new Set<string>());
  function setRunBusy(id: string, value: boolean) {
    setBusyRuns((current) => {
      if (current.has(id) === value) return current;
      const next = new Set(current);
      if (value) next.add(id);
      else next.delete(id);
      return next;
    });
  }
  const opSeq = useRef(0);
  const activeOp = useRef(0);
  const onBusyChangeRef = useRef(onBusyChange);
  onBusyChangeRef.current = onBusyChange;
  const landingState = useRef<SignOffLandingState>({
    loading: true, approvals: false, evidence: false, evidenceLoading: false,
  });
  const copiedReportTimer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const copiedCommandTimer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const copiedStashTimer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const barRef = useRef<HTMLDivElement>(null);
  const reviseButtonRef = useRef<HTMLButtonElement>(null);
  const returnFocus = useRef(false);
  const currentRun = useRef(runId);
  currentRun.current = runId;
  const context = loaded?.runId === runId ? loaded.value : suppliedLineage;
  const confirmation = pendingConfirmation?.runId === runId ? pendingConfirmation : null;
  const completedResult = completed?.runId === runId ? completed.result : null;
  const currentOutcome = outcome?.runId === runId ? outcome.result : null;
  const currentStashed = stashed?.runId === runId ? stashed : null;
  const currentStashRestore = stashRestoreState?.runId === runId ? stashRestoreState : null;
  const busy = busyRuns.has(runId) || Boolean(trackedRun) || currentStashRestore?.status === 'restoring';
  const stashBlocked = currentStashed?.blocked || currentStashRestore?.status === 'blocked'
    || completedResult?.action === 'rollback';
  const currentGuidance = guidance?.runId === runId ? guidance : null;
  const effectiveStatus = completedResult?.status ?? runStatus ?? context?.status ?? '';
  const isSuperseded = (staleRun?.runId === runId && staleRun.superseded) || runStatus === 'SUPERSEDED'
    || context?.status === 'SUPERSEDED' || effectiveStatus === 'SUPERSEDED';
  const isStale = stale || staleRun?.runId === runId || isSuperseded;
  const staleNow = useRef(isStale);
  staleNow.current = isStale;
  const isApproved = effectiveStatus === 'COMPLETED';
  const checklist = context?.unattended;
  const candidate = checklist?.merge_sha;
  const changed = rejected?.runId === runId;
  const ready = !busy && !isStale && !archived && effectiveStatus === 'READY_FOR_FINAL_GATE'
    && context?.status === 'READY_FOR_FINAL_GATE';
  const canApprove = ready && ((!checklist && !changed)
    || Boolean(candidate && /^(?:[a-f\d]{40}|[a-f\d]{64})$/i.test(candidate) && (!changed || candidate !== rejected.sha)));
  const canRevise = ready && Boolean(priorRfc?.trim() && onRequestRevision);
  // Reverting a revision changes the result commit without changing the run ID.
  const diffHead = context?.lineage.result_sha ?? null;
  const lineagePending = !context && lineageError !== runId;
  const [diffLoad, setDiffLoad] = useState<(
    { runId: string; head: string | null } & ({ diff: RunDiffResponse } | { failure: unknown })
  ) | null>(null);
  const diffLoaderRef = useRef(diffLoader);
  diffLoaderRef.current = diffLoader;
  const hasDiffLoader = Boolean(diffLoader);
  const [diffAttempt, setDiffAttempt] = useState(0);
  useEffect(() => {
    // Inline loaders change identity on every render. Read once per result, or on explicit retry.
    const load = diffLoaderRef.current;
    if (!load || lineagePending) return undefined;
    let active = true;
    const target = { runId, head: diffHead };
    load(runId).then(
      (diff) => {
        if (!active) return;
        if (diff.run_id !== runId || (diffHead && diff.head_sha !== diffHead)) {
          setDiffLoad({ ...target, failure: new Error('Diff does not match the current run result.') });
          return;
        }
        setDiffLoad({ ...target, diff });
      },
      (failure: unknown) => { if (active) setDiffLoad({ ...target, failure }); },
    );
    return () => { active = false; };
  }, [runId, diffHead, lineagePending, hasDiffLoader, diffAttempt]);
  const currentDiffLoad = diffLoader && diffLoad?.runId === runId && diffLoad.head === diffHead ? diffLoad : null;
  const diff = currentDiffLoad && 'diff' in currentDiffLoad ? currentDiffLoad.diff : null;
  const diffFailure = currentDiffLoad && 'failure' in currentDiffLoad ? currentDiffLoad.failure : undefined;
  const diffNotice = currentDiffLoad && 'failure' in currentDiffLoad ? diffFailureNotice(diffFailure, locale) : null;
  // Another read can help after a general failure; an unavailable diff stays unavailable.
  const diffRetryable = Boolean(diffNotice)
    && !(diffFailure instanceof ApiError && diffFailure.code === 'DIFF_UNAVAILABLE');
  function retryDiff() {
    // Back to loading: the plain list shows until the new answer arrives.
    setDiffLoad(null);
    setDiffAttempt((attempt) => attempt + 1);
  }
  // Notes are open only where they have somewhere to go: a revisable run whose diff is on screen.
  const canAnnotate = canRevise && diff !== null;
  const annotations = useSignoffAnnotations({ runId, headSha: diff?.head_sha ?? '', enabled: canAnnotate });
  const lineNotes = canAnnotate ? annotations.annotations : NO_LINE_ANNOTATIONS;
  const diffFileOrder = diff ? diff.files.map((file) => file.path) : [];
  const lineNotesTooLong = compiledAnnotationsTooLong(lineNotes, diffFileOrder);
  const canRollback = !busy && !isStale && !archived && Boolean(context?.lineage.result_sha)
    && (effectiveStatus === 'READY_FOR_FINAL_GATE' || effectiveStatus === 'PAUSED')
    && (context?.status === 'READY_FOR_FINAL_GATE' || context?.status === 'PAUSED');
  const canUndo = !busy && !isStale && !archived && isApproved && !currentGuidance && !context?.guidance
    && Boolean(context?.mergedSha && context.preMergeSha
      && (!context.currentBaseSha || context.mergedSha.toLowerCase() === context.currentBaseSha.toLowerCase()));
  const confirmationTarget = confirmation?.mode === 'undo' ? context?.preMergeSha
    : confirmation?.mode === 'revert_revision' ? context?.lineage.start_sha : context?.rootStartSha;
  const canConfirm = Boolean(confirmation && confirmation.target === confirmationTarget
    && (confirmation.mode === 'undo' ? canUndo : canRollback)
    && (confirmation.mode !== 'revert_revision' || context?.lineage.parent_run_id));
  const lineageSummary: LineageSummaryProps = {
    runId,
    status: isSuperseded ? 'SUPERSEDED' : effectiveStatus || 'UNKNOWN',
    lineage: context?.lineage ?? { parent_run_id: null, base_ref: null, start_sha: null, result_sha: null },
    rootStartSha: context?.rootStartSha ?? null,
    currentBaseSha: context?.currentBaseSha ?? null,
    mergedSha: context?.mergedSha
      ?? (completedResult?.action === 'approve' ? completedResult.merged_commit ?? null : null),
  };
  const { parent_run_id: parentId, start_sha: startSha, result_sha: resultSha, base_ref: baseRef } = lineageSummary.lineage;
  const ancestors = context?.chain?.slice(0, -1) ?? (parentId
    ? [{ runId: parentId, status: '', startSha: null, resultSha: startSha }] : []);
  const targetInput: LineageTargetInput = {
    runId, status: lineageSummary.status, baseRef, children: childRunIds,
    chain: [...ancestors, { runId, status: lineageSummary.status, startSha, resultSha }],
    rootStartSha: lineageSummary.rootStartSha,
    currentBaseSha: lineageSummary.currentBaseSha,
    mergedSha: context?.mergedSha ?? null,
    preMergeSha: context?.preMergeSha ?? null,
    readOnly: isStale,
    baseMoved: Boolean(currentGuidance || context?.guidance),
  };
  const targets = lineageTargets(targetInput);
  const selected = confirmation && targets.find((target) => target.mode === confirmation.mode && target.toSha === confirmation.target);
  const preview = selected ? rollbackPreview(selected, targetInput) : null;
  const pendingRfc: RfcSide = { state: rfcLoader ? 'loading' : 'missing' };
  const rfc = preview?.rfcCompareRunId ? {
    current: rfcByRun.get(runId) ?? pendingRfc,
    target: rfcByRun.get(preview.rfcCompareRunId) ?? pendingRfc,
  } : null;
  const reportHref = sanitizeReportUrl(digest.reportUrl) || `/api/runs/${encodeURIComponent(runId)}/report`;
  const costDisplay = formatReportedUsd(summary.totalCostUsd, locale);
  const costCoverage = usageCoverage(summary.usage, locale);
  const interventions = context?.human_interventions;
  const waivers = context?.waivedAnnotations ?? [];
  const evidence = evidenceState?.runId === runId ? evidenceState.value ?? undefined : undefined;
  landingState.current = {
    // An error from an earlier run must not count as this run's answer.
    loading: !context && lineageError !== runId,
    approvals: Boolean(context?.approvalActivity),
    evidence: Boolean(evidenceLoader),
    evidenceLoading: Boolean(evidenceLoader) && evidenceState?.runId !== runId,
  };
  const [translationState, setTranslationState] = useState<{
    key: string; status: 'loading' | RunTranslationsResponse['status']; map: ReadonlyMap<string, string>;
  } | null>(null);
  const translationKey = runId + '\u0000' + locale;
  const translations = translationState?.key === translationKey ? translationState.map : undefined;
  const signOffOutcome = buildSignOffOutcome({
    summary, evidence, runStatus: lineageSummary.status, style: expressionStyle, locale, translations,
  });
  const untranslated = [...new Set([
    ...signOffOutcome.untranslated,
    ...(evidence?.criteria ?? []).map(criterion => criterion.text.trim())
      .filter(text => needsTranslation(text, locale) && !translations?.has(text)),
  ])];
  const untranslatedKey = untranslated.join('\u0000');
  const requestedTranslations = useRef(new Set<string>());
  useEffect(() => {
    if (landingPending || !translationLoader || !untranslated.length) return;
    const request = translationKey + '\u0001' + untranslatedKey;
    if (requestedTranslations.current.has(request)) return;
    requestedTranslations.current.add(request);
    const key = translationKey;
    setTranslationState(previous => ({ key, status: 'loading', map: previous?.key === key ? previous.map : new Map() }));
    translationLoader(runId, locale, untranslated).then(
      result => setTranslationState(previous => ({
        key, status: result.status,
        map: new Map([...(previous?.key === key ? previous.map : []), ...Object.entries(result.translations)]),
      })),
      () => setTranslationState(previous => ({ key, status: 'failed', map: previous?.key === key ? previous.map : new Map() })),
    );
    // `untranslatedKey` stands for the list; a new list for the same run asks only for the new texts.
  }, [landingPending, translationLoader, translationKey, untranslatedKey]);
  const translationStatus = translationState?.key === translationKey ? translationState.status : null;
  const translationNote = !untranslated.length ? null
    : translationStatus === 'loading' ? m3.signOff.outcome.translating(untranslated.length)
      : translationLoader ? m3.signOff.outcome.translationUnavailable : null;
  // Plain-language explanations of the criteria come from the same model, once per run and language.
  const [plainState, setPlainState] = useState<{
    key: string; status: 'loading' | RunTranslationsResponse['status']; map: ReadonlyMap<string, string>;
  } | null>(null);
  const criterionTexts = [...new Set((evidence?.criteria ?? []).map(criterion => criterion.text.trim()).filter(Boolean))];
  const criterionTextsKey = criterionTexts.join('\u0000');
  const requestedPlain = useRef<{ key: string; texts: string; loader: TranslationLoader } | null>(null);
  useEffect(() => {
    if (landingPending || !translationLoader || !criterionTexts.length) return;
    const key = translationKey;
    const previous = requestedPlain.current;
    if (previous?.key === key && previous.texts === criterionTextsKey && previous.loader === translationLoader) return;
    requestedPlain.current = { key, texts: criterionTextsKey, loader: translationLoader };
    setPlainState({ key, status: 'loading', map: new Map() });
    translationLoader(runId, locale, criterionTexts, 'plain').then(
      result => setPlainState(previous => previous?.key === key
        ? { key, status: result.status, map: new Map(Object.entries(result.translations)) } : previous),
      () => setPlainState(previous => previous?.key === key ? { key, status: 'failed', map: new Map() } : previous),
    );
    // `criterionTextsKey` stands for the list.
  }, [landingPending, translationLoader, translationKey, criterionTextsKey]);
  const plain = plainState?.key === translationKey ? plainState : null;
  const plainLoading = Boolean(translationLoader) && (!plain || plain.status === 'loading');
  const evidenceStatus = evidence?.rfc_available ? 'ready' : !evidenceLoader || evidenceState?.runId === runId ? 'unavailable' : 'loading';
  const tally = evidence ? criteriaTally(evidence.criteria) : null;
  const criteriaTotal = evidence?.criteria.length ?? 0;
  const runGates = evidence?.run_level_receipts.length ? gateResult(evidence.run_level_receipts) : null;
  const noGateFailed = tally?.failed === 0 && runGates !== 'failed' && !evidence?.summary.environment_error
    && Boolean(runGates || evidence?.criteria.some((criterion) => criterion.receipts.length));
  // What approving means, shown only while approving is what comes next; otherwise the bar says what happened.
  const showReadiness = ready && !currentOutcome;
  const lockedReason = busy || isStale || isApproved || currentOutcome || lineageError === runId ? null
    : archived ? bar.archived
      : lineagePending ? bar.loading
        : ready ? null : bar.notReady(MESSAGES[locale].inspector.runStatuses[effectiveStatus]
          ?? MESSAGES[locale].inspector.runStatuses.UNKNOWN);
  const tasks = summary.deliverables ?? [];
  const localizedItems = new Map([...signOffOutcome.completed, ...signOffOutcome.incomplete].map(item => [item.key, item]));
  const statuses = MESSAGES[locale].inspector.runStatuses;
  const originals = [
    ...tasks.map(task => [task.title, evidence?.task_summaries?.[task.id] || task.summary].filter(Boolean).join('\n')),
    ...(evidence?.criteria ?? []).map(criterion => criterion.text),
  ];

  useEffect(() => { setOriginalsOpen(false); setReportExpanded(null); }, [locale, runId]);

  useEffect(() => {
    setConfirmation(null);
    setReviseOpen(false);
    setNote('');
    setError(null);
    setCopiedReport(false);
    setCopiedCommand(false);
    setStashed(null);
    setShowAllDirty(false);
    setCopiedStashCmd(false);
    setStashRestoreState(null);
    clearTimeout(copiedReportTimer.current);
    clearTimeout(copiedCommandTimer.current);
    clearTimeout(copiedStashTimer.current);
  }, [runId]);

  useEffect(() => () => {
    clearTimeout(copiedReportTimer.current);
    clearTimeout(copiedCommandTimer.current);
    clearTimeout(copiedStashTimer.current);
    if (activeOp.current !== 0) {
      activeOp.current = 0;
      inFlight.current.clear();
      onBusyChangeRef.current?.(false);
    }
  }, []);

  useEffect(() => {
    let active = true;
    setLoaded(null);
    setLineageError(null);
    if (!suppliedLineage) {
      lineageLoader(runId).then((value) => {
        if (active) setLoaded({ runId, value });
      }).catch(() => {
        if (active) setLineageError(runId);
      });
    }
    return () => { active = false; };
  }, [runId, suppliedLineage, lineageLoader, rejected]);

  // 操作条的高度会变，舞台高度也随底栏展开而变：滚动定位要让开操作条，操作条最多占舞台的一部分。
  useEffect(() => {
    const element = barRef.current;
    const stage = element?.closest?.<HTMLElement>('.guided-workbench__stage');
    if (!element || !stage || typeof ResizeObserver === 'undefined') return undefined;
    const observer = new ResizeObserver(() => {
      stage.style.scrollPaddingBlockEnd = `${element.offsetHeight}px`;
      element.style.setProperty('--sign-off-stage', `${stage.clientHeight}px`);
    });
    observer.observe(element);
    observer.observe(stage);
    return () => {
      observer.disconnect();
      stage.style.scrollPaddingBlockEnd = '';
    };
  }, []);

  useEffect(() => {
    if (reviseOpen || !returnFocus.current) return;
    returnFocus.current = false;
    reviseButtonRef.current?.focus();
  }, [reviseOpen]);

  useEffect(() => {
    const unregister = LANDING_IDS.map((locationId) => registerLanding(locationId, ({ route, params, reason }) =>
      route.view === 'run' && route.runId === runId
        ? landSignOffSection(typeof document === 'undefined' ? null : document, locationId, params,
          landingState.current, reason)
        : 'pending'));
    return () => { for (const remove of unregister) remove(); };
  }, [runId]);

  // A route landing can arrive before this panel mounts and before its run detail or evidence is
  // read. Retry when either settles; this also retries once on mount.
  useEffect(() => {
    notifyLandingData();
  }, [runId, loaded, lineageError, evidenceState, suppliedLineage]);

  // Hosts pass an inline fetcher; reload only when the run or language changes, not on every host render.
  const reportFetcherRef = useRef(reportFetcher);
  reportFetcherRef.current = reportFetcher;
  const hasReportFetcher = Boolean(reportFetcher);
  useEffect(() => {
    const fetchReport = reportFetcherRef.current;
    if (!fetchReport) return;
    let active = true;
    setReportLoading(true);
    setReportError(false);
    fetchReport(runId, locale)
      .then((markdown) => {
        if (!active) return;
        setReportMarkdown(markdown);
      })
      .catch(() => {
        if (!active) return;
        setReportError(true);
      })
      .finally(() => {
        if (active) setReportLoading(false);
      });
    return () => { active = false; };
  }, [runId, locale, hasReportFetcher]);

  // Hosts may pass a new loader on every render; read it through a ref.
  const approvalLoaderRef = useRef(approvalLoader);
  approvalLoaderRef.current = approvalLoader;
  const handleApprovalRef = useRef(handleApproval);
  handleApprovalRef.current = handleApproval;
  const showFailureRef = useRef(showFailure);
  showFailureRef.current = showFailure;
  const pollNow = useRef<(() => void) | null>(null);
  const hasApprovalLoader = Boolean(approvalLoader);

  // On open, refresh or a switch back to this run, restore the background approval it may have.
  useEffect(() => {
    setLastApproval(null);
    setPollTrouble(null);
    const load = approvalLoaderRef.current;
    if (!load) return undefined;
    let active = true;
    const operationRunId = runId;
    const openedAt = opSeq.current;
    load(operationRunId).then((response) => {
      if (active && response.run_id === operationRunId && openedAt === opSeq.current) {
        handleApprovalRef.current(operationRunId, response.approval, true);
      }
    }, () => { /* A failed first read changes nothing: the approve button follows its usual rules. */ });
    return () => { active = false; };
  }, [runId, hasApprovalLoader]);

  const trackedKey = trackedRun ? `${trackedRun.runId}\u0000${trackedRun.approvalId}` : null;
  useEffect(() => {
    if (!trackedKey) return undefined;
    const operationRunId = runId;
    let stopped = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const schedule = () => { clearTimeout(timer); timer = setTimeout(tick, approvalPollMs); };
    function tick() {
      const load = approvalLoaderRef.current;
      if (!load) return;
      clearTimeout(timer);
      load(operationRunId).then((response) => {
        if (stopped) return;
        if (response.run_id !== operationRunId) {
          setPollTrouble(operationRunId);
          schedule();
          return;
        }
        setPollTrouble(null);
        handleApprovalRef.current(operationRunId, response.approval, false);
        if (response.approval?.state === 'running') schedule();
      }, (failure: unknown) => {
        if (stopped) return;
        if (failure instanceof ApiError && (failure.status === 404 || failure.status === 409)) {
          setTracked((current) => current?.runId === operationRunId ? null : current);
          setPollTrouble(null);
          showFailureRef.current(failure);
          return;
        }
        setPollTrouble(operationRunId);
        schedule();
      });
    }
    pollNow.current = tick;
    tick();
    return () => { stopped = true; clearTimeout(timer); pollNow.current = null; };
  }, [trackedKey, approvalPollMs]);

  // A status change pushed by the server while the approval runs is worth an immediate read.
  useEffect(() => { pollNow.current?.(); }, [runStatus]);

  const gating = trackedRun?.phase === 'gating' && trackedRun.gate !== null;
  useEffect(() => {
    if (!gating) return undefined;
    setNowSec(Date.now() / 1000);
    const timer = setInterval(() => setNowSec(Date.now() / 1000), 1000);
    return () => clearInterval(timer);
  }, [gating]);

  async function loadRfc(id: string) {
    if (!rfcLoader || requestedRfcs.current.has(id)) return;
    requestedRfcs.current.add(id);
    function record(side: RfcSide) {
      setRfcByRun((previous) => new Map(previous).set(id, side));
    }
    record({ state: 'loading' });
    try {
      const artifact = await rfcLoader(id);
      record(artifact ? { state: 'ready', text: artifact.text, truncated: artifact.truncated } : { state: 'missing' });
    } catch {
      requestedRfcs.current.delete(id);
      record({ state: 'error' });
    }
  }

  function selectTimeMachineTarget(target: TimeMachineTarget) {
    const next = rollbackPreview(target, targetInput);
    if (!next || busy) return;
    setReviseOpen(false);
    setError(null);
    setConfirmation({ runId, mode: next.mode, target: next.toSha });
    if (next.rfcCompareRunId) {
      void loadRfc(runId);
      void loadRfc(next.rfcCompareRunId);
    }
  }

  async function triggerOpen(key: string, options: { path?: string; reveal?: boolean }) {
    if (!onOpenPath || openingKey !== null) return;
    setOpeningKey(key);
    setOpenError(false);
    try {
      await onOpenPath(options);
    } catch {
      setOpenError(true);
    } finally {
      setOpeningKey(null);
    }
  }

  async function copyBattleReport() {
    if (!reportMarkdown || typeof navigator === 'undefined' || !navigator.clipboard) return;
    try {
      await navigator.clipboard.writeText(reportMarkdown);
      setCopiedReport(true);
      clearTimeout(copiedReportTimer.current);
      copiedReportTimer.current = setTimeout(() => setCopiedReport(false), 2000);
    } catch {
      // Ignore clipboard permission denials in non-secure contexts.
    }
  }

  function showFailure(failure: unknown) {
    if (failure instanceof ApiError && failure.unattendedChange === 'UNATTENDED_CHECKLIST_CHANGED') {
      setRejected({ runId, sha: candidate });
      return;
    }
    if (isStaleRunError(failure)) {
      setStaleRun({ runId, superseded: failure instanceof ApiError && failure.code === 'RUN_SUPERSEDED' });
      setConfirmation(null);
      setReviseOpen(false);
    }
    setError({ cause: failure });
  }

  /** The result of a successful approval, from the synchronous answer or a background poll. */
  async function applyApprovalSuccess(operationRunId: string, result: FinalizeResult) {
    if (result.run_id !== operationRunId || result.action !== 'approve' || result.status !== 'COMPLETED'
      || !result.merged_commit || (candidate && result.merged_commit !== candidate)) {
      setStaleRun({ runId: operationRunId, superseded: false });
      throw new Error('Invalid approval response. Refresh the run before retrying.');
    }
    setStashed(approvalStash(operationRunId, result.stashed));
    const success: ApprovalSuccessResult = { ...result, action: 'approve', status: 'COMPLETED',
      merged_commit: result.merged_commit, changed_files: result.changed_files ?? [] };
    setOutcome({ runId: operationRunId, result: result.reintegrated
      ? { kind: 'reintegrated', result: { ...success, reintegrated: true, gates: result.gates ?? [] } }
      : { kind: 'merged', result: { ...success, reintegrated: false } } });
    setCompleted({ runId: operationRunId, result });
    setConfirmation(null);
    setReviseOpen(false);
    onFinalized(result);
    // The approval response reports the head at the time of merge. The event supplies
    // the exact pre-merge target; neither the root nor the revision start is a substitute.
    try {
      const fresh = await lineageLoader(operationRunId);
      if (currentRun.current === operationRunId && fresh.status === 'COMPLETED'
        && fresh.mergedSha === result.merged_commit) {
        setLoaded({ runId: operationRunId, value: { ...fresh, currentBaseSha: result.base_head } });
      }
    } catch { /* A missing target keeps undo disabled until authoritative data is available. */ }
  }

  function showApprovalFailure(operationRunId: string, failure: unknown) {
    if (failure instanceof ApiError && failure.data) {
      setStashed(approvalStash(operationRunId, failure.data.stashed, failure.data));
    }
    const failed = approvalFailure(failure);
    if (failed) setOutcome({ runId: operationRunId, result: failed });
    else showFailure(failure);
  }

  /** Apply what the server reports about the run's background approval. */
  function handleApproval(operationRunId: string, approval: RunApproval | null, initial: boolean) {
    if (currentRun.current !== operationRunId) return;
    if (approval?.state === 'running') {
      setTracked((current) => {
        const same = current?.runId === operationRunId;
        // Another device may start a newer approval; never go back to an older one.
        if (same && approvalNumber(approval.approval_id) < approvalNumber(current.approvalId)) return current;
        return { runId: operationRunId, approvalId: approval.approval_id, phase: approval.phase, gate: approval.gate ?? null };
      });
      return;
    }
    setTracked((current) => current?.runId === operationRunId ? null : current);
    setPollTrouble(null);
    if (!approval) {
      if (!initial) {
        lineageLoader(operationRunId).then((value) => {
          if (currentRun.current === operationRunId) setLoaded({ runId: operationRunId, value });
        }, () => {});
      }
      return;
    }
    if (approval.state === 'succeeded') {
      // A refresh restores only the pending local changes. The host already handled completion.
      if (initial) {
        const { result } = approval;
        if (result.run_id === operationRunId && result.action === 'approve' && result.status === 'COMPLETED'
          && result.merged_commit && (!context?.mergedSha || context.mergedSha === result.merged_commit)) {
          setStashed(approvalStash(operationRunId, result.stashed));
        }
      } else {
        void applyApprovalSuccess(operationRunId, approval.result).catch((failure) => {
          if (currentRun.current === operationRunId) showFailure(failure);
        });
      }
      return;
    }
    if (approval.state === 'failed') {
      if (initial) setLastApproval({ runId: operationRunId, kind: 'failed', startedAt: approval.started_at ?? null });
      if (initial && approval.code === 'UNATTENDED_CHECKLIST_CHANGED') setRejected({ runId: operationRunId });
      else showApprovalFailure(operationRunId, approvalError(approval));
      return;
    }
    setLastApproval({ runId: operationRunId, kind: 'interrupted', startedAt: approval.started_at ?? null });
    setStashed(approvalStash(operationRunId, approval.stashed));
  }

  async function approve(options?: { stashDirty?: boolean }) {
    if (inFlight.current.has(runId) || !canApprove) return;
    const operationRunId = runId;
    const opId = ++opSeq.current;
    activeOp.current = opId;
    inFlight.current.add(operationRunId);
    onBusyChangeRef.current?.(true);
    setRunBusy(operationRunId, true);
    setError(null);
    setOutcome(null);
    setStashed(null);
    setStashRestoreState(null);
    setLastApproval(null);
    setReviseOpen(false);
    try {
      const result = await finalizer(operationRunId, {
        ...buildFinalizePayload('approve', '', {
          stash_dirty: options?.stashDirty, background: Boolean(approvalLoader),
        }),
        ...(candidate && { reviewed_merge_sha: candidate }),
      });
      if (currentRun.current !== operationRunId) return;
      if (isFinalizeAccepted(result)) {
        if (result.run_id !== operationRunId) {
          setStaleRun({ runId: operationRunId, superseded: false });
          throw new Error('Invalid approval response. Refresh the run before retrying.');
        }
        setTracked({ runId: operationRunId, approvalId: result.approval.approval_id, phase: 'integrating', gate: null });
        return;
      }
      await applyApprovalSuccess(operationRunId, result);
    } catch (failure) {
      if (currentRun.current !== operationRunId) return;
      if (approvalLoader && failure instanceof ApiError && failure.code === 'RUN_BUSY') {
        // Another device or Studio process may already be approving this run.
        try {
          const current = await approvalLoader(operationRunId);
          if (current.approval?.state === 'running') {
            handleApproval(operationRunId, current.approval, false);
            return;
          }
        } catch { /* Fall through to the busy error. */ }
        if (currentRun.current !== operationRunId) return;
      }
      showApprovalFailure(operationRunId, failure);
    } finally {
      inFlight.current.delete(operationRunId);
      if (activeOp.current === opId) {
        activeOp.current = 0;
        onBusyChangeRef.current?.(false);
      }
      setRunBusy(operationRunId, false);
    }
  }

  function closeRevise() {
    returnFocus.current = true;
    setReviseOpen(false);
  }

  async function requestRevision() {
    const requested = note.trim();
    if (inFlight.current.has(runId) || !canRevise || (!requested && lineNotes.length === 0) || lineNotesTooLong
      || !priorRfc || !onRequestRevision) return;
    // Compiled now: turning busy closes the notes until the request settles.
    const compiled = compileLineAnnotations(lineNotes, diffFileOrder);
    const revision: SignOffRevisionContext = {
      runId, prior_rfc: priorRfc, requested_changes: requested || ONLY_LINE_ANNOTATIONS,
      ...(compiled ? { line_annotations: compiled } : {}),
    };
    const operationRunId = runId;
    const opId = ++opSeq.current;
    activeOp.current = opId;
    inFlight.current.add(operationRunId);
    onBusyChangeRef.current?.(true);
    setRunBusy(operationRunId, true);
    setError(null);
    try {
      const result = await onRequestRevision(revision);
      if (currentRun.current !== operationRunId) return;
      if (result.run_id !== operationRunId || result.status !== 'SUPERSEDED') {
        setStaleRun({ runId, superseded: false });
        throw new Error('The revision response did not confirm this run. Refresh its status.');
      }
      setStaleRun({ runId, superseded: true });
      // The notes are in the session now; the draft has done its job.
      annotations.clear();
      setReviseOpen(false);
    } catch (failure) {
      if (currentRun.current === operationRunId) showFailure(failure);
    } finally {
      inFlight.current.delete(operationRunId);
      if (activeOp.current === opId) {
        activeOp.current = 0;
        onBusyChangeRef.current?.(false);
      }
      setRunBusy(operationRunId, false);
    }
  }

  async function rollback() {
    if (!confirmation || inFlight.current.has(runId)) return;
    const { mode, target } = confirmation;
    const currentTarget = mode === 'undo' ? context?.preMergeSha
      : mode === 'revert_revision' ? context?.lineage.start_sha : context?.rootStartSha;
    if (target !== currentTarget || (mode === 'undo' ? !canUndo : !canRollback)
      || (mode === 'revert_revision' && !context?.lineage.parent_run_id)) return;
    const operationRunId = runId;
    const opId = ++opSeq.current;
    activeOp.current = opId;
    inFlight.current.add(operationRunId);
    onBusyChangeRef.current?.(true);
    setRunBusy(operationRunId, true);
    setError(null);
    try {
      if (mode !== 'undo') {
        const fresh = await lineageLoader(operationRunId);
        if (currentRun.current !== operationRunId || staleNow.current) return;
        const freshTarget = mode === 'revert_revision' ? fresh.lineage.start_sha : fresh.rootStartSha;
        if ((fresh.status !== 'READY_FOR_FINAL_GATE' && fresh.status !== 'PAUSED')
          || fresh.lineage.result_sha !== context?.lineage.result_sha || freshTarget !== target
          || (mode === 'revert_revision' && fresh.lineage.parent_run_id !== context?.lineage.parent_run_id)) {
          setStaleRun({ runId, superseded: fresh.status === 'SUPERSEDED' });
          throw new Error('The run changed after confirmation. Refresh before rolling back.');
        }
      }
      // Legacy runs use the guarded finalize rollback; explicit modes require lineage.
      const legacy = mode === 'undo' && !context?.lineage.start_sha
        ? await finalizer(operationRunId, buildFinalizePayload('rollback', '')) as FinalizeResult : null;
      const result = legacy ? { ...legacy, mode } : await rollbacker(operationRunId, mode);
      if (currentRun.current !== operationRunId) return;
      if (result.run_id !== operationRunId || result.mode !== mode || result.status !== 'PAUSED'
        || (legacy && legacy.action !== 'rollback') || result.restored_to !== target) {
        setStaleRun({ runId, superseded: false });
        throw new Error('Rollback response did not match the confirmed target. Refresh the run.');
      }
      const finalized: FinalizeResult = legacy ?? { ...result, action: 'rollback', backup_tag: null };
      setCompleted({ runId, result: finalized });
      if (context) setLoaded({ runId, value: { ...context, status: result.status,
        lineage: { ...context.lineage, result_sha: mode === 'undo' ? context.lineage.result_sha : result.restored_to },
        currentBaseSha: result.base_head,
        mergedSha: mode === 'undo' ? null : context.mergedSha,
        preMergeSha: mode === 'undo' ? null : context.preMergeSha } });
      setOutcome(null);
      setConfirmation(null);
      onFinalized(finalized);
    } catch (failure) {
      if (currentRun.current !== operationRunId) return;
      if (failure instanceof ApiError && failure.status === 409 && failure.code === 'MERGE_NOT_HEAD') {
        const text = stringField(failure.data?.guidance) ?? localizeGuidedError(failure, locale);
        // Copy only the command actually returned by the server. Its placeholder is intentional.
        const command = text.match(/git revert -m 1 <merge-commit>/)?.[0] ?? null;
        setGuidance({ runId, text, command });
        setConfirmation(null);
      } else showFailure(failure);
    } finally {
      inFlight.current.delete(operationRunId);
      if (activeOp.current === opId) {
        activeOp.current = 0;
        onBusyChangeRef.current?.(false);
      }
      setRunBusy(operationRunId, false);
    }
  }

  async function restoreStash() {
    const stashSha = currentStashed?.sha;
    if (!stashSha || busy || stashBlocked || isStale || inFlight.current.has(runId)) return;
    const operationRunId = runId;
    inFlight.current.add(operationRunId);
    setStashRestoreState({ runId: operationRunId, status: 'restoring' });
    try {
      await stashRestorer(stashSha);
      if (currentRun.current !== operationRunId) return;
      setStashRestoreState({ runId: operationRunId, status: 'restored' });
    } catch (failure) {
      if (currentRun.current !== operationRunId) return;
      if (failure instanceof ApiError && failure.code === 'STASH_CONFLICT') {
        const conflicts = Array.isArray(failure.data?.conflicts)
          ? failure.data.conflicts.filter((path): path is string => typeof path === 'string')
          : [];
        setStashRestoreState({ runId: operationRunId, status: 'conflict', conflicts });
      } else if (failure instanceof ApiError && failure.code === 'STASH_NOT_FOUND') {
        setStashRestoreState({ runId: operationRunId, status: 'not_found' });
      } else if (failure instanceof ApiError && failure.code === 'STASH_CHECKOUT_CHANGED') {
        setStashRestoreState({ runId: operationRunId, status: 'blocked',
          errorMessage: stringField(failure.data?.guidance) ?? failure.message });
      } else {
        setStashRestoreState({ runId: operationRunId, status: 'error', errorMessage: localizeGuidedError(failure, locale) });
      }
    } finally {
      inFlight.current.delete(operationRunId);
    }
  }

  return (
    <section className="guided-sign-off" aria-label={copy.title} aria-busy={busyRuns.has(runId) || undefined}>
      <header className="guided-sign-off__header">
        <h2 className="guided-sign-off__title"><Term id="sign-off">{copy.title}</Term></h2>
        <div className="guided-sign-off__header-actions">
          {onOpenPath && (
            <Button
              variant="secondary"
              size="sm"
              disabled={openingKey !== null}
              onClick={() => void triggerOpen('workspace', {})}
            >
              <FolderOpen size={14} aria-hidden="true" />
              {copy.openFolder}
            </Button>
          )}
          <a
            className="guided-sign-off__report"
            href={reportHref}
            target="_blank"
            rel="noreferrer"
          >
            {copy.battleReport}
          </a>
        </div>
      </header>

      <SignOffOutcomeCard key={runId} outcome={signOffOutcome} evidenceStatus={evidenceStatus}
        criteriaNote={tally && criteriaTotal ? bar.criteria(tally.passed, tally.failed, tally.pending) : null}
        translationNote={translationNote}
        structure={expressionStyle.structure} locale={locale} onOpenPreferences={onOpenExpressionStyle} />

      <div className="guided-sign-off__summary">
        <div className="guided-sign-off__kpis" id="signoff-kpis">
          <div className="guided-sign-off__kpi" data-passed={digest.allPassed ? 'true' : 'false'}>
            <span className="guided-sign-off__kpi-label">{copy.kpiTests}</span>
            <strong className="guided-sign-off__kpi-value">{summary.testsPassed}/{summary.testsTotal}</strong>
          </div>
          <div className="guided-sign-off__kpi">
            <span className="guided-sign-off__kpi-label">{copy.kpiFiles}</span>
            <strong className="guided-sign-off__kpi-value">{summary.changedFiles.length}</strong>
          </div>
          <div className="guided-sign-off__kpi">
            <span className="guided-sign-off__kpi-label">{copy.kpiCost}</span>
            <strong className="guided-sign-off__kpi-value">{costDisplay}</strong>
            {costCoverage ? <span className="guided-sign-off__kpi-note">{costCoverage}</span> : null}
          </div>
          {interventions ? (
            <div className="guided-sign-off__kpi">
              <span className="guided-sign-off__kpi-label">{copy.kpiHumanInterventions}</span>
              <strong className="guided-sign-off__kpi-value">{interventions.total}</strong>
              <span className="guided-sign-off__kpi-note">{humanInterventionNote(interventions, locale)}</span>
            </div>
          ) : null}
        </div>

        {waivers.length > 0 ? (
          <section className="guided-sign-off__waivers" aria-label={waivedCopy.title}>
            <h3 className="guided-sign-off__files-title">{waivedCopy.title}</h3>
            <p className="guided-sign-off__report-state">{waivedCopy.detail}</p>
            <ul className="guided-sign-off__waiver-list">
              {waivers.map((item, index) => (
                <li key={`${item.node}\u0000${item.round}\u0000${item.model}\u0000${item.actor}\u0000${index}`}
                  className="guided-sign-off__waiver">
                  <span className="guided-sign-off__waiver-field">
                    <span className="guided-sign-off__waiver-label">{waiverLabels.node}</span>
                    <code data-term-skip="true">{item.node}</code>
                  </span>
                  <span className="guided-sign-off__waiver-field">
                    <span className="guided-sign-off__waiver-label">{waiverLabels.round}</span>
                    <span>{item.round}</span>
                  </span>
                  <span className="guided-sign-off__waiver-field">
                    <span className="guided-sign-off__waiver-label">{waiverLabels.model}</span>
                    <code data-term-skip="true">{item.model}</code>
                  </span>
                  <span className="guided-sign-off__waiver-field">
                    <span className="guided-sign-off__waiver-label">{waiverLabels.actor}</span>
                    <span>{item.actor}</span>
                  </span>
                </li>
              ))}
            </ul>
          </section>
        ) : null}

        {checklist && <SignOffChecklist key={runId} data={checklist} locale={locale} reportFor={context?.reportFor}
          markOutlier={!busy && !archived && !isStale ? context?.markOutlier : undefined} />}
        {context?.approvalActivity ? (
          <div id="signoff-approvals">
            <ApprovalActivity runId={runId} counts={context.approvalActivity} revision={effectiveStatus}
              client={client} locale={locale} receipts={gateReceipts} />
          </div>
        ) : null}

        {evidenceLoader ? <EvidenceMatrix runId={runId} runStatus={runStatus} locale={locale} loader={evidenceLoader}
          id="signoff-evidence" translations={translations} plainTexts={plain?.map} plainLoading={plainLoading}
          key={runId} onEvidenceLoaded={handleEvidenceLoaded} onEvidenceError={handleEvidenceError} onOpenTask={onOpenTask}
          onConfirmBinding={isStale || busy ? undefined : onConfirmBinding} canRevise={canRevise}
          onRequestChanges={(rows) => {
            if (!canRevise || !rows.length) return;
            const addition = criteriaChangeNote(rows, MESSAGES[locale].guided.evidence.changeNoteHeader);
            setNote((previous) => previous.trim() ? `${previous}\n\n${addition}` : addition);
            setConfirmation(null);
            setError(null);
            setReviseOpen(true);
          }} /> : null}

        {tasks.length > 0 && (
          <details className="guided-sign-off__deliverables">
            <summary className="guided-sign-off__files-title">{copy.deliverablesTitle} ({tasks.length})</summary>
            <ul className="guided-sign-off__deliverable-list">
              {tasks.map(task => {
                const item = localizedItems.get('task-' + task.id)!;
                return (
                  <li key={task.id} className="guided-sign-off__deliverable">
                    <div className="guided-sign-off__deliverable-head">
                      <strong className="guided-sign-off__deliverable-title">
                        <MarkdownInline text={item.title} locale={locale} />
                      </strong>
                      <span className="guided-sign-off__deliverable-status" data-status={task.status}>
                        {statuses[task.status] ?? statuses.UNKNOWN}
                      </span>
                    </div>
                    {item.summary && (
                      <OutcomeSummary text={item.summary} className="guided-sign-off__deliverable-summary" termLocale={locale} />
                    )}
                  </li>
                );
              })}
            </ul>
          </details>
        )}
        {originals.length > 0 && <details key={runId + locale} className="guided-sign-off__originals"
          onToggle={event => setOriginalsOpen(event.currentTarget.open)}>
          <summary>{m3.signOff.outcome.originals}</summary>
          {originalsOpen && (
            <ol>
              {originals.map((record, index) => (
                <li key={index}><MarkdownAuto text={record} locale={locale} /></li>
              ))}
            </ol>
          )}
        </details>}

        <div className="guided-sign-off__files" id="signoff-files">
          <h3 className="guided-sign-off__files-title">
            {diff ? `${copy.changedFiles} (${diff.totals.files})` : digest.changedFiles}
          </h3>
          {diffNotice ? (
            <p className="guided-sign-off__report-state" data-diff-notice="true">
              {diffNotice}
              {diffRetryable ? <>{' '}<Button variant="secondary" size="xs" data-action="retry" onClick={retryDiff}>
                {copy.diff.retry}
              </Button></> : null}
            </p>
          ) : null}
          {openError && <p className="guided-sign-off__error" role="alert">{copy.openFailed}</p>}
          {/* The diff viewer shows open repair items itself; without it they still show above the file list. */}
          {!(diff && diffLoader) && <RepairOpenItems repair={repair} locale={locale} />}
          {diff && diffLoader ? (
            <SignoffDiffViewer diff={diff} locale={locale} loadFile={(path) => diffLoader(runId, path)}
              annotations={annotations} canAnnotate={canAnnotate} onOpenPath={onOpenPath} repair={repair} />
          ) : summary.changedFiles.length > 0 ? (
            <ul className="guided-sign-off__file-list">
              {summary.changedFiles.map((file) => (
                <li key={file} className="guided-sign-off__file">
                  <code data-term-skip="true">{file}</code>
                  {onOpenPath && (
                    <div className="guided-sign-off__file-actions">
                      <Button
                        variant="ghost"
                        size="xs"
                        disabled={openingKey !== null}
                        onClick={() => void triggerOpen(`open:${file}`, { path: file, reveal: false })}
                      >
                        <ExternalLink size={12} aria-hidden="true" />
                        {copy.openFile}
                      </Button>
                      <Button
                        variant="ghost"
                        size="xs"
                        disabled={openingKey !== null}
                        onClick={() => void triggerOpen(`reveal:${file}`, { path: file, reveal: true })}
                      >
                        <FolderOpen size={12} aria-hidden="true" />
                        {copy.revealFile}
                      </Button>
                    </div>
                  )}
                </li>
              ))}
            </ul>
          ) : null}
        </div>

        {(reportFetcher || reportMarkdown !== null || reportError) && (
          <div className="guided-sign-off__inline-report">
            <div className="guided-sign-off__inline-report-head">
              <h3 className="guided-sign-off__files-title">{copy.battleReportInline}</h3>
              <div className="guided-sign-off__inline-report-actions">
                {reportMarkdown && typeof navigator !== 'undefined' && navigator.clipboard && (
                  <Button variant="ghost" size="xs" onClick={() => void copyBattleReport()}>
                    {copiedReport ? copy.copiedReport : copy.copyReport}
                  </Button>
                )}
                {reportMarkdown && (
                  <Button variant="ghost" size="xs" onClick={() => setReportExpanded(!reportExpanded)}>
                    {reportExpanded ? copy.battleReportToggleHide : copy.battleReportToggleShow}
                  </Button>
                )}
              </div>
            </div>
            {reportLoading && <p className="guided-sign-off__report-state">{copy.battleReportLoading}</p>}
            {reportError && <p className="guided-sign-off__error" role="alert">{copy.battleReportFailed}</p>}
            {reportExpanded && reportMarkdown && (
              <div className="guided-sign-off__report-body">
                <MarkdownView markdown={reportMarkdown} />
              </div>
            )}
          </div>
        )}
      </div>

      <details className="guided-sign-off__technical" id="signoff-lineage">
        <summary className="guided-sign-off__files-title">{bar.technical}</summary>
        <LineageTimeMachine locale={locale} summary={lineageSummary} targets={targets}
          selectedKey={selected?.key ?? null} onSelect={selectTimeMachineTarget}
          preview={preview} rfc={rfc} busy={busy} canConfirm={canConfirm}
          onConfirm={() => void rollback()} onCancel={() => setConfirmation(null)}
          serverChecksHead={preview?.mode === 'undo' && !context?.currentBaseSha} />
        {currentGuidance || context?.guidance ? (
          <div className="guided-sign-off__confirm" role="alert">
            <strong>{m3.rollback.moved}</strong>
            <p>
              <MarkdownInline
                text={locale === 'zh' || /\p{Script=Han}/u.test(currentGuidance?.text ?? context?.guidance ?? '')
                  ? m3.signOff.revertGuidance : currentGuidance?.text ?? context?.guidance ?? ''}
                locale={locale}
              />
            </p>
            {(currentGuidance?.command ?? context?.revertCommand) ? (
              <div className="guided-sign-off__command">
                <code>{currentGuidance?.command ?? context?.revertCommand}</code>
                <Button variant="secondary" size="xs" onClick={() => {
                  const command = currentGuidance?.command ?? context?.revertCommand;
                  if (!command || typeof navigator === 'undefined' || !navigator.clipboard) return;
                  void navigator.clipboard.writeText(command).then(() => {
                    setCopiedCommand(true);
                    clearTimeout(copiedCommandTimer.current);
                    copiedCommandTimer.current = setTimeout(() => setCopiedCommand(false), 2000);
                  }).catch(() => {});
                }}>{copiedCommand ? (locale === 'zh' ? '已复制' : 'Copied')
                  : (currentGuidance?.command ?? context?.revertCommand)?.includes('<')
                    ? (locale === 'zh' ? '复制命令模板' : 'Copy command template')
                    : (locale === 'zh' ? '复制命令' : 'Copy command')}</Button>
              </div>
            ) : null}
          </div>
        ) : null}
      </details>

      <div className="guided-sign-off__bar" role="region" aria-label={bar.label} ref={barRef}>
        <div className="guided-sign-off__tray">
          {lineageError === runId ? (
            <p className="guided-sign-off__error" role="alert">
              {locale === 'zh' ? '无法读取运行历史；回退操作不可用。' : 'Could not load run lineage; rollback is unavailable.'}
            </p>
          ) : null}
          {changed && !isApproved && <p role="alert" className="guided-sign-off__error">
            {MESSAGES[locale].unattended.UNATTENDED_CHECKLIST_CHANGED}
          </p>}
          {trackedRun ? (
            <div className="guided-sign-off__progress" data-approval-phase={trackedRun.phase} aria-busy="true"
              aria-label={m3.signOff.background.progressLabel}>
              {!(trackedRun.phase === 'gating' && trackedRun.gate) ? (
                <p className="guided-sign-off__progress-status" role="status">
                  {m3.signOff.background.integrating}
                </p>
              ) : null}
              {trackedRun.phase === 'gating' && trackedRun.gate ? (
                <LiveGate runId={runId} gate={gateStart(trackedRun.gate)} locale={locale} nowSec={nowSec}
                  loadLog={gateLogLoader} />
              ) : null}
              <p className="guided-sign-off__report-state">{m3.signOff.background.keepWorktree}</p>
              {pollTrouble === runId ? (
                <p className="guided-sign-off__report-state" role="status">{m3.signOff.background.progressUnavailable}</p>
              ) : null}
            </div>
          ) : currentOutcome && currentOutcome.kind !== 'merged' ? (
            <>
              {lastApproval?.runId === runId && lastApproval.kind === 'failed' ? (
                <p className="guided-sign-off__report-state">
                  {m3.signOff.background.failedAt(lastApproval.startedAt
                    ? new Date(lastApproval.startedAt * 1000).toLocaleString(locale === 'zh' ? 'zh-CN' : 'en-US') : '—')}
                </p>
              ) : null}
              {/* The merge result says only what happened to the branch; checks are the separate verification result. */}
              <div className={currentOutcome.kind === 'conflict' || currentOutcome.kind === 'gate_failed'
                || currentOutcome.kind === 'dirty_worktree'
                ? 'guided-sign-off__error' : 'guided-sign-off__done'}
              role={currentOutcome.kind === 'conflict' || currentOutcome.kind === 'gate_failed'
                || currentOutcome.kind === 'dirty_worktree' ? 'alert' : 'status'}
              data-outcome={currentOutcome.kind}>
                {currentOutcome.kind === 'reintegrated' ? (
                  <>
                    <strong>{m3.signOff.reintegrated}</strong>
                    <p>{locale === 'zh' ? '基准分支在运行期间发生变化；本次结果已与新基准整合。'
                      : 'The base branch advanced during this run; the result was integrated with the updated base.'}</p>
                  </>
                ) : currentOutcome.kind === 'dirty_worktree' ? (
                  <>
                    <strong>{m3.signOff.dirtyWorktree.title}</strong>
                    <p>{m3.signOff.dirtyWorktree.explain}</p>
                    {currentOutcome.dirty_entries.length > 0 ? (() => {
                      const entries = showAllDirty ? currentOutcome.dirty_entries : currentOutcome.dirty_entries.slice(0, 6);
                      const hiddenCount = currentOutcome.dirty_entries.length - entries.length;
                      return (
                        <>
                          <ul className="guided-sign-off__dirty-list">
                            {entries.map((entry) => {
                              const isBatonConfig = entry.path === '.baton' || entry.path.startsWith('.baton/');
                              return (
                                <li key={entry.path}>
                                  <code data-term-skip="true">{entry.path}</code>
                                  <span className="guided-sign-off__dirty-tag">
                                    {entry.status === 'untracked'
                                      ? m3.signOff.dirtyWorktree.untrackedTag
                                      : m3.signOff.dirtyWorktree.modifiedTag}
                                  </span>
                                  {isBatonConfig ? (
                                    <span className="guided-sign-off__dirty-tag">
                                      {m3.signOff.dirtyWorktree.batonConfigTag}
                                    </span>
                                  ) : null}
                                </li>
                              );
                            })}
                          </ul>
                          {hiddenCount > 0 ? (
                            <p className="guided-sign-off__dirty-hint">
                              {m3.signOff.dirtyWorktree.moreFiles(hiddenCount)}{' '}
                              <Button variant="ghost" size="xs" onClick={() => setShowAllDirty(true)}>
                                {m3.signOff.dirtyWorktree.showAll}
                              </Button>
                            </p>
                          ) : null}
                        </>
                      );
                    })() : null}
                    <div className="guided-sign-off__dirty-actions">
                      <Button
                        variant="default"
                        primary={primary}
                        size="sm"
                        disabled={!canApprove}
                        onClick={() => void approve({ stashDirty: true })}
                      >
                        {busy ? copy.working : m3.signOff.dirtyWorktree.stashAndMerge}
                      </Button>
                      <p className="guided-sign-off__dirty-hint">{m3.signOff.dirtyWorktree.stashHint}</p>
                      <div className="guided-sign-off__command">
                        <span>{m3.signOff.dirtyWorktree.manualCommandLabel}</span>
                        <code data-term-skip="true">git stash push -u</code>
                        <Button
                          variant="ghost"
                          size="xs"
                          onClick={() => {
                            if (typeof navigator === 'undefined' || !navigator.clipboard) return;
                            void navigator.clipboard.writeText('git stash push -u').then(() => {
                              setCopiedStashCmd(true);
                              clearTimeout(copiedStashTimer.current);
                              copiedStashTimer.current = setTimeout(() => setCopiedStashCmd(false), 2000);
                            }).catch(() => {});
                          }}
                        >
                          {copiedStashCmd ? m3.signOff.dirtyWorktree.copied : m3.signOff.dirtyWorktree.copyCommand}
                        </Button>
                      </div>
                    </div>
                  </>
                ) : currentOutcome.kind === 'conflict' ? (
                  <>
                    <strong>{m3.signOff.conflict}</strong>
                    <p>{locale === 'zh' ? '没有合并任何改动。' : 'Nothing was merged.'} {m3.drift.conflict}</p>
                    <p>{m3.signOff.currentBaseSha}: <code data-term-skip="true">{currentOutcome.base_head}</code></p>
                    <ul>{currentOutcome.conflicts.map((path) => <li key={path}><code data-term-skip="true">{path}</code></li>)}</ul>
                  </>
                ) : (
                  <>
                    <strong>{currentOutcome.error.code === 'GATE_EXECUTION_FAILED'
                      ? m3.errors.GATE_EXECUTION_FAILED : m3.signOff.gateFailed}</strong>
                    <p>{m3.drift.gateFailed}</p>
                  </>
                )}
              </div>
              {currentOutcome.kind === 'reintegrated' ? <VerificationResult gates={completedResult?.gates} locale={locale} />
                : currentOutcome.kind === 'gate_failed' ? <VerificationResult gates={currentOutcome.gates} locale={locale} /> : null}
            </>
          ) : !isApproved && lastApproval?.runId === runId && lastApproval.kind === 'interrupted' ? (
            <div className="guided-sign-off__notice" role="status" data-approval-state="interrupted">
              <p>{m3.signOff.background.interrupted}</p>
            </div>
          ) : null}
          {currentStashed && !trackedRun ? (
            <div className="guided-sign-off__notice guided-sign-off__stash-banner"
              role={stashBlocked || currentStashRestore?.status === 'conflict' ? 'alert' : 'status'}
              data-stash-status={currentStashRestore?.status ?? (stashBlocked ? 'blocked' : 'pending')}>
              {currentStashRestore?.status === 'restored' ? (
                <p>{m3.signOff.dirtyWorktree.stashRestored}</p>
              ) : currentStashRestore?.status === 'not_found' ? (
                <p>{m3.signOff.dirtyWorktree.stashNotFound}</p>
              ) : (
                <>
                  {currentStashed.sha && <code data-term-skip="true">stash {currentStashed.sha}</code>}
                  {currentStashRestore?.status === 'conflict' ? (
                    <>
                      <p>{m3.signOff.dirtyWorktree.stashConflict}</p>
                      {currentStashRestore.conflicts?.length ? (
                        <ul className="guided-sign-off__dirty-list">
                          {currentStashRestore.conflicts.map((path) => (
                            <li key={path}><code data-term-skip="true">{path}</code></li>
                          ))}
                        </ul>
                      ) : null}
                    </>
                  ) : stashBlocked ? (
                    <>
                      {currentStashed.error && <p>{currentStashed.error}</p>}
                      <p>{currentStashRestore?.errorMessage ?? currentStashed.guidance}</p>
                      <p>{locale === 'zh' ? '请在原工作区核对当前分支和暂存记录，解决冲突后再恢复本地改动。'
                        : 'Check the branch and stash in the original workspace. Resolve any conflicts before restoring local changes.'}</p>
                      <code data-term-skip="true">git status</code>
                      <code data-term-skip="true">git stash list --format="%H %gs"</code>
                    </>
                  ) : (
                    <>
                      <p>{m3.signOff.dirtyWorktree.stashedNotice(currentStashed.fileCount)}</p>
                      {currentStashRestore?.errorMessage && <p>{currentStashRestore.errorMessage}</p>}
                      <Button variant="secondary" size="xs" disabled={busy || isStale} onClick={() => void restoreStash()}>
                        {currentStashRestore?.status === 'restoring'
                          ? m3.signOff.dirtyWorktree.restoringStash : m3.signOff.dirtyWorktree.restoreStash}
                      </Button>
                    </>
                  )}
                </>
              )}
            </div>
          ) : null}
          {completedResult?.action === 'rollback' ? (
            <p className="guided-sign-off__done" role="status">{m3.rollback.restored}: <code data-term-skip="true">{completedResult.restored_to}</code></p>
          ) : null}
          {isStale ? (
            <p className="guided-sign-off__error" role="status">{isSuperseded ? m3.errors.RUN_SUPERSEDED : m3.errors.RUN_STALE}</p>
          ) : null}

          {error ? (
            <p className="guided-sign-off__error" role="alert">{error}</p>
          ) : null}
          {reviseOpen ? (
            <div
              className="guided-sign-off__revise"
              onKeyDown={(event) => {
                if (event.key === 'Escape') {
                  event.preventDefault();
                  closeRevise();
                }
              }}
            >
              <Textarea
                className="guided-sign-off__note"
                value={note}
                aria-label={copy.revise}
                placeholder={lineNotes.length > 0 ? copy.diff.noteOptional : copy.reviseNote}
                disabled={!canRevise}
                autoFocus
                onChange={(event) => setNote(event.currentTarget.value)}
              />
              <p className="guided-sign-off__report-state">{copy.reviseHint}</p>
              {lineNotes.length > 0 ? (
                <p className="guided-sign-off__report-state">{copy.diff.notesIncluded(lineNotes.length)}</p>
              ) : null}
              {lineNotesTooLong ? (
                <p className="guided-sign-off__error">{copy.diff.limitCompiled(MAX_COMPILED_CHARS)}</p>
              ) : null}
              <Button
                variant="secondary"
                size="sm"
                disabled={!canRevise || (!note.trim() && lineNotes.length === 0) || lineNotesTooLong}
                onClick={() => void requestRevision()}
              >
                {copy.reviseSubmit}
              </Button>
              <Button variant="ghost" size="sm" disabled={busy} onClick={closeRevise}>
                {m3.rollback.cancel}
              </Button>
            </div>
          ) : null}
        </div>
        <div className="guided-sign-off__actions">
          <div className="guided-sign-off__status">
            {showReadiness ? (
              <>
                {evidenceStatus === 'loading' ? <span>{m3.signOff.outcome.evidencePending}</span>
                  : !tally ? <span>{m3.signOff.outcome.evidenceUnavailable}</span> : (
                    <>
                      {tally.failed > 0 ? (
                        <button type="button" className="guided-sign-off__jump" data-tone="failed"
                          onClick={() => jumpToEvidence('[data-cell="receipt_failed"][data-criterion]')}>
                          {bar.failed(tally.failed)}
                        </button>
                      ) : null}
                      {runGates === 'failed' ? (
                        <button type="button" className="guided-sign-off__jump" data-tone="failed"
                          onClick={() => jumpToEvidence('[data-field="run-level"]')}>
                          {bar.gateFailed}
                        </button>
                      ) : null}
                      {tally.pending > 0 ? (
                        <button type="button" className="guided-sign-off__jump"
                          onClick={() => jumpToEvidence('[data-criterion]:not([data-cell="receipt_passed"], [data-cell="receipt_failed"])')}>
                          {bar.pending(tally.pending)}
                        </button>
                      ) : null}
                      {criteriaTotal === 0 ? <span>{bar.noCriteria}</span>
                        : tally.passed === criteriaTotal ? <span>{bar.allPassed(criteriaTotal)}</span> : null}
                      {noGateFailed ? <span>{bar.noGateFailed}</span> : null}
                    </>
                  )}
                <span>{bar.impact(diff?.totals.files ?? summary.changedFiles.length, baseRef)}</span>
              </>
            ) : lockedReason ? <span>{lockedReason}</span>
              : isApproved && !trackedRun && currentOutcome?.kind !== 'reintegrated' ? (
                <strong role="status" data-outcome={currentOutcome?.kind}>{m3.signOff.merged}</strong>
              ) : null}
            {lineNotes.length > 0 ? (
              <>
                <span data-annotation-count={lineNotes.length}>{copy.diff.notesTitle(lineNotes.length)}</span>
                <span>{copy.diff.notesApproveHint}</span>
              </>
            ) : null}
            {!isApproved && !isStale && !archived && (!onRequestRevision || !priorRfc?.trim()) ? (
              <span>
                {locale === 'zh' ? '当前会话中无蓝图草稿，无法退回修改。' : 'This session has no blueprint draft, so changes cannot be requested.'}
              </span>
            ) : null}
          </div>
          {isApproved ? (canUndo ? (
            <Button variant="ghost" size="sm" onClick={() => {
              const target = document.getElementById('signoff-lineage');
              if (target) revealElement(target);
            }}>
              {bar.undo}
            </Button>
          ) : null) : (
            <>
              {reviseOpen ? null : (
                <Button
                  ref={reviseButtonRef}
                  variant="secondary"
                  size="sm"
                  disabled={!canRevise}
                  onClick={() => {
                    setError(null);
                    setConfirmation(null);
                    setReviseOpen(true);
                  }}
                >
                  {copy.revise}
                </Button>
              )}
              <Button
                variant="default"
                primary={primary && currentOutcome?.kind !== 'dirty_worktree'}
                size="sm"
                disabled={!canApprove}
                onClick={() => void approve()}
              >
                {busy ? copy.working : baseRef ? copy.approveInto(baseRef) : copy.approve}
              </Button>
            </>
          )}
        </div>
      </div>
    </section>
  );
}

function SignOffChecklist({ data, locale, markOutlier, reportFor }: Pick<SignOffLineage, 'markOutlier' | 'reportFor'> & {
  data: UnattendedChecklist; locale: Locale;
}) {
  const { unattended: t, guided, approvalPolicy } = MESSAGES[locale];
  const { reported, total } = data.coverage;
  const [result, setResult] = useState<OutlierResult | 'saving' | 'failed'>();
  const comparison = data.outlier ?? (typeof result === 'object' ? result : undefined);
  const labels = { ...t, invocations: guided.limits.fields.max_invocations, model_minutes: guided.limits.fields.max_model_minutes };
  const limits = ({ warn, stop }: PhaseLimits[keyof PhaseLimits]) =>
    `${t.warn} ${warn} / ${stop === null ? t.warnOnly : `${t.stop} ${stop}`}`;
  const amount = (usd: number | null) => usd === null ? guided.relay.unknown : formatReportedUsd(usd, locale);
  const kinds = {
    retry: translateEventKind('failure_retried', locale),
    retry_with_scope: translateEventKind('task_scope_extended', locale),
    retry_with_gate_timeout: translateEventKind('gate_timeout_extended', locale),
    milestone_amendment: approvalPolicy.eventLabels.auto_approved + ' · ' + approvalPolicy.kindLabels.milestone_amendment,
  };
  return <section className="guided-sign-off__verification" aria-label={t.checklist}>
    <h3 className="guided-sign-off__files-title">{t.checklist}</h3>
    <code>{data.merge_sha ?? guided.relay.unknown}</code>
    <p>{t.coverage} {reported}/{total} · {t.reported_cost_usd} {amount(reported ? data.usage.reported_cost_usd : null)}
      {reported < total && ` · ${total - reported} × ${guided.relay.unknown}`} · {t.costHint}</p>
    {data.actions.map((action, i) => {
      const href = sanitizeReportUrl(reportFor?.(action.run_id) ?? '');
      return <article key={i} className="mt-2">
        <strong>{kinds[action.kind]}</strong> · {href
          ? <a href={href} target="_blank" rel="noreferrer" className="underline">{action.run_id}</a>
          : action.run_id} / {action.node_id} · {amount(action.cost_usd)}
        <p>{action.reason}</p>
        {action.model_changes.map(({ from, to }, j) => <p key={j}>{from} → {to}</p>)}
        {action.added_paths.length > 0 && <ul aria-label={t.addedPaths}>
          {action.added_paths.map(path => <li key={path}>{t.addedPaths} · <code>{path}</code></li>)}
        </ul>}
        {action.flags.map((flag, j) => <p key={j} className="guided-sign-off__error">
          {t[flag.kind]} · <code>{flag.path} @ {flag.sha}</code>
          {flag.tags?.map(tag => ` · ${t[tag]}`)}
        </p>)}
      </article>;
    })}
    {data.unresolved.map((issue, i) => <p key={i}>{t.unresolved} · {issue}</p>)}
    {comparison ? <ul aria-live="polite">
      {(Object.keys(comparison.before) as (keyof PhaseLimits)[]).map(key => <li key={key}>
        {labels[key]} · {t.change(limits(comparison.before[key]), limits(comparison.after[key]))}
      </li>)}
    </ul> : markOutlier && <Button className="mt-2 h-auto whitespace-normal" disabled={result === 'saving'}
      onClick={async () => {
        setResult('saving');
        try { setResult(await markOutlier()); }
        catch { setResult('failed'); }
      }}>{t.outlier}</Button>}
    {result === 'failed' && <p role="alert">{guided.m3.errors.unknown}</p>}
  </section>;
}

/** The verification result in one of its states; only "passed" is shown in green. */
function VerificationResult({ gates, locale }: { gates: unknown; locale: Locale }) {
  const copy = MESSAGES[locale].guided.m3.signOff;
  const state = verificationState(gates);
  const labels = {
    unconfirmed: unconfirmed(locale), passed: copy.verificationPassed, failed: copy.verificationFailed,
    not_configured: copy.noGates, not_returned: copy.verificationNotReturned,
  };
  const label = labels[state];
  const listed = Array.isArray(gates) ? gates as GateCommandResult[] : [];
  return (
    <section className="guided-sign-off__verification" data-verification={state} aria-label={copy.verification}>
      <strong>{copy.verification}{locale === 'zh' ? '：' : ': '}{label}</strong>
      {state === 'not_returned' ? <p>{copy.verificationNotReturnedHint}</p> : null}
      {listed.length ? <ul>{receiptHistory(listed, locale).map(({ receipt: gate, history }, index) => (
        <li key={`${gate.command}-${index}`}>
          <code data-term-skip="true">{gate.command}</code> — {history}{labels[verdict(gate)]}
          {gate.environment_error ? <> ({copy.background.couldNotRun(gate.environment_error)})</> : <> ({gate.exit_code})</>}
          {(gate.stderr || gate.stdout || gate.output_tail) ? (
            <details><summary>{copy.outcome.originals}</summary><pre>{gate.stderr || gate.stdout || gate.output_tail}</pre></details>
          ) : null}
        </li>
      ))}</ul> : null}
    </section>
  );
}

export function GuidedSignOffPanel(props: GuidedSignOffPanelProps) {
  return useGuidedSignOffView(props);
}
