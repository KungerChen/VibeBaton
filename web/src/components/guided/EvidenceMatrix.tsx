import { gateResult, receiptDetail, receiptHistory, unconfirmed } from './gateReceipt';
import { engineeringText, isCrossLanguage, type Translations } from './engineeringText';
import { Term } from '../term/Term';
import { hasBlockMarkdown, MarkdownInline, MarkdownView, stripInlineMarkdown } from '../ui/MarkdownView';
import './EvidenceMatrix.css';
import { useEffect, useLayoutEffect, useState, type ReactNode } from 'react';
import { ApiError, type CriterionBindingInput, type EvidenceCriterion, type GateReceipt, type RunEvidenceResponse } from '../../api/client';
import { MESSAGES, type Locale } from '../../i18n/messages';
import { isStaleRunError } from './guidedErrors';

export type EvidenceLoader = (runId: string) => Promise<RunEvidenceResponse>;

export type EvidenceCell = 'receipt_unconfirmed' | 'receipt_passed' | 'receipt_failed' | 'receipt_environment_error' | 'files_only' | 'not_linked' | 'bound_not_run';

export type ConfirmBinding = (body: Omit<CriterionBindingInput, 'source'>) => Promise<void>;

interface EvidenceActions {
  onConfirmBinding?: ConfirmBinding;
  canRevise?: boolean;
  onRequestChanges?(rows: EvidenceCriterion[]): void;
  onOpenTask?(taskId: string): void;
}

interface PlainTextProps {
  /** Model explanations of criterion text, keyed by the original; an empty string means none is needed. */
  plainTexts?: ReadonlyMap<string, string>;
  /** The explanations are still being asked for: show none rather than the rough rewrite. */
  plainLoading?: boolean;
}

export function criteriaChangeNote(rows: readonly Pick<EvidenceCriterion, 'index' | 'text'>[], header: string): string {
  return [header, ...rows.map((row) => `${row.index}. ${row.text}`)].join('\n');
}

const TEST_COMMAND_RE = /\b(?:unittest|pytest|vitest|jest|npm\s+test|cargo\s+test|go\s+test)\b/i;
const BUILD_COMMAND_RE = /\b(?:npm\s+run\s+build|vite\s+build|tsc|eslint|ruff|mypy|flake8)\b/i;
const API_CALL_RE = /\b(?:GET|POST|PUT|PATCH|DELETE)\s+\/\S+/;
const FILE_PATH_RE = /(?:[\w.-]+\/)+[\w.-]+\.[a-z0-9]+/i;
const FILE_EXT_RE = /\.(?:py|tsx?|jsx?|css|json|md|sql|sh)$/i;
const CLI_RUNNER_RE = /^(?:python|node|npm|npx|git|sh|bash)\s+/i;

function fileBaseName(filePath: string): string {
  const parts = filePath.split(/[/\\]/);
  return parts[parts.length - 1] || filePath;
}

function formatPlainFile(filePath: string, fileWord: string, locale: Locale): string {
  const name = fileBaseName(filePath);
  return locale === 'zh' ? `${fileWord}（${name}）` : `${fileWord} (${name})`;
}

function escapeRegExp(value: string): string {
  return value.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
}

