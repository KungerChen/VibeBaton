import { useEffect, useState, useSyncExternalStore } from 'react';
import { ApiError } from '../../api/client';
import type { Locale } from '../../i18n/messages';
import {
  dispatchProjectDefaultsChanged, dispatchWorkspaceChanged, dispatchWorkspaceReadinessChanged, isWorkspaceIdentity, sameWorkspace,
} from '../../lib/workspaceEvents';
import type { PendingEdit } from '../guided/signoffAnnotations';
import type { GuidedSessionSwitchLock } from '../guided/useGuidedSession';
import { assistantApi, detectSecret, type AssistantApiClient, type AssistantChat } from './api';
import { tierFromDecision } from './types';
import type {
  AssistantCompaction, AssistantCompactResult, AssistantProfile, AssistantProfileResponse, AssistantQuota, AssistantTelemetry,
  BoundaryView, CardAction, CardError, CardReceipt, CardResult, CardView,
  ChatChannel, ChatEvent, ChatReference, ChatRequest, ConfirmCardResult, ContextDivider, ConversationMode,
  DismissCardResult, NavigateView, QuestionAnswer, QuestionStatus, QuestionView, RefreshCardResult, Tier, TierDecision,
  ViewContext, WorkspaceIdentity,
} from './types';

/** Unsent choices and typed text on a pending question. `question.answers` keeps the last sent answers. */
export type QuestionEdit = Readonly<{
  answers: Readonly<Record<string, QuestionAnswer>>;
  drafts: Readonly<Record<string, string>>;
}>;

type TranscriptCard = CardView & Readonly<{ awaitingReceipt?: true }>;

const projectDefaultActions: ReadonlySet<CardAction> = new Set([
  'set_budget_profile', 'set_project_limits', 'set_project_approval_policy', 'set_role_model',
]);

type CardMessage = Readonly<{
  role: 'card';
  card: TranscriptCard;
  /** Arrival order breaks timestamp ties and supports older previews without a timestamp. */
  previewOrder: number;
  /** Refresh keeps the replacement in this transcript slot and archives stale previews here. */
  previousCards?: readonly CardView[];
}>;

type AssistantAttachment = Readonly<{ content?: never } & (
  | CardMessage
  | { role: 'boundary'; boundary: BoundaryView; sourceWorkspace?: WorkspaceIdentity | null }
  | { role: 'navigate'; navigate: NavigateView; sourceWorkspace?: WorkspaceIdentity | null }
  | { role: 'question'; question: QuestionView; sourceWorkspace?: WorkspaceIdentity | null; edit?: QuestionEdit }
)>;

interface AnswerTurn {
  readonly beforeMessageIndex: number;
  readonly attachments: AssistantAttachment[];
  workspace: WorkspaceIdentity | null;
  provider: string | null;
}

export type AssistantMessage = Readonly<
  | { role: 'user'; content: string }
  | {
    role: 'assistant'; content: string; thinking?: string; stopped: boolean;
    references: readonly ChatReference[]; workspace: WorkspaceIdentity | null; telemetry?: AssistantTelemetry;
  }
> | AssistantAttachment;

export interface DividerEntry extends ContextDivider {
  /** Insert immediately before the first retained turn. */
  readonly beforeMessageIndex: number;
}

export interface AssistantConnection {
  readonly channel: ChatChannel;
  readonly provider: string;
  readonly model: string;
  readonly tierDecision: Exclude<TierDecision, 'offline'>;
  /** HTTP hostname or CLI tool name, when resolved from settings. */
  readonly dataDestination: string | null;
  /** Reasoning effort chosen in settings; absent means the model's default. */
  readonly effort?: string | null;
  readonly window_tokens?: number;
  readonly compact_ratio?: number;
}

type AnswerStatus = 'starting' | 'answering' | 'tool';

export interface ActiveAnswer {
  readonly text: string;
  readonly thinking: string;
  readonly status: AnswerStatus;
  readonly toolName: string | null;
  readonly stopping: boolean;
  readonly tierDecision: AssistantConnection['tierDecision'] | null;
  readonly workspace: WorkspaceIdentity | null;
}

type WorkspaceVerification = 'checking' | 'verified' | 'failed';
type CompactPhase = 'idle' | 'compacting' | 'done' | 'error';

export interface QuotaState {
  readonly quota: AssistantQuota | null;
  readonly loading: boolean;
  readonly error: boolean;
  /** Client time (ms) of the last successful sync; absent until one succeeds. */
  readonly syncedAt?: number;
}

/** Reopening the quota popover refetches once the last successful sync is older than this. */
export const QUOTA_REOPEN_TTL_MS = 60_000;

export type QuotaFreshness = 'ok_data' | 'ok_empty' | 'failed_stale' | 'failed_empty';

function hasQuotaData(quota: AssistantQuota | null | undefined, nowSeconds: number): boolean {
  if (!quota) return false;
  const ledger = quota.local_ledger;
  return quota.unlimited || quota.remaining_percent != null || quota.requests != null
    || quota.monthly_cost_usd != null || quotaCooldownSeconds(quota, nowSeconds) > 0
    || !!quota.groups?.some((group) => group.windows.length > 0)
    || !!ledger && (ledger.calls > 0 || ledger.tokens > 0 || ledger.estimated_cost_usd > 0);
}

/** Classify a quota entry; a failed refresh keeps the previous meter, so it reads as stale rather than empty. */
export function quotaFreshness(entry: QuotaState | null | undefined, nowSeconds = Date.now() / 1000): QuotaFreshness {
  const data = hasQuotaData(entry?.quota, nowSeconds);
  if (entry?.error) return data ? 'failed_stale' : 'failed_empty';
  return data ? 'ok_data' : 'ok_empty';
}

export interface AssistantState {
  readonly open: boolean;
  readonly sessionId: string | null;
  readonly mode: ConversationMode;
  readonly profile: AssistantProfile | null;
  readonly view: Readonly<ViewContext>;
  readonly currentWorkspace: WorkspaceIdentity | null;
  readonly workspaceVerification: WorkspaceVerification;
  readonly draft: string;
  readonly messages: readonly AssistantMessage[];
  readonly dividers: readonly DividerEntry[];
  readonly activeAnswer: ActiveAnswer | null;
  readonly busyCardId: string | null;
  readonly compactPhase: CompactPhase;
  readonly compaction: AssistantCompaction | null;
  readonly telemetry: AssistantTelemetry | null;
  readonly suggestions: readonly string[];
  readonly quotas: Readonly<Record<string, QuotaState | undefined>>;
  readonly tier: Tier;
  readonly connection: AssistantConnection | null;
  readonly error: Readonly<{ code: string; message?: string }> | null;
}

