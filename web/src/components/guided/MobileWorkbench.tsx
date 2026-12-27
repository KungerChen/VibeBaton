import { formatRoute } from '../../lib/hashRoute';
import { recoveryCopy, recoveryRoute } from './recoveryCopy';
import './MobileWorkbench.css';
import { useEffect, useMemo, useRef, useState } from 'react';
import {
  ApiError,
  isFinalizeAccepted, type BatonApiClient, type GateReceipt, type InboxItem, type MergeTargetInfo,
  type OpenDecision, type RunApproval, type RunDecision, type RunDiffFile, type RunDiffResponse, type RunEvidenceResponse,
  type RunSnapshot,
} from '../../api/client';
import type { RunHandoffResponse } from '../../api/diagnosis';
import { computeLiveSeconds, formatDurationSec, isRunStatusActive, useLiveClock } from '../../engine/liveClock';
import { formatBlockedScope } from '../../i18n/blockedScope';
import { formatLiveEventMessage } from '../../i18n/liveEvents';
import { MESSAGES, type Locale } from '../../i18n/messages';
import { formatProviderDisplay } from '../../i18n/presets';
import { isRunArchived, type RunAction } from '../../state/runStore';
import type { LiveRunSnapshot, RunListItem } from '../../types/graph';
import { formatReportedUsd } from '../inspector/billingFormat';
import { BrandMark } from '../ui/BrandMark';
import { Button } from '../ui/button';
import { MarkdownAuto } from '../ui/MarkdownAuto';
import { MarkdownInline } from '../ui/MarkdownView';
import { Modal } from '../ui/Modal';
import { receiptHistory } from './gateReceipt';
import {
  buildResolvePayload, cleanHumanPrompt, decisionErrorText, decisionReasonNotice, optionsFromEvent, toResolveRunRequest,
  useGuidedDecisionContent, type GuidedDecisionModalProps, type GuidedDecisionOption,
} from './GuidedDecisionModal';
import { localizeGuidedError } from './guidedErrors';
import { runLevelDecision, waitingDecision } from './GuidedWorkbench';
import { createLiveOutputPoller } from './LiveCallOutput';
import { activeProviderQuotas, QuotaStatusSection } from './QuotaStatus';
import { planTitles, reasonLabel } from './SignoffDiffViewer';

export interface MobileWorkbenchProps {
  client: BatonApiClient;
  locale: Locale;
  snapshot: LiveRunSnapshot | null;
  /** The run in the address is not on screen yet, or could not be read. */
  load?: 'loading' | 'failed';
  onRetryLoad?: () => void;
  recentRuns: readonly RunListItem[];
  inboxItems: readonly InboxItem[];
  liveNowSec?: number;
  controlsBusy: boolean;
  reconnecting?: boolean;
  isRemoteSession: boolean;
  allowRemoteFinalize: boolean;
  onChangeLocale: (locale: Locale) => void;
  onSelectRun: (runId: string) => void;
  onChangeRun: (runId: string, action: RunAction) => Promise<boolean>;
  onRunUpdated?: (runId: string) => Promise<boolean>;
  onOpenSettings: () => void;
  onSignOut: () => void | Promise<void>;
  onToast: (message: string, kind?: 'ok' | 'err') => void;
}

function collectEvidenceGates(evidence: RunEvidenceResponse | null): GateReceipt[] {
  if (!evidence) return [];
  const seen = new Set<number>();
  const list: GateReceipt[] = [];
  for (const r of evidence.run_level_receipts ?? []) {
    if (!seen.has(r.event_id)) { seen.add(r.event_id); list.push(r); }
  }
  for (const c of evidence.criteria ?? []) {
    for (const r of c.receipts ?? []) {
      if (!seen.has(r.event_id)) { seen.add(r.event_id); list.push(r); }
    }
  }
  return list;
}

function readOpenDecisions(snapshot: LiveRunSnapshot | null): OpenDecision[] {
  const raw = (snapshot as { open_decisions?: unknown } | null)?.open_decisions;
  return Array.isArray(raw) ? (raw as OpenDecision[]) : [];
}

function readDecisionBlocking(
  snapshot: LiveRunSnapshot | null,
  decisionId: string,
): { in_milestone: number; later_milestones: number; later_tasks: number } | null {
  const map = (snapshot as { decision_blocking?: Record<string, unknown> } | null)?.decision_blocking;
  const entry = map?.[decisionId];
  if (!entry || typeof entry !== 'object') return null;
  const rec = entry as Record<string, unknown>;
  return {
    in_milestone: typeof rec.in_milestone === 'number' ? rec.in_milestone : 0,
    later_milestones: typeof rec.later_milestones === 'number' ? rec.later_milestones : 0,
    later_tasks: typeof rec.later_tasks === 'number' ? rec.later_tasks : 0,
  };
}

function activeLiveTarget(snapshot: LiveRunSnapshot | null): string | undefined {
  if (!snapshot) return undefined;
  const runningTask = snapshot.tasks.find((t) => ['RUNNING', 'REVIEWING', 'GATE_CHECKING'].includes(String(t.status)));
  if (runningTask && typeof runningTask.id === 'string') return runningTask.id;
  const runningMs = snapshot.milestones.find((m) => m.status === 'RUNNING');
  if (runningMs && typeof runningMs.id === 'string') return runningMs.id;
  const lastTask = snapshot.tasks.at(-1);
  return typeof lastTask?.id === 'string' ? lastTask.id : undefined;
}

interface DecisionView { question: string; taskTitle?: string; options: GuidedDecisionOption[] }

