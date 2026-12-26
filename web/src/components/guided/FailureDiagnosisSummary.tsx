import { lazy, Suspense, useEffect, useId, useLayoutEffect, useMemo, useRef, useState } from 'react';
import type { BatonApiClient } from '../../api/client';
import type { DiagnosisChatRequest, DiagnosisChatResult, RetryRunRequest, RunDiagnosisResponse, StartRunDiagnosisRequest } from '../../api/diagnosis';
import { formatDurationSec } from '../../engine/liveClock';
import { MESSAGES, type Locale } from '../../i18n/messages';
import { useExpressionStyle } from '../../lib/expressionStyle';
import { renderMarkdownAuto } from '../ui/MarkdownAuto';
import {
  currentDiagnosis, DEFAULT_GATE_TIMEOUT_SEC, diagnosisStatusText, failedTaskSummary, primaryFailureAction, retryRequestFor,
  type ConfirmedRetryAction, type FailureActionId, createRetryConfirmation,
} from './failureDiagnosis';
import { localizeGuidedError } from './guidedErrors';
import './FailureDiagnosis.css';

const FailureDiagnosisDialog = lazy(() => import('./FailureDiagnosisDialog').then(({ FailureDiagnosisDialog }) => ({ default: FailureDiagnosisDialog })));

export type FailureDiagnosisClient = Pick<
  BatonApiClient, 'getRunDiagnosis' | 'startRunDiagnosis' | 'sendDiagnosisChat' | 'retryRun' | 'getL0Models'
> & Partial<Pick<BatonApiClient, 'getRunHandoff' | 'postRunHandoff'>>;

/** What the failed-run panel needs to read and act on the run's diagnosis. */
export interface FailureDiagnosisBinding {
  client: FailureDiagnosisClient;
  /** Changes whenever the shown run's events do; a diagnosis finishing arrives through the run event stream. */
  refreshKey: unknown;
  /** Reads the shown run again after a confirmed retry. */
  onRetried(): void;
  /** Reserve this dialog's run controls until released, or return null if another action owns them. */
  beginRunChange?(): (() => void) | null;
}

type LoadState = {
  source: symbol; data: RunDiagnosisResponse | null; load: 'loading' | 'ready' | 'error'; refreshKey?: unknown; attempt?: number;
};

function chatId(data: RunDiagnosisResponse) {
  return data.selected_id ?? currentDiagnosis(data)?.diagnosis_id;
}

/** The run's diagnosis, read again whenever `refreshKey` changes; a failed read keeps the last good answer. */
export function useRunDiagnosis(client: Partial<FailureDiagnosisClient> | undefined, runId: string, refreshKey: unknown) {
  const source = useMemo(() => Symbol(runId), [client, runId]);
  const [state, setState] = useState<LoadState>({ source, data: null, load: 'loading' });
  const [attempt, setAttempt] = useState(0);
  const enabled = typeof client?.getRunDiagnosis === 'function';
  useEffect(() => {
    if (!enabled) return;
    let active = true;
    client.getRunDiagnosis!(runId).then(
      (data) => {
        if (active) setState(previous => {
          // The server appends to chat.jsonl before returning the POST. An older GET must not erase that turn.
          const prior = previous.source === source && previous.data;
          const keep = prior && chatId(prior) === chatId(data) && prior.chat.length > data.chat.length;
          return { source, data: keep ? { ...data, chat: prior.chat } : data, load: 'ready', refreshKey, attempt };
        });
      },
      () => { if (active) setState(previous => ({
        source, data: previous.source === source ? previous.data : null, load: 'error', refreshKey, attempt,
      })); },
    );
    return () => { active = false; };
  }, [client, enabled, runId, refreshKey, attempt, source]);
  const own = state.source === source ? state : { data: null, load: 'loading' as const };
  return {
    enabled,
    data: own.data,
    load: state.refreshKey !== refreshKey || state.attempt !== attempt ? 'loading' as const : own.load,
    reload: () => setAttempt((value) => value + 1),
    appendChat(request: DiagnosisChatRequest, result: DiagnosisChatResult) {
      // One-based turn numbers distinguish repeat questions. Read any missing earlier turns from the server.
      const offset = (result.turn - 1) * 2;
      if (offset > (own.data?.chat.length ?? 0)) {
        setAttempt(value => value + 1);
        return;
      }
      setState(previous => {
        const data = previous.data;
        if (previous.source !== source || !data || chatId(data) !== request.diagnosis_id
          || data.chat.length >= offset + 2) return previous;
        return { ...previous, data: { ...data, chat: [...data.chat.slice(0, offset),
          { role: 'user', content: request.message },
          { role: 'assistant', content: result.reply, model: result.responding_model },
        ] } };
      });
    },
  };
}

