import './GuidedDecisionModal.css';
import { useEffect, useId, useRef, useState, type FormEvent } from 'react';
import { BatonApiClient, type RunDecision } from '../../api/client';
import { MESSAGES, type Locale } from '../../i18n/messages';
import { Button } from '../ui/button';
import { Label, Textarea } from '../ui/input';
import { Modal } from '../ui/Modal';
import { TermScope } from '../term/TermScope';
import { isStaleRunError, localizeGuidedError } from './guidedErrors';

export interface GuidedDecisionOption {
  /** Only choices the backend /resolve endpoint accepts. */
  id: RunDecision;
  label_en: string;
  label_zh: string;
  hint_en: string;
  hint_zh: string;
}

export interface GuidedResolvePayload {
  runId: string;
  taskId: string;
  choice: RunDecision;
  note: string;
}

export type GuidedDecisionResolver = (payload: GuidedResolvePayload) => Promise<unknown>;

export interface GuidedDecisionIssue {
  file?: string;
  message: string;
  suggestedFix?: string;
}

export interface GuidedDecisionContext {
  kind: 'plan_amendment' | 'merge_conflict' | 'general';
  taskTitle?: string;
  milestoneLabel?: string;
  gateStatus?: 'passed' | 'failed' | null;
  allowedPaths?: string[];
  summary?: string;
  issues?: GuidedDecisionIssue[];
}

export interface GuidedDecisionModalProps {
  open: boolean;
  runId: string;
  taskId: string;
  question: string;
  options: GuidedDecisionOption[];
  context?: GuidedDecisionContext;
  onResolved(): void;
  locale: Locale;
  resolver?: GuidedDecisionResolver;
  /** A stale run must no longer offer a decision. */
  onStale?(): void;
  /** Submit button text naming the target, for example "Reply to task T3". */
  submitLabel?: string;
  primary?: boolean;
}

const DEFAULT_OPTIONS: readonly GuidedDecisionOption[] = [
  {
    id: 'approve',
    label_en: 'Approve',
    label_zh: '批准',
    hint_en: 'Accept this direction and let the team continue.',
    hint_zh: '同意继续推进，让团队按当前范围和你的备注往下执行。',
  },
  {
    id: 'reject',
    label_en: 'Reject',
    label_zh: '拒绝',
    hint_en: 'Keep this task paused until the plan is adjusted.',
    hint_zh: '暂不继续这项任务；如需调整任务拆分或白名单，可停止并重新规划。',
  },
];

export const PLAN_AMENDMENT_OPTIONS: readonly GuidedDecisionOption[] = [
  {
    id: 'approve',
    label_en: 'Approve within current file scope',
    label_zh: '按当前文件范围继续放行',
    hint_en: 'Keep the current file whitelist and pass this task on what is achievable within allowed files (deferring out-of-scope edits to integration tasks).',
    hint_zh: '保持当前文件白名单不变，确认只考核白名单内能完成的部分并放行（超出白名单的改动留给后续集成任务；也可在下方备注说明）。',
  },
  {
    id: 'reject',
    label_en: 'Hold task',
    label_zh: '暂不放行（保留暂停）',
    hint_en: 'Keep the run paused here; use Stop & replan afterward if you want to widen file scope or revise the blueprint.',
    hint_zh: '维持暂停状态；如果你希望扩大文件白名单或修改任务拆分，随后可点「停止并重新规划」返回蓝图调整。',
  },
];

const MACHINE_PROMPT_HEADER = /^Task\(s\)\s*\[[^\]]*\]\s*in milestone\s+\S+\s+require human decision\.\s*(?:\r?\n|$)/i;
const MILESTONE_AMENDMENT_PREFIX = /^Milestone\s+\S+\s+reviewer requested PLAN_AMENDMENT:\s*/i;

export function cleanHumanPrompt(raw: string, taskId?: string): string {
  let cleaned = raw.trim().replace(MACHINE_PROMPT_HEADER, '').replace(MILESTONE_AMENDMENT_PREFIX, '').trim();
  if (taskId) {
    const escaped = taskId.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
    const taskPrefix = new RegExp(`^${escaped}(?:\\s*[（(][^）)]*[）)])?\\s*[:：]\\s*`);
    cleaned = cleaned.replace(taskPrefix, '').trim();
  }
  return cleaned || raw.trim();
}