/** The decision's own question and choices, read the same way as the desktop drawer. */
function decisionView(snapshot: LiveRunSnapshot, decision: OpenDecision): DecisionView {
  // The shared readers only describe a WAITING_HUMAN run, but a paused run can still hold an open decision.
  const waiting = { ...snapshot, run: { ...snapshot.run, status: 'WAITING_HUMAN' } } as RunSnapshot;
  const task = waitingDecision(waiting, decision);
  if (task) return { question: task.question, taskTitle: task.context?.taskTitle, options: task.options };
  const question = cleanHumanPrompt(runLevelDecision(waiting, decision)?.question ?? '');
  if (decision.decision_kind !== 'plan_signoff') return { question, options: optionsFromEvent(decision) };
  const en = MESSAGES.en.guided.decision.planSignoff;
  const zh = MESSAGES.zh.guided.decision.planSignoff;
  return {
    question,
    options: [
      { id: 'approve', label_en: en.approve, label_zh: zh.approve, hint_en: en.approveHint, hint_zh: zh.approveHint },
      { id: 'reject', label_en: en.reject, label_zh: zh.reject, hint_en: en.rejectHint, hint_zh: zh.rejectHint },
    ],
  };
}

/** The desktop form. It also asks for the new model when the server lists its own answers. */
function DecisionForm(props: GuidedDecisionModalProps) {
  return useGuidedDecisionContent(props);
}

function DecisionCard({ snapshot, decision, locale, busy, client, onDecide, onAnswered }: {
  snapshot: LiveRunSnapshot;
  decision: OpenDecision;
  locale: Locale;
  busy: boolean;
  client: BatonApiClient;
  onDecide: (choice: RunDecision, note: string) => void;
  onAnswered: () => void;
}) {
  const messages = MESSAGES[locale];
  const copy = messages.guided.remoteAccess;
  const [note, setNote] = useState('');
  const { question, taskTitle, options } = decisionView(snapshot, decision);
  const { inbox } = messages.guided;
  const target = decision.task_id ? inbox.targetTask(decision.task_id)
    : decision.milestone_id ? inbox.targetMilestone(decision.milestone_id) : inbox.targetRun;
  const kind = decision.decision_kind === 'plan_signoff'
    ? messages.guided.decision.planSignoff.title : messages.approvalPolicy.kindLabels[decision.decision_kind];
  const notice = decisionReasonNotice(decision, locale);
  const scope = formatBlockedScope(readDecisionBlocking(snapshot, decision.decision_id) ?? undefined, locale);
  const paths = decision.purpose === 'repair_paths' ? decision.repair_paths?.missing ?? [] : null;
  const pathsMissing = paths !== null && (paths.length === 0 || !decision.repair_paths_digest);
  const runId = String(snapshot.run?.id ?? '');
  if (decision.options) return (
    <article className="mobile-workbench__decision" data-decision-id={decision.decision_id}>
      <h3 className="mobile-workbench__decision-title">{target}</h3>
      <DecisionForm open runId={runId} taskId={decision.task_id ?? ''} decisionId={decision.decision_id} openDecisions={[decision]}
        approvalPolicy={(snapshot as Partial<RunSnapshot>).approval_policy} question={question} options={options} locale={locale}
        disabled={busy} resolver={(payload) => client.resolveRun(runId, toResolveRunRequest(payload))} onResolved={onAnswered}
        onConflict={() => {}} loadReviewModels={() => client.getNodeModels(runId).then((models) => models.options.review)} />
    </article>
  );
  return (
    <article className="mobile-workbench__decision" data-decision-id={decision.decision_id}>
      <h3 className="mobile-workbench__decision-title">{kind ? `${target} · ${kind}` : target}</h3>
      {taskTitle ? <div className="mobile-workbench__metric-label"><MarkdownInline text={taskTitle} locale={locale} /></div> : null}
      {question ? <MarkdownAuto text={question} locale={locale} /> : null}
      {notice ? <p className="mobile-workbench__notice"><MarkdownInline text={notice.text} locale={locale} /></p> : null}
      {paths?.length ? (
        <div>
          <div className="mobile-workbench__metric-label">{copy.mobileRequestedFiles}</div>
          <ul className="mobile-workbench__files" data-field="repair-paths">
            {paths.map((entry, index) => <li key={index}><code>{entry.path}</code> {entry.reason}</li>)}
          </ul>
        </div>
      ) : null}
      {scope ? <div className="mobile-workbench__blocked-scope" data-field="blocked-scope">{scope}</div> : null}
      <input
        type="text"
        className="mobile-workbench__input"
        aria-label={`${copy.mobileDecisionNote} · ${target}`}
        disabled={busy}
        placeholder={copy.mobileDecisionNote}
        value={note}
        onChange={(e) => setNote(e.target.value)}
      />
      {options.map((option) => {
        const hint = locale === 'zh' ? option.hint_zh : option.hint_en;
        return (
          <div key={option.id} className="mobile-workbench__option">
            <Button
              variant="outline"
              disabled={busy || (option.id === 'approve' && pathsMissing)}
              data-mobile-decision={option.id}
              onClick={() => onDecide(option.id, note)}
            >
              {locale === 'zh' ? option.label_zh : option.label_en}
            </Button>
            {hint ? <p className="mobile-workbench__metric-label">{hint}</p> : null}
          </div>
        );
      })}
    </article>
  );
}

/** Rejections that mean the reviewed target itself moved; every other refusal keeps its own explanation. */
const TARGET_CHANGED_CODES: readonly (string | undefined)[] = ['UNATTENDED_CHECKLIST_CHANGED', 'BASE_MOVED'];
const SHOWN_FAILURE_FILES = 8;

function stringList(value: unknown): string[] {
  return Array.isArray(value) ? value.filter((item): item is string => typeof item === 'string') : [];
}

