import './GuidedDecisionModal.css';
import { useEffect, useId, useRef, useState, type FormEvent } from 'react';
import {
  BatonApiClient,
  isProviderStillNotReadyError,
  type ApprovalPolicySnapshot,
  type ApprovalPurpose,
  type BlockedScope,
  type OpenDecision,
  type OpenDecisionDetail,
  type ResolveRunRequest,
  type RunApprovalState,
  type RunDecision,
  type SceneTargetOption,
} from '../../api/client';
import { formatBlockedScope } from '../../i18n/blockedScope';
import { MESSAGES, type Locale } from '../../i18n/messages';
import { formatProviderDisplay } from '../../i18n/presets';
import { isPolicyGateKind } from '../../policy/approvalPolicy';
import { Button } from '../ui/button';
import { Label, Textarea } from '../ui/input';
import { MarkdownAuto } from '../ui/MarkdownAuto';
import { hasBlockMarkdown, MarkdownInline, MarkdownView } from '../ui/MarkdownView';
import { ModelPicker } from '../ui/ModelPicker';
import { isStaleRunError, localizeGuidedError } from './guidedErrors';
import { optionId, pickerOption, specFor } from './NodeModelEditor';

export interface GuidedDecisionOption {
  /** Only choices the backend /resolve endpoint accepts. */
  id: RunDecision;
  label_en: string;
  label_zh: string;
  hint_en: string;
  hint_zh: string;
}

export interface GuidedResolveMetadata {
  decisionId: string;
  expectedPolicyVersion: number;
  idempotencyKey?: string;
  autoApproveSameKind?: boolean;
  source?: ResolveRunRequest['source'];
  /** The digest of the exact path request shown; sent only when approving a `repair_paths` decision. */
  repairPathsDigest?: string;
  /** The model that takes over the review; sent only with `reassign_reviewer`. */
  reviewModel?: string;
}

interface GuidedResolveTarget {
  runId: string;
  taskId: string;
  choice: RunDecision;
  note: string;
}

type GuardedResolveMetadata = GuidedResolveMetadata & { idempotencyKey: string; autoApproveSameKind: boolean };
type LegacyResolveMetadata = Partial<Record<keyof GuidedResolveMetadata, never>>;

export type GuidedResolvePayload = GuidedResolveTarget & (GuardedResolveMetadata | LegacyResolveMetadata);

/** For typed decisions, use resolveRun with toResolveRunRequest, targeting decisionId. */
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
  disabled?: boolean;
  /** Pins the form to the selected record when a task has multiple open decisions. */
  decisionId?: string;
  /**
   * Typed open decisions from the run snapshot. The entry whose task_id matches this form's
   * taskId supplies decision_id and decision_kind.
   */
  openDecisions?: readonly OpenDecision[];
  /** The snapshot's blocked counts by decision ID; the form shows the one of its own decision. */
  decisionBlocking?: Readonly<Record<string, BlockedScope>>;
  /** Effective run approval policy; its version is submitted and its gates identify exemptions. */
  approvalPolicy?: ApprovalPolicySnapshot | null;
  /** Optional server preview of the decisions exempted by the latest policy switch. */
  newlyExemptDecisionIds?: readonly string[];
  /** Re-read the run after a 409 conflict so the form can show the latest decision state. */
  onConflict?(): void | Promise<void>;
  /** Reads the models that can review now, once a new reviewer has to be chosen. */
  loadReviewModels?(): Promise<readonly SceneTargetOption[]>;
}

interface DecisionConflict {
  decisionId: string | undefined;
  policyVersion: number;
  snapshot?: RunApprovalState;
}

const DEFAULT_OPTIONS: readonly GuidedDecisionOption[] = [
  {
    id: 'approve',
    label_en: 'Approve',
    label_zh: '批准',
    hint_en: 'Accept this direction and let the team continue.',
    hint_zh: '同意继续推进，按当前范围及所填备注执行。',
  },
  {
    id: 'reject',
    label_en: 'Reject',
    label_zh: '拒绝',
    hint_en: 'The whole run pauses here, not just this task. To change the task split or file scope, stop and replan.',
    hint_zh: '整次运行将在此暂停，不仅限于当前任务。如需调整任务拆分或白名单，可停止并重新规划。',
  },
];