function errorCode(failure: unknown): string | undefined {
  const code = typeof failure === 'object' && failure !== null && 'code' in failure ? failure.code : undefined;
  return typeof code === 'string' ? code : undefined;
}

function errorText(failure: unknown, locale: Locale): string {
  const copy = MESSAGES[locale].guided.m3.diagnosis;
  const errors: Record<string, string> = copy.errors;
  const code = errorCode(failure);
  if (code && errors[code]) return errors[code];
  // A rejected option is a 400 with only the server's English reason; say so in the reader's language.
  const status = typeof failure === 'object' && failure !== null && 'status' in failure ? failure.status : undefined;
  if (status === 400 && !code) return copy.requestRejected(failure instanceof Error ? failure.message : String(failure));
  return localizeGuidedError(failure, locale);
}

const CONFIRMED: readonly FailureActionId[] = ['retry_with_note', 'retry_with_scope', 'retry_with_gate_timeout'];

export interface FailureDiagnosisSummaryProps {
  advanced?: boolean;
  runId: string;
  /** The run's short ID, for the dialog title. */
  shortId: string;
  locale: Locale;
  /** Run controls are busy, or the shown snapshot is not the synced one. */
  blocked: boolean;
  /** Whether this panel holds the workbench's one primary action. */
  primary: boolean;
  /** Without it the panel offers only retry, replan (with a session) and later, as before. */
  binding?: FailureDiagnosisBinding;
  onRetry(): void;
  onStopAndReplan?: () => void;
  onLater(): void;
}

/**
 * The failed-run panel's diagnosis summary and action buttons. Facts come only from the server's fact pack; the model's
 * category and cause are marked as its analysis. Every fix the diagnosis proposes is confirmed before `/retry` runs.
 */