function MergeFailure({ error, locale }: { error: ApiError; locale: Locale }) {
  const copy = MESSAGES[locale].guided.remoteAccess;
  const reasons: Readonly<Record<string, string>> = MESSAGES[locale].guided.m3.errors;
  const dirty = error.code === 'DIRTY_WORKTREE';
  const files = dirty ? stringList(error.data?.dirty_files) : stringList(error.data?.conflicts);
  const reason = error.code ? reasons[error.code] : undefined;
  const detail = localizeGuidedError(error, locale);
  return (
    <div className="mobile-workbench__notice" data-tone="failed" data-field="mobile-merge-failure" data-code={error.code} role="alert">
      <strong>{dirty ? copy.mobileDirtyTitle : copy.mobileMergeFailed}</strong>
      {dirty ? <p>{copy.mobileDirtyBody}</p> : (
        <>
          {reason ? <p>{reason}</p> : null}
          {detail !== reason ? <p>{detail}</p> : null}
        </>
      )}
      {files.length > 0 ? (
        <ul className="mobile-workbench__files">
          {files.slice(0, SHOWN_FAILURE_FILES).map((path) => <li key={path}><code>{path}</code></li>)}
          {files.length > SHOWN_FAILURE_FILES ? <li>{copy.mobileMoreFiles(files.length - SHOWN_FAILURE_FILES)}</li> : null}
        </ul>
      ) : null}
    </div>
  );
}