export const PLAN_AMENDMENT_OPTIONS: readonly GuidedDecisionOption[] = [
  {
    id: 'approve',
    label_en: 'Approve within the current allowed paths',
    label_zh: '按当前白名单放行',
    hint_en: 'Keep the allowed paths as they are, judge the task on what it can finish inside them, and continue; edits beyond them go to later tasks. Add a note if needed.',
    hint_zh: '不改白名单，只按白名单内能完成的部分验收并继续；超出的改动留给后续任务，可在备注里说明。',
  },
  {
    id: 'reject',
    label_en: 'Hold (pauses the whole run)',
    label_zh: '暂不放行（暂停整次运行）',
    hint_en: 'The whole run pauses here, not just this task. To widen the allowed paths or split tasks differently, use Stop & replan afterward.',
    hint_zh: '整次运行将在此暂停，不仅限于当前任务。如需扩大白名单或重新拆分任务，随后可点击「停止并重新规划」返回蓝图调整。',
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

const SEPARATION_OPTION_COPY: Record<'reassign_reviewer' | 'waive_once' | 'redo' | 'abort', Omit<GuidedDecisionOption, 'id'>> = {
  reassign_reviewer: {
    label_en: 'Reassign reviewer',
    label_zh: '改派其他评审模型',
    hint_en: 'Keep the current candidate and review budget, and switch the reviewer to a different model.',
    hint_zh: '保留当前候选和修复次数，改用其他模型继续评审。',
  },
  waive_once: {
    label_en: 'Waive once for this review',
    label_zh: '仅本次豁免',
    hint_en: 'Allow same-model review for this exact candidate and round only; recorded in audit and signoff.',
    hint_zh: '仅对当前候选和轮次单次放行同模评审，写入审计并标注在验收页与战报。',
  },
  redo: {
    label_en: 'Redo this node',
    label_zh: '重做当前节点',
    hint_en: 'Run only this node again. With the same models it usually stops here again.',
    hint_zh: '仅重新执行当前节点，不影响其他任务。模型没有变化时，通常会再次停在这里。',
  },
  abort: {
    label_en: 'Abort run',
    label_zh: '中止运行',
    hint_en: 'End this run. It cannot be continued.',
    hint_zh: '结束本次运行，之后不能再继续。',
  },
};

function isRunDecision(value: string): value is RunDecision {
  return value === 'approve' || value === 'reject'
    || value === 'reassign_reviewer' || value === 'waive_once' || value === 'redo' || value === 'abort';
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

function normalizeOption(value: unknown, optionLabels?: Record<string, unknown> | null): GuidedDecisionOption | null {
  if (typeof value === 'string') {
    const id = value.trim();
    if (!isRunDecision(id)) return null;
    const rawLabel = optionLabels && isRecord(optionLabels[id]) ? optionLabels[id] : null;
    const fallback = id in SEPARATION_OPTION_COPY
      ? SEPARATION_OPTION_COPY[id as keyof typeof SEPARATION_OPTION_COPY]
      : null;
    const labelEn = readText(rawLabel?.en) || fallback?.label_en || id;
    const labelZh = readText(rawLabel?.zh) || fallback?.label_zh || labelEn;
    return {
      id,
      label_en: labelEn,
      label_zh: labelZh,
      hint_en: fallback?.hint_en ?? '',
      hint_zh: fallback?.hint_zh ?? '',
    };
  }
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

function readOptions(value: unknown, optionLabels?: Record<string, unknown> | null): GuidedDecisionOption[] {
  if (!Array.isArray(value)) return [];
  return value.flatMap((entry) => {
    const option = normalizeOption(entry, optionLabels);
    return option ? [option] : [];
  });
}

function defaultOptions(): GuidedDecisionOption[] {
  return DEFAULT_OPTIONS.map((option) => ({ ...option }));
}

/** The stop after planning always answers with its own two choices. */
function planSignoffOptions(): GuidedDecisionOption[] {
  const en = MESSAGES.en.guided.decision.planSignoff;
  const zh = MESSAGES.zh.guided.decision.planSignoff;
  return [
    { id: 'approve', label_en: en.approve, label_zh: zh.approve, hint_en: en.approveHint, hint_zh: zh.approveHint },
    { id: 'reject', label_en: en.reject, label_zh: zh.reject, hint_en: en.rejectHint, hint_zh: zh.rejectHint },
  ];
}

/** The open decision a form answers: the latest one of its task (none for a whole run), or the one it is pinned to. */
function openDecisionFor(openDecisions: readonly OpenDecision[] | undefined, taskId: string, decisionId?: string) {
  return openDecisions?.filter((decision) => (decision.task_id ?? '') === taskId
    && (decisionId === undefined || decision.decision_id === decisionId)).at(-1);
}

/** The sign-in remediation an auth-expired decision carries, or null for ordinary decisions. */
export function authExpiredNotice(detail: OpenDecisionDetail | undefined, locale: Locale): string | null {
  if (!detail || detail.reason !== 'auth_expired') return null;
  const copy = MESSAGES[locale].guided.decision.authExpired;
  const tool = detail.provider ? formatProviderDisplay(detail.provider) : copy.unknownTool;
  if (detail.login_cmd) return copy.login(tool, detail.login_cmd);
  if (detail.api_key_env) return copy.apiKey(tool, detail.api_key_env);
  // A custom CLI without a registry entry has no command or key to name, but its login still expired.
  return copy.relogin(tool);
}

/** The localized message for a resolve refusal the form shows in place, or null for other failures. */
export function decisionErrorText(failure: unknown, locale: Locale): string | null {
  return isProviderStillNotReadyError(failure) ? MESSAGES[locale].guided.decision.authExpired.stillNotReady : null;
}

/** A decision whose reason changes what the person must do before continuing. */
export interface DecisionReasonNotice {
  reason: 'auth_expired' | 'gate_environment_error' | 'review_separation_unsatisfiable';
  text: string;
}

/**
 * The remediation a decision carries, chosen by its reason: sign in again for an expired login,
 * or fix the environment for a gate command that could not start.
 */
export function decisionReasonNotice(detail: OpenDecisionDetail | undefined, locale: Locale): DecisionReasonNotice | null {
  if (!detail) return null;
  if (detail.reason === 'review_separation_unsatisfiable') {
    const copy = MESSAGES[locale].guided.decision;
    // Without a reviewer to reassign, it is the fix of the milestone that no model may make.
    const { milestone_id: milestone, task_id: task, options } = detail as Partial<OpenDecision>;
    const fixBlocked = milestone && !task && options && !options.includes('reassign_reviewer');
    return { reason: detail.reason, text: fixBlocked ? copy.fixBlockedNotice : copy.separationNotice };
  }
  if (detail.reason === 'auth_expired') {
    const text = authExpiredNotice(detail, locale);
    return text ? { reason: 'auth_expired', text } : null;
  }
  if (detail.reason === 'gate_environment_error') {
    const command = detail.command?.trim();
    const environmentError = detail.environment_error?.trim();
    if (!command || !environmentError) return null;
    return {
      reason: 'gate_environment_error',
      text: MESSAGES[locale].guided.decision.gateEnvironmentError.notice(command, environmentError),
    };
  }
  return null;
}

/**
 * Live WAITING_HUMAN events may carry choices in the event row itself or in its decoded
 * `payload` / raw `payload_json`. Only approve/reject are kept; events without usable choices fall back to those defaults.
 */
export function hasExplicitOptions(event: unknown): boolean {
  const row = parseRecord(event);
  if (!row) return false;
  if (readOptions(row.options, parseRecord(row.option_labels)).length > 0) return true;
  for (const key of ['payload', 'payload_json'] as const) {
    const payload = parseRecord(row[key]);
    if (readOptions(payload?.options, parseRecord(payload?.option_labels)).length > 0) return true;
  }
  return false;
}

export function optionsFromEvent(event: unknown): GuidedDecisionOption[] {
  const row = parseRecord(event);
  if (!row) return defaultOptions();

  const direct = readOptions(row.options, parseRecord(row.option_labels));
  if (direct.length > 0) return direct;

  for (const key of ['payload', 'payload_json'] as const) {
    const payload = parseRecord(row[key]);
    const options = readOptions(payload?.options, parseRecord(payload?.option_labels));
    if (options.length > 0) return options;
  }

  return defaultOptions();
}

function generateIdempotencyKey(): string {
  const random = globalThis.crypto?.randomUUID?.()
    ?? Array.from(globalThis.crypto.getRandomValues(new Uint8Array(16)), (byte) => byte.toString(16).padStart(2, '0')).join('');
  return `decision-${random}`;
}

export function buildResolvePayload(
  runId: string,
  taskId: string,
  choice: RunDecision,
  note = '',
  metadata?: GuidedResolveMetadata,
): GuidedResolvePayload {
  const payload = { runId, taskId, choice, note: note.trim() };
  if (!metadata) return payload;
  return {
    ...payload,
    ...metadata,
    idempotencyKey: metadata.idempotencyKey ?? generateIdempotencyKey(),
    autoApproveSameKind: metadata.autoApproveSameKind === true,
  };
}

/** The policy-aware body the resolve endpoint expects, without Guided-only field names. */
export function toResolveRunRequest(payload: GuidedResolvePayload): ResolveRunRequest {
  const request = { decision: payload.choice, note: payload.note };
  if (payload.decisionId === undefined) return request;
  return {
    ...request,
    decision_id: payload.decisionId,
    expected_policy_version: payload.expectedPolicyVersion,
    idempotency_key: payload.idempotencyKey,
    auto_approve_same_kind: payload.autoApproveSameKind,
    ...(payload.source ? { source: payload.source } : {}),
    ...(payload.repairPathsDigest ? { repair_paths_digest: payload.repairPathsDigest } : {}),
    ...(payload.reviewModel ? { review_model: payload.reviewModel } : {}),
  };
}

// Moves to the shared message resources when the Studio wiring lands; kept here so the form stays self-contained.
const PURPOSE_COPY = {
  en: {
    label: 'What this approval allows',
    purposes: {
      review_retry: 'Review again. The same candidate is reviewed again; no files are added and nothing is rewritten. The reviewer may still ask for changes.',
      review_auth: 'Resume the review after signing in. The same candidate is reviewed again; no files are added.',
      scope_amendment: 'Scope change under the current policy. Work stays inside the scope it already has; approving adds no files.',
      repair_paths: 'Allow these exact files for the listed issues, on this candidate only. Other tasks and later cycles do not get them.',
      merge_conflict: 'Resolve this merge conflict only. It does not pass a review or widen any scope.',
      plan_signoff: 'Sign off the plan only.',
      milestone_signoff: 'Sign off this milestone only.',
      final_merge: 'Merge the result into the main branch only.',
    } satisfies Record<ApprovalPurpose, string>,
    pathsLabel: (n: number) => `Requested files (${n})`,
    operations: { create: 'create', modify: 'modify', delete: 'delete', rename: 'rename' } as Record<string, string>,
    missing: 'This request lacks the file list or its confirmation digest, so it cannot be approved here. Reject it or handle it by hand.',
  },
  zh: {
    label: '本次批准的用途',
    purposes: {
      review_retry: '重新评审。只对同一候选再审一次，不增加文件，不重写代码，评审者仍可提出修改。',
      review_auth: '登录后继续评审。只对同一候选再审一次，不增加文件。',
      scope_amendment: '按现有策略处理范围修订。只在已有范围内继续，批准本身不增加文件。',
      repair_paths: '为下列问题放行这些文件，仅限本次候选。其他任务和后续周期不能沿用。',
      merge_conflict: '只用于解决这次合并冲突，不代替评审，也不扩大范围。',
      plan_signoff: '只用于批准计划。',
      milestone_signoff: '只用于验收这个里程碑。',
      final_merge: '只用于把结果合并到主分支。',
    } satisfies Record<ApprovalPurpose, string>,
    pathsLabel: (n: number) => `申请的文件（${n}）`,
    operations: { create: '新建', modify: '修改', delete: '删除', rename: '重命名' } as Record<string, string>,
    missing: '这条申请缺少文件清单或确认摘要，不能在这里批准。可以拒绝，或转人工处理。',
  },
} satisfies Record<Locale, unknown>;

/** A `repair_paths` decision can only be approved with its listed files and the digest to echo back. */
function exactPathsReady(decision: OpenDecision | undefined): boolean {
  return decision?.purpose !== 'repair_paths'
    || (!!decision.repair_paths_digest && !!decision.repair_paths?.missing?.length);
}

let fallbackClient: Promise<BatonApiClient> | undefined;

function getDecisionClient(): Promise<BatonApiClient> {
  if (!fallbackClient) {
    const client = new BatonApiClient();
    fallbackClient = client.init().then(() => client);
  }
  return fallbackClient;
}

async function defaultResolver(payload: GuidedResolvePayload): Promise<unknown> {
  const client = await getDecisionClient();
  if (payload.decisionId !== undefined) return client.resolveRun(payload.runId, toResolveRunRequest(payload));
  return client.resolveRunTask(payload.runId, {
    taskId: payload.taskId,
    choice: payload.choice,
    note: payload.note,
  });
}

/** A consumed decision or stale policy version; distinct from a superseded/stale run. */
function isDecisionConflictError(failure: unknown): boolean {
  if (typeof failure !== 'object' || failure === null || !('status' in failure) || failure.status !== 409) return false;
  const error = failure as { code?: unknown; data?: { code?: unknown } };
  const code = error.code ?? error.data?.code;
  return code === 'RUN_STATE_CONFLICT' || code === undefined;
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
  disabled = false,
  decisionId: selectedDecisionId,
  openDecisions,
  decisionBlocking,
  approvalPolicy,
  newlyExemptDecisionIds,
  onConflict,
  loadReviewModels,
}: GuidedDecisionModalProps) {
  const copy = MESSAGES[locale].guided.decision;
  const policyCopy = MESSAGES[locale].approvalPolicy;
  const questionId = useId();
  const noteId = useId();
  const groupName = useId();
  const [choice, setChoice] = useState<RunDecision | null>(null);
  const [note, setNote] = useState('');
  const [error, setError] = useState<string>();
  const [submitting, setSubmitting] = useState(false);
  const [autoApproveVersion, setAutoApproveVersion] = useState<number>();
  const [conflict, setConflict] = useState<DecisionConflict>();
  const [reviewers, setReviewers] = useState<readonly SceneTargetOption[]>([]);
  const [reviewerId, setReviewerId] = useState('');
  const choosesReviewer = choice === 'reassign_reviewer';
  const reviewer = choosesReviewer ? reviewers.find((option) => optionId(option) === reviewerId) : undefined;
  const submittingRef = useRef<symbol | null>(null);
  const idempotencyKeys = useRef(new Map<string, string>());
  const openDecision = openDecisionFor(openDecisions, taskId, selectedDecisionId);
  const planSignoff = openDecision?.decision_kind === 'plan_signoff' ? copy.planSignoff : null;
  const decisionId = openDecision?.decision_id;
  const holdsUp = formatBlockedScope(decisionId ? decisionBlocking?.[decisionId] : undefined, locale);
  const suppliedVersion = approvalPolicy?.version ?? 0;
  const conflictMatches = conflict?.decisionId === decisionId && conflict?.policyVersion === suppliedVersion;
  const refreshed = conflictMatches ? conflict?.snapshot : undefined;
  const decisions = (refreshed ? refreshed.open_decisions : openDecisions) ?? [];
  const policy = refreshed ? refreshed.approval_policy : approvalPolicy;
  const policyVersion = policy?.version ?? 0;
  const decisionUnavailable = (selectedDecisionId !== undefined && !openDecision)
    || (decisionId !== undefined && conflictMatches
    && (!refreshed || !decisions.some((decision) => decision.decision_id === decisionId)))
    || (decisionId === undefined && conflict?.decisionId !== undefined);
  const exactPaths = openDecision?.purpose === 'repair_paths';
  const pathsReady = exactPathsReady(openDecision);
  // An exact path grant is never approved for the same kind in bulk.
  const policyGate = isPolicyGateKind(openDecision?.decision_kind) && !exactPaths;
  const purposeCopy = PURPOSE_COPY[locale];
  const autoApproveSameKind = autoApproveVersion === policyVersion;

  const gates: readonly string[] | undefined = policy?.gates;
  const preview = refreshed ? undefined : newlyExemptDecisionIds;
  const exemptDecisions = gates && !decisionUnavailable ? decisions.filter(({ decision_id, decision_kind }) => (
    isPolicyGateKind(decision_kind) && !gates.includes(decision_kind)
      && (decision_id === decisionId || !preview || preview.includes(decision_id))
  // Applying a policy never approves an exact path grant.
  )).filter((decision) => decision.purpose !== 'repair_paths') : [];
  const exempt = exemptDecisions.some((decision) => decision.decision_id === decisionId);
  const effects = new Set(exemptDecisions.map((decision) => decision.decision_kind));
  const fallbackOptions = context?.kind === 'plan_amendment'
    ? PLAN_AMENDMENT_OPTIONS.map((option) => ({ ...option }))
    : defaultOptions();
  const visibleOptions = planSignoff ? planSignoffOptions() : options.length > 0 ? options : fallbackOptions;
  const canSubmit = !disabled && !decisionUnavailable && (exempt || visibleOptions.some((option) => option.id === choice))
    && (choice !== 'approve' || pathsReady) && (!choosesReviewer || Boolean(reviewer));
  const reasonNotice = decisionReasonNotice(openDecision, locale);
  const separation = reasonNotice?.reason === 'review_separation_unsatisfiable';
  const cleanedQuestion = separation ? reasonNotice.text : cleanHumanPrompt(question, taskId);
  const kindLabel = openDecision ? openDecision.decision_kind === 'plan_signoff'
    ? copy.planSignoff.title : policyCopy.kindLabels[openDecision.decision_kind] : context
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
    setReviewers([]);
    setReviewerId('');
    setNote('');
    setError(undefined);
    setSubmitting(false);
    setAutoApproveVersion(undefined);
    idempotencyKeys.current = new Map();
    return () => { submittingRef.current = null; };
  }, [open, runId, taskId, decisionId]);

  useEffect(() => {
    setConflict(undefined);
  }, [open, runId, taskId]);

  useEffect(() => {
    if (!choosesReviewer || !loadReviewModels) return;
    let active = true;
    setReviewers([]);
    loadReviewModels().then((options) => { if (active) setReviewers(options); },
      (cause) => { if (active) setError(localizeGuidedError(cause, locale)); });
    return () => { active = false; };
  }, [choosesReviewer, runId]);

  if (!open) return null;

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const submittedChoice: RunDecision | null = exempt ? 'approve' : choice;
    if (submittingRef.current || !canSubmit || !submittedChoice) return;
    const submission = Symbol();
    const keys = idempotencyKeys.current;
    const source = exempt ? 'policy_apply' : undefined;
    const applySameKind = !exempt && policyGate && autoApproveSameKind && submittedChoice === 'approve';
    submittingRef.current = submission;
    setSubmitting(true);
    setError(undefined);
    let settled = 0;
    try {
      // The API resolves one decision at a time. A failure stops the rest of this apply action.
      for (const target of exempt ? exemptDecisions : [openDecision]) {
        const targetNote = target?.decision_id === decisionId ? note.trim() : '';
        let metadata: GuidedResolveMetadata | undefined;
        if (target) {
          // Echo the digest of the request the person saw; it binds the approval to that exact file list.
          const digest = submittedChoice === 'approve' && target.purpose === 'repair_paths' ? target.repair_paths_digest : undefined;
          const reviewModel = reviewer && specFor(reviewer, reviewer.efforts.length ? reviewer.default_effort : '');
          const request = JSON.stringify([target.decision_id, policyVersion, submittedChoice, targetNote, applySameKind, source, digest, reviewModel]);
          const key = keys.get(request) ?? generateIdempotencyKey();
          keys.set(request, key);
          metadata = {
            decisionId: target.decision_id,
            expectedPolicyVersion: policyVersion,
            idempotencyKey: key,
            autoApproveSameKind: applySameKind,
            source,
            ...(digest ? { repairPathsDigest: digest } : {}),
            ...(reviewModel ? { reviewModel } : {}),
          };
        }
        await resolver(buildResolvePayload(runId, target ? target.task_id ?? '' : taskId, submittedChoice, targetNote, metadata));
        settled += 1;
      }
      if (submittingRef.current === submission) onResolved();
    } catch (cause) {
      if (submittingRef.current !== submission) return;
      const stillNotReady = decisionErrorText(cause, locale);
      if (stillNotReady) {
        setError(stillNotReady);
        if (settled > 0) void onConflict?.();
        return;
      }
      if (isDecisionConflictError(cause)) {
        const refresh: DecisionConflict = { decisionId, policyVersion: suppliedVersion };
        setConflict(refresh);
        setChoice(null);
        setAutoApproveVersion(undefined);
        setError(policyCopy.decisionChanged);
        const state = isRecord(cause) && isRecord(cause.data) && Array.isArray(cause.data.open_decisions)
          ? cause.data as RunApprovalState : undefined;
        try {
          if (onConflict) {
            if (state) setConflict({ ...refresh, snapshot: state });
            await onConflict();
          } else if (!openDecision && onStale && isStaleRunError(cause)) {
            onStale();
          } else {
            const snapshot = await (await getDecisionClient()).getRun(runId);
            if (submittingRef.current === submission) setConflict({ ...refresh, snapshot });
          }
        } catch {
          // Keep the conflict visible and the stale decision guarded if the read fails.
        }
      } else if (isStaleRunError(cause) && onStale) {
        onStale();
      } else {
        setError(localizeGuidedError(cause, locale));
        if (settled > 0) void onConflict?.();
      }
    } finally {
      if (submittingRef.current === submission) {
        submittingRef.current = null;
        setSubmitting(false);
      }
    }
  }

  return (
      <div className="guided-decision" data-decision-kind={openDecision?.decision_kind}>
        {context ? (
          <div className="guided-decision__context">
            {(context.taskTitle || context.milestoneLabel) ? (
              <div className="guided-decision__header">
                {context.taskTitle ? (
                  <strong className="guided-decision__task-title">
                    <MarkdownInline text={context.taskTitle} locale={locale} />
                  </strong>
                ) : null}
                {context.milestoneLabel ? <span className="guided-decision__milestone">{context.milestoneLabel}</span> : null}
              </div>
            ) : null}
            {(kindLabel || gateLabel) ? (
              <div className="guided-decision__badges">
                {kindLabel ? <span className="guided-decision__tag" data-kind={context.kind}>{kindLabel}</span> : null}
                {gateLabel ? <span className="guided-decision__tag" data-gate={context.gateStatus ?? undefined}>{gateLabel}</span> : null}
              </div>
            ) : null}
            <div className="guided-decision__block">
              <span className="guided-decision__block-label">{copy.blockerLabel}</span>
              <MarkdownAuto
                className="guided-decision__question"
                id={questionId}
                text={cleanedQuestion}
                locale={locale}
                termLocale={locale}
              />
            </div>
            {distinctSummary ? (
              <div className="guided-decision__block">
                <span className="guided-decision__block-label">{copy.progressLabel}</span>
                <MarkdownAuto
                  className="guided-decision__summary"
                  text={distinctSummary}
                  locale={locale}
                  termLocale={locale}
                />
              </div>
            ) : null}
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
                      <MarkdownAuto text={issue.message} locale={locale} />
                      {issue.suggestedFix ? (
                        hasBlockMarkdown(issue.suggestedFix) ? (
                          <div className="guided-decision__suggestion" data-markdown="block">
                            <strong>{copy.suggestedFixLabel}: </strong>
                            <MarkdownView markdown={issue.suggestedFix} locale={locale} breaks compact />
                          </div>
                        ) : (
                          <p className="guided-decision__suggestion">
                            <strong>{copy.suggestedFixLabel}: </strong>
                            <MarkdownInline text={issue.suggestedFix} locale={locale} />
                          </p>
                        )
                      ) : null}
                    </li>
                  ))}
                </ul>
              </details>
            ) : null}
          </div>
        ) : (
          <>
            {kindLabel ? <p className="guided-decision__block-label">{kindLabel}</p> : null}
            <MarkdownAuto
              className="guided-decision__question"
              id={questionId}
              text={cleanedQuestion}
              locale={locale}
              termLocale={locale}
            />
          </>
        )}

        {reasonNotice && !separation ? (
          <p className="guided-decision__auth"
            data-auth-expired={reasonNotice.reason === 'auth_expired' ? 'true' : undefined}
            data-gate-environment-error={reasonNotice.reason === 'gate_environment_error' ? 'true' : undefined}
            role="status">
            <MarkdownInline text={reasonNotice.text} />
          </p>
        ) : null}

        {holdsUp ? <p className="guided-decision__blocked" data-field="blocked">{holdsUp}</p> : null}

        {!separation && openDecision?.purpose && Object.hasOwn(purposeCopy.purposes, openDecision.purpose) ? (
          <div className="guided-decision__block" data-field="purpose" data-purpose={openDecision.purpose}>
            <span className="guided-decision__block-label">{purposeCopy.label}</span>
            <p className="guided-decision__effect">{purposeCopy.purposes[openDecision.purpose]}</p>
            {exactPaths && openDecision.repair_paths?.missing?.length ? (
              <details className="guided-decision__details" open>
                <summary>{purposeCopy.pathsLabel(openDecision.repair_paths.missing.length)}</summary>
                <ul className="guided-decision__issues" data-field="repair-paths">
                  {openDecision.repair_paths.missing.map((entry, index) => (
                    <li key={index} className="guided-decision__issue" data-operation={entry.operation}>
                      <code data-term-skip="true">{entry.issue_id}</code>{' '}
                      <span>{Object.hasOwn(purposeCopy.operations, entry.operation)
                        ? purposeCopy.operations[entry.operation] : entry.operation}</span>{' '}
                      <code data-term-skip="true">{entry.path}</code>
                      {entry.reason ? <p className="guided-decision__option-hint">{entry.reason}</p> : null}
                    </li>
                  ))}
                </ul>
              </details>
            ) : null}
            {!pathsReady ? <p className="guided-decision__error" data-field="repair-paths-missing">{purposeCopy.missing}</p> : null}
          </div>
        ) : null}

        {exempt ? (
          <div className="guided-decision__policy">
            <span className="guided-decision__block-label">{copy.exemptLead(policyVersion)}</span>
            {[...effects].map((kind) => (
              <p className="guided-decision__effect" key={kind}>
                {kind === 'plan_signoff' ? copy.planSignoff.effect : policyCopy.effects[kind]}
              </p>
            ))}
          </div>
        ) : (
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
                    disabled={disabled || submitting || decisionUnavailable}
                    onChange={() => {
                      setChoice(option.id);
                      if (option.id === 'reject') setAutoApproveVersion(undefined);
                      setError(undefined);
                    }}
                  />
                  <span className="guided-decision__option-body">
                    <span className="guided-decision__option-label">
                      <MarkdownInline text={label} locale={locale} disableLinks />
                    </span>
                    {hint ? (
                      <span className="guided-decision__option-hint">
                        <MarkdownInline text={hint} locale={locale} disableLinks />
                      </span>
                    ) : null}
                  </span>
                </label>
              );
            })}
          </div>
        )}

        <form className="guided-decision__form" aria-busy={submitting} onSubmit={(event) => void submit(event)}>
          {choosesReviewer ? (
            <div className="guided-decision__field">
              <Label>{copy.newReviewer}</Label>
              <ModelPicker options={reviewers.map(pickerOption)} value={reviewerId} ariaLabel={copy.newReviewer} locale={locale}
                disabled={disabled || submitting || decisionUnavailable}
                getOptionDisabledReason={(option) => openDecision?.blocked_reviewers?.includes(option.model.toLowerCase())
                  ? MESSAGES[locale].nodeModel.reviewSeparation.self_review : null}
                onChange={(id) => { setReviewerId(id); setError(undefined); }} />
            </div>
          ) : null}
          {policyGate && !exempt ? (
            <label className="guided-decision__auto-approve">
              <input
                type="checkbox"
                checked={autoApproveSameKind}
                disabled={disabled || submitting || decisionUnavailable || choice === 'reject'}
                onChange={(event) => {
                  setAutoApproveVersion(event.currentTarget.checked ? policyVersion : undefined);
                  setError(undefined);
                }}
              />
              <span>{policyCopy.autoApproveSameKind}</span>
            </label>
          ) : null}
          <div className="guided-decision__field">
            <Label htmlFor={noteId}>{copy.noteLabel}</Label>
            <Textarea
              id={noteId}
              rows={3}
              value={note}
              disabled={disabled || submitting || decisionUnavailable}
              onChange={(event) => {
                setNote(event.currentTarget.value);
                setError(undefined);
              }}
            />
          </div>
          {error ? <p className="guided-decision__error" role="alert">{error}</p> : null}
          <div className="guided-decision__actions">
            <Button
              type="submit"
              variant="default"
              primary={primary}
              className="guided-decision__submit"
              disabled={!canSubmit || submitting}
            >
              {submitting
                ? copy.submitting
                : exempt
                  ? policyCopy.applyPolicyAndContinue(exemptDecisions.length)
                  : choice === 'approve'
                    ? planSignoff?.approve ?? copy.submitApprove
                    : choice === 'reject'
                      ? planSignoff?.reject ?? copy.submitReject
                      : submitLabel ?? copy.submit}
            </Button>
          </div>
        </form>
      </div>
  );
}
