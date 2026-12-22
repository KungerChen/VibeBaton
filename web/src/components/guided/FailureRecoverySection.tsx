import { useCallback, useEffect, useId, useMemo, useRef, useState } from 'react';
import type { RunSnapshot } from '../../api/client';
import type { PostRunHandoffRequest, RetryModelOption, RunHandoffInfo, RunHandoffResponse } from '../../api/diagnosis';
import { LIVE_EVENT_LIMIT } from '../../state/runStore';
import { MESSAGES, type Locale } from '../../i18n/messages';
import { formatProviderDisplay } from '../../i18n/presets';
import { activeCooldowns, buildProviderQuotaView } from '../../lib/providerQuota';
import type { ProviderQuotaEntry } from '../../types/graph';
import { ModelPicker, type ModelPickerOption } from '../ui/ModelPicker';
import type { FailureDiagnosisBinding } from './FailureDiagnosisSummary';
import type { QuotaRowInput } from './QuotaStatus';
import { createLaunchRequestId } from './useGuidedSession';
import './FailureDiagnosis.css';

export interface FailureRecoverySectionProps {
  runId: string;
  locale: Locale;
  blocked: boolean;
  diagnosis?: FailureDiagnosisBinding;
  /**
   * The run's repair state, from `summarizeRepairFailures(events)`. On a repair-contract run it turns retry into a
   * per-task choice and lists each failed task's open issues; absent or legacy, retry and handoff keep the old form.
   * `null` means the run history is still being read: the panel waits rather than offer the legacy batch retry.
   */
  repair?: RepairFailureSummary | null;
  /** Provider quota rows used only to label cooling channels in the retry model picker. */
  quotas?: readonly QuotaRowInput[] | null;
  nowSec?: number;
}

function cooldownProviderSet(quotas: readonly QuotaRowInput[] | null | undefined, nowSec: number): Set<string> {
  const numeric = (value: unknown) => typeof value === 'number' ? value : null;
  const cooldowns = (quotas ?? []).map((row): ProviderQuotaEntry => ({
    provider: typeof row.provider === 'string' ? row.provider : '',
    cooldown_until: numeric(row.cooldown_until) ?? 0,
    consecutive_429s: numeric(row.consecutive_429s) ?? 0,
    reset_at: numeric(row.reset_at),
    updated_at: numeric(row.updated_at),
    last_rate_limit_at: numeric(row.last_rate_limit_at),
    quota_kind: typeof row.quota_kind === 'string' ? row.quota_kind : '',
    rate_limit_summary: typeof row.rate_limit_summary === 'string' ? row.rate_limit_summary : '',
  }));
  return new Set(activeCooldowns(buildProviderQuotaView({ cooldowns, nowSec })).map((entry) => entry.provider));
}

/** One node's repair facts from its events: open issue IDs, rounds used and why repair stopped. */
export interface NodeRepairSummary {
  unresolved: string[];
  repairsUsed: number | null;
  repairLimit: number | null;
  /** A server reason code such as `budget_exhausted`; null while repair has not stopped this cycle. */
  stopReason: string | null;
}

export interface RepairFailureSummary {
  /** `repair_contract` of `run_created`; null on runs created before Phase 32. */
  contract: number | null;
  /** By `task:<id>` or `milestone:<id>`. */
  nodes: Record<string, NodeRepairSummary>;
}

const ISSUE_ID = /^[A-Za-z][\w.-]{0,31}$/;
const REASON_CODE = /^[a-z][a-z0-9_]{0,63}$/;

function eventPayload(event: Record<string, unknown>): Record<string, unknown> {
  const raw = event.payload ?? event.payload_json;
  let value: unknown = raw;
  if (typeof raw === 'string') {
    try { value = JSON.parse(raw); } catch { return {}; }
  }
  return typeof value === 'object' && value !== null && !Array.isArray(value) ? value as Record<string, unknown> : {};
}

function issueIds(value: unknown): string[] {
  return Array.isArray(value) ? value.filter((id): id is string => typeof id === 'string' && ISSUE_ID.test(id)) : [];
}

function count(value: unknown): number | null {
  return typeof value === 'number' && Number.isInteger(value) && value >= 0 ? value : null;
}

