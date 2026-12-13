import { afterEach, describe, expect, test, vi } from 'vitest';
import { WORKSPACE_CHANGED_EVENT, WORKSPACE_READINESS_CHANGED_EVENT } from '../../lib/workspaceEvents';
import type { AssistantApiClient, AssistantChat } from './api';
import { createAssistantStore, isGenerating, latestPendingCard, pendingCards } from './assistantStore';
import type {
  AssistantProfile, AssistantProfileResponse, BoundaryView, CardView, ChatEvent, ChatRequest, ConfirmCardResult, ContextDivider,
  DismissCardResult, RefreshCardResult, Tier, TierDecision, WorkspaceIdentity,
} from './types';
import { isStreamingTier, tierFromDecision } from './types';

type Turn = { emit(event: ChatEvent): void; finish(): void; fail(error: Error): void; chat: AssistantChat };

function scriptedChats() {
  const turns: Turn[] = [];
  const startChat = vi.fn((_request: ChatRequest, emit: (event: ChatEvent) => void): AssistantChat => {
    let finish!: () => void;
    let fail!: (error: Error) => void;
    const finished = new Promise<void>((resolve, reject) => { finish = resolve; fail = reject; });
    const chat = { finished, stop: vi.fn(async () => { finish(); return null; }) };
    turns.push({ emit, finish, fail, chat });
    return chat;
  });
  const confirmCard = vi.fn<(id: string) => Promise<ConfirmCardResult>>();
  const refreshCard = vi.fn<(id: string) => Promise<RefreshCardResult>>();
  const dismissCard = vi.fn<(id: string) => Promise<DismissCardResult>>();
  const fetchWorkspaceInfo = vi.fn<AssistantApiClient['fetchWorkspaceInfo']>();
  const fetchProfile = vi.fn<AssistantApiClient['fetchProfile']>();
  const client = { startChat, confirmCard, refreshCard, dismissCard, fetchWorkspaceInfo, fetchProfile };
  return { store: createAssistantStore(client), turns, ...client };
}

const sessionId = 'session-1';
const workspaceA: WorkspaceIdentity = { path: '/home/test/fixture', generation: 7 };
const workspaceB: WorkspaceIdentity = { path: '/projects/other', generation: 8 };
const boundary: BoundaryView = {
  code: 'BOUNDARY_CREDENTIALS', title: 'Credentials are protected', reason: 'Keys are private.',
  alternative: 'Manage them in settings.', entryRoute: { view: 'settings', section: 'providers' },
};
const card: CardView = {
  cardId: 'preview-1', action: 'set_budget_profile', scope: 'project',
  rows: [{ label: 'Budget profile', before: 'balanced', after: 'eco' }], notes: [],
  workspacePath: '~/fixture', workspaceGeneration: workspaceA.generation,
  afterRepoRead: false, relaxing: false, status: 'pending',
};

function finishTurn(turn: Turn, workspace: WorkspaceIdentity, text = 'Here is a preview.') {
  turn.emit({ type: 'done', session_id: sessionId, text, stopped: false, tier: 'page_only', references: [],
    usage: null, reported_cost_usd: null, workspace });
  turn.finish();
}

async function showCards({ store, turns }: ReturnType<typeof scriptedChats>, ...cards: CardView[]) {
  const send = store.send('Suggest a change');
  const turn = turns.at(-1)!;
  for (const preview of cards) turn.emit({ type: 'card', session_id: sessionId, card: preview });
  finishTurn(turn, workspaceA);
  await send;
}

