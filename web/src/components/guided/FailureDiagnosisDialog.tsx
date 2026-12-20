import { Fragment, useEffect, useId, useState, type FormEvent, type RefObject } from 'react';
import type { BatonApiClient, L0ModelsResult } from '../../api/client';
import type { DiagnosisFacts, RunDiagnosisResponse } from '../../api/diagnosis';
import { formatDurationSec } from '../../engine/liveClock';
import { MESSAGES, type Locale } from '../../i18n/messages';
import { formatReportedUsd } from '../inspector/billingFormat';
import { Button } from '../ui/button';
import { MarkdownView } from '../ui/MarkdownView';
import { Modal } from '../ui/Modal';
import { currentDiagnosis } from './failureDiagnosis';
import { BrainstormTurn } from './GuidedBrainstormStep';
import { localizeGuidedError } from './guidedErrors';
import { L0ModelSwitcher } from './L0ModelSwitcher';
import './FailureDiagnosis.css';

/** Server timestamps are epoch seconds; any other value is shown as sent. */
function formatWhen(value: number | string | null | undefined, locale: Locale, fallback: string): string {
  if (typeof value === 'number' && Number.isFinite(value)) {
    return new Date(value * 1000).toLocaleString(locale === 'zh' ? 'zh-CN' : 'en-US');
  }
  return typeof value === 'string' && value ? value : fallback;
}

/** What the drawer and the dialog say about the current diagnosis before, or instead of, its result. */
export function diagnosisStatusText(
  data: Pick<RunDiagnosisResponse, 'diagnoses' | 'current_id' | 'skipped'> | null,
  load: 'loading' | 'ready' | 'error',
  locale: Locale,
): string | null {
  const copy = MESSAGES[locale].guided.m3.diagnosis;
  const reasons: Record<string, string> = copy.reasons;
  const entry = currentDiagnosis(data);
  const reasonOf = (reason: string | null | undefined) => (reason ? reasons[reason] : undefined);
  // A skip of the current failure outranks a diagnosis of an earlier one.
  if (data?.skipped && (!entry || entry.superseded)) return [copy.skipped, reasonOf(data.skipped.reason)].filter(Boolean).join(' ');
  if (!entry) return load === 'loading' ? copy.loading : load === 'error' ? copy.loadFailed : copy.none;
  if (entry.status === 'running') return copy.running;
  if (entry.status === 'failed') return [copy.failedStatus, reasonOf(entry.reason)].filter(Boolean).join(' ');
  return entry.superseded ? copy.superseded : null;
}

