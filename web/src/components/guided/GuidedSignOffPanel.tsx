import { gateResult } from './gateReceipt';
import { Term } from '../term/Term';
import './GuidedSignOffPanel.css';
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { FolderOpen } from 'lucide-react';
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
  runReportPath,
  type RunApproval,
  type RunApprovalGate,
  type RunApprovalResponse,
  type HumanInterventions,
  type RestoreStashResult,
  type RollbackMode,
  type RollbackResult,
  type RunDiffResponse,
  type RunEvidenceResponse,
  type RunTranslationsResponse,
} from '../../api/client';
import { MESSAGES, type Locale } from '../../i18n/messages';
import { useExpressionStyle } from '../../lib/expressionStyle';
import { useTextCopy } from '../../lib/useTextCopy';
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
import { InspectorPanel } from '../ui/InspectorPanel';
import { Textarea } from '../ui/input';
import { MarkdownInline, MarkdownView } from '../ui/MarkdownView';
import { ApprovalActivity } from './BriefingRunBlock';
import { criteriaChangeNote, criteriaTally, EvidenceMatrix, type ConfirmBinding, type EvidenceLoader } from './EvidenceMatrix';
import { isStaleRunError, localizeGuidedError } from './guidedErrors';
import type { LineageSummaryProps } from './LineageSummary';
import { LineageTimeMachine, type RfcSide } from './LineageTimeMachine';
import { SignOffOutcomeCard } from './SignOffOutcomeCard';
import { needsTranslation } from './engineeringText';
import { eventPayload, loadSignOffLineage, stringField, type SignOffLineage } from './signOffLineage';
import { buildSignOffOutcome } from './signOffOutcome';
import { LiveGate, type GateStart } from './GateActivity';
import { lineageTargets, rollbackPreview, type LineageTargetInput, type TimeMachineTarget } from './lineageTargets';
import {
  sanitizeReportUrl, SignOffChecklist, SignOffDeliverables, SignOffOriginals, VerificationResult,
} from './SignOffEvidence';
import { SignOffFileActions, useOpenPath } from './SignOffFileActions';
import { SignoffDiffViewer } from './SignoffDiffViewer';
import { RepairOpenItems, type RepairFailureSummary } from './FailureRecoverySection';
import {
  MAX_COMPILED_CHARS,
  NO_ANNOTATIONS,
  compileLineAnnotations,
  compiledAnnotationsTooLong,
  useSignoffAnnotations,
} from './signoffAnnotations';

export { loadSignOffLineage, signOffApprovalActivity, type SignOffLineage } from './signOffLineage';
export { sanitizeReportUrl, verificationState, type VerificationState } from './SignOffEvidence';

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

/** A client of the same-origin Studio API, behind the panel's defaults. Callers may inject their own calls. */
async function studioClient(): Promise<BatonApiClient> {
  const client = new BatonApiClient();
  await client.init();
  return client;
}

const finalizeRun: SignOffFinalizer = async (runId, payload) => (await studioClient()).finalizeRun(runId, payload);

export interface SignOffRevisionContext {
  runId: string;
  prior_rfc: string;
  requested_changes: string;
  /** The compiled line notes (`compileLineAnnotations`); the key is absent when there are none. */
  line_annotations?: string;
}

/** The overall note sent when the user wrote only line notes; a model reads it, so it stays in English. */
const ONLY_LINE_ANNOTATIONS = 'Apply the line annotations below.';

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

const loadLineage: SignOffLineageLoader = async (runId) => loadSignOffLineage(await studioClient(), runId);
const rollbackRun: SignOffRollback = async (runId, mode) => (await studioClient()).rollbackRun(runId, mode);
const restoreWorkspaceStash = async (stashSha: string) => (await studioClient()).restoreWorkspaceStash(stashSha);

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
  const found = (element: Element) => {
    revealElement(element);
    return 'done' as const;
  };
  const unavailable = (code: ReasonCode) => {
    reason(code);
    return 'unavailable' as const;
  };
  if (locationId === 'run.signoff.criterion') {
    if (!state.evidence) return unavailable('section_missing');
    const criterion = Number(params.criterion);
    const row = Number.isSafeInteger(criterion) && criterion > 0
      ? dom?.querySelector(`[data-criterion="${criterion}"]`) : null;
    if (row) return found(row);
    if (state.evidenceLoading) return 'pending';
    const matrix = dom?.getElementById('signoff-evidence');
    if (!matrix) return unavailable('section_missing');
    // Stay on the matrix: the criterion may appear when the blueprint is revised.
    highlightElement(matrix);
    return unavailable('item_missing');
  }

  // Only the other sections need the run detail; a criterion needs the evidence matrix, not history.
  if (state.loading) return 'pending';
  const rendered = (locationId !== 'run.signoff.approvals' || state.approvals)
    && (locationId !== 'run.signoff.evidence' || state.evidence);
  // `run.signoff.files` lands on the section with the id `signoff-files`, and so on.
  const target = rendered ? dom?.getElementById(locationId.replace('run.signoff.', 'signoff-')) : null;
  return target ? found(target) : unavailable('section_missing');
}