describe('Assistant store', () => {
  test('shares visibility changes through stable, subscribable snapshots', () => {
    const store = createAssistantStore();
    const changed = vi.fn();
    const unsubscribe = store.subscribe(changed);
    const before = store.getSnapshot();

    store.setOpen(true);
    const opened = store.getSnapshot();
    store.setOpen(true);
    expect(before.open).toBe(false);
    expect(opened.open).toBe(true);
    expect(store.getSnapshot()).toBe(opened);
    expect(changed).toHaveBeenCalledTimes(1);
    unsubscribe();
    store.toggle();
    expect(store.getSnapshot().open).toBe(false);
    expect(changed).toHaveBeenCalledTimes(1);
  });

  test('streams into the active answer, then keeps the final reply and divider in conversation order', async () => {
    const { store, turns, startChat } = scriptedChats();
    const view = { route: 'run', run_id: 'run-1', task_id: 'task-1', locale: 'en' } as const;
    store.setView(view);
    store.setOpen(true);
    const connection = { channel: 'api', provider: 'custom', model: 'fixture-model',
      tierDecision: 'query_on_demand_stream', dataDestination: 'model.example' } as const;
    store.setConnection(connection);
    const send = store.send('What did the check report?');
    const turn = turns[0];
    expect(startChat).toHaveBeenCalledExactlyOnceWith({ message: 'What did the check report?', session_id: null, view },
      expect.any(Function));
    expect(store.getSnapshot().activeAnswer).toMatchObject({ status: 'starting', text: '' });

    turn.emit({ type: 'status', session_id: sessionId, phase: 'answering', channel: 'api', tier: 'query_on_demand_stream',
      provider: connection.provider, model: connection.model });
    turn.emit({ type: 'status', session_id: sessionId, phase: 'tool', name: 'get_task_detail' });
    expect(store.getSnapshot().activeAnswer).toMatchObject({ status: 'tool', toolName: 'get_task_detail' });
    turn.emit({ type: 'tool', session_id: sessionId, name: 'get_task_detail', ok: true });
    turn.emit({ type: 'delta', session_id: sessionId, text: 'Exit code ' });
    turn.emit({ type: 'delta', session_id: sessionId, text: '0' });
    expect(store.getSnapshot()).toMatchObject({
      sessionId, connection, tier: 'query_on_demand', activeAnswer: { status: 'answering', text: 'Exit code 0' },
      messages: [{ role: 'user', content: 'What did the check report?' }],
    });
    const references = [{ run_id: 'run-1', task_id: 'task-1' }];
    turn.emit({ type: 'done', session_id: sessionId, text: 'Exit code 0', stopped: false, tier: 'query_on_demand_stream',
      references, usage: null, reported_cost_usd: null });
    turn.finish();
    await send;

    const followUp = store.send('Which command was used?');
    const second = turns[1];
    expect(startChat).toHaveBeenLastCalledWith({ message: 'Which command was used?', session_id: sessionId, view },
      expect.any(Function));
    const divider = {
      kind: 'compacted', note: '',
      archived_messages: [{ role: 'user', content: 'What did the check report?', tool_calls: [], tool_call_id: null }],
    } satisfies ContextDivider;
    second.emit({ type: 'status', session_id: sessionId, phase: 'context', divider });
    second.emit({ type: 'done', session_id: sessionId, text: 'The test command.', stopped: false,
      tier: 'query_on_demand_stream', references: [], usage: null, reported_cost_usd: null });
    second.finish();
    await followUp;

    expect(store.getSnapshot()).toMatchObject({
      open: true, sessionId, activeAnswer: null,
      messages: [
        { role: 'user', content: 'What did the check report?' },
        { role: 'assistant', content: 'Exit code 0', stopped: false, references },
        { role: 'user', content: 'Which command was used?' },
        { role: 'assistant', content: 'The test command.' },
      ],
      dividers: [{ ...divider, beforeMessageIndex: 2 }],
    });
    store.newConversation();
    expect(store.getSnapshot()).toMatchObject({
      open: true, connection, view, tier: 'query_on_demand', sessionId: null,
      messages: [], dividers: [], activeAnswer: null,
    });
  });

  test('retains partial text after stopping and rejects overlapping sends', async () => {
    const { store, turns, startChat } = scriptedChats();
    const send = store.send('Explain the check');
    const turn = turns[0];
    await store.send('Overlap');
    turn.emit({ type: 'delta', session_id: sessionId, text: 'Partial reply' });

    await store.stop();

    expect(startChat).toHaveBeenCalledTimes(1);
    expect(turn.chat.stop).toHaveBeenCalledTimes(1);
    expect(store.getSnapshot()).toMatchObject({
      sessionId, activeAnswer: null, error: null,
      messages: [
        { role: 'user', content: 'Explain the check' },
        { role: 'assistant', content: 'Partial reply', stopped: true },
      ],
    });
    await send;
  });

  test('ignores late events from a previous conversation', async () => {
    const { store, turns, startChat } = scriptedChats();
    const old = store.send('Old conversation');
    store.newConversation();
    const fresh = store.send('New conversation');
    turns[0].emit({ type: 'delta', session_id: sessionId, text: 'Stale data' });
    await old;

    expect(turns[0].chat.stop).toHaveBeenCalledTimes(1);
    expect(startChat).toHaveBeenLastCalledWith({ message: 'New conversation', session_id: null, view: {} },
      expect.any(Function));
    expect(store.getSnapshot()).toMatchObject({ sessionId: null, messages: [{ content: 'New conversation' }],
      activeAnswer: { text: '' } });

    await store.stop();
    await fresh;
  });

  test('starts a new session for each selected mode and keeps the mode on follow-up turns', async () => {
    const { store, turns, startChat } = scriptedChats();
    expect(store.getSnapshot().mode).toBe('project');
    const project = store.send('Review this project');
    finishTurn(turns[0], workspaceA);
    await project;
    store.setDraft('Old draft');

    store.newConversation('temporary');
    expect(store.getSnapshot()).toMatchObject({ mode: 'temporary', sessionId: null, messages: [], draft: '' });
    const temporary = store.send('A temporary question');
    expect(startChat).toHaveBeenLastCalledWith(expect.objectContaining({ mode: 'temporary', session_id: null }), expect.any(Function));
    finishTurn(turns[1], workspaceA);
    await temporary;

    const followUp = store.send('Another question');
    expect(startChat).toHaveBeenLastCalledWith(expect.objectContaining({ mode: 'temporary', session_id: sessionId }), expect.any(Function));
    finishTurn(turns[2], workspaceA);
    await followUp;

    store.newConversation();
    expect(store.getSnapshot()).toMatchObject({ mode: 'temporary', sessionId: null, messages: [] });
    store.newConversation('project');
    expect(store.getSnapshot().mode).toBe('project');
    const fresh = store.send('Back to the project');
    expect(startChat).toHaveBeenLastCalledWith(expect.objectContaining({ mode: 'project', session_id: null }), expect.any(Function));
    finishTurn(turns[3], workspaceA);
    await fresh;
  });

  test('caches the localized profile across conversations and workspace switches', async () => {
    const { store, fetchProfile } = scriptedChats();
    const profile = { name: '助手', avatar: 'default', personality: 'concise_engineer' } satisfies AssistantProfile;
    const result = { profile, path_available: true, scope: 'local' } satisfies AssistantProfileResponse;
    fetchProfile.mockResolvedValueOnce(result);
    store.setView({ locale: 'zh' });

    expect(store.getSnapshot().profile).toBeNull();
    await expect(store.refreshProfile()).resolves.toBe(result);
    expect(fetchProfile).toHaveBeenCalledExactlyOnceWith('zh');
    store.newConversation('temporary');
    store.setCurrentWorkspace(workspaceB);
    expect(store.getSnapshot().profile).toBe(profile);
  });

  test('keeps a saved profile when an older read completes', async () => {
    const { store, fetchProfile } = scriptedChats();
    let finishRead!: (result: AssistantProfileResponse) => void;
    fetchProfile.mockReturnValueOnce(new Promise((resolve) => { finishRead = resolve; }));
    const read = store.refreshProfile('en');
    const profile = { name: 'Atlas', avatar: 'book', personality: 'Explain the tradeoffs each time.' } satisfies AssistantProfile;

    store.setProfile(profile);
    finishRead({ profile: { ...profile, name: 'Assistant' }, path_available: true, scope: 'local' });

    await expect(read).resolves.toBeNull();
    expect(store.getSnapshot().profile).toBe(profile);
  });

  test('keeps a detected credential out of both the transport and the transcript', async () => {
    const { store, startChat } = scriptedChats();

    await store.send('sk-fixture_0123456789');

    expect(startChat).not.toHaveBeenCalled();
    expect(store.getSnapshot()).toMatchObject({ messages: [], error: { code: 'SECRET_DETECTED' } });
  });
});