/**
 * Per-node repair facts from the run's events, oldest first. Only IDs, counts and reason codes are kept; model text
 * never reaches the recovery panel. An explicit retry of a node starts a new cycle: its budget and stop reset, its
 * open issues stay until a review closes them.
 */
export function summarizeRepairFailures(events: readonly Record<string, unknown>[]): RepairFailureSummary {
  let contract: number | null = null;
  const nodes: Record<string, NodeRepairSummary> = {};
  const node = (key: string) => (nodes[key] ??= { unresolved: [], repairsUsed: null, repairLimit: null, stopReason: null });
  for (const event of events) {
    const payload = eventPayload(event);
    const taskId = typeof event.task_id === 'string' && event.task_id ? event.task_id : null;
    const milestoneId = typeof event.milestone_id === 'string' && event.milestone_id ? event.milestone_id : null;
    const key = taskId ? `task:${taskId}` : milestoneId ? `milestone:${milestoneId}` : null;
    switch (event.kind) {
      case 'run_created':
        contract = count(payload.repair_contract);
        break;
      case 'review_issues_updated': {
        if (!key) break;
        const entry = node(key);
        const resolved = new Set(issueIds(payload.resolved));
        const open = [...entry.unresolved, ...issueIds(payload.new_finding), ...issueIds(payload.persistent),
          ...issueIds(payload.regression)].filter((id) => !resolved.has(id));
        entry.unresolved = [...new Set(open)];
        break;
      }
      case 'repair_routing':
      case 'repair_stopped': {
        const stopped = event.kind === 'repair_stopped';
        if (!key || (!stopped && payload.phase !== 'plan' && payload.phase !== 'result')) break;
        const entry = node(key);
        // A planned round may never run. Only older confirmed dispatches omit the actual count.
        const target = payload.actual_target;
        const legacyDispatch = !stopped && payload.phase === 'result' && payload.status === 'dispatched'
          && !Object.hasOwn(payload, 'repairs_used') && typeof target === 'object' && target !== null
          && !Array.isArray(target) && Object.keys(target).length > 0;
        entry.repairsUsed = count(legacyDispatch ? payload.round : payload.repairs_used) ?? entry.repairsUsed;
        entry.repairLimit = count(payload.repair_limit) ?? entry.repairLimit;
        if (stopped || (payload.phase === 'result' && payload.status === 'stopped')) {
          entry.stopReason = typeof payload.reason === 'string' && REASON_CODE.test(payload.reason) ? payload.reason : 'unknown';
        }
        if (stopped && Array.isArray(payload.unresolved)) entry.unresolved = [...new Set(issueIds(payload.unresolved))];
        break;
      }
      case 'failure_retried': {
        // A retry or a hand-back names the nodes it reopens; each starts a new cycle.
        const reopened = [
          ...(Array.isArray(payload.task_ids) ? payload.task_ids : []).map((id) => `task:${String(id)}`),
          ...(Array.isArray(payload.milestone_ids) ? payload.milestone_ids : []).map((id) => `milestone:${String(id)}`),
        ];
        for (const nodeKey of reopened) {
          const entry = nodes[nodeKey];
          if (entry) Object.assign(entry, { repairsUsed: null, repairLimit: null, stopReason: null });
        }
        break;
      }
    }
  }
  return { contract, nodes };
}

type RunHistoryClient = { getRun?(id: string): Promise<Pick<RunSnapshot, 'events'>> };

/**
 * The shown run's repair state. The live snapshot keeps only the latest `LIVE_EVENT_LIMIT` events, which can drop
 * `run_created` (the contract version) and early review events; a full window is then re-read from the run history.
 * Until that read lands the result is `null`, so a repair-contract run never falls back to the legacy batch retry.
 */
export function useRepairSummary(
  runId: string | null | undefined, events: readonly Record<string, unknown>[], client?: RunHistoryClient,
): RepairFailureSummary | null | undefined {
  const truncated = Boolean(runId && events.length >= LIVE_EVENT_LIMIT && typeof client?.getRun === 'function');
  const latestEventId = events.at(-1)?.id;
  const live = useMemo(() => (runId && !truncated ? summarizeRepairFailures(events) : undefined), [runId, truncated, events]);
  const [history, setHistory] = useState<{ runId: string; latestEventId: unknown; summary: RepairFailureSummary }>();
  useEffect(() => {
    if (!truncated || !runId || !client?.getRun) return;
    let active = true;
    client.getRun(runId).then((snapshot) => {
      if (active) setHistory({ runId, latestEventId, summary: summarizeRepairFailures(snapshot.events) });
    }, () => { /* Keep the legacy-safe absence; the next event retries the read. */ });
    return () => { active = false; };
  }, [truncated, runId, latestEventId, client]);
  if (!truncated) return live;
  return history && history.runId === runId && history.latestEventId === latestEventId ? history.summary : null;
}

