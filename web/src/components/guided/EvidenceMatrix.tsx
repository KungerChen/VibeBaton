import { engineeringText, isCrossLanguage, type Translations } from './engineeringText';
import { Term } from '../term/Term';
import './EvidenceMatrix.css';
import { useEffect, useState } from 'react';
import { ApiError, type CriterionBindingInput, type EvidenceCriterion, type GateReceipt, type RunEvidenceResponse } from '../../api/client';
import { MESSAGES, type Locale } from '../../i18n/messages';
import { isStaleRunError } from './guidedErrors';

export type EvidenceLoader = (runId: string) => Promise<RunEvidenceResponse>;

export type EvidenceCell = 'receipt_passed' | 'receipt_failed' | 'files_only' | 'not_linked' | 'bound_not_run';

export type ConfirmBinding = (body: Omit<CriterionBindingInput, 'source'>) => Promise<void>;

interface EvidenceActions {
  onConfirmBinding?: ConfirmBinding;
  canRevise?: boolean;
  onRequestChanges?(rows: EvidenceCriterion[]): void;
  onOpenTask?(taskId: string): void;
}

export function criteriaChangeNote(rows: readonly Pick<EvidenceCriterion, 'index' | 'text'>[], header: string): string {
  return [header, ...rows.map((row) => `${row.index}. ${row.text}`)].join('\n');
}

/**
 * What a criterion's cell shows. A row counts as passed only with a receipt and a recorded pass;
 * changed files alone and rows without a link stay neutral.
 */
export function evidenceCell(criterion: Pick<EvidenceCriterion, 'state' | 'result' | 'receipts'>): EvidenceCell {
  if (criterion.state === 'bound_not_run') return 'bound_not_run';
  if (criterion.state === 'receipt' && criterion.receipts.length > 0) {
    return criterion.result === 'passed' && latestReceipts(criterion.receipts).every((receipt) => receipt.exit_code === 0)
      ? 'receipt_passed' : 'receipt_failed';
  }
  return criterion.state === 'files_only' ? 'files_only' : 'not_linked';
}

/** The latest receipt of each command, in the order the commands first ran. */
function latestReceipts(receipts: readonly GateReceipt[]): GateReceipt[] {
  const latest = new Map<string, GateReceipt>();
  for (const receipt of receipts) latest.set(receipt.command, receipt);
  return [...latest.values()];
}

/** The localized name of a gate target: milestones, tasks and the final gate read as words in Chinese. */
function formatReceiptTarget(targetId: string, locale: Locale): string {
  if (locale !== 'zh' || !isCrossLanguage(targetId, locale)) return targetId;
  if (/^final$/i.test(targetId)) return '终审';
  const milestoneTask = /^M(\d+)-T(\d+)$/i.exec(targetId);
  if (milestoneTask) return `${milestoneTask[1]} / ${milestoneTask[2]}`;
  const milestone = /^M(\d+)$/i.exec(targetId);
  if (milestone) return `里程碑 ${milestone[1]}`;
  const task = /^T(\d+)$/i.exec(targetId);
  if (task) return `任务 ${task[1]}`;
  return targetId;
}

function ReceiptList({ receipts, locale }: { receipts: readonly GateReceipt[]; locale: Locale }) {
  const card = MESSAGES[locale].guided.relay.handoff;
  return (
    <ul className="evidence-matrix__receipts">
      {receipts.map((receipt) => {
        const passed = receipt.exit_code === 0;
        return (
          <li key={receipt.event_id} data-field="receipt" data-passed={passed}>
            <code>{receipt.command}</code>
            <p>
              <strong className={passed ? 'evidence-matrix__pass' : 'evidence-matrix__fail'}>
                {passed ? card.receiptPassed : card.receiptFailed}
              </strong>{' · '}{card.exitCode(receipt.exit_code)}{' · '}
              <span title={receipt.target_id}>{card.scopes[receipt.scope]}{' '}
                {formatReceiptTarget(receipt.target_id, locale)}
              </span>
            </p>
            {receipt.output_tail ? (
              <details>
                <summary>{card.outputTail}</summary>
                <pre className="evidence-matrix__output">{receipt.output_tail}</pre>
              </details>
            ) : null}
          </li>
        );
      })}
    </ul>
  );
}

