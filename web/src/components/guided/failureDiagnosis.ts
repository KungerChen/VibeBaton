import type {
  DiagnosisExecution, DiagnosisFacts, DiagnosisRecommendedAction, PostRunHandoffRequest, RetryRunRequest, RunDiagnosisEntry, RunDiagnosisResponse,
} from '../../api/diagnosis';
import { formatDurationSec } from '../../engine/liveClock';
import { MESSAGES, type Locale } from '../../i18n/messages';
import { createLaunchRequestId } from './useGuidedSession';

/** One key per exact submission in this confirmation, including a restored earlier choice. */
export function createRetryConfirmation() {
  const keys = new Map<string, string>();
  return <T extends RetryRunRequest | PostRunHandoffRequest>(body: T) => {
    const request = JSON.stringify(body);
    const idempotency_key = keys.get(request) ?? createLaunchRequestId();
    keys.set(request, idempotency_key);
    return { ...body, idempotency_key };
  };
}

/** Every control the failed-run panel can show; the three `retry_with_*` actions confirm before they run. */
export type FailureActionId =
  | 'retry' | 'diagnose' | 'replan' | 'later' | 'view_diagnosis'
  | 'retry_with_note' | 'retry_with_scope' | 'retry_with_gate_timeout';

export type ConfirmedRetryAction = 'retry_with_note' | 'retry_with_scope' | 'retry_with_gate_timeout';

export interface FailureActionPlan {
  /** The panel's single primary action. */
  primary: FailureActionId;
  secondary: FailureActionId[];
  /** The diagnosis's suggestion behind a `retry_with_scope` or `retry_with_gate_timeout` primary action. */
  executable: DiagnosisRecommendedAction | null;
}

/** M2 caps the scope extension at ten paths and the gate timeout at 7200 seconds; 1800 is the gate default. */
const MAX_ADD_PATHS = 10;
const MAX_GATE_TIMEOUT_SEC = 7200;
export const DEFAULT_GATE_TIMEOUT_SEC = 1800;

