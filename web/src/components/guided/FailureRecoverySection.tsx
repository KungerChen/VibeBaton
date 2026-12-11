import { useCallback, useEffect, useId, useRef, useState } from 'react';
import type { RetryModelOption, RunHandoffInfo, RunHandoffResponse } from '../../api/diagnosis';
import { MESSAGES, type Locale } from '../../i18n/messages';
import { formatProviderDisplay } from '../../i18n/presets';
import type { FailureDiagnosisBinding } from './FailureDiagnosisSummary';
import { createLaunchRequestId } from './useGuidedSession';
import './FailureDiagnosis.css';

export interface FailureRecoverySectionProps {
  runId: string;
  locale: Locale;
  blocked: boolean;
  diagnosis?: FailureDiagnosisBinding;
}

type RecoveryCopy = (typeof MESSAGES)[Locale]['guided']['relay']['failureRecovery'];
type RecoveryError = keyof RecoveryCopy['errors'];
type RecoveryAction = 'retry' | 'prepare' | 'return';
type CopyField = 'handoff-path' | 'handoff-branch';
type Snapshot = { data: RunHandoffResponse; open: boolean };
type RetryDraft = { model: string; effort: string; note: string; key: string };

const RETURN_REFRESH_ERRORS: ReadonlySet<RecoveryError> = new Set([
  'WORKTREE_DIRTY', 'NO_HANDOFF_COMMIT', 'INVALID_HANDOFF_BASE', 'RUN_NOT_FAILED', 'RUN_BUSY',
]);

function modelId(option: RetryModelOption): string {
  return `${option.provider}:${option.model}`;
}

function updatedSnapshot(previous: Snapshot | null, data: RunHandoffResponse): Snapshot {
  const sameRun = previous?.data.run_id === data.run_id ? previous : null;
  const before = sameRun?.data.handoff;
  const handoff = data.handoff;
  // Preserve manual toggles until a refresh detects new local work.
  const open = !!handoff && (before
    ? !!sameRun?.open
      || (handoff.dirty && !before.dirty)
      || (handoff.ahead_commits > 0 && before.ahead_commits === 0)
      || (!handoff.worktree_exists && before.worktree_exists)
    : handoff.dirty || handoff.ahead_commits > 0 || !handoff.worktree_exists);
  return { data, open };
}

function handoffStatus(handoff: RunHandoffInfo, copy: RecoveryCopy['status']): string {
  if (!handoff.valid_base) return copy.invalidBase;
  if (handoff.dirty) return copy.dirty(handoff.dirty_files.length);
  if (handoff.ahead_commits > 0) return copy.ahead(handoff.ahead_commits);
  return copy.awaitingCommit;
}

function recoveryError(failure: unknown, action: RecoveryAction, copy: RecoveryCopy): RecoveryError {
  const code = typeof failure === 'object' && failure !== null && 'code' in failure && typeof failure.code === 'string'
    ? failure.code.toUpperCase() : undefined;
  if (code && Object.hasOwn(copy.errors, code)) return code as RecoveryError;
  const status = typeof failure === 'object' && failure !== null && 'status' in failure && typeof failure.status === 'number'
    ? failure.status : undefined;
  if (status === 400) return 'INVALID_INPUT';
  if (status === 409) return 'RUN_BUSY';
  return action === 'retry' ? 'PROVIDER_NOT_READY' : 'HANDOFF_UNAVAILABLE';
}