/** Single-column 4-card mobile workbench for narrow viewports (< 640px). */
export function MobileWorkbench({
  client,
  locale,
  snapshot,
  load,
  onRetryLoad,
  recentRuns,
  inboxItems,
  liveNowSec,
  controlsBusy,
  reconnecting = false,
  isRemoteSession,
  allowRemoteFinalize,
  onChangeLocale,
  onSelectRun,
  onChangeRun,
  onRunUpdated,
  onOpenSettings,
  onSignOut,
  onToast,
}: MobileWorkbenchProps) {
  const messages = MESSAGES[locale];
  const copy = messages.guided.remoteAccess;
  const inspector = messages.inspector;

  const runId = typeof snapshot?.run?.id === 'string' ? snapshot.run.id : '';
  const owner = { runId, client };
  const view = { ...owner, run: snapshot?.run, decisions: readOpenDecisions(snapshot) };
  const shown = useRef(view);
  shown.current = view;
  const stillShown = () => shown.current.runId === runId && shown.current.client === client;
  const status = typeof snapshot?.run?.status === 'string' ? snapshot.run.status : '';
  const [receipt, setReceipt] = useState<{ run: typeof shown.current.run; status: string; failed: boolean }>();
  const update = receipt && receipt.run === snapshot?.run ? receipt : undefined;
  const displayedStatus = update?.status ?? status;
  const isArchived = isRunArchived(snapshot?.run, recentRuns);
  const isActive = isRunStatusActive(status);
  const telemetry = snapshot?.telemetry ?? null;
  const serverNow = telemetry?.server_now;
  const hasActiveQuotas = activeProviderQuotas(snapshot?.quotas, Math.floor(Date.now() / 1000)).length > 0;
  const clockNowSec = useLiveClock(liveNowSec === undefined && (isActive || hasActiveQuotas), serverNow);
  const effectiveNowSec = liveNowSec ?? clockNowSec;
  const elapsed = computeLiveSeconds(telemetry?.elapsed_sec ?? 0, serverNow, isActive && Number.isFinite(serverNow), effectiveNowSec);
  const doneCount = snapshot?.tasks.filter((t) => t.status === 'PASSED').length ?? 0;
  const totalCount = snapshot?.tasks.length ?? 0;

  // Unmount the old cards on a project or run switch, even when a project copy has the same IDs.
  const [answered, setAnswered] = useState({ ...owner, ids: [] as string[] });
  const openDecisions = answered.client === client && answered.runId === runId
    ? view.decisions.filter(decision => !answered.ids.includes(decision.decision_id)) : [];
  function markAnswered(id: string) {
    if (!stillShown() || !shown.current.decisions.some(decision => decision.decision_id === id)) return;
    setAnswered(previous => ({ ...previous, ids: [...previous.ids, id] }));
  }
  const [retryModel, setRetryModel] = useState('');
  const [retryNote, setRetryNote] = useState('');
  const [reviseNote, setReviseNote] = useState('');
  const [actions, setActions] = useState<Array<typeof owner>>([]);
  const busyAction = actions.some(item => item.runId === runId && item.client === client);
  function setBusyAction(busy: boolean) {
    setActions(items => busy ? [...items, owner] : items.filter(item => item !== owner));
  }

  const [handoff, setHandoff] = useState<RunHandoffResponse | null>(null);
  const [liveText, setLiveText] = useState('');
  const [evidence, setEvidence] = useState<RunEvidenceResponse | 'error' | null>(null);
  const [evidenceAttempt, setEvidenceAttempt] = useState(0);
  const [lastCheck, setLastCheck] = useState<typeof owner & { completed: boolean }>();
  const [approval, setApproval] = useState<RunApproval | null>(null);
  const [mergeTarget, setMergeTarget] = useState<{ runId: string; client: BatonApiClient; info: MergeTargetInfo | 'error' } | null>(null);
  const [mergeTargetAttempt, setMergeTargetAttempt] = useState(0);
  const [mergeFailure, setMergeFailure] = useState<ApiError | null>(null);
  const [confirming, setConfirming] = useState<{ branch: string; sha: string } | null>(null);
  const [diff, setDiff] = useState<RunDiffResponse | null>(null);
  const [diffUnavailable, setDiffUnavailable] = useState(false);
  const [expandedFile, setExpandedFile] = useState<string | null>(null);
  const [loadedFileDiff, setLoadedFileDiff] = useState<Record<string, RunDiffFile>>({});

  useEffect(() => {
    setAnswered({ runId, client, ids: [] });
    setExpandedFile(null);
    setDiff(null);
    setDiffUnavailable(false);
    setEvidence(null);
    setLastCheck(undefined);
    setApproval(null);
    setReceipt(undefined);
    setMergeTarget(null);
    setMergeFailure(null);
    setConfirming(null);
    setHandoff(null);
    setLiveText('');
    setRetryModel('');
    setRetryNote('');
    setReviseNote('');
  }, [runId, client]);

  const diffGuard = useRef({ runId, seq: 0, headSha: '', baseSha: '', pathSeq: new Map<string, number>() });
  const signOffVisible = status === 'READY_FOR_FINAL_GATE' || status === 'COMPLETED';
  useEffect(() => {
    const guard = diffGuard.current;
    guard.runId = runId;
    guard.headSha = diff?.head_sha ?? '';
    guard.baseSha = diff?.base_sha ?? '';
    guard.seq += 1;
    guard.pathSeq.clear();
    setLoadedFileDiff({});
    return () => { guard.seq += 1; guard.pathSeq.clear(); };
  }, [runId, signOffVisible, diff?.head_sha, diff?.base_sha]);

  useEffect(() => {
    if (isRemoteSession || !runId || status !== 'FAILED' || typeof client.getRunHandoff !== 'function') return;
    let active = true;
    void client.getRunHandoff(runId).then((res) => {
      if (!active) return;
      setHandoff(res);
      if (res.retry_models.length > 0) {
        const first = res.retry_models[0];
        setRetryModel((current) => current || `${first.provider}:${first.model}`);
      }
    }).catch(() => {});
    return () => { active = false; };
  }, [runId, status, client, isRemoteSession]);

  const targetId = activeLiveTarget(snapshot);
  useEffect(() => {
    if (!runId || !targetId || typeof client.getRunLiveOutput !== 'function') return;
    const poller = createLiveOutputPoller(
      (offset, raw) => client.getRunLiveOutput(runId, { target: targetId, offset, raw }),
      (view) => setLiveText(view.text), 3000,
    );
    // A settled run has no next call to wait for, so reading ends with its last one.
    poller.start(isActive ? 'target' : 'call', false);
    return () => poller.stop();
  }, [runId, targetId, isActive, client]);

  function reportMergeFailure(error: ApiError) {
    setMergeFailure(error);
    if (TARGET_CHANGED_CODES.includes(error.code)) {
      setMergeTarget(null);
      setMergeTargetAttempt((n) => n + 1);
    }
  }

  // Keep the action's receipt until a fresh snapshot arrives. Only the read is safe to retry.
  async function refreshResult(result: { run_id: string; status: string }) {
    if (!onRunUpdated || !stillShown() || result.run_id !== runId || shown.current.run?.status !== status) return;
    const pending = { run: shown.current.run, status: result.status, failed: false };
    setReceipt(pending);
    const loaded = await onRunUpdated(runId).catch(() => false);
    setReceipt(previous => previous !== pending ? previous : loaded ? undefined : { ...pending, failed: true });
  }

  // The stream and the approval response can report the same completion in either order.
  const check = lastCheck?.runId === runId && lastCheck.client === client ? lastCheck : undefined;
  const evidenceKey = status === 'COMPLETED' || check?.completed ? 'completed' : check;
  useEffect(() => { setEvidence(null); }, [signOffVisible, evidenceKey, evidenceAttempt]);
  useEffect(() => {
    if (!runId || !signOffVisible || typeof client.getRunEvidence !== 'function') return;
    let active = true;
    void client.getRunEvidence(runId).then(res => {
      if (active) setEvidence(res);
    }).catch(() => { if (active) setEvidence('error'); });
    return () => { active = false; };
  }, [runId, signOffVisible, client, reconnecting, evidenceKey, evidenceAttempt]);

  // Approvals are numbered a1, a2…; overlapping reads can also repeat the same completion.
  const newestApproval = useRef<RunApproval | null>(null);
  useEffect(() => { newestApproval.current = null; }, [runId, client]);
  function applyApproval(next: RunApproval | null) {
    const previous = newestApproval.current;
    const number = (value: RunApproval | null) => Number(value?.approval_id.slice(1)) || 0;
    if (number(next) < number(previous) || (previous && previous.state !== 'running' && previous.approval_id === next?.approval_id)) return;
    newestApproval.current = next;
    setApproval(next);
    if (previous?.state === 'running' && next && next.state !== 'running') {
      setLastCheck({ ...owner, completed: next.state === 'succeeded' });
      if (next.state === 'succeeded') void refreshResult(next.result);
    }
    if (next?.state === 'failed') reportMergeFailure(new ApiError(409, next.error, { ...next.details, code: next.code }));
  }

  useEffect(() => {
    if (!runId || !signOffVisible) return;
    let active = true;
    if (typeof client.getRunApproval === 'function') {
      void client.getRunApproval(runId).then((res) => { if (active) applyApproval(res.approval); }).catch(() => {});
    }
    if (typeof client.getRunDiff === 'function') {
      void client.getRunDiff(runId)
        .then((res) => { if (active) { setDiff(res); setDiffUnavailable(false); } })
        .catch(() => { if (active) setDiffUnavailable(true); });
    }
    return () => { active = false; };
  }, [runId, signOffVisible, client, reconnecting]);

  useEffect(() => {
    if (!runId || !signOffVisible) return;
    let active = true;
    const requestedRunId = runId;
    void client.getMergeTarget(requestedRunId).then(
      (info) => { if (active) setMergeTarget({ runId: requestedRunId, client, info }); },
      () => { if (active) setMergeTarget({ runId: requestedRunId, client, info: 'error' }); },
    );
    return () => { active = false; };
  }, [runId, signOffVisible, client, mergeTargetAttempt]);

  const approvalRunning = status === 'READY_FOR_FINAL_GATE' && approval?.state === 'running';
  useEffect(() => {
    if (!approvalRunning) return;
    let active = true;
    // The merge runs in the background, so its failure is only visible in the recorded approval.
    const timer = setInterval(() => {
      void client.getRunApproval(runId).then((res) => { if (active) applyApproval(res.approval); }).catch(() => {});
    }, 2000);
    return () => { active = false; clearInterval(timer); };
  }, [approvalRunning, runId, client]);

  const currentTarget = mergeTarget?.runId === runId && mergeTarget.client === client ? mergeTarget.info : null;
  const targetInfo = currentTarget && currentTarget !== 'error' ? currentTarget : null;
  const targetError = currentTarget === 'error';
  const branch = targetInfo?.base_ref?.trim() || null;
  const candidate = targetInfo?.merge_sha?.trim() || null;
  const targetReady = Boolean(branch && candidate);
  const remoteFinalizeBlocked = isRemoteSession && !allowRemoteFinalize;
  const canFinalize = status === 'READY_FOR_FINAL_GATE' && !isArchived && !update && !busyAction && !approvalRunning;
  const canApprove = canFinalize && !remoteFinalizeBlocked && targetReady;
  const canConfirm = canApprove && confirming?.branch === branch && confirming?.sha === candidate;
  useEffect(() => { if (confirming && !canConfirm) setConfirming(null); }, [confirming, canConfirm]);

  async function toggleFileDiff(file: RunDiffFile) {
    if (expandedFile === file.path) {
      setExpandedFile(null);
      return;
    }
    setExpandedFile(file.path);
    if (file.deferred && !loadedFileDiff[file.path] && runId && typeof client.getRunDiff === 'function') {
      const guard = diffGuard.current;
      const { seq, headSha, baseSha } = guard;
      const reqId = (guard.pathSeq.get(file.path) ?? 0) + 1;
      guard.pathSeq.set(file.path, reqId);
      try {
        const single = await client.getRunDiff(runId, file.path);
        if (
          diffGuard.current.seq !== seq
          || diffGuard.current.runId !== runId
          || diffGuard.current.pathSeq.get(file.path) !== reqId
          || (single.run_id && single.run_id !== runId)
          || (headSha && single.head_sha && single.head_sha !== headSha)
          || (baseSha && single.base_sha && single.base_sha !== baseSha)
        ) return;
        const found = single.files.find((item) => item.path === file.path);
        if (found) setLoadedFileDiff((prev) => ({ ...prev, [file.path]: found }));
      } catch {
        // Keep metadata summary visible on demand fetch failure.
      }
    }
  }

  async function submitDecision(decision: OpenDecision, choice: RunDecision, note: string) {
    if (!runId || busyAction) return;
    setBusyAction(true);
    try {
      const policy = (snapshot as Partial<RunSnapshot> | null)?.approval_policy;
      await client.resolveRun(runId, toResolveRunRequest(buildResolvePayload(runId, decision.task_id ?? '', choice, note, {
        decisionId: decision.decision_id,
        expectedPolicyVersion: policy?.version ?? 0,
        ...(choice === 'approve' && decision.purpose === 'repair_paths' ? { repairPathsDigest: decision.repair_paths_digest } : {}),
      })));
      markAnswered(decision.decision_id);
    } catch (err) {
      if (!stillShown()) return;
      const changed = err instanceof ApiError && err.code === 'RUN_STATE_CONFLICT';
      onToast(decisionErrorText(err, locale)
        ?? (changed ? messages.approvalPolicy.decisionChanged : localizeGuidedError(err, locale)), 'err');
    } finally {
      setBusyAction(false);
    }
  }

  async function submitRetry() {
    if (isRemoteSession || !runId || busyAction) return;
    setBusyAction(true);
    try {
      const result = await client.retryRun(runId, {
        ...(retryModel ? { retry_model: retryModel } : {}),
        ...(retryNote.trim() ? { note: retryNote.trim() } : {}),
      });
      if (!stillShown()) return;
      setRetryNote(value => value === retryNote ? '' : value);
      void refreshResult(result);
    } catch (err) {
      if (!stillShown()) return;
      onToast(err instanceof Error ? err.message : String(err), 'err');
    } finally {
      setBusyAction(false);
    }
  }

  async function submitFinalize(action: 'approve' | 'revise', reviewedSha?: string) {
    if (!runId || !canFinalize) return;
    if (action === 'revise' && !reviseNote.trim()) return;
    if (action === 'approve' && (!canConfirm || reviewedSha !== candidate)) return;
    setMergeFailure(null);
    setBusyAction(true);
    try {
      // The action goes to the workspace its target was read from.
      const workspace = targetInfo?.workspace;
      const target = workspace ? client.withRunWorkspace(workspace) : client;
      const unattended = action === 'revise'
        && Boolean((snapshot as Partial<RunSnapshot> | null)?.unattended)
        && workspace
        && typeof target.previewUnattended === 'function'
        ? { confirmation: (await target.previewUnattended({ parent_run_id: runId, expected_workspace: workspace })).confirmation }
        : undefined;
      if (!stillShown()) return;
      const result = await target.finalizeRun(runId, {
        action,
        note: reviseNote.trim(),
        ...(reviewedSha ? { background: true, reviewed_merge_sha: reviewedSha } : {}),
        ...(unattended ? { unattended } : {}),
      });
      if (!stillShown()) return;
      if (action === 'revise') setReviseNote(value => value === reviseNote ? '' : value);
      // Polling starts from this answer, so a connection lost right after it cannot hide how the merge ended.
      if (isFinalizeAccepted(result)) applyApproval(result.approval);
      else {
        if (action === 'approve') setLastCheck({ ...owner, completed: result.status === 'COMPLETED' });
        void refreshResult(result);
      }
    } catch (err) {
      if (!stillShown()) return;
      if (action === 'approve' && err instanceof ApiError && err.status === 409) {
        if (err.data?.gates?.length) setLastCheck({ ...owner, completed: false });
        reportMergeFailure(err);
        return;
      }
      onToast(err instanceof Error ? err.message : String(err), 'err');
    } finally {
      setBusyAction(false);
    }
  }

  const outputTailLines = useMemo(
    () => (liveText ? liveText.trimEnd().split(/\r?\n/).slice(-60).join('\n') : ''),
    [liveText],
  );
  // An event without a message or a known kind only reads "Event recorded"; it tells the reader nothing.
  const recentEvents = useMemo(() => {
    const emptySummary = formatLiveEventMessage('', '', locale).summary;
    return (snapshot?.events ?? []).map((ev) => ({
      id: ev.id,
      summary: formatLiveEventMessage(String(ev.kind ?? ''), String(ev.message ?? ''), locale, ev.payload ?? ev.payload_json).summary,
    })).filter(({ summary }) => summary !== emptySummary).slice(-8).reverse();
  }, [snapshot?.events, locale]);
  const gates = receiptHistory(collectEvidenceGates(evidence === 'error' ? null : evidence), locale);
  const diffFiles = diff?.files ?? [];
  const titles = planTitles(diff?.milestones ?? []);
  const reasonCopy = messages.guided.signOff.diff.reasons;
  const targetChanged = TARGET_CHANGED_CODES.includes(mergeFailure?.code);
  const progress = messages.guided.m3.signOff.background;
  const otherRunItems = inboxItems.filter((item) => item.run_id !== runId);
  const canRetry = status === 'FAILED' && !isArchived && !update;
  const needsAttention = openDecisions.length > 0 || canRetry;

  const progressCard = (
    <section className="mobile-workbench__card" data-mobile-card="progress">
      <div className="mobile-workbench__card-head">
        <h2 className="mobile-workbench__card-title">{copy.mobileProgressTitle}</h2>
      </div>
      <div>
        <div className="mobile-workbench__metric-label">{copy.mobileOutputHeading}</div>
        {outputTailLines ? (
          <pre className="mobile-workbench__log" data-field="mobile-live-output">{outputTailLines}</pre>
        ) : (
          <p className="mobile-workbench__notice">{copy.mobileNoOutput}</p>
        )}
      </div>
      {recentEvents.length > 0 ? (
        <div>
          <div className="mobile-workbench__metric-label">{copy.mobileEventsHeading}</div>
          <ul className="mobile-workbench__list" data-field="mobile-events">
            {recentEvents.map(({ id, summary }, idx) => (
              <li key={String(id ?? idx)} className="mobile-workbench__list-item">
                <MarkdownInline text={summary} locale={locale} />
              </li>
            ))}
          </ul>
        </div>
      ) : null}
    </section>
  );

  const statusCard = (
    <section className="mobile-workbench__card" data-mobile-card="status">
      <div className="mobile-workbench__card-head">
        <h2 className="mobile-workbench__card-title">{copy.mobileStatusTitle}</h2>
        {displayedStatus ? (
          <span className="mobile-workbench__status-pill" data-status={displayedStatus}>
            {inspector.runStatuses[displayedStatus] ?? displayedStatus}
          </span>
        ) : null}
      </div>
      {isArchived ? <p className="mobile-workbench__notice" role="status">{messages.guided.workbench.archivedNotice}</p> : null}
      {update?.failed ? (
        <div className="mobile-workbench__notice" role="status">
          {locale === 'zh' ? '操作已完成，详情未能刷新。' : 'Action completed. Details could not be refreshed.'}
          <Button size="sm" variant="outline" data-mobile-refresh-status="true"
            onClick={() => void refreshResult({ run_id: runId, status: update.status })}>{messages.guided.relay.failureRecovery.refresh}</Button>
        </div>
      ) : null}
      {!snapshot ? (
        <div className="mobile-workbench__notice" role={load === 'failed' ? 'alert' : 'status'} data-run-load={load}>
          {load === 'failed' ? copy.mobileRunLoadFailed : load ? copy.mobileRunLoading : copy.mobileNoActiveRun}{' '}
          {load === 'failed' && onRetryLoad ? (
            <Button size="sm" variant="outline" data-mobile-run-retry="true" onClick={onRetryLoad}>{copy.mobileMergeRetry}</Button>
          ) : null}
        </div>
      ) : (
        <>
          <div className="mobile-workbench__metrics">
            <div className="mobile-workbench__metric">
              <div className="mobile-workbench__metric-label">{copy.mobileTasksLabel}</div>
              <div className="mobile-workbench__metric-val">
                {messages.guided.relay.overview.tasksDone(doneCount, totalCount)}
              </div>
            </div>
            <div className="mobile-workbench__metric">
              <div className="mobile-workbench__metric-label">{copy.mobileElapsedLabel}</div>
              <div className="mobile-workbench__metric-val">{formatDurationSec(elapsed, locale, isActive)}</div>
            </div>
            <div className="mobile-workbench__metric">
              <div className="mobile-workbench__metric-label">{copy.mobileCostLabel}</div>
              <div className="mobile-workbench__metric-val">
                {formatReportedUsd(telemetry?.billing?.total_cost_usd, locale)}
              </div>
            </div>
            <div className="mobile-workbench__metric">
              <div className="mobile-workbench__metric-label">{copy.mobileRunIdLabel}</div>
              <div className="mobile-workbench__metric-val">{runId.slice(-8)}</div>
            </div>
          </div>
          <QuotaStatusSection locale={locale} quotas={snapshot.quotas} nowSec={effectiveNowSec} />
          {runId && !isArchived && (status === 'RUNNING' || status === 'PAUSED') ? (
            <div className="mobile-workbench__actions">
              <Button
                size="sm"
                variant="outline"
                disabled={controlsBusy || busyAction}
                data-mobile-control={status === 'RUNNING' ? 'pause' : 'resume'}
                onClick={() => void onChangeRun(runId, status === 'RUNNING' ? 'pause' : 'resume')}
              >
                {status === 'RUNNING'
                  ? inspector.pauseRun
                  : inspector.resumeRun}
              </Button>
            </div>
          ) : null}
        </>
      )}
    </section>
  );

  const inboxCard = needsAttention || otherRunItems.length > 0 ? (
    <section className="mobile-workbench__card" data-mobile-card="inbox">
      <div className="mobile-workbench__card-head">
        <h2 className="mobile-workbench__card-title">{copy.mobileInboxTitle}</h2>
      </div>

      {snapshot ? openDecisions.map((decision) => (
        <DecisionCard key={decision.decision_id} snapshot={snapshot} decision={decision} locale={locale} busy={busyAction || isArchived}
          client={client} onAnswered={() => markAnswered(decision.decision_id)}
          onDecide={(choice, note) => void submitDecision(decision, choice, note)} />
      )) : null}

      {canRetry && runId && isRemoteSession ? (
        <a href={formatRoute(recoveryRoute(runId))}>{recoveryCopy[locale].desktop}</a>
      ) : canRetry && !isRemoteSession ? (
        <div className="mobile-workbench__decision" data-mobile-retry="true">
          <label className="mobile-workbench__metric-label">
            {copy.mobileModelLabel}
            <select
              className="mobile-workbench__select"
              aria-label={copy.mobileModelLabel}
              value={retryModel}
              onChange={(e) => setRetryModel(e.target.value)}
            >
              <option value="">{messages.guided.relay.failureRecovery.modelLabel}</option>
              {(handoff?.retry_models ?? []).map((opt) => {
                const spec = `${opt.provider}:${opt.model}`;
                return (
                  <option key={spec} value={spec}>
                    {`${formatProviderDisplay(opt.provider)} / ${opt.label || opt.model}`}
                  </option>
                );
              })}
            </select>
          </label>
          <input
            type="text"
            className="mobile-workbench__input"
            aria-label={copy.mobileRetryNote}
            placeholder={copy.mobileRetryNote}
            value={retryNote}
            onChange={(e) => setRetryNote(e.target.value)}
          />
          <Button size="sm" disabled={busyAction} data-mobile-retry-btn="true" onClick={() => void submitRetry()}>
            {copy.mobileRetryButton}
          </Button>
        </div>
      ) : null}

      {!needsAttention ? (
        <ul className="mobile-workbench__list">
          {otherRunItems.slice(0, 4).map((item) => (
            <li key={item.id} className="mobile-workbench__list-item">
              <Button size="sm" variant="ghost" onClick={() => onSelectRun(item.run_id)}>
                <MarkdownInline text={`${item.run_id.slice(-8)} · ${item.message || item.title}`} locale={locale} disableLinks />
              </Button>
            </li>
          ))}
        </ul>
      ) : null}
    </section>
  ) : null;

  return (
    <main className="mobile-workbench" data-mobile-workbench="true" data-run-id={runId || undefined}>
      {/* Always mounted, so a screen reader announces the text when it appears. */}
      <div className="mobile-workbench__connection" data-field="mobile-reconnecting" role="status">
        {reconnecting ? copy.mobileReconnecting : null}
      </div>
      <header className="mobile-workbench__header">
        <span className="mobile-workbench__brand">
          <BrandMark size={22} />
          <span>VibeBaton</span>
        </span>
        <div className="mobile-workbench__header-actions">
          <Button size="sm" variant="ghost" onClick={() => onChangeLocale(locale === 'en' ? 'zh' : 'en')}>
            {locale === 'en' ? '中文' : 'EN'}
          </Button>
          {!isRemoteSession ? (
            <Button size="sm" variant="outline" onClick={onOpenSettings}>
              {copy.mobileDesktopSettings}
            </Button>
          ) : (
            <Button size="sm" variant="outline" data-mobile-signout="true" onClick={() => void onSignOut()}>
              {copy.mobileSignOut}
            </Button>
          )}
        </div>
        {recentRuns.length > 0 ? (
          <select
            className="mobile-workbench__run-select"
            aria-label={copy.mobileRunSelect}
            value={runId}
            onChange={(e) => onSelectRun(e.target.value)}
          >
            {runId ? null : <option value="">-</option>}
            {recentRuns.map((item) => {
              const state = item.id === runId && displayedStatus ? displayedStatus : item.status;
              const archived = item.id === runId ? isArchived : item.archived_at != null;
              return <option key={item.id} value={item.id}>{`${item.id} (${inspector.runStatuses[state] ?? state})`}
                {archived ? ` · ${messages.guided.inbox.archived}` : ''}</option>;
            })}
          </select>
        ) : null}
      </header>

      {/* Whatever waits on the reader comes before the run's figures. */}
      {needsAttention ? inboxCard : null}
      {statusCard}
      {needsAttention ? null : inboxCard}

      {signOffVisible ? null : progressCard}

      {/* Card 4: Sign-Off & Risk-Sorted Single-Column Diff */}
      {signOffVisible ? (
        <section className="mobile-workbench__card" data-mobile-card="signoff">
          <div className="mobile-workbench__card-head">
            <h2 className="mobile-workbench__card-title">{copy.mobileSignOffTitle}</h2>
          </div>

          {targetInfo ? (
            <div className="mobile-workbench__metrics" data-field="mobile-merge-target">
              {([
                ['mobile-merge-project', copy.mobileMergeProject, targetInfo.project],
                ['mobile-merge-branch', copy.mobileMergeBranch, branch ?? messages.guided.relay.unknown],
                ['mobile-merge-sha', copy.mobileMergeCommit, candidate ? candidate.slice(0, 8) : messages.guided.relay.unknown],
              ] as const).map(([field, label, value]) => (
                <div key={field} className="mobile-workbench__metric">
                  <div className="mobile-workbench__metric-label">{label}</div>
                  <div className="mobile-workbench__metric-val" data-field={field}>{value}</div>
                </div>
              ))}
            </div>
          ) : null}

          {targetError ? (
            <div className="mobile-workbench__decision" data-field="mobile-target-error">
              <p className="mobile-workbench__notice">{copy.mobileMergeLoadFailed}</p>
              <Button size="sm" variant="outline" data-mobile-target-retry="true"
                onClick={() => { setMergeTarget(null); setMergeTargetAttempt((n) => n + 1); }}>
                {copy.mobileMergeRetry}
              </Button>
            </div>
          ) : null}

          {targetInfo && !targetReady ? <p className="mobile-workbench__notice" data-field="mobile-target-unknown">{copy.mobileMergeUnknown}</p> : null}

          {evidence === 'error' ? (
            <div className="mobile-workbench__decision" data-field="mobile-evidence-error">
              <p className="mobile-workbench__notice" role="alert">{messages.guided.m3.signOff.outcome.evidenceUnavailable}</p>
              <Button size="sm" variant="outline" data-mobile-evidence-retry="true"
                onClick={() => setEvidenceAttempt(n => n + 1)}>{copy.mobileMergeRetry}</Button>
            </div>
          ) : gates.length > 0 ? (
            <ul className="mobile-workbench__list" data-field="mobile-gates">
              {gates.map(({ receipt, label, suffix }) => (
                <li key={receipt.event_id} className="mobile-workbench__list-item mobile-workbench__diff-head">
                  <span><span className="mobile-workbench__metric-label">{receipt.target_id}</span> {receipt.command}</span>
                  <span className="mobile-workbench__gate-badge" data-status={suffix}>{label}</span>
                </li>
              ))}
            </ul>
          ) : null}

          {diffUnavailable ? (
            <p className="mobile-workbench__notice">{copy.mobileDiffUnavailable}</p>
          ) : diffFiles.length > 0 ? (
            <div>
              <div className="mobile-workbench__metric-label">{copy.mobileDiffHeading(diffFiles.length)}</div>
              <ul className="mobile-workbench__list" data-field="mobile-diff-list">
                {diffFiles.map((file) => {
                  const full = loadedFileDiff[file.path] ?? file;
                  const open = expandedFile === file.path;
                  const reasons = (file.reasons ?? []).map((reason) => reasonLabel(reason, reasonCopy, titles)).join(' · ');
                  return (
                    <li key={file.path} className="mobile-workbench__diff-file" data-diff-path={file.path}>
                      <div className="mobile-workbench__diff-head">
                        <code>{file.path}</code>
                        <span className="mobile-workbench__diff-stats">{`+${file.additions} -${file.deletions}`}</span>
                      </div>
                      <div className="mobile-workbench__diff-head">
                        <span className="mobile-workbench__metric-label">{reasons}</span>
                        <Button size="sm" variant="ghost" aria-expanded={open} onClick={() => void toggleFileDiff(file)}>
                          {open ? copy.mobileHideDiff : copy.mobileShowDiff}
                        </Button>
                      </div>
                      {open && full.hunks && full.hunks.length > 0 ? (
                        <pre className="mobile-workbench__diff-hunk">
                          {full.hunks.flatMap((h, hIdx) =>
                            h.lines.map((ln, lIdx) => (
                              <span
                                key={`${hIdx}-${lIdx}`}
                                className={
                                  ln.type === 'add'
                                    ? 'mobile-workbench__diff-line-add'
                                    : ln.type === 'del'
                                      ? 'mobile-workbench__diff-line-del'
                                      : undefined
                                }
                              >
                                {`${ln.type === 'add' ? '+' : ln.type === 'del' ? '-' : ' '}${ln.text}\n`}
                              </span>
                            )),
                          )}
                        </pre>
                      ) : null}
                    </li>
                  );
                })}
              </ul>
            </div>
          ) : null}

          {isArchived || update ? null : status === 'READY_FOR_FINAL_GATE' ? (
            <>
              <textarea
                className="mobile-workbench__textarea"
                rows={2}
                aria-label={copy.mobileRevisePlaceholder}
                placeholder={copy.mobileRevisePlaceholder}
                value={reviseNote}
                onChange={(e) => setReviseNote(e.target.value)}
              />
              {remoteFinalizeBlocked ? (
                <p className="mobile-workbench__notice" data-field="remote-finalize-guard">
                  {copy.mobileRemoteFinalizeDisabled}
                </p>
              ) : null}
              {approvalRunning ? (
                <p className="mobile-workbench__notice" data-field="mobile-approval-progress" role="status">
                  {approval.gate ? progress.gating(approval.gate.index, approval.gate.total) : progress.integrating}
                </p>
              ) : targetChanged ? (
                <p className="mobile-workbench__notice" data-field="mobile-target-drift" role="alert">{copy.mobileMergeDrifted}</p>
              ) : mergeFailure ? <MergeFailure error={mergeFailure} locale={locale} />
                : approval?.state === 'interrupted' ? (
                  <p className="mobile-workbench__notice" data-field="mobile-approval-interrupted" role="alert">{progress.interrupted}</p>
                ) : null}
              <div className="mobile-workbench__actions">
                <Button
                  size="sm"
                  disabled={!canApprove}
                  data-mobile-approve-merge="true"
                  onClick={() => { if (branch && candidate) setConfirming({ branch, sha: candidate }); }}
                >
                  {branch ? copy.mobileApproveMergeInto(branch) : copy.mobileApproveMerge}
                </Button>
                <Button
                  size="sm"
                  variant="outline"
                  disabled={!canFinalize || !reviseNote.trim()}
                  data-mobile-revise="true"
                  onClick={() => void submitFinalize('revise')}
                >
                  {copy.mobileReviseButton}
                </Button>
              </div>
            </>
          ) : <p className="mobile-workbench__notice" data-field="mobile-merged" role="status">{messages.guided.m3.signOff.merged}</p>}
        </section>
      ) : null}

      {/* 验收时先看签收，再看过程。 */}
      {signOffVisible ? progressCard : null}

      <Modal open={canConfirm} title={confirming ? copy.mobileMergeConfirmTitle(confirming.branch) : ''}
        onClose={() => setConfirming(null)}>
        {confirming ? (
          <div className="mobile-workbench__confirm" data-field="mobile-merge-confirm">
            <p>{copy.mobileMergeConfirmBody(confirming.branch)}</p>
            <div className="mobile-workbench__metrics">
              <div className="mobile-workbench__metric">
                <div className="mobile-workbench__metric-label">{copy.mobileMergeBranch}</div>
                <div className="mobile-workbench__metric-val">{confirming.branch}</div>
              </div>
              <div className="mobile-workbench__metric">
                <div className="mobile-workbench__metric-label">{copy.mobileMergeCommit}</div>
                <div className="mobile-workbench__metric-val">{confirming.sha.slice(0, 8)}</div>
              </div>
            </div>
            <div className="mobile-workbench__actions">
              <Button onClick={() => setConfirming(null)}>{copy.mobileMergeCancel}</Button>
              <Button variant="default" data-mobile-confirm-merge="true"
                onClick={() => { setConfirming(null); void submitFinalize('approve', confirming.sha); }}>
                {copy.mobileMergeConfirm}
              </Button>
            </div>
          </div>
        ) : null}
      </Modal>
    </main>
  );
}
