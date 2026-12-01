import type { EvidenceCriterion, RunEvidenceResponse } from '../../api/client';
import { MESSAGES, type Locale } from '../../i18n/messages';
import type { ExpressionStyle } from '../../lib/expressionStyle';
import { engineeringText } from './engineeringText';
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
}

export function isCompletedTask(status: unknown): boolean {
  return status === 'PASSED' || status === 'COMPLETED';
}

function plainText(value: string): string {
  return value
    .replace(/^\s*\[?M\d+[-_ ]?T\d+\b\]?\s*[:：.、-]?\s*/i, '')
    .replace(/\b(?:commit|sha)\s*[:=]?\s*[0-9a-f]{7,40}\b/gi, '')
    .replace(/\b(?:[0-9a-f]{40}|(?=[0-9a-f]*\d)(?=[0-9a-f]*[a-f])[0-9a-f]{7,39})\b/gi, '')
    .replace(/\bexit_code(?:\s*[:=]\s*-?\d+)?\b|\bgate_receipt\b/gi, '')
    .replace(/\([\s,，;；]*\)|（[\s,，;；]*）/g, '')
    .replace(/\s+([.。,，!?！？])/g, '$1')
    .replace(/\s+/g, ' ')
    .trim();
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
    if (criterion.result === 'passed' && criterion.receipts.some((receipt) => receipt.exit_code === 0 && receipt.passed)) return;
  }
  if (criterion.state === 'files_only') return copy.filesOnly;
  if (criterion.state === 'bound_not_run') return copy.boundNotRun;
  return copy.unlinked;
}

function criterionTitle(criterion: EvidenceCriterion, technical: boolean, copy: OutcomeCopy, locale: Locale): string {
  const commands = new Set([...criterion.receipts.map(receipt => receipt.command), ...(criterion.binding?.gate_commands ?? [])]);
  let prose = criterion.text.replace(/`([^`]+)`/g, (_, text: string) => commands.has(text) ? copy.automatedCheck : text);
  for (const file of criterion.files) prose = prose.replace('（' + file + '）', '').replace(' (' + file + ')', '');
  const title = engineeringText(plainText(prose), locale, 'criterion', criterion.files);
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

export function buildSignOffOutcome({ summary, evidence, runStatus, style, locale }: {
  summary: SignOffSummary;
  evidence?: RunEvidenceResponse;
  runStatus: string;
  style: ExpressionStyle;
  locale: Locale;
}): SignOffOutcome {
  const copy = MESSAGES[locale].guided.m3.signOff.outcome;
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
    const localized = title === task.id || !prose ? copy.untitled : engineeringText(prose, locale, 'task', files, task.role);
    const item: OutcomeItem = {
      key: 'task-' + task.id,
      title: technical && locale === 'en' && !/\p{Script=Han}/u.test(task.id)
        ? '[' + task.id + '] ' + localized : localized,
      summary: note && engineeringText(plainText(note), locale, 'note', files, task.role),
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
      title: criterionTitle(criterion, technical, copy, locale),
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
  };
}