type HandoffRerun = 'auto' | 'verify' | 'rerun';

// Moves to the shared message resources when the Studio wiring lands; kept here so this panel stays self-contained.
const REPAIR_COPY = {
  en: {
    failedTasks: 'Failed tasks',
    openTitle: 'Still open from review or repair',
    milestonePrefix: 'Milestone ',
    openIssues: (ids: string) => `Open issues: ${ids}`,
    noOpenIssues: 'No open review issues recorded',
    rounds: (used: number, limit: number) => `Repair rounds used: ${used}/${limit}`,
    stopped: (reason: string) => `Stopped: ${reason}`,
    stopReasons: {
      budget_exhausted: 'repair rounds used up',
      no_eligible_upgrade: 'no eligible upgrade target',
      locked: 'automatic upgrade is locked',
      cooldown_exceeded: 'provider cooldown exceeded the wait limit',
      blocked: 'the repair reported it could not fix an issue',
      no_effective_increment: 'the repair changed nothing',
      untrusted_repair_output: 'the repair output could not be trusted',
      empty_scope: 'no files may be changed for these issues',
    } as Record<string, string>,
    nextSteps: 'You can pick another model and retry, hand the fix back by hand, or stop and replan.',
    targets: 'Retry these tasks',
    retryOne: (task: string) => `Retry only ${task}`,
    retrySelected: (n: number) => `Retry ${n} selected tasks`,
    scopeOne: (task: string, model: string) => `Only ${task} starts a new cycle, on ${model}.`,
    scopeMany: (tasks: string, model: string) => `${tasks} each start a new cycle, all on ${model}.`,
    kept: (tasks: string) => `${tasks} stay failed with their model and counts. The milestone waits until every failed task is fixed.`,
    noTarget: 'Select at least one task.',
    handoffTitle: 'After hand-back',
    handoffAuto: 'Decide by the change (default)',
    handoffAutoHint: 'Tasks the commit touches are verified on it; a task without tests is reimplemented. Untouched tasks stay failed.',
    handoffVerify: 'Verify only, do not reimplement',
    handoffVerifyHint: 'Tasks the commit touches are verified on it. Verification still runs. Untouched tasks stay failed.',
    handoffRerun: 'Reimplement every failed task',
    handoffRerunHint: (tasks: string) => `Reimplemented from your commit, then verified: ${tasks}`,
    handoffFailed: (tasks: string) => `Failed now: ${tasks}`,
  },
  zh: {
    failedTasks: '失败任务',
    openTitle: '审核或返修仍未了结',
    milestonePrefix: '里程碑 ',
    openIssues: (ids: string) => `未结问题：${ids}`,
    noOpenIssues: '没有记录到未结的审核问题',
    rounds: (used: number, limit: number) => `返修轮次：已用 ${used}/${limit}`,
    stopped: (reason: string) => `已停止：${reason}`,
    stopReasons: {
      budget_exhausted: '返修轮次已用完',
      no_eligible_upgrade: '没有合资格的升档目标',
      locked: '自动升档已锁定',
      cooldown_exceeded: '提供方冷却超过等待上限',
      blocked: '返修报告有问题无法修复',
      no_effective_increment: '返修没有带来任何改动',
      untrusted_repair_output: '返修输出不可信',
      empty_scope: '这些问题没有可修改的文件',
    } as Record<string, string>,
    nextSteps: '可以改选模型后重试、人工修复后交还，或停止并重新规划。',
    targets: '重试这些任务',
    retryOne: (task: string) => `只重试 ${task}`,
    retrySelected: (n: number) => `重试所选的 ${n} 个任务`,
    scopeOne: (task: string, model: string) => `只有 ${task} 开始新一轮，使用 ${model}。`,
    scopeMany: (tasks: string, model: string) => `${tasks} 各自开始新一轮，都使用 ${model}。`,
    kept: (tasks: string) => `${tasks} 保持失败，模型和计数不变。全部失败任务解决前，里程碑不会放行。`,
    noTarget: '至少选择一个任务。',
    handoffTitle: '交还之后',
    handoffAuto: '按改动判断（默认）',
    handoffAutoHint: '提交涉及的任务在交还提交上验证；没有测试的任务重新实现。未涉及的任务保持失败。',
    handoffVerify: '只验证，不重新实现',
    handoffVerifyHint: '提交涉及的任务在交还提交上验证，验证照常进行。未涉及的任务保持失败。',
    handoffRerun: '重新实现全部失败任务',
    handoffRerunHint: (tasks: string) => `从你的提交出发重新实现并验证：${tasks}`,
    handoffFailed: (tasks: string) => `当前失败：${tasks}`,
  },
} satisfies Record<Locale, unknown>;