const emptyConversation = {
  sessionId: null,
  draft: '',
  messages: [],
  dividers: [],
  activeAnswer: null,
  compactPhase: 'idle',
  compaction: null,
  telemetry: null,
  suggestions: [],
  error: null,
} satisfies Partial<AssistantState>;

type ConversationSnapshot = Pick<AssistantState, keyof typeof emptyConversation>;

const initialState: AssistantState = {
  ...emptyConversation,
  open: false,
  mode: 'project',
  profile: null,
  view: {},
  currentWorkspace: null,
  workspaceVerification: 'checking',
  busyCardId: null,
  quotas: {},
  tier: 'offline',
  connection: null,
};

export function isGenerating(state: AssistantState): boolean {
  return state.activeAnswer !== null;
}

function positiveNumber(value: number | null | undefined): number | null {
  return value != null && Number.isFinite(value) && value > 0 ? value : null;
}

export function contextWindowTokens(state: AssistantState, selectedWindow?: number | null): number | null {
  return positiveNumber(selectedWindow) ?? positiveNumber(state.connection?.window_tokens)
    ?? positiveNumber(state.telemetry?.window_tokens);
}

export function contextPercent(usedTokens?: number | null, windowTokens?: number | null): number | null {
  const window = positiveNumber(windowTokens);
  if (window === null || usedTokens == null || !Number.isFinite(usedTokens)) return null;
  return Math.max(0, Math.min(100, Math.round(usedTokens / window * 100)));
}

export function autoCompactRatio(state: AssistantState): number {
  const ratio = state.connection?.compact_ratio ?? state.telemetry?.compact_ratio;
  return ratio != null && ratio > 0 && ratio <= 1 ? ratio : 0.8;
}

export function canCompact(state: AssistantState, selectedWindow?: number | null): boolean {
  return !!state.sessionId && !isGenerating(state) && !state.busyCardId
    && state.compactPhase !== 'compacting' && state.compactPhase !== 'done'
    && !providerCoolingDown(state)
    && contextWindowTokens(state, selectedWindow) !== null;
}

export function quotaCooldownSeconds(quota?: AssistantQuota | null, nowSeconds = Date.now() / 1000): number {
  const deadline = positiveNumber(quota?.cooldown_until);
  return deadline === null ? 0 : Math.max(0, Math.ceil(deadline - nowSeconds));
}

function providerCoolingDown(state: AssistantState): boolean {
  const provider = state.connection?.provider;
  return !!provider && Object.hasOwn(state.quotas, provider) && quotaCooldownSeconds(state.quotas[provider]?.quota) > 0;
}

export function useQuotaCooldown(quota?: AssistantQuota | null): number {
  const [, setTick] = useState(0);
  const deadline = positiveNumber(quota?.cooldown_until);
  useEffect(() => {
    if (deadline == null || deadline <= Date.now() / 1000) return;
    const timer = setInterval(() => {
      setTick((tick) => tick + 1);
      if (deadline <= Date.now() / 1000) clearInterval(timer);
    }, 1000);
    return () => clearInterval(timer);
  }, [deadline]);
  return quotaCooldownSeconds(quota);
}

/** Boolean cooldown state backed by a single timeout until expiry, avoiding 1s polling when seconds are not rendered. */
export function useQuotaCoolingDown(quota?: AssistantQuota | null): boolean {
  const [tick, setTick] = useState(0);
  const deadline = positiveNumber(quota?.cooldown_until);
  useEffect(() => {
    if (deadline == null) return;
    const delay = deadline * 1000 - Date.now();
    if (delay <= 0) return;
    const MAX_TIMEOUT_MS = 0x7fffffff;
    const timer = setTimeout(() => setTick((n) => n + 1), Math.min(Math.ceil(delay), MAX_TIMEOUT_MS));
    return () => clearTimeout(timer);
  }, [deadline, tick]);
  return quotaCooldownSeconds(quota) > 0;
}

function usableSuggestions(suggestions: readonly string[] | undefined): readonly string[] {
  if (!Array.isArray(suggestions)) return [];
  const distinct = new Set<string>();
  for (const suggestion of suggestions) {
    if (typeof suggestion !== 'string') continue;
    const text = suggestion.trim();
    if (text && !detectSecret(text)) distinct.add(text);
    if (distinct.size === 3) break;
  }
  return [...distinct];
}

export function pendingCards(state: AssistantState): readonly CardView[] {
  return state.messages.flatMap((message) =>
    message.role === 'card' && message.card.status === 'pending' ? [message.card] : []);
}

export function latestPendingCard(state: AssistantState): CardView | null {
  let latest: CardMessage | undefined;
  for (const message of state.messages) {
    if (message.role !== 'card' || message.card.status !== 'pending') continue;
    const time = message.card.createdAt ?? 0;
    const latestTime = latest?.card.createdAt ?? 0;
    if (!latest || time > latestTime || (time === latestTime && message.previewOrder > latest.previewOrder)) latest = message;
  }
  return latest?.card ?? null;
}

function cardMatchesWorkspace(card: CardView, workspace: WorkspaceIdentity): boolean {
  return card.workspacePath === workspace.path && card.workspaceGeneration === workspace.generation;
}

/** Loaded on demand to keep the sign-off code out of the main bundle. False when the draft was not stored. */
async function saveSignoffDraft(workspace: string, { run_id: runId, head_sha: headSha, draft }: CardReceipt): Promise<boolean> {
  // The sign-off page keys drafts by the full path, so it would never find one stored under a shortened `~` path.
  if (workspace.startsWith('~') || typeof runId !== 'string' || typeof headSha !== 'string' || typeof draft !== 'object') return false;
  return import('../guided/signoffAnnotations')
    .then((signoff) => signoff.stageAssistantSignoffEdit({ workspace, runId, headSha }, draft as PendingEdit)).catch(() => false);
}

function staleOutsideWorkspace(card: TranscriptCard, workspace: WorkspaceIdentity | null): TranscriptCard {
  if (card.status === 'pending' && !card.awaitingReceipt && workspace && !cardMatchesWorkspace(card, workspace)) {
    return { ...card, status: 'stale', reason: 'workspace_changed' };
  }
  return card;
}

function invalidatePendingCards(messages: readonly AssistantMessage[], workspace: WorkspaceIdentity) {
  return messages.map((message) => {
    if (message.role !== 'card') return message;
    const card = staleOutsideWorkspace(message.card, workspace);
    return card === message.card ? message : { ...message, card };
  });
}