function FactsTable({ facts, locale }: { facts: DiagnosisFacts; locale: Locale }) {
  const messages = MESSAGES[locale];
  const copy = messages.guided.m3.diagnosis;
  const labels = copy.facts;
  const list = (items: readonly string[], empty: string) => items.length
    ? <ul className="failure-diagnosis-dialog__list">{items.map((item) => <li key={item}><code>{item}</code></li>)}</ul>
    : empty;
  return (
    <div className="failure-diagnosis-dialog__table-wrap">
      <table className="failure-diagnosis-dialog__table">
        <tbody>
          <tr><th scope="row">{labels.status}</th>
            <td data-field="status">{messages.inspector.runStatuses[facts.run.status] ?? facts.run.status}</td></tr>
          <tr><th scope="row">{labels.mode}</th><td>{facts.run.mode ?? labels.none}</td></tr>
          <tr><th scope="row">{labels.startedAt}</th>
            <td data-numeric="true">{formatWhen(facts.run.created_at, locale, copy.notRecorded)}</td></tr>
          <tr><th scope="row">{labels.finishedAt}</th>
            <td data-numeric="true">{formatWhen(facts.run.finished_at, locale, copy.notRecorded)}</td></tr>
          <tr><th scope="row">{labels.earlierRetries}</th><td data-numeric="true">{facts.failure_epoch}</td></tr>
          {facts.failed_tasks.map((task) => {
            const lastReceipt = task.gate_receipts.at(-1);
            return (
              <Fragment key={task.task_id}>
                <tr className="failure-diagnosis-dialog__task-row">
                  <th scope="rowgroup" colSpan={2}>{labels.task} <code>{task.task_id}</code>{task.title ? ` ${task.title}` : ''}</th>
                </tr>
                <tr><th scope="row">{copy.attempts}</th><td data-numeric="true" data-field="attempts">{task.attempts}</td></tr>
                <tr><th scope="row">{copy.modelTime}</th><td data-numeric="true">
                  {formatDurationSec(task.executions.reduce((sum, call) => sum + (call.duration_sec ?? 0), 0), locale)}
                </td></tr>
                <tr><th scope="row">{labels.exitCodes}</th><td data-numeric="true" data-field="exit-codes">
                  {task.gate_receipts.length
                    ? task.gate_receipts.map((receipt) => receipt.exit_code ?? copy.notRecorded).join(', ')
                    : copy.notRecorded}
                </td></tr>
                <tr><th scope="row">{labels.verifyCmd}</th>
                  <td>{task.verify_cmd ? <code>{task.verify_cmd}</code> : labels.none}</td></tr>
                <tr><th scope="row">{labels.allowedPaths}</th><td>{list(task.allowed_paths, labels.anyPath)}</td></tr>
                <tr><th scope="row">{labels.outOfScope}</th><td>{list(task.out_of_scope_tests, labels.none)}</td></tr>
                <tr><th scope="row">{labels.calls}</th><td data-numeric="true">
                  {task.executions.length ? (
                    <ul className="failure-diagnosis-dialog__list">
                      {task.executions.map((call, index) => (
                        <li key={index}>
                          {[call.model ?? copy.notRecorded, formatDurationSec(call.duration_sec ?? 0, locale),
                            formatReportedUsd(call.cost_usd, locale)].join(' · ')}
                        </li>
                      ))}
                    </ul>
                  ) : labels.none}
                </td></tr>
                <tr><th scope="row">{labels.lastError}</th><td>
                  {task.last_error ? <pre className="failure-diagnosis-dialog__pre">{task.last_error}</pre> : labels.none}
                </td></tr>
                {lastReceipt?.output_tail ? (
                  <tr><th scope="row">{labels.gateOutput}</th>
                    <td><pre className="failure-diagnosis-dialog__pre">{lastReceipt.output_tail}</pre></td></tr>
                ) : null}
              </Fragment>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

export interface FailureDiagnosisDialogProps {
  nested?: boolean;
  title: string;
  locale: Locale;
  data: RunDiagnosisResponse | null;
  load: 'loading' | 'ready' | 'error';
  /** Lists the models a new diagnosis can use. */
  client?: Pick<BatonApiClient, 'getL0Models'>;
  /** A diagnosis is starting or running, so another cannot start. */
  diagnosing: boolean;
  sending: boolean;
  error: string | null;
  /** The control that opened the dialog; it gets the focus back on close. */
  returnFocusTo: RefObject<HTMLElement | null>;
  onRediagnose(model: string | null): void;
  /** Resolves true once the reply arrived, which clears the question. */
  onSend(message: string): Promise<boolean>;
  onClose(): void;
}

/**
 * The full diagnosis over the workbench: the run's recorded facts, the model's report, and a read-only follow-up chat.
 * Its only primary button is Send; fixes are confirmed in the drawer.
 */
export function FailureDiagnosisDialog({
  nested, title, locale, data, load, client, diagnosing, sending, error, returnFocusTo, onRediagnose, onSend, onClose,
}: FailureDiagnosisDialogProps) {
  const copy = MESSAGES[locale].guided.m3.diagnosis;
  const dialogCopy = copy.dialog;
  const factsId = useId();
  const analysisId = useId();
  const chatId = useId();
  const questionId = useId();
  const [models, setModels] = useState<L0ModelsResult | null>(null);
  const [modelsLoading, setModelsLoading] = useState(true);
  const [modelsError, setModelsError] = useState<string | null>(null);
  const [modelsAttempt, setModelsAttempt] = useState(0);
  const [model, setModel] = useState<string | null>(null);
  const [question, setQuestion] = useState('');
  const current = currentDiagnosis(data);
  const status = diagnosisStatusText(data, load, locale);
  const report = current?.status === 'completed' ? data?.report_markdown?.trim() ?? '' : '';
  const canChat = current?.status === 'completed' && !current.superseded;

  useEffect(() => {
    if (typeof client?.getL0Models !== 'function') { setModelsLoading(false); return; }
    let active = true;
    setModelsLoading(true);
    setModelsError(null);
    client.getL0Models().then((result) => { if (active) setModels(result); },
      (failure: unknown) => { if (active) setModelsError(localizeGuidedError(failure, locale)); })
      .finally(() => { if (active) setModelsLoading(false); });
    return () => { active = false; };
  }, [client, modelsAttempt]);

  useEffect(() => {
    const target = returnFocusTo;
    // Let the native dialog finish closing before focusing outside it.
    return () => { queueMicrotask(() => target.current?.focus({ preventScroll: true })); };
  }, [returnFocusTo]);

  async function send(event: FormEvent) {
    event.preventDefault();
    const message = question.trim();
    if (!message || sending || !canChat) return;
    if (await onSend(message)) setQuestion('');
  }

  return (
    <Modal open wide nested={nested} title={title} onClose={onClose}>
      <div className="failure-diagnosis-dialog" data-failure-diagnosis-dialog="true">
        <section className="failure-diagnosis-dialog__section" aria-labelledby={factsId} data-section="facts">
          <h3 id={factsId} className="failure-diagnosis-dialog__heading">{dialogCopy.factsTitle}</h3>
          {data ? <FactsTable facts={data.facts} locale={locale} /> : (
            <p className="failure-diagnosis__status" role="status">{load === 'error' ? copy.loadFailed : copy.loading}</p>
          )}
        </section>

        <section className="failure-diagnosis-dialog__section" aria-labelledby={analysisId} data-section="analysis">
          <h3 id={analysisId} className="failure-diagnosis-dialog__heading">{dialogCopy.analysisTitle}</h3>
          <div className="failure-diagnosis-dialog__model-row">
            <L0ModelSwitcher models={models?.models ?? []} selected={model} autoSelected={current?.target ?? null}
              loading={modelsLoading} error={modelsError} label={dialogCopy.modelChoice} onChange={setModel}
              onRetry={() => setModelsAttempt((value) => value + 1)} />
            <Button variant="outline" size="sm" disabled={diagnosing} onClick={() => onRediagnose(model)}>
              {dialogCopy.rediagnose}
            </Button>
          </div>
          {current?.target && typeof current.heterogeneous === 'boolean' ? (
            <p className="failure-diagnosis__caveat" data-field="heterogeneous">
              {current.heterogeneous ? dialogCopy.avoidsFailedModel : dialogCopy.sameAsFailedModel}
            </p>
          ) : null}
          {status ? <p className="failure-diagnosis__status" role="status">{status}</p> : null}
          {report ? (
            <>
              <p className="failure-diagnosis__caveat" data-field="model-caveat">
                {[copy.caveat, current?.target ? copy.analysisBy(current.target) : ''].filter(Boolean).join(' · ')}
              </p>
              <div className="failure-diagnosis-dialog__report"><MarkdownView markdown={report} /></div>
            </>
          ) : current?.status === 'completed' ? <p className="failure-diagnosis__status">{dialogCopy.noReport}</p> : null}
        </section>

        <section className="failure-diagnosis-dialog__section" aria-labelledby={chatId} data-section="chat">
          <h3 id={chatId} className="failure-diagnosis-dialog__heading">{dialogCopy.chatTitle}</h3>
          <p className="failure-diagnosis-dialog__notice" role="note">{dialogCopy.readOnly}</p>
          {data?.chat.length ? (
            <ol className="guided-brainstorm__transcript failure-diagnosis-dialog__transcript" aria-label={dialogCopy.chatTitle}>
              {data.chat.map((turn, index) => (
                <BrainstormTurn key={index} message={{ role: turn.role, content: turn.content }}
                  respondingModel={turn.model ?? current?.target ?? null}
                  modelLabel={turn.role === 'assistant' ? dialogCopy.modelLabel : undefined} />
              ))}
            </ol>
          ) : null}
          {canChat ? (
            <form className="failure-diagnosis-dialog__composer" onSubmit={(event) => void send(event)}>
              <label className="failure-diagnosis-dialog__label" htmlFor={questionId}>{dialogCopy.question}</label>
              <textarea id={questionId} className="failure-diagnosis-dialog__input" rows={3} value={question}
                disabled={sending} onChange={(event) => setQuestion(event.currentTarget.value)} />
              <div className="failure-diagnosis-dialog__composer-actions">
                <Button type="submit" variant="default" disabled={sending || !question.trim()}>
                  {sending ? dialogCopy.sending : dialogCopy.send}
                </Button>
              </div>
            </form>
          ) : (
            <p className="failure-diagnosis__status">{current?.superseded ? copy.superseded : dialogCopy.chatUnavailable}</p>
          )}
          {error ? <p className="failure-diagnosis__error" role="alert">{error}</p> : null}
        </section>
      </div>
    </Modal>
  );
}