type RepairCopy = (typeof REPAIR_COPY)[Locale];

function stopReasonText(reason: string, copy: RepairCopy): string {
  return Object.hasOwn(copy.stopReasons, reason) ? copy.stopReasons[reason] : reason;
}

function listIds(ids: readonly string[], locale: Locale): string {
  return ids.join(locale === 'zh' ? '、' : ', ');
}

/**
 * Nodes that still carry open review issues or a repair stop, for screens that must not read as all clear (sign-off).
 * Renders nothing when every node is settled.
 */
export function RepairOpenItems({ repair, locale }: { repair?: RepairFailureSummary | null; locale: Locale }) {
  const copy = REPAIR_COPY[locale];
  const open = Object.entries(repair?.nodes ?? {}).filter(([, node]) => node.unresolved.length || node.stopReason);
  if (!open.length) return null;
  return (
    <section className="failure-recovery__tasks" data-field="repair-open-items" role="status">
      <p className="failure-diagnosis__status">{copy.openTitle}</p>
      <ul>
        {open.map(([key, node]) => (
          <li key={key} data-node={key}>
            <code>{key.replace(/^task:/, '').replace(/^milestone:/, copy.milestonePrefix)}</code>
            {node.unresolved.length > 0 && <span data-field="open-issues"> {copy.openIssues(listIds(node.unresolved, locale))}</span>}
            {node.stopReason && <span data-field="stop-reason"> {copy.stopped(stopReasonText(node.stopReason, copy))}</span>}
          </li>
        ))}
      </ul>
    </section>
  );
}

type RecoveryCopy = (typeof MESSAGES)[Locale]['guided']['relay']['failureRecovery'];
type RecoveryError = keyof RecoveryCopy['errors'];
type RecoveryAction = 'retry' | 'prepare' | 'return';
type CopyField = 'handoff-path' | 'handoff-branch';
type Snapshot = { data: RunHandoffResponse; open: boolean };
type RetryDraft = { model: string; effort: string; note: string; tasks: string[] };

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

