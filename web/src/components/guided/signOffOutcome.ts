import type { EvidenceCriterion, RunEvidenceResponse } from '../../api/client';
import { MESSAGES, type Locale } from '../../i18n/messages';
import type { ExpressionStyle } from '../../lib/expressionStyle';
import { engineeringText, needsTranslation, type Translations } from './engineeringText';
import type { SignOffSummary } from './GuidedSignOffPanel';

type OutcomeCopy = (typeof MESSAGES)[Locale]['guided']['m3']['signOff']['outcome'];

export interface OutcomeItem {
  key: string;
  title: string;
  summary?: string;
  reason?: string;
  files: string[];
  commands: string[];
}

export interface SignOffOutcome {
  intro: string;
  checks: string;
  changedCount: number;
  completed: OutcomeItem[];
  incomplete: OutcomeItem[];
  /** Original texts that still read in the other language and have no model translation yet. */
  untranslated: string[];
}

export function isCompletedTask(status: unknown): boolean {
  return status === 'PASSED' || status === 'COMPLETED';
}

/** `keepLines` keeps the line breaks a Markdown summary needs for its headings and lists. */
function plainText(value: string, keepLines = false): string {
  const text = value
    .replace(/^\s*\[?M\d+[-_ ]?T\d+\b\]?\s*[:：.、-]?\s*/i, '')
    .replace(/\b(?:commit|sha)\s*[:=]?\s*[0-9a-f]{7,40}\b/gi, '')
    .replace(/\b(?:[0-9a-f]{40}|(?=[0-9a-f]*\d)(?=[0-9a-f]*[a-f])[0-9a-f]{7,39})\b/gi, '')
    .replace(/\bexit_code(?:\s*[:=]\s*-?\d+)?\b|\bgate_receipt\b/gi, '')
    .replace(/\([\s,，;；]*\)|（[\s,，;；]*）/g, '')
    .replace(/[^\S\n]+([.。,，!?！？])/g, '$1');
  // A one-line title is shown as plain text, so Markdown emphasis would appear as literal asterisks.
  return keepLines
    ? text.replace(/\r\n?/g, '\n').replace(/[^\S\n]+$/gm, '').replace(/\n{3,}/g, '\n\n').trim()
    : text.replace(/(\*\*|__)(?=\S)(.+?)(?<=\S)\1/g, '$2')
      .replace(/\s+([.。,，!?！？])/g, '$1').replace(/\s+/g, ' ').trim();
}

function taskReason(status: string, copy: OutcomeCopy): string {
  switch (status) {
    case 'FAILED': return copy.taskFailed;
    case 'RUNNING':
    case 'GATE_CHECKING':
    case 'REVIEWING': return copy.taskRunning;
    case 'WAITING_HUMAN': return copy.taskWaiting;
    case 'SKIPPED': return copy.taskSkipped;
    default: return copy.taskPending;
  }
}

function criterionReason(criterion: EvidenceCriterion, copy: OutcomeCopy): string | undefined {
  if (criterion.state === 'receipt') {
    if (criterion.result === 'failed') return copy.checkFailed;
    if (criterion.result === 'environment_error') return copy.checkEnvironmentError;
    if (criterion.result === 'passed' && criterion.receipts.some((receipt) => receipt.exit_code === 0 && receipt.passed)) return;
  }
  if (criterion.state === 'files_only') return copy.filesOnly;
  if (criterion.state === 'bound_not_run') return copy.boundNotRun;
  return copy.unlinked;
}