/** Highlight a section, opening it first when it is folded. */
function revealElement(target: Element) {
  if (target.tagName === 'DETAILS') (target as HTMLDetailsElement).open = true;
  highlightElement(target);
}

/** Go to the evidence rows (or block) matching the selector and move keyboard focus to the first one. */
function jumpToEvidence(selector: string) {
  const targets = [...document.querySelectorAll<HTMLElement>(`#signoff-evidence :is(${selector})`)];
  for (const target of targets) revealElement(target);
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

/** One model answer per run and language (`key`): translations, or plain explanations. */
interface TranslatedTexts {
  key: string;
  status: 'loading' | RunTranslationsResponse['status'];
  map: ReadonlyMap<string, string>;
}

/**
 * Guided Mode step 4: show the verification result, changed files and Battle Report, then let the
 * user approve, request revisions or (after an inline confirmation) restore the pre-run snapshot.
 */
export function useGuidedSignOffView({
  runId,
  runStatus,
  summary: liveSummary,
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
  const trackedRun = tracked?.runId === runId ? tracked : null;
  const [completed, setCompleted] = useState<{ runId: string; result: FinalizeResult } | null>(null);
  const [outcome, setOutcome] = useState<{ runId: string; result: ApproveAndMergeResult } | null>(null);
  const [stashed, setStashed] = useState<ReturnType<typeof approvalStash>>(null);
  const [showAllDirty, setShowAllDirty] = useState(false);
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
  const [failure, setError] = useState<{ cause: unknown } | null>(null);
  const cause = failure?.cause;
  const error = failure && (cause instanceof ApiError && cause.code && cause.code in m3.errors
    ? m3.errors[cause.code as keyof typeof m3.errors] : localizeGuidedError(cause, locale));
  const opener = useOpenPath(onOpenPath);
  const [report, setReport] = useState<{ runId: string; locale: Locale; markdown: string | null } | null>(
    initialReportMarkdown === null ? null : { runId, locale, markdown: initialReportMarkdown },
  );
  const currentReport = report?.runId === runId && (!reportFetcher || report.locale === locale) ? report : null;
  const reportMarkdown = currentReport?.markdown ?? null;
  const reportLoading = Boolean(reportFetcher && !currentReport);
  const reportError = currentReport?.markdown === null;
  const [openDetail, setOpenDetail] = useState<'report' | 'deliverables' | 'originals' | null>(null);
  const [receivedEvidence, setEvidenceState] = useState<{
    runId: string; loader?: EvidenceLoader; value: RunEvidenceResponse | null;
  } | null>(null);
  const evidenceState = receivedEvidence?.loader === evidenceLoader ? receivedEvidence : null;
  const evidence = evidenceState?.runId === runId ? evidenceState.value ?? undefined : undefined;
  // The snapshot only retains recent events. Full evidence lists task changes in first-seen order.
  const summary = useMemo(() => (evidence?.file_tasks ? {
    ...liveSummary, changedFiles: [...new Set([...Object.keys(evidence.file_tasks), ...liveSummary.changedFiles])],
  } : liveSummary), [evidence?.file_tasks, liveSummary]);
  const digest = summarizeSignOff(summary, locale);
  const [receiptRevision, setReceiptRevision] = useState(0);
  const handleEvidenceLoaded = useCallback((value: RunEvidenceResponse) => {
    if (value.run_id === runId) setEvidenceState({ runId, loader: evidenceLoader, value });
  }, [runId, evidenceLoader]);
  const handleEvidenceError = useCallback(() => setEvidenceState({ runId, loader: evidenceLoader, value: null }), [runId, evidenceLoader]);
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
  const activeOpsRef = useRef(0);
  const onBusyChangeRef = useRef(onBusyChange);
  onBusyChangeRef.current = onBusyChange;
  const landingState = useRef<SignOffLandingState>({
    loading: true, approvals: false, evidence: false, evidenceLoading: false,
  });
  const barRef = useRef<HTMLDivElement>(null);
  const filesRef = useRef<HTMLDetailsElement>(null);
  const reviseButtonRef = useRef<HTMLButtonElement>(null);
  const returnFocus = useRef(false);
  const currentRun = useRef(runId);
  currentRun.current = runId;
  const context = loaded?.runId === runId ? loaded.value : suppliedLineage;
  const confirmation = pendingConfirmation?.runId === runId ? pendingConfirmation : null;
  const completedResult = completed?.runId === runId ? completed.result : null;
  const receiptStatus = completedResult?.status ?? runStatus;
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
  // A paired device that may not start runs has no use for the blueprint: its request goes on as it is written.
  const wordsOnly = client?.remoteAuthInfo?.allow_remote_launch === false;
  const revisable = Boolean((wordsOnly || priorRfc?.trim()) && onRequestRevision);
  const canRevise = ready && revisable;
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
  const annotations = useSignoffAnnotations({ workspace: summary.workspacePath ?? '', runId, headSha: diff?.head_sha ?? '', enabled: canAnnotate });
  const lineNotes = canAnnotate ? annotations.annotations : NO_ANNOTATIONS;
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
  const reportHref = sanitizeReportUrl(digest.reportUrl) || runReportPath(runId, locale);
  const costDisplay = formatReportedUsd(summary.totalCostUsd, locale);
  const costCoverage = usageCoverage(summary.usage, locale);
  const interventions = context?.human_interventions;
  const waivers = context?.waivedAnnotations ?? [];
  // Clear the previous verdict before painting a new status or returning to a run.
  useLayoutEffect(() => { setEvidenceState(null); }, [runId, evidenceLoader, receiptStatus, receiptRevision]);
  landingState.current = {
    // An error from an earlier run must not count as this run's answer.
    loading: !context && lineageError !== runId,
    approvals: Boolean(context?.approvalActivity),
    evidence: Boolean(evidenceLoader),
    evidenceLoading: Boolean(evidenceLoader) && evidenceState?.runId !== runId,
  };
  // A slow translation can finish while the reader is viewing a different run or language.
  const [translationsBySource, setTranslationsBySource] = useState(() => new Map<TranslationLoader, Map<string, TranslatedTexts>>());
  const translationKey = runId + '\u0000' + locale;
  const translationState = translationLoader && translationsBySource.get(translationLoader)?.get(translationKey);
  const translations = translationState?.map;
  const translating = translationState?.status === 'loading';
  const signOffOutcome = useMemo(() => buildSignOffOutcome({
    summary, evidence, runStatus: lineageSummary.status, style: expressionStyle, locale, translations,
  }), [summary, evidence, lineageSummary.status, expressionStyle, locale, translations]);
  const untranslated = useMemo(() => [...new Set([
    ...signOffOutcome.untranslated,
    ...(evidence?.criteria ?? []).map(criterion => criterion.text.trim())
      .filter(text => needsTranslation(text, locale) && !translations?.has(text)),
  ])], [signOffOutcome.untranslated, evidence?.criteria, locale, translations]);
  const untranslatedKey = untranslated.join('\u0000');
  const requestedTranslations = useRef(new WeakMap<TranslationLoader, Set<string>>());
  useEffect(() => {
    // New evidence can arrive before the titles are translated. Ask for the remaining texts afterwards.
    if (landingPending || !translationLoader || !untranslated.length || translating) return;
    const request = translationKey + '\u0001' + untranslatedKey;
    const requested = requestedTranslations.current.get(translationLoader) ?? new Set<string>();
    if (requested.has(request)) return;
    requested.add(request);
    requestedTranslations.current.set(translationLoader, requested);
    const update = (status: TranslatedTexts['status'], texts: Record<string, string> = {}) =>
      setTranslationsBySource(previous => {
        const entries = new Map(previous.get(translationLoader));
        const map = new Map(entries.get(translationKey)?.map);
        for (const [text, translation] of Object.entries(texts)) map.set(text, translation);
        entries.set(translationKey, { key: translationKey, status, map });
        return new Map(previous).set(translationLoader, entries);
      });
    update('loading');
    translationLoader(runId, locale, untranslated).then(
      result => update(result.status, result.translations),
      () => update('failed'),
    );
    // `untranslatedKey` stands for the list; a new list for the same run asks only for the new texts.
  }, [landingPending, translationLoader, translationKey, untranslatedKey, translating]);
  const translationNote = !untranslated.length ? null
    : translating ? m3.signOff.outcome.translating(untranslated.length)
      : translationLoader ? m3.signOff.outcome.translationUnavailable : null;
  // Plain-language explanations of the criteria come from the same model, once per run and language.
  type PlainRequest = { key: string; texts: string; loader: TranslationLoader };
  const [plainState, setPlainState] = useState<(TranslatedTexts & PlainRequest) | null>(null);
  const criterionTexts = useMemo(
    () => [...new Set((evidence?.criteria ?? []).map(criterion => criterion.text.trim()).filter(Boolean))],
    [evidence?.criteria],
  );
  const criterionTextsKey = criterionTexts.join('\u0000');
  const requestedPlain = useRef<PlainRequest | null>(null);
  useEffect(() => {
    if (landingPending || !translationLoader || !criterionTexts.length) return;
    const key = translationKey;
    const previous = requestedPlain.current;
    if (previous?.key === key && previous.texts === criterionTextsKey && previous.loader === translationLoader) return;
    const request = { key, texts: criterionTextsKey, loader: translationLoader };
    requestedPlain.current = request;
    const update = (status: TranslatedTexts['status'], texts: Record<string, string> = {}) => {
      if (requestedPlain.current === request) setPlainState({ ...request, status, map: new Map(Object.entries(texts)) });
    };
    update('loading');
    translationLoader(runId, locale, criterionTexts, 'plain').then(
      result => update(result.status, result.translations),
      () => update('failed'),
    );
    // `criterionTextsKey` stands for the list.
  }, [landingPending, translationLoader, translationKey, criterionTextsKey]);
  const plain = plainState?.key === translationKey && plainState.texts === criterionTextsKey
    && plainState.loader === translationLoader ? plainState : null;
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
  const originals = [
    ...tasks.map(task => [task.title, evidence?.task_summaries?.[task.id] || task.summary].filter(Boolean).join('\n')),
    ...(evidence?.criteria ?? []).map(criterion => criterion.text),
  ];
  // The page lists these; the panel shows one of them in full.
  const details = [
    { id: 'report', title: copy.battleReportInline, shown: Boolean(reportFetcher || reportMarkdown !== null || reportError),
      content: reportMarkdown ? <MarkdownView markdown={reportMarkdown} /> : null },
    { id: 'deliverables', title: `${copy.deliverablesTitle} (${tasks.length})`, shown: tasks.length > 0,
      content: <SignOffDeliverables tasks={tasks} items={localizedItems} locale={locale} /> },
    { id: 'originals', title: `${copy.originalRecords} (${originals.length})`, shown: originals.length > 0,
      content: <SignOffOriginals records={originals} locale={locale} /> },
  ] as const;
  const shownDetail = details.find(({ id, shown }) => shown && id === openDetail);
  const reportNotice = reportError ? <p className="guided-sign-off__error" role="alert">{copy.battleReportFailed}</p>
    : reportLoading && <p className="guided-sign-off__report-state" role="status">{copy.battleReportLoading}</p>;

  useEffect(() => {
    setConfirmation(null);
    setCompleted(null);
    setOutcome(null);
    setReviseOpen(false);
    setNote('');
    setError(null);
    setOpenDetail(null);
    setStashed(null);
    setShowAllDirty(false);
    setStashRestoreState(null);
    setUnsavedEditsBlock(false);
  }, [runId]);

  useEffect(() => () => {
    if (activeOpsRef.current > 0) {
      activeOpsRef.current = 0;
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

  // Reload the report alongside the evidence. A failed gate can leave the run status unchanged.
  const reportFetcherRef = useRef(reportFetcher);
  reportFetcherRef.current = reportFetcher;
  const hasReportFetcher = Boolean(reportFetcher);
  useLayoutEffect(() => {
    const fetchReport = reportFetcherRef.current;
    if (!fetchReport) return;
    let active = true;
    setReport(null);
    fetchReport(runId, locale).then(
      markdown => { if (active) setReport({ runId, locale, markdown }); },
      () => { if (active) setReport({ runId, locale, markdown: null }); },
    );
    return () => { active = false; };
  }, [runId, locale, hasReportFetcher, receiptStatus, receiptRevision]);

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
    let reqSeq = 0;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const schedule = () => { clearTimeout(timer); timer = setTimeout(tick, approvalPollMs); };
    function tick() {
      const load = approvalLoaderRef.current;
      if (!load || stopped) return;
      const seq = ++reqSeq;
      clearTimeout(timer);
      load(operationRunId).then((response) => {
        if (stopped || seq !== reqSeq) return;
        if (response.run_id !== operationRunId) {
          setPollTrouble(operationRunId);
          schedule();
          return;
        }
        setPollTrouble(null);
        if (response.approval?.state !== 'running') stopped = true;
        handleApprovalRef.current(operationRunId, response.approval, false);
        if (!stopped) schedule();
      }, (failure: unknown) => {
        if (stopped || seq !== reqSeq) return;
        if (failure instanceof ApiError && (failure.status === 404 || failure.status === 409)) {
          stopped = true;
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

  function showApprovalFailure(operationRunId: string, failure: unknown, initial = false) {
    if (failure instanceof ApiError && failure.data) {
      setStashed(approvalStash(operationRunId, failure.data.stashed, failure.data));
      // A failed gate can add receipts without changing READY_FOR_FINAL_GATE.
      if (!initial && failure.data.gates?.length) setReceiptRevision(value => value + 1);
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
      else showApprovalFailure(operationRunId, approvalError(approval), initial);
      return;
    }
    setLastApproval({ runId: operationRunId, kind: 'interrupted', startedAt: approval.started_at ?? null });
    setStashed(approvalStash(operationRunId, approval.stashed));
  }

  /** Keeps this run busy while `work` runs; a failure is reported only while the run is still on screen. */
  async function operate(work: () => Promise<void>, onFailure: (failure: unknown) => void | Promise<void> = showFailure) {
    opSeq.current += 1;
    activeOpsRef.current += 1;
    inFlight.current.add(runId);
    onBusyChangeRef.current?.(true);
    setRunBusy(runId, true);
    setError(null);
    try {
      await work();
    } catch (failure) {
      if (currentRun.current === runId) await onFailure(failure);
    } finally {
      inFlight.current.delete(runId);
      if (activeOpsRef.current > 0) {
        activeOpsRef.current -= 1;
        if (activeOpsRef.current === 0) {
          onBusyChangeRef.current?.(false);
        }
      }
      setRunBusy(runId, false);
    }
  }

  async function approve(options?: { stashDirty?: boolean }) {
    if (inFlight.current.has(runId) || !canApprove) return;
    setOutcome(null);
    setStashed(null);
    setStashRestoreState(null);
    setLastApproval(null);
    setReviseOpen(false);
    await operate(async () => {
      const result = await finalizer(runId, {
        ...buildFinalizePayload('approve', '', {
          stash_dirty: options?.stashDirty, background: Boolean(approvalLoader),
        }),
        ...(candidate && { reviewed_merge_sha: candidate }),
      });
      if (currentRun.current !== runId) return;
      if (isFinalizeAccepted(result)) {
        if (result.run_id !== runId) {
          setStaleRun({ runId, superseded: false });
          throw new Error('Invalid approval response. Refresh the run before retrying.');
        }
        setTracked({ runId, approvalId: result.approval.approval_id, phase: 'integrating', gate: null });
        return;
      }
      await applyApprovalSuccess(runId, result);
    }, async (failure) => {
      if (approvalLoader && failure instanceof ApiError && failure.code === 'RUN_BUSY') {
        // Another device or Studio process may already be approving this run.
        try {
          const current = await approvalLoader(runId);
          if (current.approval?.state === 'running') {
            handleApproval(runId, current.approval, false);
            return;
          }
        } catch { /* Fall through to the busy error. */ }
        if (currentRun.current !== runId) return;
      }
      showApprovalFailure(runId, failure);
    });
  }

  function closeRevise() {
    returnFocus.current = true;
    setReviseOpen(false);
  }

  const [unsavedEditsBlock, setUnsavedEditsBlock] = useState(false);
  const [discardEpoch, setDiscardEpoch] = useState(0);

  async function requestRevision() {
    const requested = note.trim();
    if (inFlight.current.has(runId) || !canRevise || (!requested && lineNotes.length === 0) || lineNotesTooLong
      || !onRequestRevision) return;
    if (annotations.latestEdit()) {
      setUnsavedEditsBlock(true);
      return;
    }
    setUnsavedEditsBlock(false);
    // Compiled now: turning busy closes the notes until the request settles.
    const compiled = compileLineAnnotations(lineNotes, diffFileOrder);
    const revision: SignOffRevisionContext = {
      runId, prior_rfc: priorRfc ?? '', requested_changes: requested || ONLY_LINE_ANNOTATIONS,
      ...(compiled ? { line_annotations: compiled } : {}),
    };
    await operate(async () => {
      const result = await (wordsOnly ? finalizer(runId, buildFinalizePayload('revise',
        `${revision.requested_changes}\n\n${compiled}`)) : onRequestRevision(revision));
      if (currentRun.current !== runId) return;
      if (result.run_id !== runId || result.status !== 'SUPERSEDED') {
        setStaleRun({ runId, superseded: false });
        throw new Error('The revision response did not confirm this run. Refresh its status.');
      }
      setStaleRun({ runId, superseded: true });
      // The notes are in the session now; the draft has done its job.
      annotations.clear();
      setReviseOpen(false);
      if (wordsOnly) onFinalized(result as FinalizeResult);
    }, (failure) => showFailure(
      wordsOnly && failure instanceof ApiError && failure.unattendedChange === 'UNATTENDED_PREVIEW_CHANGED'
        ? new Error(locale === 'zh' ? '无人值守的运行要先确认上限，请在电脑上提修改意见。'
          : 'The limits of an unattended run have to be confirmed first. Request changes on the computer.')
        : failure));
  }

  async function rollback() {
    if (!confirmation || !canConfirm || inFlight.current.has(runId)) return;
    const { mode, target } = confirmation;
    await operate(async () => {
      if (mode !== 'undo') {
        const fresh = await lineageLoader(runId);
        if (currentRun.current !== runId || staleNow.current) return;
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
        ? await finalizer(runId, buildFinalizePayload('rollback', '')) as FinalizeResult : null;
      const result = legacy ? { ...legacy, mode } : await rollbacker(runId, mode);
      if (currentRun.current !== runId) return;
      if (result.run_id !== runId || result.mode !== mode || result.status !== 'PAUSED'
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
    }, (failure) => {
      if (failure instanceof ApiError && failure.status === 409 && failure.code === 'MERGE_NOT_HEAD') {
        const text = stringField(failure.data?.guidance) ?? localizeGuidedError(failure, locale);
        // Copy only the command actually returned by the server. Its placeholder is intentional.
        const command = text.match(/git revert -m 1 <merge-commit>/)?.[0] ?? null;
        setGuidance({ runId, text, command });
        setConfirmation(null);
      } else showFailure(failure);
    });
  }

  async function restoreStash() {
    const stashSha = currentStashed?.sha;
    if (!stashSha || busy || stashBlocked || isStale || inFlight.current.has(runId)) return;
    inFlight.current.add(runId);
    setStashRestoreState({ runId, status: 'restoring' });
    try {
      await stashRestorer(stashSha);
      if (currentRun.current === runId) setStashRestoreState({ runId, status: 'restored' });
    } catch (failure) {
      if (currentRun.current !== runId) return;
      if (failure instanceof ApiError && failure.code === 'STASH_CONFLICT') {
        const conflicts = Array.isArray(failure.data?.conflicts)
          ? failure.data.conflicts.filter((path): path is string => typeof path === 'string')
          : [];
        setStashRestoreState({ runId, status: 'conflict', conflicts });
      } else if (failure instanceof ApiError && failure.code === 'STASH_NOT_FOUND') {
        setStashRestoreState({ runId, status: 'not_found' });
      } else if (failure instanceof ApiError && failure.code === 'STASH_CHECKOUT_CHANGED') {
        setStashRestoreState({ runId, status: 'blocked', errorMessage: stringField(failure.data?.guidance) ?? failure.message });
      } else {
        setStashRestoreState({ runId, status: 'error', errorMessage: localizeGuidedError(failure, locale) });
      }
    } finally {
      inFlight.current.delete(runId);
    }
  }

  const merged = currentOutcome?.kind === 'merged' || currentOutcome?.kind === 'reintegrated';
  const dirtyEntries = currentOutcome?.kind === 'dirty_worktree' ? currentOutcome.dirty_entries : [];
  const shownDirtyEntries = showAllDirty ? dirtyEntries : dirtyEntries.slice(0, 6);
  const hiddenDirtyCount = dirtyEntries.length - shownDirtyEntries.length;
  const revertGuidance = currentGuidance?.text ?? context?.guidance;
  const revertCommand = currentGuidance?.command ?? context?.revertCommand;
  const reportCopy = useTextCopy(shownDetail?.id === 'report' ? reportMarkdown : null, report, 2000);
  const commandCopy = useTextCopy(revertCommand, runId, 2000);
  const stashCommand = 'git stash push -u';
  const stashCopy = useTextCopy(stashCommand, currentOutcome, 2000);
  const manualCopy = MESSAGES[locale].guided.pasteRfc.draftActions.clipboardUnavailable;

  return (
    <section className="guided-sign-off" aria-label={copy.title} aria-busy={busyRuns.has(runId) || undefined}>
      <header className="guided-sign-off__header">
        <h2 className="guided-sign-off__title"><Term id="sign-off">{copy.title}</Term></h2>
        <div className="guided-sign-off__header-actions">
          {onOpenPath && (
            <Button
              variant="secondary"
              size="sm"
              disabled={opener.opening}
              onClick={() => void opener.open({})}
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

      <section className="guided-sign-off__section" aria-labelledby="signoff-verdict-title">
        <h3 className="guided-sign-off__section-title" id="signoff-verdict-title">{copy.sectionVerdict}</h3>
        <SignOffOutcomeCard key={runId} outcome={signOffOutcome} evidenceStatus={evidenceStatus}
          criteriaNote={tally && criteriaTotal ? bar.criteria(tally.passed, tally.failed, tally.pending) : null}
          translationNote={translationNote}
          structure={expressionStyle.structure} locale={locale} onOpenPreferences={onOpenExpressionStyle} />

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
                  {(['node', 'round', 'model', 'actor'] as const).map((field) => (
                    <span key={field} className="guided-sign-off__waiver-field">
                      <span className="guided-sign-off__waiver-label">{waiverLabels[field]}</span>
                      {field === 'node' || field === 'model'
                        ? <code data-term-skip="true">{item[field]}</code> : <span>{item[field]}</span>}
                    </span>
                  ))}
                </li>
              ))}
            </ul>
          </section>
        ) : null}

      </section>

      <section className="guided-sign-off__section" aria-labelledby="signoff-proof-title">
        <h3 className="guided-sign-off__section-title" id="signoff-proof-title">{copy.sectionEvidence}</h3>
        {checklist && <SignOffChecklist key={runId} data={checklist} locale={locale} reportFor={context?.reportFor}
          markOutlier={!busy && !archived && !isStale ? context?.markOutlier : undefined} />}
        {context?.approvalActivity ? (
          <div id="signoff-approvals">
            <ApprovalActivity runId={runId} counts={context.approvalActivity} revision={effectiveStatus}
              client={client} locale={locale} receipts={gateReceipts} />
          </div>
        ) : null}

        {evidenceLoader ? <EvidenceMatrix runId={runId} runStatus={receiptStatus} locale={locale} loader={evidenceLoader}
          receiptRevision={receiptRevision}
          id="signoff-evidence" translations={translations} plainTexts={plain?.map} plainLoading={plainLoading}
          key={runId} onEvidenceLoaded={handleEvidenceLoaded} onEvidenceError={handleEvidenceError} onOpenTask={onOpenTask}
          onConfirmBinding={isStale || archived || busy ? undefined : onConfirmBinding} canRevise={canRevise}
          onRequestChanges={(rows) => {
            if (!canRevise || !rows.length) return;
            const addition = criteriaChangeNote(rows, MESSAGES[locale].guided.evidence.changeNoteHeader);
            setNote((previous) => previous.trim() ? `${previous}\n\n${addition}` : addition);
            setConfirmation(null);
            setError(null);
            setUnsavedEditsBlock(false);
            setReviseOpen(true);
          }} /> : null}

        {details.map(({ id, title, shown, content }) => shown && (
          <div key={id} className="guided-sign-off__detail" data-detail={id}>
            <h3 className="guided-sign-off__files-title">{title}</h3>
            {id === 'report' && reportNotice}
            <Button variant="secondary" size="xs" aria-label={`${copy.viewDetail} ${title}`} aria-haspopup="dialog"
              disabled={!content} onClick={() => setOpenDetail(id)}>
              {copy.viewDetail}
            </Button>
          </div>
        ))}
      </section>

      <section className="guided-sign-off__section" aria-labelledby="signoff-changes-title">
        <h3 className="guided-sign-off__section-title" id="signoff-changes-title">{copy.sectionChanges}</h3>
        <div className="guided-sign-off__files">
          {diffNotice ? (
            <p className="guided-sign-off__report-state" data-diff-notice="true">
              {diffNotice}
              {diffRetryable ? <>{' '}<Button variant="secondary" size="xs" data-action="retry" onClick={retryDiff}>
                {copy.diff.retry}
              </Button></> : null}
            </p>
          ) : null}
          {opener.openFailed && <p className="guided-sign-off__error" role="alert">{copy.openFailed}</p>}
          {/* Notices and open repair items stay in sight while the files are folded. */}
          <RepairOpenItems repair={repair} locale={locale} />
          <details key={runId} id="signoff-files" ref={filesRef}>
            <summary>
              <h3 className="guided-sign-off__files-title">
                {diff ? `${copy.changedFiles} (${diff.totals.files})` : digest.changedFiles}
              </h3>
            </summary>
            {diff && diffLoader ? (
              <SignoffDiffViewer diff={diff} locale={locale} loadFile={(path) => diffLoader(runId, path)}
                annotations={annotations} canAnnotate={canAnnotate} onOpenPath={onOpenPath}
                discardEpoch={discardEpoch}
                onEditShown={() => { if (filesRef.current) filesRef.current.open = true; }} />
            ) : summary.changedFiles.length > 0 ? (
              <ul className="guided-sign-off__file-list">
                {summary.changedFiles.map((file) => (
                  <li key={file} className="guided-sign-off__file">
                    <code data-term-skip="true">{file}</code>
                    {onOpenPath && <SignOffFileActions className="guided-sign-off__file-actions" path={file}
                      locale={locale} opener={opener} />}
                  </li>
                ))}
              </ul>
            ) : null}
          </details>
        </div>
      </section>

      {shownDetail && (
        <InspectorPanel modal title={shownDetail.title} onClose={() => setOpenDetail(null)}
          actions={shownDetail.id === 'report' && reportMarkdown && typeof navigator !== 'undefined' && navigator.clipboard ? (
            <Button variant="ghost" size="xs" onClick={() => void reportCopy.write()}>
              {reportCopy.status === 'copied' ? copy.copiedReport : copy.copyReport}
            </Button>
          ) : null}>
          {shownDetail.id === 'report' && reportCopy.status === 'failed' && <p role="alert">{manualCopy}</p>}
          {shownDetail.content ?? (shownDetail.id === 'report' && reportNotice)}
        </InspectorPanel>
      )}

      <details className="guided-sign-off__technical" id="signoff-lineage">
        <summary className="guided-sign-off__files-title">{bar.technical}</summary>
        <LineageTimeMachine locale={locale} summary={lineageSummary} targets={targets}
          selectedKey={selected?.key ?? null} onSelect={selectTimeMachineTarget}
          preview={preview} rfc={rfc} busy={busy} canConfirm={canConfirm}
          onConfirm={() => void rollback()} onCancel={() => setConfirmation(null)}
          serverChecksHead={preview?.mode === 'undo' && !context?.currentBaseSha} />
        {revertGuidance ? (
          <div className="guided-sign-off__confirm" role="alert">
            <strong>{m3.rollback.moved}</strong>
            <p>
              <MarkdownInline locale={locale}
                text={locale === 'zh' || /\p{Script=Han}/u.test(revertGuidance) ? m3.signOff.revertGuidance : revertGuidance} />
            </p>
            {revertCommand ? (
              <div className="guided-sign-off__command">
                <code>{revertCommand}</code>
                <Button variant="secondary" size="xs" onClick={() => void commandCopy.write()}>
                  {commandCopy.status === 'copied' ? (locale === 'zh' ? '已复制' : 'Copied')
                    : revertCommand.includes('<') ? (locale === 'zh' ? '复制命令模板' : 'Copy command template')
                      : (locale === 'zh' ? '复制命令' : 'Copy command')}
                </Button>
                {commandCopy.status === 'failed' && <span role="alert">{manualCopy}</span>}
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
                <LiveGate runId={runId} gate={gateStart(trackedRun.gate)} locale={locale}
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
              <div className={merged ? 'guided-sign-off__done' : 'guided-sign-off__error'} role={merged ? 'status' : 'alert'}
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
                    <p>
                      {locale === 'zh' ? '工作区有未提交改动，为避免覆盖已中止合并。可先暂存并合并（事后可一键恢复），或手动处理后重试。'
                        : 'Merging updates files in the project folder and could overwrite these changes, so nothing was touched. Stash them and merge (restore with one click afterwards), or commit or stash them yourself and click Approve & merge again.'}
                    </p>
                    {dirtyEntries.length > 0 ? (
                      <ul className="guided-sign-off__dirty-list">
                        {shownDirtyEntries.map(({ path, status }) => (
                          <li key={path}>
                            <code data-term-skip="true">{path}</code>
                            <span className="guided-sign-off__dirty-tag">
                              {status === 'untracked' ? m3.signOff.dirtyWorktree.untrackedTag : m3.signOff.dirtyWorktree.modifiedTag}
                            </span>
                            {path === '.baton' || path.startsWith('.baton/') ? (
                              <span className="guided-sign-off__dirty-tag">{m3.signOff.dirtyWorktree.batonConfigTag}</span>
                            ) : null}
                          </li>
                        ))}
                      </ul>
                    ) : null}
                    {hiddenDirtyCount > 0 ? (
                      <p className="guided-sign-off__dirty-hint">
                        {m3.signOff.dirtyWorktree.moreFiles(hiddenDirtyCount)}{' '}
                        <Button variant="ghost" size="xs" onClick={() => setShowAllDirty(true)}>
                          {m3.signOff.dirtyWorktree.showAll}
                        </Button>
                      </p>
                    ) : null}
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
                        <code data-term-skip="true">{stashCommand}</code>
                        <Button variant="ghost" size="xs" onClick={() => void stashCopy.write()}>
                          {stashCopy.status === 'copied' ? m3.signOff.dirtyWorktree.copied : m3.signOff.dirtyWorktree.copyCommand}
                        </Button>
                      </div>
                      {stashCopy.status === 'failed' && <p role="alert">{manualCopy}</p>}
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
                if (event.key === 'Escape' && !event.nativeEvent?.isComposing && event.keyCode !== 229) {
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
              {!wordsOnly && <p className="guided-sign-off__report-state">{copy.reviseHint}</p>}
              {lineNotes.length > 0 ? (
                <p className="guided-sign-off__report-state">{copy.diff.notesIncluded(lineNotes.length)}</p>
              ) : null}
              {lineNotesTooLong ? (
                <p className="guided-sign-off__error">{copy.diff.limitCompiled(MAX_COMPILED_CHARS)}</p>
              ) : null}
              {unsavedEditsBlock ? (
                <div className="guided-sign-off__error" role="alert">
                  <span>
                    {locale === 'zh'
                      ? '存在未保存的行批注草稿，请先保存或放弃草稿后再退回修改。'
                      : 'Unsaved line-note edits exist. Save or discard them before requesting changes.'}
                  </span>
                  <Button variant="ghost" size="xs" data-action="discard-unsaved-edits" onClick={() => {
                    annotations.clearEdits();
                    setDiscardEpoch((epoch) => epoch + 1);
                    setUnsavedEditsBlock(false);
                  }}>
                    {locale === 'zh' ? '放弃未保存草稿' : 'Discard unsaved edits'}
                  </Button>
                </div>
              ) : null}
              <Button
                variant="secondary"
                size="sm"
                disabled={!canRevise || (!note.trim() && lineNotes.length === 0) || lineNotesTooLong}
                onClick={() => void requestRevision()}
              >
                {wordsOnly ? copy.revise : copy.reviseSubmit}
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
            {!isApproved && !isStale && !archived && !revisable ? (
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
                    setUnsavedEditsBlock(false);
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

export function GuidedSignOffPanel(props: GuidedSignOffPanelProps) {
  return useGuidedSignOffView(props);
}