export function FailureRecoverySection({ runId, locale, blocked, diagnosis, repair, quotas, nowSec }: FailureRecoverySectionProps) {
  const copy = MESSAGES[locale].guided.relay.failureRecovery;
  const repairCopy = REPAIR_COPY[locale];
  const client = diagnosis?.client;
  const enabled = typeof client?.getRunHandoff === 'function';
  const confirmTitle = useId();
  const [snapshot, setSnapshot] = useState<Snapshot | null>(null);
  const [draft, setDraft] = useState<RetryDraft | null>(null);
  const [reviewNote, setReviewNote] = useState('');
  const [rerun, setRerun] = useState<HandoffRerun>('auto');
  const [submitting, setSubmitting] = useState<RecoveryAction | null>(null);
  const [retryError, setRetryError] = useState<RecoveryError>();
  const [handoffError, setHandoffError] = useState<RecoveryError>();
  const [copied, setCopied] = useState<Partial<Record<CopyField, string>>>({});
  const latestRead = useRef(0);
  const submitPending = useRef(false);
  const lastReturn = useRef<{ request: string; key: string }>(undefined);
  // One key per exact retry request: a changed target or model is a new request, a resubmission reuses its key.
  const retryKeys = useRef(new Map<string, string>());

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
  if (!diagnosis || !enabled || !visible || repair === null) return null;
  const { handoff, retry_models: models, failed_models: failedModels } = visible.data;
  if (!handoff && !models.length && !handoffError) return null;

  const failed = new Set(failedModels.map((target) => target.split('@', 1)[0]));
  const preferred = models.find((option) => !failed.has(modelId(option))) ?? models[0];
  const selected = models.find((option) => modelId(option) === draft?.model);
  const draftEffort = draft?.effort ?? '';
  const efforts = selected?.efforts ?? [];
  const effort = efforts.includes(draftEffort) ? draftEffort : selected?.default_effort ?? '';
  const postHandoff = client?.postRunHandoff;
  // Only repair-contract runs accept a task selector; older runs keep the retry of every failure.
  const failedTasks = repair?.contract === 1 ? handoff?.failed_task_ids ?? [] : [];
  const retryModel = selected ? `${modelId(selected)}${effort && efforts.length ? `@${effort}` : ''}` : '';
  const retryModelLabel = selected
    ? `${formatProviderDisplay(selected.provider)} / ${selected.label}${effort && efforts.length ? ` @${effort}` : ''}` : '';
  const selectedModelId = selected ? modelId(selected) : '';
  const modelOptions: ModelPickerOption[] = models.map((option) => {
    const extra = option as RetryModelOption & {
      context_window?: number;
      provider_context_windows?: Record<string, number>;
    };
    return {
      id: modelId(option),
      label: `${option.label}${failed.has(modelId(option)) ? copy.failedSuffix : ''}`,
      provider: option.provider,
      model: option.model,
      contextWindow: extra.provider_context_windows?.[option.provider] ?? extra.context_window,
      provider_context_windows: extra.provider_context_windows,
    };
  });
  const chosen = draft ? failedTasks.filter((task) => draft.tasks.includes(task)) : [];
  const quotaNowSec = nowSec ?? Math.floor(Date.now() / 1000);
  const sortContext = {
    readyProviders: models.map((option) => option.provider),
    cooldownProviders: cooldownProviderSet(quotas, quotaNowSec),
  };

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
    retryKeys.current = new Map();
    setDraft({ model: modelId(preferred), effort: preferred.default_effort, note: '', tasks: [...failedTasks] });
  }

  function retry() {
    if (!draft || !selected || !diagnosis || (failedTasks.length > 0 && !chosen.length)) return;
    void submit('retry', async () => {
      const note = draft.note.trim();
      const body = {
        retry_model: retryModel, ...(note ? { note, note_source: 'human' as const } : {}),
        ...(failedTasks.length ? { retry_task_ids: chosen } : {}),
      };
      const request = JSON.stringify(body);
      const idempotency_key = retryKeys.current.get(request) ?? createLaunchRequestId();
      retryKeys.current.set(request, idempotency_key);
      await diagnosis.client.retryRun(runId, { ...body, idempotency_key });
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
      const choice: Pick<PostRunHandoffRequest, 'rerun_failed_tasks'> = failedTasks.length && rerun !== 'auto'
        ? { rerun_failed_tasks: rerun === 'rerun' } : {};
      const request = JSON.stringify([note, choice]);
      if (lastReturn.current?.request !== request) lastReturn.current = { request, key: createLaunchRequestId() };
      await postHandoff.call(client, runId, {
        action: 'return', ...(note ? { note } : {}), ...choice, idempotency_key: lastReturn.current.key,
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

  function taskFacts(task: string) {
    const facts = repair?.nodes[`task:${task}`];
    return (
      <>
        <code>{task}</code>
        <span data-field="open-issues">
          {' '}{facts?.unresolved.length ? repairCopy.openIssues(listIds(facts.unresolved, locale)) : repairCopy.noOpenIssues}
        </span>
        {facts?.repairsUsed != null && facts.repairLimit != null && (
          <span data-field="repair-rounds"> {repairCopy.rounds(facts.repairsUsed, facts.repairLimit)}</span>
        )}
        {facts?.stopReason && <span data-field="stop-reason"> {repairCopy.stopped(stopReasonText(facts.stopReason, repairCopy))}</span>}
      </>
    );
  }

  function failedTaskList() {
    const selecting = !!draft;
    return (
      <fieldset className="failure-recovery__tasks" data-field="failed-tasks">
        <legend>{selecting ? repairCopy.targets : repairCopy.failedTasks}</legend>
        <ul>
          {failedTasks.map((task) => (
            <li key={task} data-task={task}>
              {draft ? (
                <label>
                  <input type="checkbox" data-field="retry-task" value={task} checked={draft.tasks.includes(task)}
                    disabled={!!submitting} onChange={(event) => {
                      const checked = event.currentTarget.checked;
                      setDraft({ ...draft, tasks: checked ? [...draft.tasks, task] : draft.tasks.filter((id) => id !== task) });
                    }} />
                  {taskFacts(task)}
                </label>
              ) : taskFacts(task)}
            </li>
          ))}
        </ul>
        {!selecting && failedTasks.some((task) => repair?.nodes[`task:${task}`]?.stopReason) && (
          <p className="failure-diagnosis__caveat">{repairCopy.nextSteps}</p>
        )}
      </fieldset>
    );
  }

  const kept = failedTasks.filter((task) => !chosen.includes(task));
  const submitText = !failedTasks.length ? copy.submitRetry
    : chosen.length === 1 ? repairCopy.retryOne(chosen[0]) : repairCopy.retrySelected(chosen.length);

  return (
    <div className="failure-recovery">
      {failedTasks.length > 0 && !draft && failedTaskList()}
      {preferred && (draft ? (
        <div className="failure-recovery__confirm" data-confirm-open="retry_with_model" role="group" aria-labelledby={confirmTitle}>
          <p className="failure-diagnosis__confirm-title" id={confirmTitle}>{copy.confirmTitle}</p>
          <label className="context-drawer__field">
            {copy.modelLabel}
            <ModelPicker
              className="context-drawer__select"
              options={modelOptions}
              sortContext={sortContext}
              value={selectedModelId}
              placeholder={copy.modelLabel}
              ariaLabel={copy.modelLabel}
              disabled={!!submitting}
              locale={locale}
              onChange={(next) => {
                if (next === selectedModelId) return;
                const option = models.find((item) => modelId(item) === next);
                if (option) setDraft({ ...draft, model: modelId(option), effort: option.default_effort });
              }}
            />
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
          {failedTasks.length > 0 && failedTaskList()}
          {failedTasks.length > 0 && (
            <p className="failure-diagnosis__status" data-field="retry-scope">
              {!chosen.length ? repairCopy.noTarget : chosen.length === 1
                ? repairCopy.scopeOne(chosen[0], retryModelLabel)
                : repairCopy.scopeMany(listIds(chosen, locale), retryModelLabel)}
              {kept.length > 0 && ` ${repairCopy.kept(listIds(kept, locale))}`}
            </p>
          )}
          <p className="failure-diagnosis__caveat">{copy.scopeNote}</p>
          {retryError && <p className="failure-diagnosis__error" role="alert">{copy.errors[retryError]}</p>}
          <div className="failure-recovery__actions">
            <button type="button" className="context-drawer__button" data-action="submit_retry_with_model"
              disabled={blocked || !!submitting || !selected || (failedTasks.length > 0 && !chosen.length)}
              onClick={retry}>{submitText}</button>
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
                {failedTasks.length > 0 && (
                  <fieldset className="failure-recovery__tasks" data-field="handoff-rerun">
                    <legend>{repairCopy.handoffTitle}</legend>
                    <p className="failure-diagnosis__status">{repairCopy.handoffFailed(listIds(failedTasks, locale))}</p>
                    {(['auto', 'verify', 'rerun'] as const).map((option) => (
                      <label key={option} className="context-drawer__field">
                        <span>
                          <input type="radio" name={`${confirmTitle}-rerun`} data-field={`handoff-rerun-${option}`} value={option}
                            checked={rerun === option} disabled={submitting === 'return'}
                            onChange={() => setRerun(option)} />
                          {option === 'auto' ? repairCopy.handoffAuto : option === 'verify' ? repairCopy.handoffVerify : repairCopy.handoffRerun}
                        </span>
                      </label>
                    ))}
                    <p className="failure-diagnosis__caveat" data-field="handoff-rerun-hint">
                      {rerun === 'auto' ? repairCopy.handoffAutoHint : rerun === 'verify' ? repairCopy.handoffVerifyHint
                        : repairCopy.handoffRerunHint(listIds(failedTasks, locale))}
                    </p>
                  </fieldset>
                )}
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