function BindingProposal({ row, commands, locale, onConfirmBinding }: {
  row: EvidenceCriterion; commands: string[]; locale: Locale; onConfirmBinding?: ConfirmBinding;
}) {
  const { evidence: copy, m3 } = MESSAGES[locale].guided;
  const [submitted, setSubmitted] = useState(false);
  const [error, setError] = useState<'confirmFailed' | 'RUN_SUPERSEDED' | 'RUN_STALE' | null>(null);
  async function confirm() {
    if (!onConfirmBinding || submitted) return;
    setSubmitted(true);
    setError(null);
    try {
      await onConfirmBinding({ criterion_index: row.index, criterion_text: row.text, gate_commands: commands });
    } catch (failure) {
      setError(isStaleRunError(failure)
        ? (failure instanceof ApiError && failure.code === 'RUN_SUPERSEDED' ? 'RUN_SUPERSEDED' : 'RUN_STALE') : 'confirmFailed');
      setSubmitted(false);
    }
  }
  return (
    <div className="evidence-matrix__proposal">
      <span>{copy.proposalAwaiting}</span>
      {commands.map((command) => <code key={command}>{command}</code>)}
      {onConfirmBinding ? <button type="button" className="evidence-matrix__retry"
        disabled={submitted || error === 'RUN_SUPERSEDED'} onClick={() => void confirm()}>{copy.confirmBinding}</button> : null}
      {error ? <p role="alert">{error === 'confirmFailed' ? copy.confirmFailed : m3.errors[error]}</p> : null}
    </div>
  );
}