describe('Assistant turn attachments and cards', () => {
  afterEach(() => vi.unstubAllGlobals());

  test('attaches the views in stream order to their completed answer and keeps the canonical workspace', async () => {
    const { store, turns } = scriptedChats();
    const send = store.send('Show what is possible');
    const turn = turns[0];
    const navigate = { route: { view: 'blueprint' }, label: 'Blueprint' } as const;
    const second = { ...card, cardId: 'preview-2' };

    turn.emit({ type: 'card', session_id: sessionId, card });
    turn.emit({ type: 'boundary', session_id: sessionId, boundary });
    turn.emit({ type: 'navigate', session_id: sessionId, navigate });
    turn.emit({ type: 'card', session_id: sessionId, card: second });
    expect(isGenerating(store.getSnapshot())).toBe(true);
    expect(store.getSnapshot().messages).toEqual([{ role: 'user', content: 'Show what is possible' }]);
    finishTurn(turn, workspaceA, '');
    await send;

    const firstView = { ...card, workspacePath: workspaceA.path };
    const secondView = { ...second, workspacePath: workspaceA.path };
    const snapshot = store.getSnapshot();
    expect(snapshot.messages).toEqual([
      { role: 'user', content: 'Show what is possible' },
      { role: 'assistant', content: '', stopped: false, references: [], workspace: workspaceA },
      { role: 'card', card: firstView, previewOrder: 1 },
      { role: 'boundary', boundary, sourceWorkspace: workspaceA }, { role: 'navigate', navigate, sourceWorkspace: workspaceA },
      { role: 'card', card: secondView, previewOrder: 2 },
    ]);
    expect(isGenerating(snapshot)).toBe(false);
    expect(pendingCards(snapshot)).toEqual([firstView, secondView]);
    expect(latestPendingCard(snapshot)).toBe(pendingCards(snapshot)[1]);
  });

  test('orders previews by server creation time even when a refresh response arrives late', async () => {
    const fixture = scriptedChats();
    const { store, confirmCard, refreshCard } = fixture;
    await showCards(fixture, { ...card, createdAt: 10 });
    confirmCard.mockResolvedValueOnce({ ok: false, status: 409, code: 'CARD_STALE', reason: 'state_changed' });
    await store.confirmCard(card.cardId);

    let finishRefresh!: (result: RefreshCardResult) => void;
    refreshCard.mockReturnValueOnce(new Promise((resolve) => { finishRefresh = resolve; }));
    const refresh = store.refreshCard(card.cardId);
    const later = { ...card, cardId: 'later-card', createdAt: 30 };
    await showCards(fixture, later);
    finishRefresh({ ok: true, data: { ...card, cardId: 'refreshed-card', createdAt: 20 } });
    await refresh;

    expect(pendingCards(store.getSnapshot()).map(({ cardId }) => cardId)).toEqual(['refreshed-card', later.cardId]);
    expect(latestPendingCard(store.getSnapshot())?.cardId).toBe(later.cardId);
  });

  test.each(['model error', 'stream disconnect', 'stop after switch'] as const)(
    'keeps the partial reply, its origin and ordered attachments after %s', async (ending) => {
      const { store, turns } = scriptedChats();
      store.setCurrentWorkspace(workspaceA);
      const sent = store.send('Explain the boundary and suggest a budget');
      const [turn] = turns;
      const navigate = { route: { view: 'blueprint' }, label: 'Blueprint' } as const;
      turn.emit({ type: 'delta', session_id: sessionId, text: 'Partial reply' });
      turn.emit({ type: 'boundary', session_id: sessionId, boundary });
      turn.emit({ type: 'card', session_id: sessionId, card });
      turn.emit({ type: 'navigate', session_id: sessionId, navigate });

      switch (ending) {
        case 'model error':
          turn.emit({ type: 'error', session_id: sessionId, code: 'MODEL_ERROR', error: 'Model unavailable' });
          turn.finish();
          break;
        case 'stream disconnect':
          turn.fail(new TypeError('Connection dropped'));
          break;
        case 'stop after switch':
          store.setCurrentWorkspace(workspaceB);
          await store.stop();
          break;
      }
      await sent;

      const stopped = ending === 'stop after switch';
      expect(store.getSnapshot()).toMatchObject({
        activeAnswer: null, currentWorkspace: stopped ? workspaceB : workspaceA,
        error: stopped ? null : { code: ending === 'model error' ? 'MODEL_ERROR' : 'REQUEST_FAILED' },
        messages: [
          { role: 'user' }, { role: 'assistant', content: 'Partial reply', stopped, workspace: workspaceA },
          { role: 'boundary', boundary }, { role: 'card', card: {
            cardId: card.cardId, workspacePath: workspaceA.path, status: stopped ? 'stale' : 'pending',
          } }, { role: 'navigate', navigate },
        ],
      });
    },
  );

  test('keeps old turns in their project and refreshes a stale view only after returning to that workspace', async () => {
    const fixture = scriptedChats();
    const { store, turns, confirmCard, refreshCard } = fixture;
    await showCards(fixture, card);
    const send = store.send('Another preview');
    const late = { ...card, cardId: 'late' };
    turns[1].emit({ type: 'card', session_id: sessionId, card: late });
    store.setCurrentWorkspace(workspaceB);
    finishTurn(turns[1], workspaceA);
    await send;

    expect(store.getSnapshot()).toMatchObject({ currentWorkspace: workspaceB, messages: [
      { role: 'user' }, { role: 'assistant', workspace: workspaceA },
      { role: 'card', card: { cardId: card.cardId, status: 'stale', reason: 'workspace_changed' } },
      { role: 'user' }, { role: 'assistant', workspace: workspaceA },
      { role: 'card', card: { cardId: late.cardId, status: 'stale', reason: 'workspace_changed' } },
    ] });
    expect(latestPendingCard(store.getSnapshot())).toBeNull();
    await expect(store.confirmCard(card.cardId)).resolves.toBeNull();
    await expect(store.refreshCard(card.cardId)).resolves.toBeNull();
    expect(confirmCard).not.toHaveBeenCalled();
    expect(refreshCard).not.toHaveBeenCalled();

    const returned = { ...workspaceA, generation: 9 };
    store.setCurrentWorkspace(returned);
    expect(pendingCards(store.getSnapshot())).toEqual([]);
    const window = new EventTarget();
    vi.stubGlobal('window', window);
    const switched = vi.fn();
    window.addEventListener(WORKSPACE_CHANGED_EVENT, switched);
    refreshCard.mockResolvedValueOnce({ ok: true, data: { ...card, cardId: 'fresh', workspaceGeneration: 11 } });
    await store.refreshCard(card.cardId);

    expect(refreshCard).toHaveBeenCalledExactlyOnceWith(card.cardId);
    expect(store.getSnapshot().currentWorkspace).toEqual({ path: returned.path, generation: 11 });
    expect(switched).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ detail: { path: returned.path, generation: 11 } }));
    expect(store.getSnapshot().messages[2]).toMatchObject({
      role: 'card', card: { ...card, cardId: 'fresh', workspaceGeneration: 11, workspacePath: returned.path },
      previousCards: [{ cardId: card.cardId, status: 'stale', reason: 'workspace_changed' }],
    });
    expect(store.getSnapshot().messages[5]).toMatchObject({ role: 'card', card: { cardId: late.cardId, status: 'stale' } });
    expect(latestPendingCard(store.getSnapshot())?.cardId).toBe('fresh');
    await expect(store.refreshCard(card.cardId)).resolves.toBeNull();
    expect(refreshCard).toHaveBeenCalledTimes(1);
  });

  test('late connection events from a source turn cannot replace the destination connection', async () => {
    const { store, turns } = scriptedChats();
    store.setCurrentWorkspace(workspaceA);
    const sent = store.send('Explain the source run');
    const [turn] = turns;
    turn.emit({ type: 'status', phase: 'starting', workspace: workspaceA, session_id: sessionId });
    store.setCurrentWorkspace(workspaceB);
    const destination = { channel: 'api', provider: 'shared', model: 'destination-model',
      tierDecision: 'query_on_demand_stream', dataDestination: 'other.example' } as const;
    store.setConnection(destination);

    turn.emit({ type: 'status', phase: 'answering', channel: 'api', provider: 'shared', model: 'source-model',
      tier: 'page_only', session_id: sessionId });
    expect(store.getSnapshot().connection).toBe(destination);
    turn.emit({ type: 'error', code: 'OFFLINE', error: 'Original provider unavailable', session_id: sessionId });
    turn.finish();
    await sent;
    expect(store.getSnapshot().connection).toBe(destination);
  });

  test('blocks card controls during a turn and applies one receipt to the executing card', async () => {
    const fixture = scriptedChats();
    const { store, turns, confirmCard, dismissCard } = fixture;
    await showCards(fixture, card, { ...card, cardId: 'preview-2' });
    const turn = store.send('Explain the change');
    await expect(store.confirmCard(card.cardId)).resolves.toBeNull();
    await expect(store.dismissCard(card.cardId)).resolves.toBeNull();
    expect(confirmCard).not.toHaveBeenCalled();
    expect(dismissCard).not.toHaveBeenCalled();
    finishTurn(turns[1], workspaceA);
    await turn;

    let resolve!: (result: ConfirmCardResult) => void;
    confirmCard.mockReturnValueOnce(new Promise((done) => { resolve = done; }));
    const confirming = store.confirmCard(card.cardId);
    expect(store.getSnapshot().messages[2]).toMatchObject({ card: { status: 'executing' } });
    expect(pendingCards(store.getSnapshot()).map((item) => item.cardId)).toEqual(['preview-2']);
    await expect(store.confirmCard(card.cardId)).resolves.toBeNull();
    const result = { ok: true, data: { status: 'executed', receipt: { profile: 'eco' }, replayed: true } } as const;
    resolve(result);
    await expect(confirming).resolves.toEqual(result);
    expect(store.getSnapshot().messages[2]).toMatchObject({ card: result.data });
    expect(confirmCard).toHaveBeenCalledExactlyOnceWith(card.cardId);

    dismissCard.mockResolvedValueOnce({ ok: true, data: { status: 'dismissed' } });
    await store.dismissCard('preview-2');
    expect(store.getSnapshot().messages[3]).toMatchObject({ card: { cardId: 'preview-2', status: 'dismissed' } });
    expect(latestPendingCard(store.getSnapshot())).toBeNull();
  });

  test('keeps the same card for retry after a transport failure or a busy session', async () => {
    const fixture = scriptedChats();
    const { store, confirmCard, refreshCard } = fixture;
    await showCards(fixture, card);
    const lost = new TypeError('Connection lost');
    confirmCard.mockRejectedValueOnce(lost)
      .mockResolvedValueOnce({ ok: false, status: 409, code: 'SESSION_BUSY' })
      .mockResolvedValueOnce({ ok: false, status: 409, code: 'CARD_STALE', reason: 'state_changed' });

    await expect(store.confirmCard(card.cardId)).rejects.toBe(lost);
    expect(latestPendingCard(store.getSnapshot())?.cardId).toBe(card.cardId);
    await expect(store.confirmCard(card.cardId)).resolves.toMatchObject({ ok: false, code: 'SESSION_BUSY' });
    expect(latestPendingCard(store.getSnapshot())?.cardId).toBe(card.cardId);
    await expect(store.confirmCard(card.cardId)).resolves.toMatchObject({ ok: false, code: 'CARD_STALE', reason: 'state_changed' });
    expect(confirmCard.mock.calls).toEqual([[card.cardId], [card.cardId], [card.cardId]]);
    expect(store.getSnapshot().messages[2]).toMatchObject({ card: { status: 'stale', reason: 'state_changed' } });

    refreshCard.mockResolvedValueOnce({ ok: false, status: 409, code: 'CARD_FAILED', reason: 'invalid_profile' });
    await expect(store.refreshCard(card.cardId)).resolves.toMatchObject({ ok: false, code: 'CARD_FAILED' });
    expect(store.getSnapshot().messages[2]).toMatchObject({ card: { status: 'stale', reason: 'state_changed' } });
  });

  test('recovers a failed confirmation reason after cancel, including a lost recovery request', async () => {
    const fixture = scriptedChats();
    const { store, confirmCard, dismissCard } = fixture;
    await showCards(fixture, card);
    confirmCard.mockRejectedValueOnce(new TypeError('First response lost'))
      .mockRejectedValueOnce(new TypeError('Recovery response lost'))
      .mockResolvedValueOnce({ ok: true, data: { status: 'failed', reason: 'invalid_profile', replayed: true } });
    dismissCard.mockResolvedValue({ ok: true, data: { status: 'failed' } });

    await expect(store.confirmCard(card.cardId)).rejects.toThrow('First response lost');
    await expect(store.dismissCard(card.cardId)).rejects.toThrow('Recovery response lost');
    expect(store.getSnapshot().messages[2]).toMatchObject({ card: { cardId: card.cardId, status: 'pending', awaitingReceipt: true } });

    await store.confirmCard(card.cardId);
    expect(store.getSnapshot().messages[2]).toMatchObject({ card: { status: 'failed', reason: 'invalid_profile' } });
    expect(confirmCard.mock.calls).toEqual([[card.cardId], [card.cardId], [card.cardId]]);
  });

  test('marks the workspace unverified when a stale card is followed by a failed read', async () => {
    const fixture = scriptedChats();
    const { store, confirmCard, fetchWorkspaceInfo } = fixture;
    await showCards(fixture, card);
    store.setCurrentWorkspace(workspaceA);
    confirmCard.mockResolvedValueOnce({ ok: false, status: 409, code: 'CARD_STALE', reason: 'workspace_changed' });
    fetchWorkspaceInfo.mockRejectedValueOnce(new TypeError('Network down'));

    await store.confirmCard(card.cardId);
    expect(store.getSnapshot()).toMatchObject({ workspaceVerification: 'failed', currentWorkspace: workspaceA });

    fetchWorkspaceInfo.mockResolvedValueOnce({ ...workspaceB, is_git_repo: true, branch: 'main', has_commits: true, has_rfc: true });
    await store.refreshWorkspaceInfo();
    expect(store.getSnapshot()).toMatchObject({ workspaceVerification: 'verified', currentWorkspace: workspaceB });
  });

  test('tells the setup wizard to reread readiness after initializing Git', async () => {
    const fixture = scriptedChats();
    const { store, confirmCard } = fixture;
    const window = new EventTarget();
    vi.stubGlobal('window', window);
    const reread = vi.fn();
    window.addEventListener(WORKSPACE_READINESS_CHANGED_EVENT, reread);
    await showCards(fixture, { ...card, action: 'init_git', scope: 'project' });
    confirmCard.mockResolvedValueOnce({ ok: true, data: { status: 'executed', receipt: { created: true } } });

    await store.confirmCard(card.cardId);
    expect(reread).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({
      detail: { path: workspaceA.path, generation: workspaceA.generation },
    }));
  });

  test('does not let a workspace read started before a switch overwrite its receipt', async () => {
    const fixture = scriptedChats();
    const { store, confirmCard, fetchWorkspaceInfo } = fixture;
    const infoA = { ...workspaceA, is_git_repo: true, branch: 'main', has_commits: true, has_rfc: true };
    let finishRead!: (workspace: typeof infoA) => void;
    fetchWorkspaceInfo.mockReturnValueOnce(new Promise((resolve) => { finishRead = resolve; }));
    confirmCard.mockResolvedValue({ ok: true, data: { status: 'executed', receipt: { ...workspaceB } } });
    await showCards(fixture, { ...card, action: 'switch_workspace' });

    const reading = store.refreshWorkspaceInfo();
    await store.confirmCard(card.cardId);
    await expect(reading).resolves.toEqual(workspaceB);
    finishRead(infoA);
    await Promise.resolve();

    expect(store.getSnapshot().currentWorkspace).toEqual(workspaceB);
  });

  test('verifies a workspace already loaded by the workbench while the read was pending', async () => {
    const { store, fetchWorkspaceInfo } = scriptedChats();
    const info = { ...workspaceA, is_git_repo: true, branch: 'main', has_commits: true, has_rfc: true };
    let finishRead!: (workspace: typeof info) => void;
    fetchWorkspaceInfo.mockReturnValueOnce(new Promise((resolve) => { finishRead = resolve; }));

    const reading = store.refreshWorkspaceInfo();
    store.noteLoadedWorkspace(workspaceA);
    finishRead(info);

    await expect(reading).resolves.toEqual(workspaceA);
    expect(store.getSnapshot().currentWorkspace).toEqual(workspaceA);
  });

  test.each([true, false])('waits for the newest overlapping read (verified: %s)', async (verified) => {
    const { store, fetchWorkspaceInfo } = scriptedChats();
    const info = { ...workspaceA, is_git_repo: true, branch: 'main', has_commits: true, has_rfc: true };
    let finishFirst!: (workspace: typeof info) => void;
    let finishLatest!: (workspace: typeof info) => void;
    let failLatest!: (error: Error) => void;
    fetchWorkspaceInfo.mockReturnValueOnce(new Promise((resolve) => { finishFirst = resolve; }))
      .mockReturnValueOnce(new Promise((resolve, reject) => { finishLatest = resolve; failLatest = reject; }));
    const first = store.refreshWorkspaceInfo();
    const latest = store.refreshWorkspaceInfo();
    const settled = vi.fn();
    void first.then(settled);

    finishFirst(info);
    await Promise.resolve();
    expect(settled).not.toHaveBeenCalled();
    expect(store.getSnapshot().workspaceVerification).toBe('checking');

    if (verified) finishLatest(info);
    else failLatest(new TypeError('Network down'));
    const result = verified ? workspaceA : null;
    await expect(Promise.all([first, latest])).resolves.toEqual([result, result]);
    expect(store.getSnapshot().workspaceVerification).toBe(verified ? 'verified' : 'failed');
  });

  test('keeps the loaded workbench when the first workspace read matches its path and generation', async () => {
    const { store, fetchWorkspaceInfo } = scriptedChats();
    const window = new EventTarget();
    vi.stubGlobal('window', window);
    const switched = vi.fn();
    window.addEventListener(WORKSPACE_CHANGED_EVENT, switched);
    fetchWorkspaceInfo.mockResolvedValue({ ...workspaceA, is_git_repo: true, branch: 'main', has_commits: true, has_rfc: true });

    store.noteLoadedWorkspace(workspaceA);
    await store.refreshWorkspaceInfo();

    expect(store.getSnapshot().currentWorkspace).toEqual(workspaceA);
    expect(switched).not.toHaveBeenCalled();
  });

  test.each<[ConfirmCardResult, Partial<CardView>]>([
    [{ ok: false, status: 409, code: 'CARD_FAILED', reason: 'invalid_profile' }, { status: 'failed', reason: 'invalid_profile' }],
    [{ ok: true, data: { status: 'failed', reason: 'invalid_profile', replayed: true } },
      { status: 'failed', reason: 'invalid_profile', replayed: true }],
    [{ ok: false, status: 409, code: 'CARD_DISMISSED' }, { status: 'dismissed' }],
    [{ ok: false, status: 404, code: 'CARD_NOT_FOUND' }, { status: 'failed', reason: 'CARD_NOT_FOUND' }],
  ])('makes a terminal confirmation outcome unavailable for further confirmation', async (result, expected) => {
    const fixture = scriptedChats();
    const { store, confirmCard } = fixture;
    await showCards(fixture, card);
    confirmCard.mockResolvedValueOnce(result);

    await expect(store.confirmCard(card.cardId)).resolves.toEqual(result);
    expect(store.getSnapshot().messages[2]).toMatchObject({ card: expected });
    expect(pendingCards(store.getSnapshot())).toEqual([]);
    await expect(store.confirmCard(card.cardId)).resolves.toBeNull();
    expect(confirmCard).toHaveBeenCalledExactlyOnceWith(card.cardId);
  });

  test('keeps cards from a locally aborted answer in the workspace reported by the server', async () => {
    const { store, turns } = scriptedChats();
    const send = store.send('Suggest a change');
    turns[0].emit({ type: 'status', phase: 'starting', workspace: workspaceA, session_id: sessionId });
    expect(store.getSnapshot().activeAnswer?.workspace).toEqual(workspaceA);
    turns[0].emit({ type: 'card', session_id: sessionId, card });
    turns[0].emit({ type: 'delta', session_id: sessionId, text: 'Partial reply' });

    await store.stop();
    await send;

    expect(store.getSnapshot().messages).toMatchObject([
      { role: 'user' }, { role: 'assistant', content: 'Partial reply', stopped: true, workspace: workspaceA },
      { role: 'card', card: { ...card, workspacePath: workspaceA.path } },
    ]);
    expect(pendingCards(store.getSnapshot())).toHaveLength(1);
  });
});