function criterionTitle(criterion: EvidenceCriterion, technical: boolean, copy: OutcomeCopy, locale: Locale,
  localize: (text: string) => string): string {
  const commands = new Set([...criterion.receipts.map(receipt => receipt.command), ...(criterion.binding?.gate_commands ?? [])]);
  const clean = (text: string, swapCommands: boolean) => {
    let prose = text.replace(/`([^`]+)`/g, (_, item: string) => swapCommands && commands.has(item) ? copy.automatedCheck : item);
    for (const file of criterion.files) prose = prose.replace('（' + file + '）', '').replace(' (' + file + ')', '');
    prose = plainText(prose);
    // A swapped-in check name keeps the space the English command had; Chinese runs without one.
    return locale === 'zh' ? prose.replace(/(?<=\p{Script=Han})\s+(?=\p{Script=Han})/gu, '') : prose;
  };
  // The built-in dictionary reads the criterion with its commands already named as checks.
  const swapped = clean(criterion.text, true);
  let title: string;
  if (!needsTranslation(swapped, locale)) title = engineeringText(swapped, locale);
  else {
    // Otherwise translate the whole criterion, the same text the evidence table shows, and name the
    // commands only once it is translated; an untranslated original stays whole.
    const localized = localize(criterion.text);
    title = clean(localized, localized !== criterion.text.trim());
  }
  return technical ? '#' + criterion.index + ' ' + title : title;
}

function runProgress(status: string, copy: OutcomeCopy): string {
  switch (status) {
    case 'PLANNING':
    case 'RUNNING': return copy.running;
    case 'READY_FOR_FINAL_GATE': return copy.ready;
    case 'PAUSED': return copy.paused;
    case 'WAITING_HUMAN': return copy.waiting;
    case 'FAILED': return copy.stopped;
    case 'SUPERSEDED': return copy.superseded;
    case 'COMPLETED': return copy.merged;
    default: return '';
  }
}

export function buildSignOffOutcome({ summary, evidence, runStatus, style, locale, translations }: {
  summary: SignOffSummary;
  evidence?: RunEvidenceResponse;
  runStatus: string;
  style: ExpressionStyle;
  locale: Locale;
  translations?: Translations;
}): SignOffOutcome {
  const copy = MESSAGES[locale].guided.m3.signOff.outcome;
  const untranslated = new Set<string>();
  const localize = (text: string) => {
    if (needsTranslation(text, locale) && !translations?.has(text.trim())) untranslated.add(text.trim());
    return engineeringText(text, locale, translations);
  };
  const technical = style.clarity === 'technical';
  const filesByTask = new Map<string, string[]>();
  const commandsByTask = new Map<string, Set<string>>();

  for (const [file, taskIds] of Object.entries(evidence?.file_tasks ?? {})) {
    for (const id of taskIds) {
      const files = filesByTask.get(id) ?? [];
      files.push(file);
      filesByTask.set(id, files);
    }
  }
  if (technical && evidence) {
    const receipts = [...evidence.run_level_receipts, ...evidence.criteria.flatMap((criterion) => criterion.receipts)];
    for (const receipt of receipts) {
      const id = receipt.scope === 'task' ? receipt.target_id
        : receipt.scope === 'merge' && receipt.target_id.startsWith('task_') ? receipt.target_id.slice(5) : null;
      if (id === null) continue;
      const commands = commandsByTask.get(id) ?? new Set<string>();
      commands.add(receipt.command);
      commandsByTask.set(id, commands);
    }
  }

  function visibleFiles(files: string[]) {
    if (style.clarity === 'plain') return [];
    return technical ? files : [...new Set(files.map((file) => file.split(/[/\\]/).at(-1) || file))];
  }

  const completed: OutcomeItem[] = [];
  const incomplete: OutcomeItem[] = [];
  for (const task of summary.deliverables ?? []) {
    const done = isCompletedTask(task.status);
    const title = task.title.trim();
    const note = evidence?.task_summaries?.[task.id] || task.summary;
    const files = filesByTask.get(task.id) ?? [];
    const prose = plainText(title);
    const localized = title === task.id || !prose ? copy.untitled : localize(prose);
    const item: OutcomeItem = {
      key: 'task-' + task.id,
      title: technical && locale === 'en' && !/\p{Script=Han}/u.test(task.id)
        ? '[' + task.id + '] ' + localized : localized,
      summary: note && localize(plainText(note, true)),
      reason: done ? undefined : taskReason(task.status, copy),
      files: visibleFiles(files),
      commands: [...(commandsByTask.get(task.id) ?? [])],
    };
    (done ? completed : incomplete).push(item);
  }

  for (const criterion of evidence?.criteria ?? []) {
    const reason = criterionReason(criterion, copy);
    const commands = technical ? [...new Set([
      ...(criterion.binding?.confirmed ? criterion.binding.gate_commands : []),
      ...criterion.receipts.map((receipt) => receipt.command),
    ])] : [];
    const item: OutcomeItem = {
      key: 'criterion-' + criterion.index + '-' + criterion.text,
      title: criterionTitle(criterion, technical, copy, locale, localize),
      reason,
      files: visibleFiles(criterion.files),
      commands,
    };
    (reason ? incomplete : completed).push(item);
  }

  const tone = style.tone === 'friendly' ? copy.friendly(incomplete.length)
    : style.tone === 'strict' ? copy.strict : copy.direct(completed.length, incomplete.length);
  return {
    intro: [runProgress(runStatus, copy), tone].filter(Boolean).join(locale === 'zh' ? '' : ' '),
    checks: MESSAGES[locale].guided.signOff.testsSummary(summary.testsPassed, summary.testsTotal),
    changedCount: summary.changedFiles.length,
    completed,
    incomplete,
    untranslated: [...untranslated],
  };
}
