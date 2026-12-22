import { formatRoute } from '../../lib/hashRoute';
import { recoveryCopy, recoveryRoute } from './recoveryCopy';
import './MobileWorkbench.css';
import { useEffect, useRef, useState } from 'react';
import {
  ApiError,
  type BatonApiClient, type GateReceipt, type InboxItem, type LiveOutputChunk, type MergeTargetInfo,
  type OpenDecision, type RunApprovalResponse, type RunDiffFile, type RunDiffResponse, type RunEvidenceResponse,
} from '../../api/client';
import type { RunHandoffResponse } from '../../api/diagnosis';
import { computeLiveSeconds, formatDurationSec, isRunStatusActive } from '../../engine/liveClock';
import { formatBlockedScope } from '../../i18n/blockedScope';
import { formatLiveEventMessage } from '../../i18n/liveEvents';
import { MESSAGES, type Locale } from '../../i18n/messages';
import { formatProviderDisplay } from '../../i18n/presets';
import type { RunAction } from '../../state/runStore';
import type { LiveRunSnapshot, RunListItem } from '../../types/graph';
import { formatReportedUsd } from '../inspector/billingFormat';
import { BrandMark } from '../ui/BrandMark';
import { Button } from '../ui/button';
import { MarkdownAuto } from '../ui/MarkdownAuto';
import { MarkdownInline } from '../ui/MarkdownView';
import { QuotaStatusSection } from './QuotaStatus';