export function FailureDiagnosisSummary({
  runId, shortId, locale, blocked, primary, advanced, binding, onRetry, onStopAndReplan, onLater,
}: FailureDiagnosisSummaryProps) {
  const messages = MESSAGES[locale].guided.m3;
  const copy = messages.diagnosis;
  const confirmCopy = copy.confirm;
  const style = useExpressionStyle();
  const headingId = useId();
  const confirmTitleId = useId();
  const noteId = useId();
  const diagnosis = useRunDiagnosis(binding?.client, runId, binding?.refreshKey);
  const [start, setStart] = useState<'posting' | 'reading' | 'DIAGNOSIS_STALE' | 'DIAGNOSIS_IN_PROGRESS'>();
  const pendingStart = useRef<StartRunDiagnosisRequest | null>(null);
  const [sending, setSending] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);
  const [chatError, setChatError] = useState<string | null>(null);
  const pendingChat = useRef<DiagnosisChatRequest | null>(null);
  const [dialogOpen, setDialogOpen] = useState(false);
  const [confirming, setConfirming] = useState<{
    action: ConfirmedRetryAction; diagnosisId: string; request: ReturnType<typeof createRetryConfirmation>; note: string;
  } | null>(null);
  const actionsRef = useRef<HTMLDivElement>(null);
  const confirmRef = useRef<HTMLDivElement>(null);
  const noteRef = useRef<HTMLTextAreaElement>(null);
  const viewRef = useRef<HTMLButtonElement>(null);
  const focusAfterCancel = useRef<FailureActionId | null>(null);

  const current = currentDiagnosis(diagnosis.data);
  const facts = diagnosis.data?.facts ?? null;
  const plan = primaryFailureAction(current, facts, Boolean(onStopAndReplan));
  const summary = failedTaskSummary(facts, plan.executable?.task_id);
  const actions = [plan.primary, ...plan.secondary]
    .filter((id) => !advanced || id !== 'later')
    .filter((id) => binding || (id !== 'diagnose' && id !== 'view_diagnosis'));
  const running = current?.status === 'running';
  const refreshOnly = start !== 'posting' && diagnosis.load === 'error' && Boolean(start || running);
  const startStatus = refreshOnly ? 'loadFailed' : start === 'posting' ? 'starting' : start ? 'loading' : undefined;
  const diagnosing = !refreshOnly && (Boolean(start) || running);
  const conflict = start === 'DIAGNOSIS_STALE' || start === 'DIAGNOSIS_IN_PROGRESS' ? copy.errors[start] : null;
  if (refreshOnly && !actions.includes('diagnose')) actions.push('diagnose');
  const usable = current?.status === 'completed' && !current.superseded ? current : null;
  // A confirmation lasts only while the diagnosis it came from is still the current one.
  const confirmOpen = usable && confirming?.diagnosisId === usable.diagnosis_id ? confirming : null;
  const confirmRequest = confirmOpen && usable && !startStatus && diagnosis.load === 'ready'
    ? retryRequestFor(confirmOpen.action, usable, confirmOpen.note)
    : null;
  const status = startStatus ? copy[startStatus] : binding ? diagnosisStatusText(diagnosis.data, diagnosis.load, locale) : null;

  useLayoutEffect(() => {
    setStart(undefined);
    setActionError(null);
    return () => { pendingStart.current = null; };
  }, [binding?.client, runId]);

  // A 202 only accepts the request. Keep the old report read-only until a current GET (including SSE) succeeds.
  useLayoutEffect(() => {
    if (start && start !== 'posting' && diagnosis.load === 'ready') setStart(undefined);
  }, [start, diagnosis.load]);

  useEffect(() => {
    if (!confirmOpen) return;
    (confirmOpen.action === 'retry_with_note' ? noteRef.current : confirmRef.current)?.focus({ preventScroll: true });
    // The step is taller than the buttons it replaces; bring its confirm button into the drawer's view.
    confirmRef.current?.scrollIntoView({ block: 'nearest' });
  }, [confirmOpen?.request]);

  useLayoutEffect(() => {
    if (confirmOpen || !focusAfterCancel.current) return;
    actionsRef.current?.querySelector<HTMLButtonElement>(`[data-action="${focusAfterCancel.current}"]`)?.focus();
    focusAfterCancel.current = null;
  }, [confirmOpen]);

  async function startDiagnosis(model: string | null) {
    if (!binding || diagnosing || pendingStart.current || blocked) return;
    if (refreshOnly) {
      setStart('reading');
      diagnosis.reload();
      return;
    }
    const request = { ...(model ? { model } : {}), locale, expression_style: style };
    pendingStart.current = request;
    setStart('posting');
    setActionError(null);
    let next: typeof start = 'reading';
    try {
      await binding.client.startRunDiagnosis(runId, request);
    } catch (failure) {
      if (pendingStart.current !== request) return;
      const code = errorCode(failure);
      if (code === 'DIAGNOSIS_STALE' || code === 'DIAGNOSIS_IN_PROGRESS') next = code;
      else {
        next = undefined;
        setActionError(errorText(failure, locale));
      }
    }
    if (pendingStart.current !== request) return;
    pendingStart.current = null;
    setStart(next);
    if (next) diagnosis.reload();
  }

  useLayoutEffect(() => {
    setSending(false);
    setChatError(null);
    return () => { pendingChat.current = null; };
  }, [binding?.client, runId, usable?.diagnosis_id]);

  async function sendChat(message: string): Promise<boolean> {
    if (!binding || !usable || startStatus || pendingChat.current || blocked) return false;
    const request = { diagnosis_id: usable.diagnosis_id, message, locale, expression_style: style };
    pendingChat.current = request;
    setSending(true);
    setChatError(null);
    try {
      const result = await binding.client.sendDiagnosisChat(runId, request);
      if (pendingChat.current !== request) return false;
      diagnosis.appendChat(request, result);
      return true;
    } catch (failure) {
      if (pendingChat.current !== request) return false;
      setChatError(errorText(failure, locale));
      if (errorCode(failure) === 'DIAGNOSIS_STALE' || errorCode(failure) === 'UNKNOWN_DIAGNOSIS') diagnosis.reload();
      return false;
    } finally {
      if (pendingChat.current === request) {
        pendingChat.current = null;
        setSending(false);
      }
    }
  }

  async function retry(request?: RetryRunRequest) {
    if (!binding || submitting || blocked) return;
    const finish = binding.beginRunChange?.();
    if (finish === null) return;
    setSubmitting(true);
    setActionError(null);
    try {
      // A replayed key answers 200 with the run's current status: the retry already happened, so it reads the same.
      await binding.client.retryRun(runId, request);
      setConfirming(null);
      binding.onRetried();
    } catch (failure) {
      setActionError(errorText(failure, locale));
      // The diagnosis belongs to an earlier failure: read it again so the panel offers what fits the run now.
      if (errorCode(failure) === 'DIAGNOSIS_STALE') diagnosis.reload();
    } finally {
      finish?.();
      setSubmitting(false);
    }
  }

  function run(id: FailureActionId) {
    setActionError(null);
    if (id === 'retry' && advanced && binding) void retry();
    else if (id === 'retry') onRetry();
    else if (id === 'replan') onStopAndReplan?.();
    else if (id === 'later') onLater();
    else if (id === 'diagnose') void startDiagnosis(null);
    else if (id === 'view_diagnosis') setDialogOpen(true);
    else if (usable && !startStatus) {
      setConfirming({ action: id as ConfirmedRetryAction, diagnosisId: usable.diagnosis_id, request: createRetryConfirmation(),
        note: usable.recommended_action?.note?.trim() ?? '' });
    }
  }

  function label(id: FailureActionId): string {
    switch (id) {
      case 'retry': return messages.failed.retry;
      case 'replan': return messages.failed.replan;
      case 'later': return messages.failed.later;
      case 'diagnose':
        if (refreshOnly || startStatus === 'loading') return MESSAGES[locale].guided.relay.failureRecovery.refresh;
        return current ? copy.rediagnose : copy.diagnose;
      case 'view_diagnosis': return copy.viewFull;
      case 'retry_with_note': return copy.retryWithNote;
      case 'retry_with_scope': return copy.retryWithScope(plan.executable?.add_paths?.length ?? 0);
      case 'retry_with_gate_timeout': return copy.retryWithTimeout(plan.executable?.gate_timeout_sec ?? 0);
    }
  }

  function disabled(id: FailureActionId): boolean {
    if (id === 'later' || id === 'view_diagnosis') return false;
    if (id === 'diagnose') return blocked || diagnosing;
    return blocked;
  }

  const suggestion = usable?.recommended_action ?? null;
  const forwardedNote = suggestion?.note?.trim() ?? '';
  const noteSource = confirmOpen?.action === 'retry_with_note'
    ? (confirmOpen.note.trim() === forwardedNote ? confirmCopy.noteFromDiagnosis : confirmCopy.noteFromYou)
    : confirmCopy.noteFromDiagnosis;

  return (
    <section className="failure-diagnosis" aria-labelledby={binding ? headingId : undefined}
      data-diagnosis-state={!binding ? undefined : current ? (current.superseded ? 'superseded' : current.status) : diagnosis.load}>
      {binding ? <h3 id={headingId} className="failure-diagnosis__title">{copy.title}</h3> : null}
      {summary ? (
        <dl className="context-drawer__facts failure-diagnosis__facts" data-field="failure-facts">
          <dt>{copy.failedTask}</dt>
          <dd><code>{summary.taskId}</code>{summary.moreTasks > 0 ? ` · ${copy.moreTasks(summary.moreTasks)}` : ''}</dd>
          <dt>{copy.attempts}</dt>
          <dd data-field="attempts">{summary.attempts}</dd>
          <dt>{copy.modelTime}</dt>
          <dd data-field="elapsed">{formatDurationSec(summary.durationSec, locale)}</dd>
          <dt>{copy.lastExitCode}</dt>
          <dd data-field="exit-code">{summary.lastExitCode ?? copy.notRecorded}</dd>
        </dl>
      ) : null}
      {status ? <p className="failure-diagnosis__status" role="status">{status}</p> : null}
      {usable?.category ? (
        <div className="failure-diagnosis__analysis" data-field="model-analysis">
          <span className="failure-diagnosis__tag" data-category={usable.category}>{copy.categories[usable.category]}</span>
          {usable.root_cause ? renderMarkdownAuto({
            className: 'failure-diagnosis__cause',
            text: usable.root_cause,
            locale,
          }) : null}
          <p className="failure-diagnosis__caveat">
            {[copy.caveat, usable.target ? copy.analysisBy(usable.target) : ''].filter(Boolean).join(' · ')}
          </p>
        </div>
      ) : null}
      {plan.primary === 'retry_with_scope' && !confirmOpen ? (
        <ul className="failure-diagnosis__paths" data-field="scope-paths">
          {(plan.executable?.add_paths ?? []).map((path) => <li key={path}><code>{path}</code></li>)}
        </ul>
      ) : null}

      {confirmOpen ? (
        <div ref={confirmRef} className="failure-diagnosis__confirm" role="group" tabIndex={-1}
          aria-labelledby={confirmTitleId} data-confirm-open={confirmOpen.action}>
          <h4 id={confirmTitleId} className="failure-diagnosis__confirm-title">{confirmCopy.title}</h4>
          <dl className="context-drawer__facts">
            {confirmOpen.action === 'retry_with_scope' ? (
              <>
                <dt>{confirmCopy.task}</dt>
                <dd><code>{suggestion?.task_id}</code></dd>
                <dt>{confirmCopy.addPaths}</dt>
                <dd>
                  <ul className="failure-diagnosis__paths" data-field="confirm-paths">
                    {(suggestion?.add_paths ?? []).map((path) => <li key={path}><code>{path}</code></li>)}
                  </ul>
                </dd>
              </>
            ) : null}
            {confirmOpen.action === 'retry_with_gate_timeout' ? (
              <>
                <dt>{confirmCopy.timeout}</dt>
                <dd data-field="confirm-timeout">
                  {confirmCopy.timeoutValue(facts?.gate_timeout_sec ?? DEFAULT_GATE_TIMEOUT_SEC, suggestion?.gate_timeout_sec ?? 0)}
                </dd>
              </>
            ) : null}
            {confirmOpen.action !== 'retry_with_note' ? (
              <>
                <dt>{confirmCopy.note}</dt>
                <dd>
                  {forwardedNote ? renderMarkdownAuto({
                    className: 'failure-diagnosis__note',
                    'data-field': 'confirm-note',
                    text: forwardedNote,
                    locale,
                  }) : confirmCopy.noNote}
                </dd>
              </>
            ) : null}
          </dl>
          {confirmOpen.action === 'retry_with_note' ? (
            <>
              <label className="context-drawer__label" htmlFor={noteId}>{confirmCopy.note}</label>
              <textarea ref={noteRef} id={noteId} className="run-decision__note" rows={4} maxLength={4000} value={confirmOpen.note}
                disabled={submitting} onChange={(event) => {
                  const note = event.currentTarget.value;
                  setConfirming((previous) => previous && { ...previous, note });
                }} />
            </>
          ) : null}
          {confirmOpen.action === 'retry_with_note' || forwardedNote ? (
            <p className="failure-diagnosis__caveat" data-field="note-source">{noteSource}</p>
          ) : null}
          <p className="context-drawer__hint">{confirmCopy.recorded}</p>
          <div className="context-drawer__actions">
            <button type="button" className="context-drawer__button" data-primary={primary ? 'true' : undefined}
              disabled={blocked || submitting || !confirmRequest}
              onClick={() => { if (confirmRequest) void retry(confirmOpen.request(confirmRequest)); }}>
              {submitting ? confirmCopy.working : confirmCopy.submit}
            </button>
            <button type="button" className="context-drawer__button" disabled={submitting}
              onClick={() => { focusAfterCancel.current = confirmOpen.action; setActionError(null); setConfirming(null); }}>
              {confirmCopy.cancel}
            </button>
          </div>
        </div>
      ) : (
        <div ref={actionsRef} className="context-drawer__actions">
          {actions.map((id) => (
            <button key={id} type="button" className="context-drawer__button" data-action={id}
              data-primary={primary && id === plan.primary ? 'true' : undefined}
              aria-haspopup={id === 'view_diagnosis' ? 'dialog' : undefined}
              ref={id === 'view_diagnosis' ? viewRef : undefined}
              disabled={submitting || disabled(id) || (CONFIRMED.includes(id) && (!usable || Boolean(startStatus)))}
              onClick={() => run(id)}>{label(id)}</button>
          ))}
        </div>
      )}
      {actionError || conflict ? <p className="failure-diagnosis__error" role="alert">{actionError ?? conflict}</p> : null}

      {binding && dialogOpen ? (
        <Suspense fallback={<p className="failure-diagnosis__status" role="status">{copy.loading}</p>}>
          <FailureDiagnosisDialog nested={advanced} title={copy.dialog.title(shortId)} locale={locale} data={diagnosis.data} load={diagnosis.load}
            client={binding.client} startStatus={startStatus} diagnosing={diagnosing || blocked} sending={sending || blocked}
            error={chatError ?? actionError ?? conflict}
            returnFocusTo={viewRef} onRediagnose={(model) => void startDiagnosis(model)} onSend={sendChat}
            onClose={() => setDialogOpen(false)} />
        </Suspense>
      ) : null}
    </section>
  );
}
