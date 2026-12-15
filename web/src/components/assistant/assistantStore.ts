import { useSyncExternalStore } from 'react';
import { ApiError } from '../../api/client';
import type { Locale } from '../../i18n/messages';
import {
  dispatchProjectDefaultsChanged, dispatchWorkspaceChanged, dispatchWorkspaceReadinessChanged, isWorkspaceIdentity, sameWorkspace,
} from '../../lib/workspaceEvents';
import type { GuidedSessionSwitchLock } from '../guided/useGuidedSession';
import { assistantApi, detectSecret, type AssistantApiClient, type AssistantChat } from './api';
import { tierFromDecision } from './types';
import type {
  AssistantProfile, AssistantProfileResponse, BoundaryView, CardAction, CardError, CardResult, CardView,
  ChatChannel, ChatEvent, ChatReference, ChatRequest, ConfirmCardResult, ContextDivider, ConversationMode,
  DismissCardResult, NavigateView, RefreshCardResult, Tier, TierDecision, ViewContext, WorkspaceIdentity,
} from './types';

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
)>;

interface AnswerTurn {
  readonly beforeMessageIndex: number;
  readonly attachments: AssistantAttachment[];
  workspace: WorkspaceIdentity | null;
}

export type AssistantMessage = Readonly<
  | { role: 'user'; content: string }
  | {
    role: 'assistant'; content: string; thinking?: string; stopped: boolean;
    references: readonly ChatReference[]; workspace: WorkspaceIdentity | null;
  }
> | AssistantAttachment;

export interface DividerEntry extends ContextDivider {
  /** Insert this divider before the question whose answer triggered tidying. */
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
  readonly tier: Tier;
  readonly connection: AssistantConnection | null;
  readonly error: Readonly<{ code: string; message?: string }> | null;
}

const initialState: AssistantState = {
  open: false,
  sessionId: null,
  mode: 'project',
  profile: null,
  view: {},
  currentWorkspace: null,
  workspaceVerification: 'checking',
  draft: '',
  messages: [],
  dividers: [],
  activeAnswer: null,
  tier: 'offline',
  connection: null,
  error: null,
};