function cardAfterError(card: CardView, error: CardError): CardView {
  switch (error.code) {
    case 'CARD_STALE': return { ...card, status: 'stale', reason: error.reason };
    case 'CARD_FAILED': return { ...card, status: 'failed', reason: error.reason };
    case 'CARD_DISMISSED': return { ...card, status: 'dismissed' };
    case 'CARD_NOT_FOUND': return { ...card, status: 'failed', reason: error.message ?? error.code };
    // The server keeps the card pending for the desktop; this remote session cannot run it.
    case 'LOCAL_DESKTOP_ONLY': return { ...card, status: 'failed', reason: error.code };
    case 'SESSION_BUSY': return card;
  }
}

/**
 * The visible user message for a complete answer set, exactly as it is sent.
 * Returns null unless every question has one listed option or allowed non-empty custom text.
 */
export function questionAnswerText(question: QuestionView, answers: readonly QuestionAnswer[]): string | null {
  if (answers.length !== question.questions.length) return null;
  const lines: string[] = [];
  for (const item of question.questions) {
    const matches = answers.filter((answer) => answer.questionId === item.id);
    if (matches.length !== 1) return null;
    const [answer] = matches;
    const choice = answer.optionId !== undefined
      ? item.options.find((option) => option.id === answer.optionId)?.label
      : item.allowCustom ? answer.custom.trim() : undefined;
    if (!choice) return null;
    lines.push(`${item.prompt}\n→ ${choice}`);
  }
  return lines.join('\n\n');
}

export type AnswerQuestionResult = 'sent' | 'invalid' | 'busy' | 'cooldown' | 'workspace_changed' | 'secret' | 'failed';

type WorkspaceClient = Partial<Pick<AssistantApiClient, 'fetchWorkspaceInfo'>>;
type StoreClient = Pick<AssistantApiClient, 'startChat'> & WorkspaceClient & Partial<Pick<AssistantApiClient,
  'confirmCard' | 'refreshCard' | 'dismissCard' | 'fetchProfile' | 'compactSession' | 'fetchQuota'>>;