test.each<[TierDecision, Tier, boolean]>([
  ['query_on_demand_stream', 'query_on_demand', true],
  ['query_on_demand_typewriter', 'query_on_demand', false],
  ['page_only_stream', 'page_only', true],
  ['page_only', 'page_only', false],
  ['cli_page_only', 'page_only', false],
  ['offline', 'offline', false],
])('uses %s for delivery and %s for the label', (decision, tier, streams) => {
  expect(tierFromDecision(decision)).toBe(tier);
  expect(isStreamingTier(decision)).toBe(streams);
});

test('a card refused for a remote session ends as failed and is not offered for a retry', async () => {
  const fixture = scriptedChats();
  const { store, confirmCard } = fixture;
  await showCards(fixture, card);
  const refused: ConfirmCardResult = { ok: false, status: 403, code: 'LOCAL_DESKTOP_ONLY' };
  confirmCard.mockResolvedValueOnce(refused);

  await expect(store.confirmCard(card.cardId)).resolves.toEqual(refused);
  const shown = store.getSnapshot().messages[2];
  expect(shown).toMatchObject({ card: { status: 'failed', reason: 'LOCAL_DESKTOP_ONLY' } });
  expect(shown).not.toMatchObject({ card: { awaitingReceipt: true } });
  expect(pendingCards(store.getSnapshot())).toEqual([]);
});