function isRunDecision(value: string): value is RunDecision {
  return value === 'approve' || value === 'reject';
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function parseRecord(value: unknown): Record<string, unknown> | null {
  if (isRecord(value)) return value;
  if (typeof value !== 'string') return null;
  try {
    const parsed: unknown = JSON.parse(value);
    return isRecord(parsed) ? parsed : null;
  } catch {
    return null;
  }
}

function readText(value: unknown): string {
  return typeof value === 'string' ? value.trim() : '';
}

function normalizeOption(value: unknown): GuidedDecisionOption | null {
  if (!isRecord(value)) return null;
  const id = readText(value.id);
  // Drop choices POST /api/runs/<id>/resolve would refuse with HTTP 400.
  if (!isRunDecision(id)) return null;
  const labelEn = readText(value.label_en);
  const hintEn = readText(value.hint_en);
  return {
    id,
    label_en: labelEn || id,
    label_zh: readText(value.label_zh) || labelEn || id,
    hint_en: hintEn,
    hint_zh: readText(value.hint_zh) || hintEn,
  };
}

function readOptions(value: unknown): GuidedDecisionOption[] {
  if (!Array.isArray(value)) return [];
  return value.flatMap((entry) => {
    const option = normalizeOption(entry);
    return option ? [option] : [];
  });
}

function defaultOptions(): GuidedDecisionOption[] {
  return DEFAULT_OPTIONS.map((option) => ({ ...option }));
}

/**
 * Live WAITING_HUMAN events may carry choices in the event row itself or in its decoded
 * `payload` / raw `payload_json`. Only approve/reject are kept; events without usable choices fall back to those defaults.
 */
export function hasExplicitOptions(event: unknown): boolean {
  const row = parseRecord(event);
  if (!row) return false;
  if (readOptions(row.options).length > 0) return true;
  for (const key of ['payload', 'payload_json'] as const) {
    const payload = parseRecord(row[key]);
    if (readOptions(payload?.options).length > 0) return true;
  }
  return false;
}

export function optionsFromEvent(event: unknown): GuidedDecisionOption[] {
  const row = parseRecord(event);
  if (!row) return defaultOptions();

  const direct = readOptions(row.options);
  if (direct.length > 0) return direct;

  for (const key of ['payload', 'payload_json'] as const) {
    const payload = parseRecord(row[key]);
    const options = readOptions(payload?.options);
    if (options.length > 0) return options;
  }

  return defaultOptions();
}

export function buildResolvePayload(
  runId: string,
  taskId: string,
  choice: RunDecision,
  note = '',
): GuidedResolvePayload {
  return { runId, taskId, choice, note: note.trim() };
}

// client.ts exposes resolveRunTask on BatonApiClient; callers may inject a resolver bound to
// the app's own client, while this lazily initialized fallback keeps the default working.
let fallbackClient: BatonApiClient | null = null;
let fallbackReady: Promise<unknown> | null = null;

async function defaultResolver(payload: GuidedResolvePayload): Promise<unknown> {
  const client = fallbackClient ?? (fallbackClient = new BatonApiClient());
  fallbackReady ??= client.init();
  await fallbackReady;
  return client.resolveRunTask(payload.runId, {
    taskId: payload.taskId,
    choice: payload.choice,
    note: payload.note,
  });
}

function ignoreClose(): void {
  // A human gate can only be left through onResolved, after the decision succeeds.
}

/** Shared decision form and submission state for the modal and non-modal drawer. */
export function useGuidedDecisionContent({
  open,
  runId,
  taskId,
  question,
  options,
  context,
  onResolved,
  locale,
  resolver = defaultResolver,
  onStale,
  submitLabel,
  primary = true,
}: GuidedDecisionModalProps) {
  const copy = MESSAGES[locale].guided.decision;
  const questionId = useId();
  const noteId = useId();
  const groupName = useId();
  const [choice, setChoice] = useState<RunDecision | null>(null);
  const [note, setNote] = useState('');
  const [error, setError] = useState<string>();
  const [submitting, setSubmitting] = useState(false);
  const submittingRef = useRef(false);
  const fallbackOptions = context?.kind === 'plan_amendment'
    ? PLAN_AMENDMENT_OPTIONS.map((option) => ({ ...option }))
    : defaultOptions();
  const visibleOptions = options.length > 0 ? options : fallbackOptions;
  const canSubmit = visibleOptions.some((option) => option.id === choice);
  const cleanedQuestion = cleanHumanPrompt(question, taskId);
  const kindLabel = context
    ? context.kind === 'plan_amendment'
      ? copy.kindPlanAmendment
      : context.kind === 'merge_conflict'
        ? copy.kindMergeConflict
        : copy.kindGeneral
    : null;
  const gateLabel = context?.gateStatus === 'passed'
    ? copy.gatePassed
    : context?.gateStatus === 'failed'
      ? copy.gateFailed
      : null;
  const distinctSummary = context?.summary && context.summary.trim() !== cleanedQuestion
    ? context.summary.trim()
    : null;

  useEffect(() => {
    if (!open) return;
    setChoice(null);
    setNote('');
    setError(undefined);
    setSubmitting(false);
    submittingRef.current = false;
  }, [open, runId, taskId]);

  if (!open) return null;

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (submittingRef.current || !canSubmit || !choice) return;
    submittingRef.current = true;
    setSubmitting(true);
    setError(undefined);
    try {
      await resolver(buildResolvePayload(runId, taskId, choice, note));
      onResolved();
    } catch (cause) {
      if (isStaleRunError(cause) && onStale) onStale();
      else setError(localizeGuidedError(cause, locale));
    } finally {
      submittingRef.current = false;
      setSubmitting(false);
    }
  }

  return (
      <div className="guided-decision">
        <p className="guided-decision__intro">{copy.intro}</p>
        {context ? (
          <div className="guided-decision__context">
            {(context.taskTitle || context.milestoneLabel) ? (
              <div className="guided-decision__header">
                {context.taskTitle ? <strong className="guided-decision__task-title">{context.taskTitle}</strong> : null}
                {context.milestoneLabel ? <span className="guided-decision__milestone">{context.milestoneLabel}</span> : null}
              </div>
            ) : null}
            {(kindLabel || gateLabel) ? (
              <div className="guided-decision__badges">
                {kindLabel ? <span className="guided-decision__tag" data-kind={context.kind}>{kindLabel}</span> : null}
                {gateLabel ? <span className="guided-decision__tag" data-gate={context.gateStatus ?? undefined}>{gateLabel}</span> : null}
              </div>
            ) : null}
            {distinctSummary ? (
              <div className="guided-decision__block">
                <span className="guided-decision__block-label">{copy.progressLabel}</span>
                <p className="guided-decision__summary"><TermScope text={distinctSummary} locale={locale} /></p>
              </div>
            ) : null}
            <div className="guided-decision__block">
              <span className="guided-decision__block-label">{copy.blockerLabel}</span>
              <p className="guided-decision__question" id={questionId}>
                <TermScope text={cleanedQuestion} locale={locale} />
              </p>
            </div>
            {context.allowedPaths && context.allowedPaths.length > 0 ? (
              <div className="guided-decision__block">
                <span className="guided-decision__block-label">{copy.allowedPathsLabel}</span>
                <p className="guided-decision__paths">
                  {context.allowedPaths.map((p) => <code key={p} data-term-skip="true">{p}</code>)}
                </p>
              </div>
            ) : null}
            {context.issues && context.issues.length > 0 ? (
              <details className="guided-decision__details">
                <summary>{copy.detailsToggle(context.issues.length)}</summary>
                <ul className="guided-decision__issues">
                  {context.issues.map((issue, idx) => (
                    <li key={idx} className="guided-decision__issue">
                      {issue.file ? <code data-term-skip="true">{issue.file}</code> : null}
                      <p>{issue.message}</p>
                      {issue.suggestedFix ? (
                        <p className="guided-decision__suggestion">
                          <strong>{copy.suggestedFixLabel}: </strong>{issue.suggestedFix}
                        </p>
                      ) : null}
                    </li>
                  ))}
                </ul>
              </details>
            ) : null}
          </div>
        ) : (
          <p className="guided-decision__question" id={questionId}>
            <TermScope text={cleanedQuestion} locale={locale} />
          </p>
        )}

        <div className="guided-decision__options" role="radiogroup" aria-labelledby={questionId}>
          {visibleOptions.map((option) => {
            const label = (locale === 'zh'
              ? option.label_zh || option.label_en
              : option.label_en || option.label_zh) || option.id;
            const hint = locale === 'zh'
              ? option.hint_zh || option.hint_en
              : option.hint_en || option.hint_zh;
            return (
              <label
                key={option.id}
                className={`guided-decision__option${choice === option.id ? ' guided-decision__option--selected' : ''}`}
              >
                <input
                  type="radio"
                  className="guided-decision__radio"
                  name={groupName}
                  value={option.id}
                  checked={choice === option.id}
                  disabled={submitting}
                  onChange={() => {
                    setChoice(option.id);
                    setError(undefined);
                  }}
                />
                <span className="guided-decision__option-body">
                  <span className="guided-decision__option-label">{label}</span>
                  {hint ? <span className="guided-decision__option-hint">{hint}</span> : null}
                </span>
              </label>
            );
          })}
        </div>

        <form className="guided-decision__form" aria-busy={submitting} onSubmit={(event) => void submit(event)}>
          <div className="guided-decision__field">
            <Label htmlFor={noteId}>{copy.noteLabel}</Label>
            <Textarea
              id={noteId}
              rows={3}
              value={note}
              disabled={submitting}
              onChange={(event) => {
                setNote(event.currentTarget.value);
                setError(undefined);
              }}
            />
          </div>
          {error ? <p className="guided-decision__error" role="alert">{error}</p> : null}
          <div className="guided-decision__actions">
            <Button type="submit" variant="default" primary={primary} disabled={!canSubmit || submitting}>
              {submitting ? copy.submitting : submitLabel ?? copy.submit}
            </Button>
          </div>
        </form>
      </div>
  );
}

/** Compatibility modal; the workbench uses the same decision form in a non-modal drawer. */
export function GuidedDecisionModal(props: GuidedDecisionModalProps) {
  const content = useGuidedDecisionContent(props);
  if (!props.open) return null;
  return <Modal open={props.open} title={MESSAGES[props.locale].guided.decision.title} onClose={ignoreClose}>
    <div data-confirm-open="true">{content}</div>
  </Modal>;
}