export function FailureRecoverySection({ runId, locale, blocked, diagnosis }: FailureRecoverySectionProps) {
  const copy = MESSAGES[locale].guided.relay.failureRecovery;
  const client = diagnosis?.client;
  const enabled = typeof client?.getRunHandoff === 'function';
  const confirmTitle = useId();
  const [snapshot, setSnapshot] = useState<Snapshot | null>(null);
  const [draft, setDraft] = useState<RetryDraft | null>(null);
  const [reviewNote, setReviewNote] = useState('');
  const [submitting, setSubmitting] = useState<RecoveryAction | null>(null);
  const [retryError, setRetryError] = useState<RecoveryError>();
  const [handoffError, setHandoffError] = useState<RecoveryError>();
  const [copied, setCopied] = useState<Partial<Record<CopyField, string>>>({});
  const latestRead = useRef(0);
  const submitPending = useRef(false);
  const lastReturn = useRef<{ note: string; key: string }>(undefined);

  const refresh = useCallback(async () => {
    if (typeof client?.getRunHandoff !== 'function') return;
    const request = ++latestRead.current;
    try {
      const data = await client.getRunHandoff(runId);
      if (request === latestRead.current) setSnapshot((previous) => updatedSnapshot(previous, data));
    } catch {
      // Keep the last readable status when a background refresh fails.
    }
  }, [client, runId]);

  useEffect(() => {
    void refresh();
    return () => { ++latestRead.current; };
  }, [refresh, diagnosis?.refreshKey]);

  useEffect(() => {
    if (!enabled || typeof window === 'undefined' || typeof window.addEventListener !== 'function') return;
    const target = window;
    const onFocus = () => { void refresh(); };
    target.addEventListener('focus', onFocus);
    return () => target.removeEventListener?.('focus', onFocus);
  }, [enabled, refresh]);

  const visible = snapshot?.data.run_id === runId ? snapshot : null;
  if (!diagnosis || !enabled || !visible) return null;
  const { handoff, retry_models: models, failed_models: failedModels } = visible.data;
  if (!handoff && !models.length && !handoffError) return null;

  const failed = new Set(failedModels.map((target) => target.split('@', 1)[0]));
  const preferred = models.find((option) => !failed.has(modelId(option))) ?? models[0];
  const selected = models.find((option) => modelId(option) === draft?.model);
  const draftEffort = draft?.effort ?? '';
  const efforts = selected?.efforts ?? [];
  const effort = efforts.includes(draftEffort) ? draftEffort : selected?.default_effort ?? '';
  const postHandoff = client?.postRunHandoff;

  async function submit(action: RecoveryAction, perform: () => Promise<void>) {
    if (blocked || submitPending.current) return;
    submitPending.current = true;
    setSubmitting(action);
    const setError = action === 'retry' ? setRetryError : setHandoffError;
    setError(undefined);
    try {
      await perform();
    } catch (failure) {
      const error = recoveryError(failure, action, copy);
      setError(error);
      if (action === 'return' && RETURN_REFRESH_ERRORS.has(error)) await refresh();
    } finally {
      submitPending.current = false;
      setSubmitting(null);
    }
  }

  function openRetry() {
    if (blocked || !preferred) return;
    setRetryError(undefined);
    setDraft({ model: modelId(preferred), effort: preferred.default_effort, note: '', key: createLaunchRequestId() });
  }

  function retry() {
    if (!draft || !selected || !diagnosis) return;
    void submit('retry', async () => {
      const note = draft.note.trim();
      const retry_model = `${modelId(selected)}${effort && efforts.length ? `@${effort}` : ''}`;
      await diagnosis.client.retryRun(runId, {
        retry_model, ...(note ? { note, note_source: 'human' } : {}), idempotency_key: draft.key,
      });
      setDraft(null);
      diagnosis.onRetried();
    });
  }

  function prepare() {
    if (!postHandoff) return;
    void submit('prepare', async () => {
      const result = await postHandoff.call(client, runId, { action: 'prepare' });
      if ('handoff' in result) {
        ++latestRead.current;
        setSnapshot((previous) => previous?.data.run_id === result.run_id
          ? updatedSnapshot(previous, { ...previous.data, handoff: result.handoff }) : previous);
      }
    });
  }

  function handBack() {
    if (!postHandoff || !handoff?.can_return || !diagnosis) return;
    void submit('return', async () => {
      const note = reviewNote.trim();
      if (lastReturn.current?.note !== note) lastReturn.current = { note, key: createLaunchRequestId() };
      await postHandoff.call(client, runId, {
        action: 'return', ...(note ? { note } : {}), idempotency_key: lastReturn.current.key,
      });
      diagnosis.onRetried();
    });
  }

  async function copyField(field: CopyField, value: string) {
    if (typeof navigator === 'undefined' || !navigator.clipboard?.writeText) return;
    try {
      await navigator.clipboard.writeText(value);
      setCopied((previous) => ({ ...previous, [field]: value }));
    } catch {
      // Keep the selectable text and the copy button available.
    }
  }

  function worktreeField(field: CopyField, label: string, value: string) {
    return (
      <div className="failure-recovery__worktree-field">
        <span>{label}</span>
        <div className="failure-recovery__actions">
          <code data-field={field}>{value}</code>
          <button type="button" className="context-drawer__button" onClick={() => void copyField(field, value)}>
            {copied[field] === value ? copy.copied : copy.copy}
          </button>
        </div>
      </div>
    );
  }

  return (
    <div className="failure-recovery">
      {preferred && (draft ? (
        <div className="failure-recovery__confirm" data-confirm-open="retry_with_model" role="group" aria-labelledby={confirmTitle}>
          <p className="failure-diagnosis__confirm-title" id={confirmTitle}>{copy.confirmTitle}</p>
          <label className="context-drawer__field">
            {copy.modelLabel}
            <select className="context-drawer__select" data-field="retry-model-select" value={selected ? modelId(selected) : ''} disabled={!!submitting}
              onChange={(event) => {
                const option = models.find((item) => modelId(item) === event.currentTarget.value);
                if (option) setDraft({ ...draft, model: modelId(option), effort: option.default_effort });
              }}>
              {!selected && <option value="" disabled>{copy.modelLabel}</option>}
              {models.map((option) => (
                <option key={modelId(option)} value={modelId(option)}>
                  {formatProviderDisplay(option.provider)} / {option.label}{failed.has(modelId(option)) ? copy.failedSuffix : ''}
                </option>
              ))}
            </select>
          </label>
          <label className="context-drawer__field">
            {copy.effortLabel}
            <select className="context-drawer__select" data-field="retry-effort-select" disabled={!!submitting || !efforts.length}
              value={efforts.length ? effort : ''} onChange={(event) => setDraft({ ...draft, effort: event.currentTarget.value })}>
              {efforts.length ? efforts.map((level) => <option key={level} value={level}>{level}</option>) : <option value="">-</option>}
            </select>
          </label>
          <label className="context-drawer__field">
            {copy.modelNoteLabel}
            <textarea className="run-decision__note" maxLength={4000} value={draft.note} disabled={!!submitting}
              onChange={(event) => setDraft({ ...draft, note: event.currentTarget.value })} />
          </label>
          <p className="failure-diagnosis__caveat">{copy.scopeNote}</p>
          {retryError && <p className="failure-diagnosis__error" role="alert">{copy.errors[retryError]}</p>}
          <div className="failure-recovery__actions">
            <button type="button" className="context-drawer__button" data-action="submit_retry_with_model"
              disabled={blocked || !!submitting || !selected} onClick={retry}>{copy.submitRetry}</button>
            <button type="button" className="context-drawer__button" disabled={submitting === 'retry'}
              onClick={() => setDraft(null)}>{copy.cancel}</button>
          </div>
        </div>
      ) : (
        <div className="failure-recovery__actions">
          <button type="button" className="context-drawer__button" data-action="open_retry_with_model"
            disabled={blocked} onClick={openRetry}>{copy.retryWithModel}</button>
        </div>
      ))}
      {handoff && (
        <details className="failure-recovery__takeover" data-takeover="true" open={visible.open}
          onToggle={(event) => {
            const open = event.currentTarget.open;
            setSnapshot((previous) => previous && previous.open !== open ? { ...previous, open } : previous);
          }}>
          <summary>{copy.manualTakeover}</summary>
          <div className="failure-recovery__takeover-body">
            {handoff.worktree_exists && worktreeField('handoff-path', copy.worktreePath, handoff.worktree_path)}
            {handoff.worktree_exists ? worktreeField('handoff-branch', copy.milestoneBranch, handoff.branch_name) : (
              <div className="failure-recovery__worktree-field">
                <span>{copy.milestoneBranch}</span>
                <code data-field="handoff-branch">{handoff.branch_name}</code>
              </div>
            )}
            {handoff.worktree_exists ? (
              <>
                <p className="failure-diagnosis__status" data-field="handoff-status">{handoffStatus(handoff, copy.status)}</p>
                <label className="context-drawer__field">
                  {copy.reviewNoteLabel}
                  <textarea className="run-decision__note" maxLength={4000} value={reviewNote} disabled={submitting === 'return'}
                    onChange={(event) => setReviewNote(event.currentTarget.value)} />
                </label>
                <div className="failure-recovery__actions">
                  <button type="button" className="context-drawer__button" data-action="handoff_refresh"
                    onClick={() => void refresh()}>{copy.refresh}</button>
                  <button type="button" className="context-drawer__button" data-action="handoff_return"
                    disabled={blocked || !!submitting || !handoff.can_return || !postHandoff}
                    onClick={handBack}>{copy.handBack}</button>
                </div>
              </>
            ) : (
              <>
                <p className="failure-diagnosis__status">{copy.noWorktreeHint}</p>
                <div className="failure-recovery__actions">
                  <button type="button" className="context-drawer__button" data-action="handoff_prepare"
                    disabled={blocked || !!submitting || !postHandoff}
                    onClick={prepare}>{submitting === 'prepare' ? copy.preparing : copy.prepare}</button>
                </div>
              </>
            )}
            {handoffError && <p className="failure-diagnosis__error" role="alert">{copy.errors[handoffError]}</p>}
          </div>
        </details>
      )}
      {!handoff && handoffError && <p className="failure-diagnosis__error" role="alert">{copy.errors[handoffError]}</p>}
    </div>
  );
}