export function EvidenceTable({ evidence, locale, translations, canRevise, onRequestChanges, onConfirmBinding, onOpenTask }:
  { evidence: RunEvidenceResponse; locale: Locale; translations?: Translations } & EvidenceActions) {
  const copy = MESSAGES[locale].guided.evidence;
  const cells = evidence.criteria.map(evidenceCell);
  const [ticked, setTicked] = useState<ReadonlySet<string>>(new Set());
  const rowKey = (row: EvidenceCriterion) => `${row.index}:${row.text}`;
  const selected = evidence.criteria.filter((row, index) => cells[index] !== 'receipt_passed' && ticked.has(rowKey(row)));
  const passed = cells.filter((cell) => cell === 'receipt_passed').length;
  const failed = cells.filter((cell) => cell === 'receipt_failed').length;
  const anyReceipt = evidence.run_level_receipts.length > 0 || evidence.criteria.some((row) => row.receipts.length > 0);
  const taskNumbers = new Map([...new Set(Object.values(evidence.file_tasks ?? {}).flat())]
    .map((id, index) => [id, String(index + 1)]));
  function fileList(files: string[]) {
    return <ul className="evidence-matrix__files">{files.map((file) => {
      const tasks = evidence.file_tasks?.[file];
      return (
        <li key={file} data-term-skip="true"><code>{file}</code>
          {onOpenTask && Array.isArray(tasks) ? tasks.map((taskId) => (
            <button key={taskId} type="button" title={taskId} className="evidence-matrix__retry" onClick={() => onOpenTask(taskId)}>
              {copy.openTask(isCrossLanguage(taskId, locale) ? taskNumbers.get(taskId)! : taskId)}
            </button>
          )) : null}
        </li>
      );
    })}</ul>;
  }
  return (
    <>
      {evidence.criteria.length > 0 ? (
        <>
          <p className="evidence-matrix__summary" data-field="summary">{copy.summary(passed, failed, evidence.criteria.length)}</p>
          <table className="evidence-matrix__table">
            <thead>
              <tr><th scope="col"><Term id="acceptance-criteria">{copy.criterion}</Term></th><th scope="col">{copy.evidenceColumn}</th></tr>
            </thead>
            <tbody>
              {evidence.criteria.map((row, index) => {
                const cell = cells[index];
                return (
                  <tr key={`${rowKey(row)}-${index}`} data-criterion={row.index} data-cell={cell}>
                    <th scope="row">
                      {canRevise && cell !== 'receipt_passed' ? (
                        <input type="checkbox" aria-label={copy.tickRow(row.index)} checked={ticked.has(rowKey(row))}
                          onChange={(event) => {
                            const checked = event.currentTarget.checked;
                            setTicked((previous) => {
                              const next = new Set(previous);
                              if (checked) next.add(rowKey(row));
                              else next.delete(rowKey(row));
                              return next;
                            });
                          }} />
                      ) : null}
                      <span className="evidence-matrix__index">{row.index}.</span> {engineeringText(row.text, locale, translations)}
                    </th>
                    <td>
                      <span className="evidence-matrix__state" data-cell={cell}>{copy.states[cell]}</span>
                      {cell === 'files_only' ? <p className="evidence-matrix__note">{copy.filesOnlyNote}</p> : null}
                      {cell === 'not_linked' ? <p className="evidence-matrix__note">{copy.notLinkedNote}</p> : null}
                      {cell === 'bound_not_run' ? <p className="evidence-matrix__note">{copy.boundNotRunNote}{' '}
                        {row.missing_commands?.map((command) => <code key={command}>{command} </code>)}</p> : null}
                      {row.binding?.confirmed ? <div className="evidence-matrix__commands">{copy.boundCommands}
                        {row.binding.gate_commands.map((command) => <code key={command}>{command}</code>)}</div> : null}
                      {row.proposal ? <BindingProposal row={row} commands={row.proposal.gate_commands}
                        locale={locale} onConfirmBinding={onConfirmBinding} /> : null}
                      {row.receipts.length > 0 ? (
                        <details>
                          <summary>{copy.receipts(row.receipts.length)}</summary>
                          <ReceiptList receipts={row.receipts} locale={locale} />
                        </details>
                      ) : null}
                      {row.files.length > 0 ? (
                        <div>{copy.files}{fileList(row.files)}</div>
                      ) : null}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
          {canRevise ? <button type="button" className="guided-setup__button" disabled={!selected.length}
            onClick={() => onRequestChanges?.(selected)}>{copy.requestChangesForTicked}</button> : null}
        </>
      ) : <p className="evidence-matrix__note" data-field="no-criteria">{evidence.rfc_available ? copy.noCriteria : copy.noRfc}</p>}
      {anyReceipt ? null : <p className="evidence-matrix__note" data-field="no-receipts">{copy.noReceiptsAtAll}</p>}
      <div className="evidence-matrix__run-level" data-field="run-level">
        <h4>{copy.runLevel}</h4>
        <p className="evidence-matrix__note">{copy.runLevelNote}</p>
        {evidence.run_level_receipts.length > 0
          ? <ReceiptList receipts={evidence.run_level_receipts} locale={locale} />
          : <p className="evidence-matrix__note">{copy.noRunLevel}</p>}
      </div>
      {evidence.run_level_files ? <div className="evidence-matrix__run-level">
        <h4>{copy.runLevelFiles}</h4>
        <p className="evidence-matrix__note">{copy.runLevelFilesNote}</p>
        {evidence.run_level_files.length ? fileList(evidence.run_level_files)
          : <p className="evidence-matrix__note">{copy.noRunLevelFiles}</p>}
      </div> : null}
    </>
  );
}

type LoadState =
  | { runId: string; phase: 'ready'; evidence: RunEvidenceResponse }
  | { runId: string; phase: 'error' };

/**
 * Sign-Off evidence matrix: the acceptance criteria of the run's own blueprint against its gate receipts.
 * Receipts can be linked by a literal citation or a confirmed binding.
 */
export function EvidenceMatrix({ runId, runStatus, locale, loader, translations, onEvidenceLoaded, onEvidenceError, onConfirmBinding,
  ...actions }: {
  runId: string;
  /** Model translations of criterion text, keyed by the original. */
  translations?: Translations;
  /** Read again when the run's status changes (an approval can add final-gate receipts). */
  runStatus?: string;
  locale: Locale;
  loader: EvidenceLoader;
  onEvidenceLoaded?: (evidence: RunEvidenceResponse) => void;
  onEvidenceError?(): void;
} & EvidenceActions) {
  const copy = MESSAGES[locale].guided.evidence;
  const [state, setState] = useState<LoadState | null>(null);
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    let active = true;
    loader(runId).then(
      (evidence) => {
        if (!active) return;
        setState({ runId, phase: 'ready', evidence });
        onEvidenceLoaded?.(evidence);
      },
      () => {
        if (!active) return;
        setState({ runId, phase: 'error' });
        onEvidenceError?.();
      },
    );
    return () => { active = false; };
  }, [loader, runId, runStatus, attempt, onEvidenceLoaded, onEvidenceError]);

  const current = state?.runId === runId ? state : null;
  return (
    <section className="evidence-matrix" aria-label={copy.title}>
      <h3 className="evidence-matrix__title">{copy.title}</h3>
      {current?.phase === 'ready' && current.evidence.criteria.some((row) => row.binding) ? null
        : <p className="evidence-matrix__note">{copy.note}</p>}
      {current === null ? <p className="evidence-matrix__note" role="status">{copy.loading}</p>
        : current.phase === 'error' ? (
          <p className="evidence-matrix__note" role="alert">
            {copy.failed}{' '}
            <button type="button" className="evidence-matrix__retry" onClick={() => setAttempt((count) => count + 1)}>{copy.retry}</button>
          </p>
        ) : <EvidenceTable key={runId} evidence={current.evidence} locale={locale} translations={translations} {...actions}
          onConfirmBinding={onConfirmBinding && (async (body) => {
            await onConfirmBinding(body);
            setAttempt((count) => count + 1);
          })} />}
    </section>
  );
}