export function isGenerating(state: AssistantState): boolean {
  return state.activeAnswer !== null;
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

type WorkspaceClient = Partial<Pick<AssistantApiClient, 'fetchWorkspaceInfo'>>;
type StoreClient = Pick<AssistantApiClient, 'startChat'> & WorkspaceClient & Partial<Pick<AssistantApiClient,
  'confirmCard' | 'refreshCard' | 'dismissCard' | 'fetchProfile'>>;

export function createAssistantStore(client: StoreClient = assistantApi) {
  let state = initialState;
  let activeChat: AssistantChat | null = null;
  // An untouched conversation uses the server's project default.
  let selectedMode: ConversationMode | undefined;
  let profileRevision = 0;
  let workspaceRead = 0;
  let pendingWorkspaceVerification: {
    result: Promise<WorkspaceIdentity | null>;
    resolve: (workspace: WorkspaceIdentity | null) => void;
  } | null = null;
  let workbenchWorkspace: WorkspaceIdentity | null = null;
  let previewOrder = 0;
  const cardRequests = new Set<string>();
  const listeners = new Set<() => void>();

  function update(patch: Partial<AssistantState>) {
    const keys = Object.keys(patch) as (keyof AssistantState)[];
    if (keys.every((key) => state[key] === patch[key])) return;
    state = { ...state, ...patch };
    for (const listener of listeners) listener();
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
    references: readonly ChatReference[] = [], thinking = '',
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
        { role: 'assistant', content: text, ...(thinking ? { thinking } : {}), stopped, references, workspace },
        ...items,
      ]
      : history;
    update({ ...patch, messages, activeAnswer: null });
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
            if (sameWorkspace(turn.workspace, state.currentWorkspace)) {
              setConnection({
                channel: event.channel, provider: event.provider, model: event.model, tierDecision: event.tier,
                dataDestination: sameProvider ? previous.dataDestination : null,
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
          case 'context':
            update({ ...session, dividers: [...state.dividers, { ...event.divider, beforeMessageIndex: turn.beforeMessageIndex }] });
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
      case 'done':
        adoptTurnWorkspace(turn, event.workspace);
        finishAnswer(turn, event.text, event.stopped, session, event.references, event.thinking || answer.thinking);
        break;
      case 'error': {
        const offline = event.code === 'OFFLINE' && sameWorkspace(turn.workspace, state.currentWorkspace);
        finishAnswer(turn, answer.text, answer.stopping, {
          ...session,
          tier: offline ? 'offline' : state.tier,
          connection: offline ? null : state.connection,
          error: { code: event.code, message: event.error },
        }, [], answer.thinking);
        break;
      }
    }
  }

  async function send(message: string, expectedWorkspace = state.currentWorkspace): Promise<void> {
    if (activeChat || !message.trim()) return;
    if (detectSecret(message)) {
      update({ error: { code: 'SECRET_DETECTED' } });
      return;
    }

    const { draft } = state;
    const question = { role: 'user', content: message } as const;
    const turn: AnswerTurn = { beforeMessageIndex: state.messages.length, workspace: expectedWorkspace, attachments: [] };
    const request: ChatRequest = { message, session_id: state.sessionId, view: state.view,
      ...(selectedMode ? { mode: selectedMode } : {}),
      ...(expectedWorkspace ? { expected_workspace: expectedWorkspace } : {}) };
    const chat = client.startChat(request, (event) => {
      if (activeChat === chat) applyEvent(event, turn);
    });
    activeChat = chat;
    update({
      messages: [...state.messages, question],
      draft: '',
      activeAnswer: { text: '', thinking: '', status: 'starting', toolName: null, stopping: false, tierDecision: null, workspace: turn.workspace },
      error: null,
    });

    try {
      await chat.finished;
    } catch (cause) {
      if (activeChat === chat && state.activeAnswer) {
        if (cause instanceof ApiError && cause.code === 'WORKSPACE_CHANGED') {
          update({
            messages: state.messages.filter((item) => item !== question),
            draft: draft || message,
            activeAnswer: null,
            connection: null,
            tier: 'offline',
            workspaceVerification: 'checking',
            error: { code: cause.code },
          });
          return;
        }
        const { text, thinking, stopping } = state.activeAnswer;
        finishAnswer(turn, text, stopping, {
          error: {
            code: (cause instanceof ApiError && cause.code) || 'REQUEST_FAILED',
            message: cause instanceof Error ? cause.message : undefined,
          },
        }, [], thinking);
      }
    } finally {
      if (activeChat === chat) {
        activeChat = null;
        // A local abort can close the stream before the server's final event arrives.
        if (state.activeAnswer) {
          finishAnswer(turn, state.activeAnswer.text, state.activeAnswer.stopping, {}, [], state.activeAnswer.thinking);
        }
      }
    }
  }

  async function stop(): Promise<void> {
    const chat = activeChat;
    const answer = state.activeAnswer;
    if (!chat || !answer) return;
    if (!answer.stopping) {
      update({ activeAnswer: { ...answer, stopping: true } });
      await chat.stop().catch(() => {});
    }
    // send() observes chat.finished and updates the transcript and any error.
    await chat.finished.catch(() => {});
  }

  function newConversation(mode?: ConversationMode) {
    const previous = activeChat;
    activeChat = null;
    selectedMode = mode ?? selectedMode;
    update({ mode: selectedMode ?? 'project', sessionId: null, draft: '', messages: [], dividers: [],
      activeAnswer: null, error: null });
    if (previous) void previous.stop().catch(() => {});
  }

  function setConnection(connection: AssistantConnection | null) {
    update({ connection, tier: connection ? tierFromDecision(connection.tierDecision) : 'offline' });
  }

  function updateWorkspace(
    { path, generation }: WorkspaceIdentity, workspaceVerification = state.workspaceVerification,
  ) {
    const workspace = { path, generation };
    if (sameWorkspace(state.currentWorkspace, workspace)) {
      update({ workspaceVerification });
    } else {
      update({ currentWorkspace: workspace, workspaceVerification, messages: invalidatePendingCards(state.messages, workspace),
        connection: null, tier: 'offline' });
    }
  }

  function synchronizeWorkspace({ path, generation }: WorkspaceIdentity, verification?: WorkspaceVerification) {
    const workspace = { path, generation };
    const previous = workbenchWorkspace;
    workbenchWorkspace = workspace;
    updateWorkspace(workspace, verification);
    if (previous && !sameWorkspace(previous, workspace)) dispatchWorkspaceChanged(workspace);
  }

  function setCurrentWorkspace(workspace: WorkspaceIdentity) {
    // The workbench receives this app-wide selection too.
    workbenchWorkspace = workspace;
    updateWorkspace(workspace);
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
  ): Promise<T | null> {
    if (isGenerating(state) || cardRequests.has(cardId)) return null;
    const message = state.messages.find((item) => item.role === 'card' && item.card.cardId === cardId);
    if (message?.role !== 'card' || message.card.status !== status) return null;
    cardRequests.add(cardId);
    try {
      const result = await request(message);
      if (result?.ok === false && result.code === 'CARD_STALE' && result.reason === 'workspace_changed') {
        await refreshWorkspaceInfo();
      }
      return result;
    } finally {
      cardRequests.delete(cardId);
    }
  }

  async function confirmCard(
    cardId: string, lockGuidedSession?: () => GuidedSessionSwitchLock | undefined,
  ): Promise<ConfirmCardResult | null> {
    let lock: GuidedSessionSwitchLock | undefined;
    try {
      return await withCardRequest(cardId, 'pending', async (message) => {
        if (!client.confirmCard) return null;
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
        return receiveConfirmation(message);
      });
    } finally {
      lock?.release();
    }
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
      replaceCard(message, { ...preview, ...outcome });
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
    });
  }

  return {
    getSnapshot: () => state,
    subscribe(listener: () => void) {
      listeners.add(listener);
      return () => { listeners.delete(listener); };
    },
    setOpen,
    setDraft: (draft: string) => update({ draft }),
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
    confirmCard,
    refreshCard,
    dismissCard,
    send,
    stop,
    newConversation,
  };
}

export type AssistantStore = ReturnType<typeof createAssistantStore>;
export const assistantStore = createAssistantStore();

export function useAssistantStore(store = assistantStore): AssistantState {
  return useSyncExternalStore(store.subscribe, store.getSnapshot, () => initialState);
}