export interface MobileWorkbenchProps {
  client: BatonApiClient;
  locale: Locale;
  snapshot: LiveRunSnapshot | null;
  recentRuns: readonly RunListItem[];
  inboxItems: readonly InboxItem[];
  liveNowSec: number;
  controlsBusy: boolean;
  isRemoteSession: boolean;
  allowRemoteFinalize: boolean;
  onChangeLocale: (locale: Locale) => void;
  onSelectRun: (runId: string) => void;
  onChangeRun: (runId: string, action: RunAction) => Promise<boolean>;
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

/** Single-column 4-card mobile workbench for narrow viewports (< 640px). */
export function MobileWorkbench({
  client,
  locale,
  snapshot,
  recentRuns,
  inboxItems,
  liveNowSec,
  controlsBusy,
  isRemoteSession,
  allowRemoteFinalize,
  onChangeLocale,
  onSelectRun,
  onChangeRun,
  onOpenSettings,
  onSignOut,
  onToast,
}: MobileWorkbenchProps) {
  const messages = MESSAGES[locale];
  const copy = messages.guided.remoteAccess;
  const inspector = messages.inspector;

  const runId = typeof snapshot?.run?.id === 'string' ? snapshot.run.id : '';
  const status = typeof snapshot?.run?.status === 'string' ? snapshot.run.status : '';
  const isActive = isRunStatusActive(status);
  const telemetry = snapshot?.telemetry ?? null;
  const serverNow = telemetry?.server_now;
  const elapsed = computeLiveSeconds(telemetry?.elapsed_sec ?? 0, serverNow, isActive && Number.isFinite(serverNow), liveNowSec);
  const doneCount = snapshot?.tasks.filter((t) => t.status === 'PASSED').length ?? 0;
  const totalCount = snapshot?.tasks.length ?? 0;
  const openDecisions = readOpenDecisions(snapshot);

  const [decisionNote, setDecisionNote] = useState('');
  const [retryModel, setRetryModel] = useState('');
  const [retryNote, setRetryNote] = useState('');
  const [reviseNote, setReviseNote] = useState('');
  const [busyAction, setBusyAction] = useState(false);

  const [handoff, setHandoff] = useState<RunHandoffResponse | null>(null);
  const [liveOutput, setLiveOutput] = useState<LiveOutputChunk | null>(null);
  const [evidence, setEvidence] = useState<RunEvidenceResponse | null>(null);
  const [approval, setApproval] = useState<RunApprovalResponse['approval']>(null);
  const [mergeTarget, setMergeTarget] = useState<{ runId: string; info: MergeTargetInfo | 'error' } | null>(null);
  const [mergeTargetAttempt, setMergeTargetAttempt] = useState(0);
  const [targetDrift, setTargetDrift] = useState<string | null>(null);
  const [diff, setDiff] = useState<RunDiffResponse | null>(null);
  const [diffUnavailable, setDiffUnavailable] = useState(false);
  const [expandedFile, setExpandedFile] = useState<string | null>(null);
  const [loadedFileDiff, setLoadedFileDiff] = useState<Record<string, RunDiffFile>>({});

  useEffect(() => {
    setExpandedFile(null);
    setDiff(null);
    setDiffUnavailable(false);
    setEvidence(null);
    setApproval(null);
    setMergeTarget(null);
    setTargetDrift(null);
    setHandoff(null);
    setLiveOutput(null);
  }, [runId]);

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
      if (res.retry_models.length > 0 && !retryModel) {
        const first = res.retry_models[0];
        setRetryModel(`${first.provider}:${first.model}`);
      }
    }).catch(() => {});
    return () => { active = false; };
  }, [runId, status, client, isRemoteSession]);

  const targetId = activeLiveTarget(snapshot);
  const eventCount = snapshot?.events.length ?? 0;
  useEffect(() => {
    if (!runId || typeof client.getRunLiveOutput !== 'function') return;
    let active = true;
    const fetchTail = () => {
      void client.getRunLiveOutput(runId, { ...(targetId ? { target: targetId } : {}), offset: 0 })
        .then((chunk) => { if (active) setLiveOutput(chunk); })
        .catch(() => {});
    };
    fetchTail();
    if (!isActive) return () => { active = false; };
    const timer = setInterval(fetchTail, 3000);
    return () => { active = false; clearInterval(timer); };
  }, [runId, targetId, isActive, eventCount, client]);

  useEffect(() => {
    if (!runId || !signOffVisible) return;
    let active = true;
    if (typeof client.getRunEvidence === 'function') {
      void client.getRunEvidence(runId).then((res) => { if (active) setEvidence(res); }).catch(() => {});
    }
    if (typeof client.getRunApproval === 'function') {
      void client.getRunApproval(runId).then((res) => { if (active) setApproval(res.approval); }).catch(() => {});
    }
    if (typeof client.getRunDiff === 'function') {
      void client.getRunDiff(runId)
        .then((res) => { if (active) { setDiff(res); setDiffUnavailable(false); } })
        .catch(() => { if (active) setDiffUnavailable(true); });
    }
    return () => { active = false; };
  }, [runId, signOffVisible, client]);

  useEffect(() => {
    if (!runId || !signOffVisible) return;
    let active = true;
    const requestedRunId = runId;
    void client.getMergeTarget(requestedRunId).then(
      (info) => { if (active) setMergeTarget({ runId: requestedRunId, info }); },
      () => { if (active) setMergeTarget({ runId: requestedRunId, info: 'error' }); },
    );
    return () => { active = false; };
  }, [runId, signOffVisible, client, mergeTargetAttempt]);

  const currentTarget = mergeTarget?.runId === runId ? mergeTarget.info : null;
  const targetInfo = currentTarget && currentTarget !== 'error' ? currentTarget : null;
  const targetError = currentTarget === 'error';
  const branch = targetInfo?.base_ref?.trim() || null;
  const candidate = targetInfo?.merge_sha?.trim() || null;
  const targetReady = Boolean(branch && candidate);
  const remoteFinalizeBlocked = isRemoteSession && !allowRemoteFinalize;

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

  async function submitDecision(decision: 'approve' | 'reject', taskId?: string) {
    if (!runId || busyAction) return;
    setBusyAction(true);
    try {
      if (taskId && typeof client.resolveRunTask === 'function') {
        await client.resolveRunTask(runId, { taskId, choice: decision, note: decisionNote.trim() });
      } else {
        await client.resolveRun(runId, { decision, note: decisionNote.trim() || undefined });
      }
      setDecisionNote('');
    } catch (err) {
      onToast(err instanceof Error ? err.message : String(err), 'err');
    } finally {
      setBusyAction(false);
    }
  }

  async function submitRetry() {
    if (isRemoteSession || !runId || busyAction) return;
    setBusyAction(true);
    try {
      await client.retryRun(runId, {
        ...(retryModel ? { retry_model: retryModel } : {}),
        ...(retryNote.trim() ? { note: retryNote.trim() } : {}),
      });
      setRetryNote('');
    } catch (err) {
      onToast(err instanceof Error ? err.message : String(err), 'err');
    } finally {
      setBusyAction(false);
    }
  }

  async function submitFinalize(action: 'approve' | 'revise') {
    if (!runId || busyAction) return;
    if (action === 'revise' && !reviseNote.trim()) return;
    const reviewedSha = action === 'approve' ? candidate : null;
    if (action === 'approve') {
      if (!reviewedSha || remoteFinalizeBlocked) return;
      setTargetDrift(null);
    }
    setBusyAction(true);
    try {
      await client.finalizeRun(runId, {
        action,
        note: reviseNote.trim(),
        ...(reviewedSha ? { background: true, reviewed_merge_sha: reviewedSha } : {}),
      });
      if (action === 'revise') setReviseNote('');
      if (action === 'approve' && typeof client.getRunApproval === 'function') {
        const latest = await client.getRunApproval(runId).catch(() => null);
        if (latest) setApproval(latest.approval);
      }
    } catch (err) {
      if (action === 'approve' && err instanceof ApiError && err.status === 409) {
        setTargetDrift(runId);
        setMergeTarget(null);
        setMergeTargetAttempt((n) => n + 1);
        return;
      }
      onToast(err instanceof Error ? err.message : String(err), 'err');
    } finally {
      setBusyAction(false);
    }
  }

  const outputTailLines = liveOutput?.text
    ? liveOutput.text.trimEnd().split(/\r?\n/).slice(-60).join('\n')
    : '';
  const recentEvents = snapshot ? [...snapshot.events].slice(-8).reverse() : [];
  const gates = collectEvidenceGates(evidence);
  const diffFiles = diff?.files ?? [];

  return (
    <main className="mobile-workbench" data-mobile-workbench="true" data-run-id={runId || undefined}>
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
            aria-label={messages.guided.relay.overview.title}
            value={runId}
            onChange={(e) => onSelectRun(e.target.value)}
          >
            {recentRuns.map((item) => (
              <option key={item.id} value={item.id}>
                {`${item.id} (${inspector.runStatuses[item.status] ?? item.status})`}
              </option>
            ))}
          </select>
        ) : null}
      </header>

      {/* Card 1: Run Status + Quotas + Pause/Resume */}
      <section className="mobile-workbench__card" data-mobile-card="status">
        <div className="mobile-workbench__card-head">
          <h2 className="mobile-workbench__card-title">{copy.mobileStatusTitle}</h2>
          {status ? (
            <span className="mobile-workbench__status-pill" data-status={status}>
              {inspector.runStatuses[status] ?? status}
            </span>
          ) : null}
        </div>
        {!snapshot ? (
          <p className="mobile-workbench__notice">{copy.mobileNoActiveRun}</p>
        ) : (
          <>
            <div className="mobile-workbench__metrics">
              <div className="mobile-workbench__metric">
                <div className="mobile-workbench__metric-label">{copy.mobileStatusTitle}</div>
                <div className="mobile-workbench__metric-val">
                  {messages.guided.relay.overview.tasksDone(doneCount, totalCount)}
                </div>
              </div>
              <div className="mobile-workbench__metric">
                <div className="mobile-workbench__metric-label">{inspector.totalElapsed('')}</div>
                <div className="mobile-workbench__metric-val">{formatDurationSec(elapsed, locale, isActive)}</div>
              </div>
              <div className="mobile-workbench__metric">
                <div className="mobile-workbench__metric-label">{inspector.billingTitle}</div>
                <div className="mobile-workbench__metric-val">
                  {formatReportedUsd(telemetry?.billing?.total_cost_usd, locale)}
                </div>
              </div>
              <div className="mobile-workbench__metric">
                <div className="mobile-workbench__metric-label">{messages.guided.relay.overview.title}</div>
                <div className="mobile-workbench__metric-val">{runId.slice(-8)}</div>
              </div>
            </div>
            <QuotaStatusSection locale={locale} quotas={snapshot.quotas} nowSec={liveNowSec} />
            {runId && (status === 'RUNNING' || status === 'PAUSED') ? (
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

      {/* Card 2: Action Inbox & Failure Retry */}
      {(openDecisions.length > 0 || status === 'FAILED' || inboxItems.length > 0) ? (
        <section className="mobile-workbench__card" data-mobile-card="inbox">
          <div className="mobile-workbench__card-head">
            <h2 className="mobile-workbench__card-title">{copy.mobileInboxTitle}</h2>
          </div>

          {openDecisions.map((dec) => {
            const blocking = readDecisionBlocking(snapshot, dec.decision_id);
            const scopeText = blocking && (blocking.in_milestone + blocking.later_milestones + blocking.later_tasks) > 0
              ? messages.guided.blockedScope(
                blocking.in_milestone,
                blocking.later_milestones,
                blocking.later_tasks,
              )
              : null;
            const fallbackScope = blocking
              ? formatBlockedScope(
                { in_milestone: blocking.in_milestone, later_milestones: blocking.later_milestones, later_tasks: blocking.later_tasks },
                locale,
              )
              : null;
            return (
              <div key={dec.decision_id} className="mobile-workbench__decision" data-decision-id={dec.decision_id}>
                <MarkdownAuto
                  text={dec.reason || String(snapshot?.run?.human_prompt ?? dec.decision_kind)}
                  locale={locale}
                />
                {scopeText ? (
                  <div className="mobile-workbench__blocked-scope" data-field="blocked-scope">{scopeText}</div>
                ) : fallbackScope ? (
                  <div className="mobile-workbench__blocked-scope" data-field="blocked-scope">{fallbackScope}</div>
                ) : null}
                <input
                  type="text"
                  className="mobile-workbench__input"
                  placeholder={copy.mobileDecisionNote}
                  value={decisionNote}
                  onChange={(e) => setDecisionNote(e.target.value)}
                />
                <div className="mobile-workbench__actions">
                  <Button
                    size="sm"
                    disabled={busyAction}
                    data-mobile-decision="approve"
                    onClick={() => void submitDecision('approve', dec.task_id ?? undefined)}
                  >
                    {messages.guided.decision.submitApprove}
                  </Button>
                  <Button
                    size="sm"
                    variant="outline"
                    disabled={busyAction}
                    data-mobile-decision="reject"
                    onClick={() => void submitDecision('reject', dec.task_id ?? undefined)}
                  >
                    {messages.guided.decision.submitReject}
                  </Button>
                </div>
              </div>
            );
          })}

          {status === 'FAILED' && runId && isRemoteSession ? (
            <a href={formatRoute(recoveryRoute(runId))}>{recoveryCopy[locale].desktop}</a>
          ) : status === 'FAILED' && !isRemoteSession ? (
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
                placeholder={copy.mobileRetryNote}
                value={retryNote}
                onChange={(e) => setRetryNote(e.target.value)}
              />
              <Button size="sm" disabled={busyAction} data-mobile-retry-btn="true" onClick={() => void submitRetry()}>
                {copy.mobileRetryButton}
              </Button>
            </div>
          ) : null}

          {openDecisions.length === 0 && status !== 'FAILED' && inboxItems.length > 0 ? (
            <ul className="mobile-workbench__list">
              {inboxItems.slice(0, 4).map((item) => (
                <li key={item.id} className="mobile-workbench__list-item">
                  <Button size="sm" variant="ghost" onClick={() => onSelectRun(item.run_id)}>
                    <MarkdownInline text={`${item.run_id.slice(-8)} · ${item.message || item.title}`} locale={locale} disableLinks />
                  </Button>
                </li>
              ))}
            </ul>
          ) : null}
        </section>
      ) : null}

      {/* Card 3: Live Progress Stream & Events */}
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
              {recentEvents.map((ev, idx) => {
                const formatted = formatLiveEventMessage(
                  String(ev.kind ?? ''),
                  String(ev.message ?? ''),
                  locale,
                  typeof ev.payload_json === 'string' ? ev.payload_json : undefined,
                );
                return (
                  <li key={String(ev.id ?? idx)} className="mobile-workbench__list-item">
                    <MarkdownInline text={formatted.summary} locale={locale} />
                  </li>
                );
              })}
            </ul>
          </div>
        ) : null}
      </section>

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
                ['mobile-merge-run', copy.mobileMergeRun, targetInfo.run_id || runId],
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
          {targetDrift === runId ? <p className="mobile-workbench__notice" data-field="mobile-target-drift" role="status">{copy.mobileMergeDrifted}</p> : null}

          {gates.length > 0 ? (
            <ul className="mobile-workbench__list" data-field="mobile-gates">
              {gates.map((gate, i) => {
                const gateStatus = gate.environment_error ? 'error' : gate.passed ? 'pass' : 'fail';
                return (
                  <li key={`${gate.command}-${i}`} className="mobile-workbench__list-item mobile-workbench__diff-head">
                    <span>{gate.command}</span>
                    <span className="mobile-workbench__gate-badge" data-status={gateStatus}>
                      {gateStatus}
                    </span>
                  </li>
                );
              })}
            </ul>
          ) : null}

          {approval?.state === 'running' ? (
            <p className="mobile-workbench__notice" data-field="mobile-approval-progress">
              {approval.phase || 'Integrating & running gates...'}
            </p>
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
                  const reasonLabel = (file.reasons ?? []).map((r) => r.kind).join(', ');
                  return (
                    <li key={file.path} className="mobile-workbench__diff-file" data-diff-path={file.path}>
                      <div className="mobile-workbench__diff-head">
                        <code>{file.path}</code>
                        <span className="mobile-workbench__diff-stats">{`+${file.additions} -${file.deletions}`}</span>
                      </div>
                      <div className="mobile-workbench__diff-head">
                        <span className="mobile-workbench__metric-label">{reasonLabel}</span>
                        <Button size="sm" variant="ghost" onClick={() => void toggleFileDiff(file)}>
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

          {status === 'READY_FOR_FINAL_GATE' ? (
            <>
              <textarea
                className="mobile-workbench__textarea"
                rows={2}
                placeholder={copy.mobileRevisePlaceholder}
                value={reviseNote}
                onChange={(e) => setReviseNote(e.target.value)}
              />
              {remoteFinalizeBlocked ? (
                <p className="mobile-workbench__notice" data-field="remote-finalize-guard">
                  {copy.mobileRemoteFinalizeDisabled}
                </p>
              ) : null}
              <div className="mobile-workbench__actions">
                <Button
                  size="sm"
                  disabled={busyAction || remoteFinalizeBlocked || !targetReady || approval?.state === 'running'}
                  data-mobile-approve-merge="true"
                  onClick={() => void submitFinalize('approve')}
                >
                  {branch ? copy.mobileApproveMergeInto(branch) : copy.mobileApproveMerge}
                </Button>
                <Button
                  size="sm"
                  variant="outline"
                  disabled={busyAction || !reviseNote.trim()}
                  data-mobile-revise="true"
                  onClick={() => void submitFinalize('revise')}
                >
                  {copy.mobileReviseButton}
                </Button>
              </div>
            </>
          ) : null}
        </section>
      ) : null}
    </main>
  );
}