export function plainCriterionDescription(
  displayText: string,
  row: Pick<EvidenceCriterion, 'receipts' | 'binding' | 'files'>,
  locale: Locale,
): string | null {
  const normalized = displayText.replace(/\r?\n+/g, ' ').replace(/\s+/g, ' ').trim();
  if (!normalized) return null;

  const hasBackticks = /`[^`]+`/.test(normalized);
  const hasApiCall = API_CALL_RE.test(normalized);
  const hasFilePath = FILE_PATH_RE.test(normalized) || row.files.some((file) => normalized.includes(file));
  if (!hasBackticks && !hasApiCall && !hasFilePath) return null;

  const knownCommands = new Set([
    ...row.receipts.map((receipt) => receipt.command.trim()),
    ...(row.binding?.gate_commands ?? []).map((command) => command.trim()),
  ]);
  const knownFiles = new Set(row.files.map((file) => file.trim()));
  const tokens = MESSAGES[locale].guided.evidence.plainTokens;

  const replaceBareProse = (segment: string): string => {
    let out = stripInlineMarkdown(segment).replace(new RegExp(API_CALL_RE.source, 'g'), tokens.apiCall);
    out = out.replace(new RegExp(FILE_PATH_RE.source, 'gi'), (match) => formatPlainFile(match, tokens.file, locale));
    for (const file of knownFiles) {
      if (!file || FILE_PATH_RE.test(file)) continue;
      out = out.replace(new RegExp(`(?<![\\w./\\\\-])${escapeRegExp(file)}(?![\\w./\\\\-])`, 'g'),
        formatPlainFile(file, tokens.file, locale));
    }
    return out;
  };

  const replaceCodeSpan = (span: string): string => {
    const trimmed = span.trim();
    if (!trimmed) return '';
    if (TEST_COMMAND_RE.test(trimmed)) return tokens.testCommand;
    if (BUILD_COMMAND_RE.test(trimmed)) return tokens.buildCommand;
    if (/^(?:GET|POST|PUT|PATCH|DELETE)\s+\//i.test(trimmed)) return tokens.apiCall;
    if (knownCommands.has(trimmed) || CLI_RUNNER_RE.test(trimmed)) return tokens.command;
    if (knownFiles.has(trimmed) || FILE_PATH_RE.test(trimmed) || FILE_EXT_RE.test(trimmed)) {
      return formatPlainFile(trimmed, tokens.file, locale);
    }
    return locale === 'zh' ? `「${trimmed}」` : trimmed;
  };

  const parts = normalized.split(/(`[^`]+`)/g);
  const plain = parts
    .map((part) => (part.startsWith('`') && part.endsWith('`') && part.length >= 2
      ? replaceCodeSpan(part.slice(1, -1))
      : replaceBareProse(part)))
    .join('');

  const collapsed = (locale === 'zh'
    ? plain.replace(/(?<=\p{Script=Han})\s+(?=\p{Script=Han})/gu, '')
    : plain).replace(/\s+/g, ' ').trim();
  const baseline = stripInlineMarkdown(normalized).replace(/`([^`]+)`/g, '$1').replace(/\s+/g, ' ').trim();
  // Only quoting or spacing changed: that is the original again, not an explanation.
  const bare = (text: string) => text.replace(/[「」\s]/g, '');

  if (!collapsed || bare(collapsed) === bare(baseline)) return null;
  return collapsed;
}

/**
 * What a criterion's cell shows. A row counts as passed only with a receipt and a recorded pass;
 * changed files alone and rows without a link stay neutral.
 */
export function evidenceCell(criterion: Pick<EvidenceCriterion, 'state' | 'result' | 'receipts'>): EvidenceCell {
  if (criterion.state === 'bound_not_run') return 'bound_not_run';
  if (criterion.state === 'receipt' && criterion.receipts.length > 0) {
    if (criterion.result === 'environment_error') return 'receipt_environment_error';
    const result = gateResult(criterion.receipts);
    if (criterion.result === 'failed' || result === 'failed') return 'receipt_failed';
    return criterion.result === 'passed' && result === 'passed' ? 'receipt_passed' : 'receipt_unconfirmed';
  }
  return criterion.state === 'files_only' ? 'files_only' : 'not_linked';
}

/** How the criteria stand. Everything without a clear pass or failure is left for a person to check. */
export function criteriaTally(criteria: readonly EvidenceCriterion[]) {
  const cells = criteria.map(evidenceCell);
  const passed = cells.filter((cell) => cell === 'receipt_passed').length;
  const failed = cells.filter((cell) => cell === 'receipt_failed').length;
  return { passed, failed, pending: cells.length - passed - failed };
}

/** The localized name of a gate target: milestones, tasks and the final gate read as words in Chinese. */
function formatReceiptTarget(targetId: string, locale: Locale): string {
  if (locale !== 'zh' || !isCrossLanguage(targetId, locale)) return targetId;
  if (/^final$/i.test(targetId)) return '验收';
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
  const evidenceCopy = MESSAGES[locale].guided.evidence;
  return (
    <ul className="evidence-matrix__receipts">
      {receiptHistory(receipts, locale).map(({ receipt, flag, label, suffix }) => {
        const environmentError = receipt.environment_error;
        return (
          <li key={receipt.event_id} data-field="receipt" data-passed={flag}
            data-gate-environment-error={environmentError ? 'true' : undefined}>
            <code>{receipt.command}</code>
            <p>
              <strong className={'evidence-matrix__' + suffix}>
                {label}
              </strong>{' · '}{receiptDetail(receipt, card)}{' '}
              {environmentError || flag === 'unconfirmed' ? null : <span className="evidence-matrix__exit-hint">
                {flag ? evidenceCopy.exitCodeOkHint : evidenceCopy.exitCodeFailHint}
              </span>}{' · '}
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

/** A run-level list, folded because it can be long; the heading keeps the count and any failure in sight. */
function RunLevelFold({ title, note, empty, count, failed, field, children }: {
  title: string; note: string; empty: string; count: number; failed?: string | null; field?: string; children: ReactNode;
}) {
  if (!count) {
    return <div className="evidence-matrix__run-level" data-field={field}>
      <h4>{title}</h4>
      <p className="evidence-matrix__note">{note}</p>
      <p className="evidence-matrix__note">{empty}</p>
    </div>;
  }
  return <details className="evidence-matrix__run-level" data-field={field}>
    <summary>
      <h4>{title} ({count})</h4>
      {failed ? <>{' '}<span className="evidence-matrix__state" data-cell="receipt_failed">{failed}</span></> : null}
    </summary>
    <p className="evidence-matrix__note">{note}</p>
    {children}
  </details>;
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

export function EvidenceTable({ evidence, locale, translations, plainTexts, plainLoading, canRevise, onRequestChanges,
  onConfirmBinding, onOpenTask }:
  { evidence: RunEvidenceResponse | null; locale: Locale; translations?: Translations } & PlainTextProps & EvidenceActions) {
  const [ticked, setTicked] = useState<ReadonlySet<string>>(new Set());
  if (!evidence) return null;
  const copy = MESSAGES[locale].guided.evidence;
  const cells = evidence.criteria.map(evidenceCell);
  const rowKey = (row: EvidenceCriterion) => `${row.index}:${row.text}`;
  const selected = evidence.criteria.filter((row, index) => cells[index] !== 'receipt_passed' && ticked.has(rowKey(row)));
  const { passed, failed } = criteriaTally(evidence.criteria);
  const anyReceipt = evidence.run_level_receipts.length > 0 || evidence.criteria.some((row) => row.receipts.length > 0);
  const fileTasks = evidence.file_tasks ?? {};
  // Only the latest result of each check counts; an earlier failure that was fixed does not.
  const runLevelFailed = receiptHistory(evidence.run_level_receipts, locale)
    .filter(({ flag, history }) => flag === false && !history).length;
  const taskNumbers = new Map([...new Set(Object.values(fileTasks).flat())]
    .map((id, index) => [id, String(index + 1)]));
  function fileList(files: string[]) {
    return <ul className="evidence-matrix__files">{files.map((file) => {
      const tasks = fileTasks[file];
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
          <p className="evidence-matrix__summary" data-field="summary">
            {copy.summary(passed, failed, evidence.criteria.length, evidence.summary.environment_error ?? 0)}
          </p>
          <table className="evidence-matrix__table">
            <thead>
              <tr><th scope="col"><Term id="acceptance-criteria">{copy.criterion}</Term></th><th scope="col">{copy.evidenceColumn}</th></tr>
            </thead>
            <tbody>
              {evidence.criteria.map((row, index) => {
                const cell = cells[index];
                const displayText = engineeringText(row.text, locale, translations);
                const modelPlain = plainTexts?.get(row.text.trim());
                const plainDescription = modelPlain !== undefined
                  ? (modelPlain && modelPlain !== displayText.trim() ? modelPlain : null)
                  : plainLoading ? null : plainCriterionDescription(displayText, row, locale);
                const blockMarkdown = hasBlockMarkdown(displayText);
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
                      <span className="evidence-matrix__index">{row.index}.</span>
                      {blockMarkdown ? (
                        <div className="evidence-matrix__criterion-markdown" data-field="criterion-markdown">
                          <MarkdownView markdown={displayText} />
                        </div>
                      ) : (
                        <>
                          {' '}
                          <span className="evidence-matrix__criterion-body" data-field="criterion-markdown">
                            <MarkdownInline text={displayText} />
                          </span>
                        </>
                      )}
                      {plainDescription ? (
                        <p className="evidence-matrix__plain" data-field="plain-description">
                          <span className="evidence-matrix__plain-label">{copy.plainLabel}</span>{' '}
                          <MarkdownInline text={plainDescription} locale={locale} />
                        </p>
                      ) : null}
                    </th>
                    <td>
                      <span className="evidence-matrix__state" data-cell={cell}>{cell === 'receipt_unconfirmed' ? unconfirmed(locale) : copy.states[cell]}</span>
                      {cell === 'receipt_passed' ? <p className="evidence-matrix__note" data-field="state-note">{copy.passedNote}</p> : null}
                      {cell === 'receipt_failed' ? <p className="evidence-matrix__note" data-field="state-note">{copy.failedNote}</p> : null}
                      {cell === 'receipt_environment_error' ? <p className="evidence-matrix__note" data-field="state-note">{copy.environmentErrorNote}</p> : null}
                      {cell === 'files_only' ? <p className="evidence-matrix__note" data-field="state-note">{copy.filesOnlyNote}</p> : null}
                      {cell === 'not_linked' ? <p className="evidence-matrix__note" data-field="state-note">{copy.notLinkedNote}</p> : null}
                      {cell === 'bound_not_run' ? <p className="evidence-matrix__note" data-field="state-note">{copy.boundNotRunNote}{' '}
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
      <RunLevelFold field="run-level" title={copy.runLevel} note={copy.runLevelNote} empty={copy.noRunLevel}
        count={evidence.run_level_receipts.length} failed={runLevelFailed ? copy.runLevelFailed(runLevelFailed) : null}>
        <ReceiptList receipts={evidence.run_level_receipts} locale={locale} />
      </RunLevelFold>
      {evidence.run_level_files ? <RunLevelFold title={copy.runLevelFiles} note={copy.runLevelFilesNote}
        empty={copy.noRunLevelFiles} count={evidence.run_level_files.length}>
        {fileList(evidence.run_level_files)}
      </RunLevelFold> : null}
    </>
  );
}

type LoadState =
  | { runId: string; loader: EvidenceLoader; phase: 'ready'; evidence: RunEvidenceResponse }
  | { runId: string; loader: EvidenceLoader; phase: 'error' };

/**
 * Sign-Off evidence matrix: the acceptance criteria of the run's own blueprint against its gate receipts.
 * Receipts can be linked by a literal citation or a confirmed binding.
 */
export function EvidenceMatrix({ runId, runStatus, receiptRevision, locale, loader, translations, plainTexts, plainLoading, onEvidenceLoaded,
  onEvidenceError, onConfirmBinding, id, ...actions }: {
  runId: string;
  /** Model translations of criterion text, keyed by the original. */
  translations?: Translations;
  /** Read again when the run's status changes (an approval can add final-gate receipts). */
  runStatus?: string;
  receiptRevision?: number;
  locale: Locale;
  loader: EvidenceLoader;
  onEvidenceLoaded?: (evidence: RunEvidenceResponse) => void;
  onEvidenceError?(): void;
  /** Stable anchor for a route landing; the Sign-Off page names this section. */
  id?: string;
} & PlainTextProps & EvidenceActions) {
  const copy = MESSAGES[locale].guided.evidence;
  const [state, setState] = useState<LoadState | null>(null);
  const [attempt, setAttempt] = useState(0);

  useLayoutEffect(() => { setState(null); }, [loader, runId, runStatus, receiptRevision]);
  useEffect(() => {
    let active = true;
    loader(runId).then(
      (evidence) => {
        if (!active) return;
        setState({ runId, loader, phase: 'ready', evidence });
        onEvidenceLoaded?.(evidence);
      },
      () => {
        if (!active) return;
        setState({ runId, loader, phase: 'error' });
        onEvidenceError?.();
      },
    );
    return () => { active = false; };
  }, [loader, runId, runStatus, receiptRevision, attempt, onEvidenceLoaded, onEvidenceError]);

  const current = state?.runId === runId && state.loader === loader ? state : null;
  return (
    <section className="evidence-matrix" id={id} aria-label={copy.title}>
      <h3 className="evidence-matrix__title">{copy.title}</h3>
      <p className="evidence-matrix__guide" data-field="plain-guide">{copy.plainGuide}</p>
      {current?.phase === 'ready' && current.evidence.criteria.some((row) => row.binding) ? null
        : <p className="evidence-matrix__note">{copy.note}</p>}
      {current === null ? <p className="evidence-matrix__note" role="status">{copy.loading}</p>
        : current.phase === 'error' ? (
          <p className="evidence-matrix__note" role="alert">
            {copy.failed}{' '}
            <button type="button" className="evidence-matrix__retry" onClick={() => setAttempt((count) => count + 1)}>{copy.retry}</button>
          </p>
        ) : null}
      {/* Keep the user's checked rows across a failed read and retry, but never display stale verdicts. */}
      <EvidenceTable key={runId} evidence={current?.phase === 'ready' ? current.evidence : null} locale={locale}
        translations={translations} plainTexts={plainTexts} plainLoading={plainLoading} {...actions}
        onConfirmBinding={onConfirmBinding && (async (body) => {
          await onConfirmBinding(body);
          setAttempt((count) => count + 1);
        })} />
    </section>
  );
}