export function createAssistantStore(client: StoreClient = assistantApi) {
  let state = initialState;
  let activeChat: AssistantChat | null = null;
  // An untouched conversation uses the server's project default.
  let selectedMode: ConversationMode | undefined;
  let temporaryUndo: { conversation: ConversationSnapshot; mode: typeof selectedMode; workspace: WorkspaceIdentity | null } | null = null;
  // The question answer in flight that the server has not accepted yet.
  let unacceptedAnswer: { groupId: string; echo: AssistantMessage } | null = null;
  let compactionRequest: object | null = null;
  let profileRevision = 0;
  let workspaceRead = 0;
  let pendingWorkspaceVerification: {
    result: Promise<WorkspaceIdentity | null>;
    resolve: (workspace: WorkspaceIdentity | null) => void;
  } | null = null;
  let workbenchWorkspace: WorkspaceIdentity | null = null;
  let previewOrder = 0;
  const cardRequests = new Set<string>();
  let quotaRequests = new Map<string, Promise<AssistantQuota | null>>();
  const listeners = new Set<() => void>();

  function update(patch: Partial<AssistantState>) {
    const keys = Object.keys(patch) as (keyof AssistantState)[];
    if (keys.every((key) => state[key] === patch[key])) return;
    state = { ...state, ...patch };
    for (const listener of listeners) listener();
  }

  function quotaEntry(provider: string): QuotaState | undefined {
    return Object.hasOwn(state.quotas, provider) ? state.quotas[provider] : undefined;
  }

  function setQuota(
    provider: string, quota: AssistantQuota | null, loading: boolean, error: boolean,
    syncedAt = quotaEntry(provider)?.syncedAt,
  ) {
    update({ quotas: { ...state.quotas, [provider]: { quota, loading, error, syncedAt } } });
  }

  function registerCooldown(provider: string | null, retryAfter: number | undefined) {
    const seconds = positiveNumber(retryAfter);
    if (!provider || seconds === null) return;
    const entry = quotaEntry(provider);
    const quota = entry?.quota ?? {
      provider, monthly_cost_usd: null, remaining_percent: null, requests: null,
      cooldown_until: null, reset_at: null, unlimited: false,
    };
    const cooldown_until = Math.max(quota.cooldown_until ?? 0, Date.now() / 1000 + seconds);
    setQuota(provider, { ...quota, cooldown_until }, entry?.loading ?? false, entry?.error ?? false);
  }

  function refreshQuota(provider: string, refresh = false): Promise<AssistantQuota | null> {
    if (!client.fetchQuota || !provider) return Promise.resolve(null);
    const requests = quotaRequests;
    const inFlight = requests.get(provider);
    if (inFlight) return inFlight;
    const fetchQuota = client.fetchQuota.bind(client);
    const request = Promise.resolve().then(() => fetchQuota(provider, refresh)).then((quota) => {
      if (requests !== quotaRequests) return null;
      if (quota.provider !== provider) throw new Error('Mismatched quota provider');
      const previous = quotaEntry(provider)?.quota;
      const previousDeadline = previous?.cooldown_until;
      // A quota request that was already in flight may predate the latest rate limit.
      const cooldown_until = previousDeadline && previousDeadline > Date.now() / 1000
        ? Math.max(previousDeadline, quota.cooldown_until ?? 0)
        : quota.cooldown_until;
      // A failed refresh keeps the previous meter but may fill in windows or a ledger it lacked.
      const nowSeconds = Date.now() / 1000;
      const adopt = !hasQuotaData(previous && { ...previous, cooldown_until: null }, nowSeconds)
        && hasQuotaData({ ...quota, cooldown_until: null }, nowSeconds);
      const meter = quota.sync_failed && previous && !adopt ? {
        ...previous,
        provider_label: quota.provider_label ?? previous.provider_label,
        remaining_percent: quota.remaining_percent ?? previous.remaining_percent,
        unlimited: quota.remaining_percent !== null ? quota.unlimited : previous.unlimited,
        reset_at: quota.reset_at ?? previous.reset_at,
        sync_failed: true,
      } : quota;
      const result = { ...meter, cooldown_until };
      const failed = quota.sync_failed === true;
      setQuota(provider, result, false, failed, failed ? quotaEntry(provider)?.syncedAt : Date.now());
      return result;
    }).catch(() => {
      if (requests === quotaRequests) setQuota(provider, quotaEntry(provider)?.quota ?? null, false, true);
      return null;
    }).finally(() => { requests.delete(provider); });
    requests.set(provider, request);
    setQuota(provider, quotaEntry(provider)?.quota ?? null, true, false);
    return request;
  }

  /** Popover reopen: fetch when never synced or the last success is older than the TTL. */
  function reopenQuota(provider: string): Promise<AssistantQuota | null> {
    const entry = quotaEntry(provider);
    const fresh = entry?.syncedAt !== undefined && Date.now() - entry.syncedAt <= QUOTA_REOPEN_TTL_MS;
    return fresh ? Promise.resolve(entry?.quota ?? null) : refreshQuota(provider);
  }

  async function refreshProfile(locale: Locale = state.view.locale ?? 'en'): Promise<AssistantProfileResponse | null> {
    if (!client.fetchProfile) return null;
    const revision = ++profileRevision;
    const result = await client.fetchProfile(locale);
    if (revision !== profileRevision) return null;
    update({ profile: result.profile });
    return result;
  }

  /** Cache a profile from a successful save and supersede any older fetch. */
  function setProfile(profile: AssistantProfile) {
    ++profileRevision;
    update({ profile });
  }

  function finishAnswer(
    { workspace, attachments }: AnswerTurn, text: string, stopped: boolean, patch: Partial<AssistantState> = {},
    references: readonly ChatReference[] = [], thinking = '', turnTelemetry?: AssistantTelemetry,
  ) {
    const { currentWorkspace, messages: history } = state;
    const items = attachments.map((item) => {
      // Run links and boundary entries name a run in the answering project's store.
      if (item.role !== 'card') return workspace ? { ...item, sourceWorkspace: workspace } : item;
      // The wire preview may shorten the home path. The turn origin gives its full path.
      const card = workspace && workspace.generation === item.card.workspaceGeneration
        ? { ...item.card, workspacePath: workspace.path }
        : item.card;
      return { ...item, card: staleOutsideWorkspace(card, currentWorkspace) };
    });
    const messages: readonly AssistantMessage[] = text || thinking || items.length
      ? [
        ...history,
        { role: 'assistant', content: text, ...(thinking ? { thinking } : {}), stopped, references, workspace,
          ...(turnTelemetry ? { telemetry: turnTelemetry } : {}) },
        ...items,
      ]
      : history;
    update({
      ...(state.compactPhase === 'compacting' ? { compactPhase: 'idle' } : {}),
      ...patch, messages, activeAnswer: null,
    });
  }

  function dividerBoundary(divider: ContextDivider, anchor: number, retainedTurns?: number | null): number {
    const questions = state.messages.flatMap((message, index) => message.role === 'user'
      ? [{ index, text: message.content.trim() }]
      : []);
    const latest = questions.at(-1)?.index ?? anchor;
    const safeAnchor = Math.min(latest, anchor);
    if (retainedTurns != null && Number.isInteger(retainedTurns) && retainedTurns > 0) {
      const beforeAnchor = questions.filter(({ index }) => index < anchor);
      return beforeAnchor.at(-retainedTurns)?.index ?? beforeAnchor[0]?.index ?? safeAnchor;
    }
    if (retainedTurns === 0 || divider.kind === 'cleared') return safeAnchor;

    const archived = new Set(divider.archived_messages.flatMap((message) =>
      (message.role === 'user' && message.content ? [message.content.trim()] : [])));
    if (archived.size === 0) return safeAnchor;
    const previous = state.dividers.reduce((index, entry) => entry.kind === 'cleared'
      ? index : Math.max(index, entry.beforeMessageIndex), 0);
    // Legacy dividers can include a synthetic user summary that was never on screen.
    const lastArchived = questions.filter(({ index, text }) => index >= previous && index < safeAnchor && archived.has(text)).at(-1);
    if (!lastArchived) return Math.min(previous || questions[0]?.index || 0, safeAnchor);
    return questions.find(({ index }) => index > lastArchived.index)?.index ?? safeAnchor;
  }

  function applyCompaction(
    { divider, telemetry, before_tokens, after_tokens, released_tokens, retained_turns }: AssistantCompactResult,
    anchor: number,
  ) {
    if (!divider && state.activeAnswer) {
      update({ compactPhase: state.compaction ? 'done' : 'idle' });
      return;
    }
    const compaction: AssistantCompaction = {
      before_tokens: before_tokens ?? divider?.before_tokens,
      after_tokens: after_tokens ?? divider?.after_tokens,
      released_tokens: released_tokens ?? divider?.released_tokens,
      retained_turns: retained_turns ?? divider?.retained_turns,
    };
    let nextTelemetry = telemetry ?? state.telemetry;
    if (divider && compaction.after_tokens != null) {
      nextTelemetry = {
        ...nextTelemetry,
        ...(telemetry ? {} : { context_parts: null }),
        context_prompt_tokens: compaction.after_tokens,
      };
    }
    update({
      compactPhase: 'done', compaction, telemetry: nextTelemetry,
      dividers: divider
        ? [...state.dividers, {
          ...divider,
          ...(compaction.released_tokens != null ? { released_tokens: compaction.released_tokens } : {}),
          ...(compaction.before_tokens != null ? { before_tokens: compaction.before_tokens } : {}),
          ...(compaction.after_tokens != null ? { after_tokens: compaction.after_tokens } : {}),
          beforeMessageIndex: dividerBoundary(divider, anchor, compaction.retained_turns),
        }]
        : state.dividers,
    });
  }

  function adoptTurnWorkspace(turn: AnswerTurn, workspace: unknown) {
    if (!isWorkspaceIdentity(workspace)) return;
    turn.workspace = workspace;
    // A turn can discover a newer workspace. A late turn still keeps its own origin.
    const current = state.currentWorkspace;
    if (current && workspace.generation <= current.generation) return;
    synchronizeWorkspace(workspace);
  }

  function applyEvent(event: ChatEvent, turn: AnswerTurn) {
    const answer = state.activeAnswer;
    if (!answer) return;
    const session = { sessionId: event.session_id };
    switch (event.type) {
      case 'status':
        switch (event.phase) {
          case 'starting':
            adoptTurnWorkspace(turn, event.workspace);
            update({ ...session, activeAnswer: { ...answer, workspace: turn.workspace } });
            return;
          case 'answering': {
            const previous = state.connection;
            const sameProvider = previous?.channel === event.channel && previous.provider === event.provider;
            const sameModel = sameProvider && previous.model === event.model;
            turn.provider = event.provider;
            if (sameWorkspace(turn.workspace, state.currentWorkspace)) {
              setConnection({
                channel: event.channel, provider: event.provider, model: event.model, tierDecision: event.tier,
                dataDestination: sameProvider ? previous.dataDestination : null,
                ...(sameModel && previous.effort !== undefined ? { effort: previous.effort } : {}),
                window_tokens: event.window_tokens ?? (sameModel ? previous.window_tokens : undefined),
                compact_ratio: event.compact_ratio ?? (sameProvider ? previous.compact_ratio : undefined),
              });
            }
            update({
              ...session,
              activeAnswer: { ...answer, status: 'answering', toolName: null, tierDecision: event.tier },
            });
            return;
          }
          case 'tool':
            update({ ...session, activeAnswer: { ...answer, status: 'tool', toolName: event.name } });
            return;
          case 'compacting':
            update({ ...session, compactPhase: 'compacting' });
            return;
          case 'context':
            update(session);
            applyCompaction(event, turn.beforeMessageIndex);
            return;
        }
        break;
      case 'delta':
        update({ ...session, activeAnswer: { ...answer, text: answer.text + event.text } });
        break;
      case 'thinking_delta':
        update({ ...session, activeAnswer: { ...answer, thinking: answer.thinking + event.text } });
        break;
      case 'tool':
        update({ ...session, activeAnswer: { ...answer, status: 'answering', toolName: null } });
        break;
      case 'card':
        turn.attachments.push({ role: 'card', card: event.card, previewOrder: ++previewOrder });
        update(session);
        break;
      case 'boundary':
        turn.attachments.push({ role: 'boundary', boundary: event.boundary });
        update(session);
        break;
      case 'navigate':
        turn.attachments.push({ role: 'navigate', navigate: event.navigate });
        update(session);
        break;
      case 'question':
        turn.attachments.push({ role: 'question', question: event.question });
        update(session);
        break;
      case 'done': {
        adoptTurnWorkspace(turn, event.workspace);
        const legacyUsage: AssistantTelemetry | undefined = event.usage || event.reported_cost_usd != null ? {
          total_input_tokens: event.usage?.prompt_tokens ?? null,
          output_tokens: event.usage?.completion_tokens ?? null,
          turn_cost_usd: event.reported_cost_usd ?? null,
          ...(event.reported_cost_usd != null ? { cost_source: 'billed' } : {}),
        } : undefined;
        const telemetry = event.telemetry ?? legacyUsage;
        const liveTelemetry = telemetry && !sameWorkspace(turn.workspace, state.currentWorkspace)
          ? { ...telemetry, window_tokens: null, compact_ratio: null }
          : telemetry;
        finishAnswer(turn, event.text, event.stopped, {
          ...session,
          ...(liveTelemetry ? { telemetry: liveTelemetry } : {}),
          suggestions: event.stopped || !sameWorkspace(turn.workspace, state.currentWorkspace)
            ? [] : usableSuggestions(event.suggestions),
        }, event.references, event.thinking || answer.thinking, telemetry);
        if (!event.stopped && telemetry && sameWorkspace(turn.workspace, state.currentWorkspace)) {
          void compactIfNeeded();
        }
        break;
      }
      case 'error': {
        if (event.provider) turn.provider = event.provider;
        if (sameWorkspace(turn.workspace, state.currentWorkspace)) registerCooldown(turn.provider, event.retry_after_sec);
        const offline = event.code === 'OFFLINE' && sameWorkspace(turn.workspace, state.currentWorkspace);
        finishAnswer(turn, answer.text, answer.stopping, {
          ...session,
          tier: offline ? 'offline' : state.tier,
          connection: offline ? null : state.connection,
          ...(state.compactPhase === 'compacting' ? { compactPhase: 'error' } : {}),
          error: { code: event.code, message: event.error },
        }, [], answer.thinking);
        break;
      }
    }
  }

  function send(message: string, expectedWorkspace = state.currentWorkspace): Promise<void> {
    return startTurn(message, expectedWorkspace);
  }

  function setQuestion(
    messages: readonly AssistantMessage[], groupId: string, status: QuestionStatus, answers?: readonly QuestionAnswer[],
  ): readonly AssistantMessage[] {
    return messages.map((message) => message.role === 'question' && message.question.groupId === groupId
      ? { ...message, question: { ...message.question, status, ...(answers ? { answers } : {}) } }
      : message);
  }

  /** A question that was not accepted returns to pending with its answers, and its echo leaves the transcript. */
  function withdrawAnswer(
    messages: readonly AssistantMessage[], { groupId, echo }: { groupId: string; echo: AssistantMessage },
  ): readonly AssistantMessage[] {
    return setQuestion(messages.filter((item) => item !== echo), groupId, 'pending');
  }

  /** A question answer keeps the composer draft and becomes answered once the server accepts the turn. */
  async function startTurn(message: string, expectedWorkspace: WorkspaceIdentity | null, groupId?: string): Promise<void> {
    if (activeChat || state.busyCardId || state.compactPhase === 'compacting' || !message.trim()) return;
    if (providerCoolingDown(state)) return;
    if (detectSecret(message)) {
      update({ error: { code: 'SECRET_DETECTED' } });
      return;
    }

    const { draft } = state;
    temporaryUndo = null;
    const question = { role: 'user', content: message } as const;
    const turn: AnswerTurn = {
      beforeMessageIndex: state.messages.length, workspace: expectedWorkspace, attachments: [],
      provider: state.connection?.provider ?? null,
    };
    const request: ChatRequest = { message, session_id: state.sessionId, view: state.view,
      ...(selectedMode ? { mode: selectedMode } : {}),
      ...(expectedWorkspace ? { expected_workspace: expectedWorkspace } : {}) };
    let accepted = false;
    const pending = groupId ? { groupId, echo: question } : null;
    unacceptedAnswer = pending;
    const rollback = () => pending
      ? withdrawAnswer(state.messages, pending) : state.messages.filter((item) => item !== question);
    const chat = client.startChat(request, (event) => {
      if (activeChat !== chat) return;
      if (groupId && !accepted) update({ messages: setQuestion(state.messages, groupId, 'answered') });
      accepted = true;
      if (unacceptedAnswer === pending) unacceptedAnswer = null;
      applyEvent(event, turn);
    });
    activeChat = chat;
    update({
      messages: [...state.messages, question],
      ...(groupId ? {} : { draft: '' }),
      activeAnswer: { text: '', thinking: '', status: 'starting', toolName: null, stopping: false, tierDecision: null, workspace: turn.workspace },
      suggestions: [],
      compactPhase: 'idle',
      compaction: null,
      error: null,
    });

    try {
      await chat.finished;
    } catch (cause) {
      if (activeChat === chat && state.activeAnswer) {
        if (cause instanceof ApiError && cause.code === 'WORKSPACE_CHANGED') {
          update({
            messages: rollback(),
            draft: groupId ? state.draft : draft || message,
            activeAnswer: null,
            connection: null,
            tier: 'offline',
            workspaceVerification: 'checking',
            error: { code: cause.code },
          });
          return;
        }
        const error = {
          code: (cause instanceof ApiError && cause.code) || 'REQUEST_FAILED',
          message: cause instanceof Error ? cause.message : undefined,
        };
        if (groupId && !accepted) {
          update({ messages: rollback(), activeAnswer: null, error });
          return;
        }
        const { text, thinking, stopping } = state.activeAnswer;
        finishAnswer(turn, text, stopping, { error }, [], thinking);
      }
    } finally {
      if (unacceptedAnswer === pending) unacceptedAnswer = null;
      if (activeChat === chat) {
        activeChat = null;
        if (groupId && !accepted && state.activeAnswer) update({ messages: rollback(), activeAnswer: null });
        // A local abort can close the stream before the server's final event arrives.
        if (state.activeAnswer) {
          finishAnswer(turn, state.activeAnswer.text, state.activeAnswer.stopping, {}, [], state.activeAnswer.thinking);
        }
        if (turn.provider && sameWorkspace(turn.workspace, state.currentWorkspace)) void refreshQuota(turn.provider);
      }
    }
  }

  /**
   * Send the answers to a pending question group as one visible user message. The turn is bound to the
   * question's own workspace (UI-003). A refused or failed send leaves the group pending with its answers.
   */
  async function answerQuestion(groupId: string, answers: readonly QuestionAnswer[]): Promise<AnswerQuestionResult> {
    const message = state.messages.find((item) => item.role === 'question' && item.question.groupId === groupId);
    if (message?.role !== 'question' || message.question.status !== 'pending') return 'invalid';
    const { question } = message;
    const text = questionAnswerText(question, answers);
    if (text === null) return 'invalid';
    if (activeChat || state.busyCardId || state.compactPhase === 'compacting') return 'busy';
    if (providerCoolingDown(state)) return 'cooldown';
    const workspace = { path: question.workspacePath, generation: question.workspaceGeneration };
    if (!sameWorkspace(state.currentWorkspace, workspace)) return 'workspace_changed';
    if (detectSecret(text)) {
      update({ messages: setQuestion(state.messages, groupId, 'pending', answers), error: { code: 'SECRET_DETECTED' } });
      return 'secret';
    }
    update({ messages: setQuestion(state.messages, groupId, 'submitting', answers) });
    await startTurn(text, workspace, groupId);
    const after = state.messages.find((item) => item.role === 'question' && item.question.groupId === groupId);
    return after?.role === 'question' && after.question.status === 'answered' ? 'sent' : 'failed';
  }

  /** Keep unsent edits in the transcript so a remounted card, or an undone temporary switch, shows them. */
  function editQuestion(groupId: string, edit: QuestionEdit) {
    update({ messages: state.messages.map((message) => message.role === 'question' && message.question.groupId === groupId
      && message.question.status === 'pending' ? { ...message, edit } : message) });
  }

  async function stop(): Promise<void> {
    const chat = activeChat;
    const answer = state.activeAnswer;
    if (!chat || !answer) return;
    if (!answer.stopping) {
      update({ activeAnswer: { ...answer, stopping: true } });
      void chat.stop().catch(() => {});
    }
    // send() observes chat.finished and updates the transcript and any error.
    await chat.finished.catch(() => {});
  }

  async function compactIfNeeded() {
    const { currentWorkspace, connection, sessionId, telemetry } = state;
    const window = contextWindowTokens(state);
    const used = telemetry?.context_prompt_tokens;
    if (!connection || !window || used == null || used < window * autoCompactRatio(state)
        || state.compactPhase !== 'idle' || state.messages.filter((m) => m.role === 'user').length < 2) return;
    // A newly selected provider can be cooling down. Recheck ownership once its first meter arrives.
    const meter = quotaRequests.get(connection.provider);
    if (meter) await meter;
    if (state.currentWorkspace !== currentWorkspace || state.connection !== connection || state.sessionId !== sessionId
        || state.telemetry !== telemetry || state.compactPhase !== 'idle') return;
    await compact(window);
  }

  async function compact(selectedWindow?: number | null): Promise<void> {
    const { sessionId, currentWorkspace, connection, messages } = state;
    if (!client.compactSession || !sessionId || !canCompact(state, selectedWindow)) return;
    const request = {};
    compactionRequest = request;
    const isCurrent = () => request === compactionRequest && state.sessionId === sessionId
      && sameWorkspace(currentWorkspace, state.currentWorkspace);
    update({ compactPhase: 'compacting', compaction: null });
    try {
      const result = await client.compactSession(sessionId, currentWorkspace ?? undefined);
      if (isCurrent()) applyCompaction(result, messages.length);
    } catch {
      if (isCurrent()) update({ compactPhase: 'error' });
    } finally {
      if (compactionRequest === request) compactionRequest = null;
      if (connection?.provider && sameWorkspace(currentWorkspace, state.currentWorkspace)) void refreshQuota(connection.provider);
    }
  }

  function newConversation(mode?: ConversationMode): boolean {
    if (state.busyCardId || state.compactPhase === 'compacting') return false;
    const { activeAnswer, sessionId, draft, messages, dividers, compactPhase, compaction,
      telemetry, suggestions, error } = state;
    if (mode === 'temporary' && state.mode === 'project') {
      // The detached request can no longer roll back an answer the server has not accepted.
      const kept = unacceptedAnswer ? withdrawAnswer(messages, unacceptedAnswer) : messages;
      const partial: AssistantMessage[] = activeAnswer && (activeAnswer.text || activeAnswer.thinking)
        ? [{
          role: 'assistant', content: activeAnswer.text, thinking: activeAnswer.thinking, stopped: true,
          workspace: activeAnswer.workspace, references: [],
        }]
        : [];
      temporaryUndo = {
        workspace: state.currentWorkspace, mode: selectedMode,
        conversation: {
          sessionId, draft, messages: [...kept, ...partial], dividers, activeAnswer: null,
          compactPhase, compaction, telemetry, suggestions, error,
        },
      };
    } else temporaryUndo = null;
    const previous = activeChat;
    activeChat = null;
    unacceptedAnswer = null;
    selectedMode = mode ?? selectedMode;
    const total = telemetry?.total_cost_usd;
    update({ ...emptyConversation, mode: selectedMode ?? 'project',
      telemetry: total == null ? null : { total_cost_usd: total, total_cost_source: telemetry?.total_cost_source },
    });
    if (previous) void previous.stop().catch(() => {});
    return true;
  }

  function undoTemporaryConversation(): boolean {
    const previous = temporaryUndo;
    if (!previous || state.mode !== 'temporary' || !sameWorkspace(previous.workspace, state.currentWorkspace)) return false;
    temporaryUndo = null;
    selectedMode = previous.mode;
    update({ ...previous.conversation, mode: 'project' });
    return true;
  }

  function setConnection(connection: AssistantConnection | null) {
    const previous = state.connection;
    const modelChanged = connection?.model !== previous?.model || connection?.provider !== previous?.provider
      || connection?.channel !== previous?.channel;
    const telemetry = modelChanged && state.telemetry?.window_tokens != null
      ? { ...state.telemetry, window_tokens: null }
      : state.telemetry;
    update({ connection, telemetry, tier: connection ? tierFromDecision(connection.tierDecision) : 'offline' });
    if (connection && connection.provider !== previous?.provider) void refreshQuota(connection.provider);
  }

  function updateWorkspace(
    { path, generation, workspace_key }: WorkspaceIdentity, workspaceVerification = state.workspaceVerification,
  ) {
    const workspace = { path, generation };
    // Keep the URL key out of serialized expected_workspace requests.
    if (workspace_key) Object.defineProperty(workspace, 'workspace_key', { value: workspace_key });
    if (sameWorkspace(state.currentWorkspace, workspace)) {
      const changed = workspace_key && workspace_key !== state.currentWorkspace?.workspace_key;
      update({ workspaceVerification, ...(changed && { currentWorkspace: workspace }) });
    } else {
      temporaryUndo = null;
      const compactPhase = compactionRequest && state.compactPhase === 'compacting' ? 'idle' : state.compactPhase;
      compactionRequest = null;
      // The first turn may establish the initial identity. Later changes own a fresh request map.
      if (state.currentWorkspace) quotaRequests = new Map();
      update({ currentWorkspace: workspace, workspaceVerification, messages: invalidatePendingCards(state.messages, workspace),
        quotas: state.currentWorkspace ? {} : state.quotas,
        connection: null, tier: 'offline', compactPhase, suggestions: [],
        telemetry: state.telemetry?.window_tokens != null ? { ...state.telemetry, window_tokens: null } : state.telemetry });
    }
  }

  function synchronizeWorkspace({ path, generation, workspace_key }: WorkspaceIdentity, verification?: WorkspaceVerification) {
    const workspace = { path, generation };
    const previous = workbenchWorkspace;
    workbenchWorkspace = workspace;
    updateWorkspace({ path, generation, workspace_key }, verification);
    if (previous && !sameWorkspace(previous, workspace)) dispatchWorkspaceChanged(workspace);
  }

  function setCurrentWorkspace(workspace: WorkspaceIdentity) {
    // The workbench receives this app-wide selection too.
    ++workspaceRead;
    const pending = pendingWorkspaceVerification;
    pendingWorkspaceVerification = null;
    workbenchWorkspace = workspace;
    updateWorkspace(workspace, pending ? 'verified' : state.workspaceVerification);
    pending?.resolve(state.currentWorkspace);
  }

  function finishWorkspaceVerification(workspace: WorkspaceIdentity | null) {
    const pending = pendingWorkspaceVerification;
    pendingWorkspaceVerification = null;
    if (workspace) synchronizeWorkspace(workspace, 'verified');
    else update({ workspaceVerification: 'failed', connection: null, tier: 'offline' });
    pending?.resolve(workspace ? state.currentWorkspace : null);
  }

  function refreshWorkspaceInfo(source: WorkspaceClient = client): Promise<WorkspaceIdentity | null> {
    if (!source.fetchWorkspaceInfo) return Promise.resolve(null);
    // Overlapping callers share the result of the newest read, even while an older request is still pending.
    if (!pendingWorkspaceVerification) {
      let resolve!: (workspace: WorkspaceIdentity | null) => void;
      const result = new Promise<WorkspaceIdentity | null>((complete) => { resolve = complete; });
      pendingWorkspaceVerification = { result, resolve };
    }
    const { result } = pendingWorkspaceVerification;
    const before = state.currentWorkspace;
    const read = ++workspaceRead;
    update({ workspaceVerification: 'checking' });
    void verify(source.fetchWorkspaceInfo.bind(source));
    return result;

    async function verify(fetchWorkspaceInfo: AssistantApiClient['fetchWorkspaceInfo']) {
      let workspace: WorkspaceIdentity | null;
      try {
        workspace = await fetchWorkspaceInfo();
      } catch {
        workspace = null;
      }
      if (read !== workspaceRead) return;
      const current = state.currentWorkspace;
      // A concurrent session load can report this same workspace before the GET completes.
      // A switch receipt or a newer turn can also advance the selection.
      const verified = isWorkspaceIdentity(workspace) && (before === current || sameWorkspace(current, workspace)
        || workspace.generation > (current?.generation ?? 0));
      finishWorkspaceVerification(verified ? workspace : null);
    }
  }

  function noteLoadedWorkspace(workspace: WorkspaceIdentity) {
    workbenchWorkspace = workspace;
    const current = state.currentWorkspace;
    if (!current) updateWorkspace(workspace);
    else if (!sameWorkspace(current, workspace)) void refreshWorkspaceInfo();
  }

  function applyWorkspaceSwitch(selection: unknown) {
    if (!isWorkspaceIdentity(selection) || selection.generation < (state.currentWorkspace?.generation ?? 0)) return;
    ++workspaceRead;
    finishWorkspaceVerification(selection);
  }

  function setOpen(open: boolean) {
    if (state.open === open) return;
    update({ open, workspaceVerification: open ? 'checking' : state.workspaceVerification });
  }

  function replaceCard(message: CardMessage, card: TranscriptCard, previousCards = message.previousCards, order = message.previewOrder) {
    const index = state.messages.findIndex((candidate) =>
      candidate.role === 'card' && candidate.card.cardId === message.card.cardId);
    if (index < 0) return;
    const messages = [...state.messages];
    messages[index] = { ...message, card: staleOutsideWorkspace(card, state.currentWorkspace), previousCards, previewOrder: order };
    update({ messages });
  }

  async function withCardRequest<T extends CardResult<unknown>>(
    cardId: string, status: 'pending' | 'stale', request: (message: CardMessage) => Promise<T | null>,
    exclusive = false,
  ): Promise<T | null> {
    if (activeChat || state.busyCardId || state.compactPhase === 'compacting' || cardRequests.has(cardId)) return null;
    const message = state.messages.find((item) => item.role === 'card' && item.card.cardId === cardId);
    if (message?.role !== 'card' || message.card.status !== status) return null;
    cardRequests.add(cardId);
    if (exclusive) update({ busyCardId: cardId });
    try {
      const result = await request(message);
      if (result?.ok === false && result.code === 'CARD_STALE' && result.reason === 'workspace_changed') {
        await refreshWorkspaceInfo();
      }
      return result;
    } finally {
      cardRequests.delete(cardId);
      if (exclusive) update({ busyCardId: null });
    }
  }

  async function confirmCard(
    cardId: string, lockGuidedSession?: () => GuidedSessionSwitchLock | undefined,
  ): Promise<ConfirmCardResult | null> {
    if (!client.confirmCard) return null;
    return withCardRequest(cardId, 'pending', async (message) => {
      let lock: GuidedSessionSwitchLock | undefined;
      try {
        const { card } = message;
        replaceCard(message, { ...card, status: 'executing' });
        const current = state.currentWorkspace;
        if (card.action === 'switch_workspace' && lockGuidedSession && (!current || cardMatchesWorkspace(card, current))) {
          try {
            lock = lockGuidedSession();
            await lock?.flush();
          } catch (cause) {
            const switched = cause instanceof ApiError && cause.code === 'WORKSPACE_CHANGED';
            if (switched) await refreshWorkspaceInfo();
            // A rejected source write still permits replay of an already submitted confirmation.
            if (!switched || !card.awaitingReceipt) {
              replaceCard(message, card);
              throw cause;
            }
          }
        }
        return await receiveConfirmation(message);
      } finally {
        lock?.release();
      }
    }, true);
  }

  async function receiveConfirmation(message: CardMessage): Promise<ConfirmCardResult | null> {
    if (!client.confirmCard) return null;
    const { card } = message;
    let result: ConfirmCardResult;
    try {
      result = await client.confirmCard(card.cardId);
    } catch (cause) {
      // A lost response can follow a completed action. Retain the ID for a replay.
      if (card.action === 'switch_workspace') await refreshWorkspaceInfo();
      replaceCard(message, { ...card, awaitingReceipt: true });
      throw cause;
    }
    const preview = { ...card, awaitingReceipt: undefined };
    if (result.ok) {
      const { workspace, ...outcome } = result.data;
      const saved = outcome.status !== 'executed' || card.action !== 'suggest_signoff_annotation'
        || await saveSignoffDraft(card.workspacePath, outcome.receipt);
      replaceCard(message, { ...preview, ...outcome, ...(saved ? {} : { status: 'failed', reason: 'DRAFT_NOT_SAVED' }) });
      if (card.action === 'switch_workspace') {
        if (outcome.replayed) {
          // A replay's receipt names its original destination. Synchronize to the current selection.
          if (!await refreshWorkspaceInfo()) applyWorkspaceSwitch(workspace);
        } else if (outcome.status === 'executed') applyWorkspaceSwitch(outcome.receipt);
      } else if (outcome.status === 'executed' && projectDefaultActions.has(card.action)) {
        dispatchProjectDefaultsChanged({ path: card.workspacePath, generation: card.workspaceGeneration });
      } else if (outcome.status === 'executed' && card.action === 'init_git') {
        dispatchWorkspaceReadinessChanged({ path: card.workspacePath, generation: card.workspaceGeneration });
      }
    } else {
      replaceCard(message, cardAfterError(result.code === 'SESSION_BUSY' ? card : preview, result));
    }
    return result;
  }

  function refreshCard(cardId: string): Promise<RefreshCardResult | null> {
    return withCardRequest(cardId, 'stale', async (message) => {
      const { card, previousCards = [] } = message;
      if (!client.refreshCard || (state.currentWorkspace && state.currentWorkspace.path !== card.workspacePath)) return null;
      const result = await client.refreshCard(cardId);
      if (result.ok) {
        // The server guarantees the replacement belongs to the same workspace.
        const replacement = { ...result.data, workspacePath: card.workspacePath };
        const current = state.currentWorkspace;
        const workspace = { path: replacement.workspacePath, generation: replacement.workspaceGeneration };
        if (!current || workspace.generation > current.generation) {
          synchronizeWorkspace(workspace);
        }
        replaceCard(message, replacement, [...previousCards, card], ++previewOrder);
      } else if (result.code !== 'CARD_FAILED') {
        // A preview validation error leaves the old card stale and eligible for another refresh.
        replaceCard(message, cardAfterError(card, result));
      }
      return result;
    });
  }

  function dismissCard(cardId: string): Promise<DismissCardResult | null> {
    if (!client.dismissCard) return Promise.resolve(null);
    return withCardRequest(cardId, 'pending', async (message) => {
      if (!client.dismissCard) return null;
      const result = await client.dismissCard(cardId);
      if (client.confirmCard && result.ok && (result.data.status === 'executed' || result.data.status === 'failed')) {
        replaceCard(message, { ...message.card, status: 'executing' });
        return receiveConfirmation(message);
      }
      const card = { ...message.card, awaitingReceipt: undefined };
      replaceCard(message, result.ok ? { ...card, ...result.data } : cardAfterError(card, result));
      return result;
    }, true);
  }

  return {
    getSnapshot: () => state,
    subscribe(listener: () => void) {
      listeners.add(listener);
      return () => { listeners.delete(listener); };
    },
    setOpen,
    setDraft(draft: string) {
      if (state.busyCardId || state.compactPhase === 'compacting') return;
      update({ draft });
    },
    toggle: () => setOpen(!state.open),
    setView(view: ViewContext) {
      const current = state.view;
      if (view.route === current.route && view.run_id === current.run_id && view.task_id === current.task_id
        && view.locale === current.locale) return;
      update({ view: { ...view } });
    },
    setConnection,
    refreshProfile,
    setProfile,
    setCurrentWorkspace,
    noteLoadedWorkspace,
    refreshWorkspaceInfo,
    refreshQuota,
    reopenQuota,
    confirmCard,
    refreshCard,
    dismissCard,
    send,
    answerQuestion,
    editQuestion,
    stop,
    compact,
    compactIfNeeded,
    newConversation,
    undoTemporaryConversation,
  };
}

export type AssistantStore = ReturnType<typeof createAssistantStore>;
export const assistantStore = createAssistantStore();

export function useAssistantStore(store = assistantStore): AssistantState {
  return useSyncExternalStore(store.subscribe, store.getSnapshot, () => initialState);
}