export function currentDiagnosis(data: Pick<RunDiagnosisResponse, 'diagnoses' | 'current_id'> | null): RunDiagnosisEntry | null {
  if (!data || data.diagnoses.length === 0) return null;
  return data.diagnoses.find((entry) => entry.diagnosis_id === data.current_id) ?? data.diagnoses[data.diagnoses.length - 1];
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

function failedTask(facts: DiagnosisFacts | null, taskId: string | null | undefined) {
  return facts?.failed_tasks.find((task) => task.task_id === taskId) ?? null;
}

function validScope(action: DiagnosisRecommendedAction | null, facts: DiagnosisFacts | null): boolean {
  const paths = action?.add_paths ?? [];
  return action?.kind === 'retry_with_scope' && failedTask(facts, action.task_id) !== null
    && paths.length > 0 && paths.length <= MAX_ADD_PATHS && paths.every((path) => typeof path === 'string' && path.trim() !== '');
}

function validGateTimeout(action: DiagnosisRecommendedAction | null, facts: DiagnosisFacts | null): boolean {
  const seconds = action?.gate_timeout_sec;
  // The server takes only a whole number above the timeout in force.
  if (action?.kind !== 'retry_with_gate_timeout' || typeof seconds !== 'number' || !Number.isInteger(seconds)
    || seconds <= (facts?.gate_timeout_sec ?? DEFAULT_GATE_TIMEOUT_SEC) || seconds > MAX_GATE_TIMEOUT_SEC) return false;
  const task = action.task_id ? failedTask(facts, action.task_id) : facts?.failed_tasks[0] ?? null;
  return task?.gate_receipts.at(-1)?.exit_code === 124;
}

/**
 * The one primary action of the failed-run panel and the rest, by the RFC's rule table. "Decide later" stays on every
 * row so the drawer can always be left, and the diagnosis view stays reachable wherever a diagnosis exists.
 */
export function primaryFailureAction(
  diagnosis: RunDiagnosisEntry | null,
  facts: DiagnosisFacts | null,
  hasSession: boolean,
): FailureActionPlan {
  const replan: FailureActionId[] = hasSession ? ['replan'] : [];
  const usable = diagnosis?.status === 'completed' && !diagnosis.superseded ? diagnosis : null;
  const action = usable?.recommended_action ?? null;
  if (usable?.category === 'transient') {
    return validGateTimeout(action, facts)
      ? { primary: 'retry_with_gate_timeout', secondary: ['retry', 'retry_with_note', 'view_diagnosis', 'later'], executable: action }
      : { primary: 'retry', secondary: ['retry_with_note', 'view_diagnosis', 'later'], executable: null };
  }
  if (usable?.category === 'deterministic') {
    if (validScope(action, facts)) {
      return { primary: 'retry_with_scope', secondary: ['retry', ...replan, 'view_diagnosis', 'later'], executable: action };
    }
    const noted: FailureActionId[] = action?.kind === 'retry' && action.note?.trim() ? ['retry_with_note'] : [];
    return hasSession
      ? { primary: 'replan', secondary: ['retry', ...noted, 'view_diagnosis', 'later'], executable: null }
      : { primary: 'view_diagnosis', secondary: ['retry', ...noted, 'later'], executable: null };
  }
  return { primary: 'retry', secondary: ['diagnose', ...replan, ...(diagnosis ? ['view_diagnosis' as const] : []), 'later'], executable: null };
}

/**
 * The `/retry` body of a confirmed action: exactly the effects its confirmation listed, or `null` when the diagnosis
 * cannot express them (no note, no task or paths, no whole-number timeout). Nothing is ever sent empty or zero, since
 * the server rejects such a field instead of ignoring it.
 */
export function retryRequestFor(
  action: ConfirmedRetryAction,
  diagnosis: RunDiagnosisEntry,
  note: string,
  idempotencyKey?: string,
): RetryRunRequest | null {
  const suggested = diagnosis.recommended_action;
  // A `diagnosis` note is valid only with its diagnosis_id, which every confirmed request carries.
  const base = { diagnosis_id: diagnosis.diagnosis_id, idempotency_key: idempotencyKey };
  if (action === 'retry_with_note') {
    const text = note.trim();
    if (!text) return null;
    return { ...base, note: text, note_source: text === (suggested?.note ?? '').trim() ? 'diagnosis' : 'human' };
  }
  const forwarded = suggested?.note?.trim() ? { note: suggested.note.trim(), note_source: 'diagnosis' as const } : {};
  if (action === 'retry_with_scope') {
    const taskId = suggested?.task_id?.trim();
    const paths = suggested?.add_paths ?? [];
    if (!taskId || paths.length === 0) return null;
    return { ...base, scope_extension: { task_id: taskId, add_paths: paths }, ...forwarded };
  }
  const seconds = suggested?.gate_timeout_sec;
  if (typeof seconds !== 'number' || !Number.isInteger(seconds) || seconds <= 0) return null;
  return { ...base, gate_timeout_sec: seconds, ...forwarded };
}

type ModelTime = { durationSec: number | null; incomplete?: true };

function modelTime(calls: DiagnosisExecution[]): ModelTime {
  // An executor can exit before reporting a duration, even when other calls did report theirs.
  const recorded = calls.map(call => call.duration_sec).filter((sec): sec is number =>
    sec != null && Number.isFinite(sec) && sec >= 0);
  const durationSec = recorded.length ? recorded.reduce((sum, sec) => sum + sec, 0) : null;
  return recorded.length === calls.length ? { durationSec } : { durationSec, incomplete: true };
}

export function formatDiagnosisTime(value: ModelTime | DiagnosisExecution[], locale: Locale): string {
  const { durationSec, incomplete } = Array.isArray(value) ? modelTime(value) : value;
  const copy = MESSAGES[locale].guided.m3.diagnosis;
  if (durationSec === null) return incomplete ? copy.notRecorded : copy.facts.none;
  const time = durationSec > 0 && durationSec < 0.1
    ? `${durationSec < 0.001 ? '<1' : Math.round(durationSec * 1000)}${locale === 'zh' ? '毫秒' : 'ms'}`
    : formatDurationSec(durationSec, locale);
  return incomplete ? `${time} + ${copy.notRecorded}` : time;
}

export interface FailedTaskSummary extends ModelTime {
  taskId: string;
  moreTasks: number;
  attempts: number;
  lastExitCode: number | null;
}

/** Show the task behind an executable suggestion, or the first failure when no task was specified. */
export function failedTaskSummary(facts: DiagnosisFacts | null, taskId?: string | null): FailedTaskSummary | null {
  const task = taskId ? failedTask(facts, taskId) : facts?.failed_tasks[0];
  if (!facts || !task) return null;
  return {
    taskId: task.task_id,
    moreTasks: facts.failed_tasks.length - 1,
    attempts: task.attempts,
    ...modelTime(task.executions),
    lastExitCode: task.gate_receipts.at(-1)?.exit_code ?? null,
  };
}
