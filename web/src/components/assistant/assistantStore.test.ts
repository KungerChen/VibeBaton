import { act, createElement } from 'react';
import { afterEach, describe, expect, test, vi } from 'vitest';
import { ApiError } from '../../api/client';
import { deferred, mount, unmountAll } from '../../testSupport/reactDom';
import { WORKSPACE_CHANGED_EVENT, WORKSPACE_READINESS_CHANGED_EVENT } from '../../lib/workspaceEvents';
import { draftKey, EDITS_PREFIX } from '../guided/signoffAnnotations';
import type { AssistantApiClient, AssistantChat } from './api';
import {
  autoCompactRatio, canCompact, contextPercent, contextWindowTokens, createAssistantStore, isGenerating,
  latestPendingCard, pendingCards, questionAnswerText, QUOTA_REOPEN_TTL_MS, quotaCooldownSeconds, quotaFreshness,
  useQuotaCoolingDown,
} from './assistantStore';
import type {
  AssistantCompactResult, AssistantProfile, AssistantProfileResponse, AssistantQuota, BoundaryView, CardView,
  ChatEvent, ChatRequest, ConfirmCardResult, ContextDivider,
  DismissCardResult, QuestionAnswer, QuestionView, RefreshCardResult, Tier, TierDecision, WorkspaceIdentity,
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
  const compactSession = vi.fn<AssistantApiClient['compactSession']>();
  const fetchQuota = vi.fn<AssistantApiClient['fetchQuota']>();
  const client = { startChat, confirmCard, refreshCard, dismissCard, fetchWorkspaceInfo, fetchProfile, compactSession, fetchQuota };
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

const fixtureConnection = {
  channel: 'api', provider: 'first', model: 'medium-model', tierDecision: 'page_only',
  dataDestination: 'fixture.invalid', effort: 'medium', window_tokens: 100_000, compact_ratio: 0.77,
} as const;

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

describe('Assistant context, quota and action interlocks', () => {
  test('releases local generation before an accepted server stop receipt returns', async () => {
    const { store, turns } = scriptedChats();
    const answer = store.send('Stop this answer locally');
    const turn = turns[0];
    const receipt = deferred<Awaited<ReturnType<AssistantChat['stop']>>>();
    vi.mocked(turn.chat.stop).mockImplementationOnce(() => {
      turn.finish();
      return receipt.promise;
    });
    await store.stop();
    await answer;
    expect(store.getSnapshot().activeAnswer).toBeNull();
    receipt.resolve({ stopped: true, session_id: sessionId });
  });

  test('keeps Context usage distinct from billed input and reads the current model window', async () => {
    const { store, turns } = scriptedChats();
    store.setCurrentWorkspace(workspaceA);
    store.setConnection(fixtureConnection);
    const answer = store.send('Analyze this');
    const turn = turns[0];
    turn.emit({ type: 'status', phase: 'answering', session_id: sessionId,
      channel: 'api', provider: 'first', model: 'medium-model', tier: 'page_only' });
    expect(store.getSnapshot().connection).toEqual(fixtureConnection);
    const telemetry = {
      context_prompt_tokens: 34_000, total_input_tokens: 130_000, window_tokens: 100_000, model_ms: 4200,
    };
    turn.emit({ type: 'done', session_id: sessionId, text: 'Done', stopped: false, tier: 'page_only',
      references: [], usage: null, reported_cost_usd: null, telemetry,
      suggestions: ['  First? ', 'First?', 'Second?', 'Third?', 'Fourth?'] });
    turn.finish();
    await answer;

    const state = store.getSnapshot();
    expect(state.telemetry).toEqual(telemetry);
    expect(state.messages.at(-1)).toMatchObject({ telemetry });
    expect(state.suggestions).toEqual(['First?', 'Second?', 'Third?']);
    expect(autoCompactRatio(state)).toBe(0.77);
    expect(contextPercent(state.telemetry?.context_prompt_tokens, contextWindowTokens(state))).toBe(34);
    const { window_tokens: _previousWindow, ...connection } = fixtureConnection;
    store.setConnection({ ...connection, model: 'new-model' });
    expect(contextWindowTokens(store.getSnapshot())).toBeNull();
    expect(contextPercent(state.telemetry?.context_prompt_tokens, contextWindowTokens(store.getSnapshot(), 200_000))).toBe(17);
  });

  test('compacts once when measured context reaches the chosen limit and keeps total cost across chats', async () => {
    const fixture = scriptedChats();
    const { store, turns, compactSession } = fixture;
    store.setCurrentWorkspace(workspaceA);
    fixture.fetchQuota.mockResolvedValue({
      provider: 'first', monthly_cost_usd: null, remaining_percent: 72, requests: 4,
      cooldown_until: null, reset_at: null, unlimited: false,
    });
    store.setConnection({ ...fixtureConnection, compact_ratio: .8 });
    await showCards(fixture);
    await store.refreshQuota('first');
    const result = deferred<AssistantCompactResult>();
    compactSession.mockReturnValueOnce(result.promise);
    const sent = store.send('Next turn');
    turns[1].emit({
      type: 'done', session_id: sessionId, text: 'Done', stopped: false, tier: 'page_only',
      references: [], usage: null, reported_cost_usd: null,
      telemetry: { context_prompt_tokens: 80_000, total_cost_usd: 1.24, total_cost_source: 'api_estimate' },
    });
    turns[1].finish();
    await sent;
    expect(compactSession).toHaveBeenCalledTimes(1);
    expect(store.getSnapshot().compactPhase).toBe('compacting');
    result.resolve({ before_tokens: 80_000, after_tokens: 48_000, released_tokens: 32_000, retained_turns: 1,
      divider: { kind: 'compacted', note: '', archived_messages: [] } });
    await result.promise;
    expect(store.getSnapshot().compactPhase).toBe('done');
    expect(store.getSnapshot().telemetry?.context_prompt_tokens).toBe(48_000);
    expect(store.newConversation()).toBe(true);
    expect(store.getSnapshot().telemetry).toEqual({ total_cost_usd: 1.24, total_cost_source: 'api_estimate' });
  });

  test('a newly selected model cannot auto-compact before its provider cooldown is checked', async () => {
    const fixture = scriptedChats();
    const { store, turns, fetchQuota, compactSession } = fixture;
    store.setCurrentWorkspace(workspaceA);
    await showCards(fixture);
    const sent = store.send('High usage on a smaller model');
    turns[1].emit({
      type: 'done', session_id: sessionId, text: 'Done', stopped: false, tier: 'page_only',
      references: [], usage: null, reported_cost_usd: null, telemetry: { context_prompt_tokens: 80_000 },
    });
    turns[1].finish();
    await sent;
    const meter = deferred<Awaited<ReturnType<AssistantApiClient['fetchQuota']>>>();
    fetchQuota.mockReturnValueOnce(meter.promise);
    store.setConnection(fixtureConnection);
    const check = store.compactIfNeeded();
    expect(compactSession).not.toHaveBeenCalled();
    meter.resolve({ provider: 'first', monthly_cost_usd: null, remaining_percent: 0, requests: 4,
      cooldown_until: Date.now() / 1000 + 120, reset_at: null, unlimited: false });
    await check;
    expect(compactSession).not.toHaveBeenCalled();
  });

  test('blocks confirm, send and mode changes during compaction and keeps the full transcript', async () => {
    const fixture = scriptedChats();
    const { store, compactSession, confirmCard, startChat, turns } = fixture;
    await showCards(fixture, card);
    const sent = store.send('Newest retained question');
    finishTurn(turns.at(-1)!, workspaceA, 'Newest retained answer');
    await sent;
    store.setConnection(fixtureConnection);
    store.setDraft('Keep my draft');
    const initial = store.getSnapshot();
    const compaction = deferred<AssistantCompactResult>();
    compactSession.mockReturnValueOnce(compaction.promise);

    const compact = store.compact();
    expect(store.getSnapshot().compactPhase).toBe('compacting');
    expect(store.newConversation('temporary')).toBe(false);
    await store.send('Should not be sent');
    await store.confirmCard(card.cardId);
    expect(confirmCard).not.toHaveBeenCalled();
    expect(startChat).toHaveBeenCalledTimes(2);

    compaction.resolve({
      divider: { kind: 'compacted', note: 'Recorded', archived_messages: [] },
      released_tokens: 30_000, before_tokens: 76_000, after_tokens: 46_000, retained_turns: 1,
    });
    await compact;
    expect(compactSession).toHaveBeenCalledExactlyOnceWith(sessionId, workspaceA);
    const done = store.getSnapshot();
    expect(done.messages).toBe(initial.messages);
    expect(done.draft).toBe('Keep my draft');
    expect(done.compactPhase).toBe('done');
    expect(done.telemetry?.context_prompt_tokens).toBe(46_000);
    expect(done.dividers.at(-1)).toMatchObject({ beforeMessageIndex: 3, released_tokens: 30_000 });
    expect(done.messages[3]).toMatchObject({ role: 'user', content: 'Newest retained question' });
    await store.compact();
    expect(compactSession).toHaveBeenCalledTimes(1);
  });

  test.each([undefined, 1])('puts the auto divider before the first retained turn (%s retained metadata)', async (retained_turns) => {
    const fixture = scriptedChats();
    const { store, turns } = fixture;
    await showCards(fixture);
    const second = store.send('Retained previous turn');
    const previous = turns.at(-1)!;
    previous.emit({
      type: 'done', session_id: sessionId, text: 'Retained', stopped: false, tier: 'page_only', references: [],
      usage: null, reported_cost_usd: null, telemetry: { context_prompt_tokens: 7200 },
    });
    previous.finish();
    await second;
    const third = store.send('Current request');
    const active = turns.at(-1)!;
    active.emit({ type: 'status', phase: 'compacting', session_id: sessionId });
    active.emit({ type: 'status', phase: 'context', session_id: sessionId, after_tokens: 8200, released_tokens: 0 });
    expect(store.getSnapshot()).toMatchObject({ compactPhase: 'idle', telemetry: { context_prompt_tokens: 7200 } });
    active.emit({
      type: 'status', phase: 'context', session_id: sessionId, before_tokens: 8200, after_tokens: 5000,
      released_tokens: 3200, retained_turns, divider: {
        kind: 'compacted', note: '', archived_messages: [
          { role: 'user', content: 'Summary of the earlier conversation\nSynthetic', tool_calls: [], tool_call_id: null },
          { role: 'user', content: 'Suggest a change', tool_calls: [], tool_call_id: null },
        ],
      },
    });
    expect(store.getSnapshot().dividers.at(-1)?.beforeMessageIndex).toBe(2);
    expect(store.getSnapshot().messages[2]).toMatchObject({ role: 'user', content: 'Retained previous turn' });
    finishTurn(active, workspaceA);
    await third;
  });

  test('discards a manual response from the previous workspace and unlocks automatic cancellation', async () => {
    const fixture = scriptedChats();
    const { store, compactSession, turns } = fixture;
    await showCards(fixture, card);
    store.setConnection(fixtureConnection);
    const compaction = deferred<AssistantCompactResult>();
    compactSession.mockReturnValueOnce(compaction.promise);
    const compact = store.compact();
    store.setCurrentWorkspace(workspaceB);
    compaction.resolve({ divider: null, released_tokens: 5, before_tokens: 10, after_tokens: 5 });
    await compact;
    expect(store.getSnapshot()).toMatchObject({ compactPhase: 'idle', compaction: null, dividers: [] });

    const answer = store.send('Work in the new project');
    turns.at(-1)!.emit({ type: 'status', session_id: sessionId, phase: 'compacting' });
    expect(store.getSnapshot().compactPhase).toBe('compacting');
    await store.stop();
    await answer;
    expect(store.getSnapshot().compactPhase).toBe('idle');
  });

  test('locks the draft, sender, other cards and compaction while awaiting a confirmation receipt', async () => {
    const fixture = scriptedChats();
    const { store, compactSession, confirmCard, startChat } = fixture;
    const secondCard = { ...card, cardId: 'unrelated' };
    await showCards(fixture, card, secondCard);
    store.setConnection(fixtureConnection);
    store.setDraft('Existing draft');
    const receipt = deferred<ConfirmCardResult>();
    confirmCard.mockReturnValueOnce(receipt.promise);
    const confirm = store.confirmCard(card.cardId);
    expect(store.getSnapshot().busyCardId).toBe(card.cardId);
    expect(store.newConversation('temporary')).toBe(false);
    expect(canCompact(store.getSnapshot())).toBe(false);
    store.setDraft('Blocked edit');
    await store.send('Blocked send');
    await store.confirmCard(secondCard.cardId);
    await store.compact();
    expect(compactSession).not.toHaveBeenCalled();
    expect(startChat).toHaveBeenCalledTimes(1);
    expect(confirmCard).toHaveBeenCalledTimes(1);
    expect(store.getSnapshot().draft).toBe('Existing draft');

    receipt.reject(new Error('Receipt lost'));
    await expect(confirm).rejects.toThrow('Receipt lost');
    expect(store.getSnapshot().busyCardId).toBeNull();
    expect(canCompact(store.getSnapshot())).toBe(true);
  });

  test('isolates pending quota, errors and cooldowns across workspace changes and returns', async () => {
    const { store, fetchQuota, turns } = scriptedChats();
    const quota: AssistantQuota = {
      provider: 'first', remaining_percent: 60, unlimited: false, requests: 1,
      reset_at: null, cooldown_until: null, monthly_cost_usd: null,
    };
    const old = deferred<AssistantQuota>();
    const other = deferred<AssistantQuota>();
    const current = deferred<AssistantQuota>();
    fetchQuota.mockReturnValueOnce(old.promise).mockReturnValueOnce(other.promise)
      .mockReturnValueOnce(current.promise);
    store.setCurrentWorkspace(workspaceA);
    store.setConnection(fixtureConnection);
    const first = store.refreshQuota('first');
    store.setCurrentWorkspace({ ...workspaceA });
    expect(store.refreshQuota('first')).toBe(first);
    await Promise.resolve();
    store.setCurrentWorkspace(workspaceB);
    expect(store.getSnapshot().quotas).toEqual({});
    store.setConnection(fixtureConnection);
    const second = store.refreshQuota('first');
    expect(second).not.toBe(first);
    await Promise.resolve();
    store.setCurrentWorkspace({ ...workspaceA, generation: 9 });
    store.setConnection(fixtureConnection);
    const latest = store.refreshQuota('first');
    old.resolve({ ...quota, cooldown_until: Date.now() / 1000 + 300 });
    other.reject(new Error('stale request'));
    expect(await first).toBeNull();
    expect(await second).toBeNull();
    expect(store.getSnapshot().quotas.first).toEqual({ quota: null, loading: true, error: false });
    expect(store.refreshQuota('first', true)).toBe(latest);
    expect(fetchQuota).toHaveBeenCalledTimes(3);
    current.resolve(quota);
    await latest;
    expect(store.getSnapshot().quotas.first?.quota).toEqual(quota);
    const sent = store.send('Ready here');
    expect(turns).toHaveLength(1);
    finishTurn(turns[0], { ...workspaceA, generation: 9 });
    await sent;
  });

  test('a new generation drops a cached cooldown and ignores a late rate limit from an earlier turn', async () => {
    const { store, fetchQuota, turns } = scriptedChats();
    const quota: AssistantQuota = {
      provider: 'first', remaining_percent: 0, unlimited: false, requests: 1,
      reset_at: null, cooldown_until: Date.now() / 1000 + 90, monthly_cost_usd: null,
    };
    fetchQuota.mockResolvedValueOnce(quota).mockResolvedValue({ ...quota, cooldown_until: null });
    store.setCurrentWorkspace(workspaceA);
    store.setConnection(fixtureConnection);
    await store.refreshQuota('first');
    store.setCurrentWorkspace({ ...workspaceA, generation: 8 });
    expect(store.getSnapshot().quotas.first).toBeUndefined();
    store.setConnection(fixtureConnection);
    await store.refreshQuota('first');
    const sent = store.send('Before switching');
    store.setCurrentWorkspace(workspaceB);
    store.setConnection(fixtureConnection);
    await store.refreshQuota('first');
    turns[0].emit({ type: 'error', session_id: sessionId, code: 'MODEL_ERROR',
      error: 'Rate limit', provider: 'first', retry_after_sec: 90 });
    turns[0].finish();
    await sent;
    expect(quotaCooldownSeconds(store.getSnapshot().quotas.first?.quota)).toBe(0);
    expect(fetchQuota).toHaveBeenCalledTimes(3);
  });

  test('isolates late quota results by provider and keeps the meter when manual sync fails', async () => {
    const { store, fetchQuota, startChat, turns, compactSession } = scriptedChats();
    const quota = {
      provider: 'first', provider_label: 'First', remaining_percent: 22, unlimited: false,
      cooldown_until: Date.now() / 1000 + 300, reset_at: null, requests: 42, monthly_cost_usd: null,
    } satisfies AssistantQuota;
    const oldRequest = deferred<AssistantQuota>();
    fetchQuota.mockReturnValueOnce(oldRequest.promise)
      .mockResolvedValueOnce({ ...quota, provider: 'second', remaining_percent: 72, cooldown_until: null });
    store.setConnection(fixtureConnection);
    const first = store.refreshQuota('first');
    expect(store.refreshQuota('first', true)).toBe(first);
    store.setConnection({ ...fixtureConnection, provider: 'second' });
    await store.refreshQuota('second');
    oldRequest.resolve(quota);
    await first;
    expect(store.getSnapshot().quotas.second?.quota?.remaining_percent).toBe(72);
    expect(quotaCooldownSeconds(store.getSnapshot().quotas.first?.quota, quota.cooldown_until - 60)).toBe(60);
    expect(quotaCooldownSeconds(quota, quota.cooldown_until)).toBe(0);

    const send = store.send('Second provider is ready');
    finishTurn(turns.at(-1)!, workspaceA);
    await send;
    fetchQuota.mockResolvedValueOnce({ ...quota, remaining_percent: null, requests: null, sync_failed: true });
    await store.refreshQuota('first', true);
    expect(store.getSnapshot().quotas.first).toMatchObject({
      error: true, loading: false, quota: { remaining_percent: 22, requests: 42, cooldown_until: quota.cooldown_until },
    });
    store.setConnection(fixtureConnection);
    await store.send('First provider remains rate limited');
    expect(startChat).toHaveBeenCalledTimes(1);
    await store.compact();
    expect(compactSession).not.toHaveBeenCalled();
  });

  test('honors a streamed retry delay even when an older quota response arrives afterward', async () => {
    const { store, turns, fetchQuota, compactSession } = scriptedChats();
    const meter = deferred<AssistantQuota>();
    fetchQuota.mockReturnValueOnce(meter.promise);
    store.setConnection(fixtureConnection);
    const quota = store.refreshQuota(fixtureConnection.provider);
    const sent = store.send('Show context');
    const turn = turns[0];
    turn.emit({
      type: 'error', session_id: sessionId, code: 'MODEL_ERROR', error: 'Provider rate limit',
      provider: fixtureConnection.provider, retry_after_sec: 100,
    });
    turn.finish();
    await sent;
    expect(quotaCooldownSeconds(store.getSnapshot().quotas.first?.quota)).toBeGreaterThan(90);

    meter.resolve({
      provider: fixtureConnection.provider, remaining_percent: 72, cooldown_until: null, reset_at: null,
      requests: 42, monthly_cost_usd: null, unlimited: false,
    });
    await quota;
    expect(quotaCooldownSeconds(store.getSnapshot().quotas.first?.quota)).toBeGreaterThan(90);
    expect(store.getSnapshot().quotas.first?.quota?.remaining_percent).toBe(72);
    expect(canCompact(store.getSnapshot())).toBe(false);
    await store.compact();
    expect(compactSession).not.toHaveBeenCalled();
  });

  test('undoes a fresh temporary conversation in memory and discards undo after sending', async () => {
    const fixture = scriptedChats();
    const { store, turns } = fixture;
    await showCards(fixture, card);
    store.setDraft('Project draft');
    const project = store.getSnapshot();
    expect(store.newConversation('temporary')).toBe(true);
    expect(store.getSnapshot()).toMatchObject({ mode: 'temporary', draft: '', messages: [], suggestions: [] });
    expect(store.undoTemporaryConversation()).toBe(true);
    expect(store.getSnapshot()).toMatchObject({
      mode: 'project', draft: project.draft, messages: project.messages, sessionId: project.sessionId,
    });
    store.newConversation('temporary');
    const send = store.send('Temporary message');
    expect(store.undoTemporaryConversation()).toBe(false);
    finishTurn(turns.at(-1)!, workspaceA);
    await send;
    expect(store.getSnapshot().mode).toBe('temporary');
  });
});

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

  test('setCurrentWorkspace supersedes an in-flight refreshWorkspaceInfo without poisoning workspaceVerification', async () => {
    const { store, fetchWorkspaceInfo } = scriptedChats();
    const wsA: WorkspaceIdentity = { path: '/home/test/workspace-a', generation: 1 };
    const wsB: WorkspaceIdentity = { path: '/home/test/workspace-b', generation: 2 };
    store.setCurrentWorkspace(wsA);

    const staleRead = deferred<WorkspaceIdentity>();
    fetchWorkspaceInfo.mockReturnValueOnce(staleRead.promise);

    const pending = store.refreshWorkspaceInfo();
    expect(store.getSnapshot().workspaceVerification).toBe('checking');

    store.setCurrentWorkspace(wsB);
    expect(store.getSnapshot().currentWorkspace).toEqual(wsB);
    expect(store.getSnapshot().workspaceVerification).toBe('verified');

    staleRead.resolve(wsA);
    await expect(pending).resolves.toEqual(wsB);
    await Promise.resolve();

    expect(store.getSnapshot().currentWorkspace).toEqual(wsB);
    expect(store.getSnapshot().workspaceVerification).toBe('verified');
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

  test.each<[string, object, boolean, boolean]>([
    ['saves one draft, also when replayed', {}, true, true],
    ['reports a receipt without a result commit', { head_sha: undefined }, true, false],
    ['reports a receipt without a draft', { draft: null }, true, false],
    ['reports a failed write', {}, false, false],
  ])('sign-off suggestion: %s', async (_name, patch, writable, saved) => {
    const fixture = scriptedChats();
    const { store, confirmCard } = fixture;
    const data = new Map<string, string>();
    vi.stubGlobal('window', Object.assign(new EventTarget(), { localStorage: {
      getItem: (key: string) => data.get(key) ?? null, removeItem: (key: string) => { data.delete(key); },
      setItem: (key: string, value: string) => { if (!writable) throw new Error('Quota exceeded'); data.set(key, value); },
    } }));
    const request = vi.fn();
    vi.stubGlobal('fetch', request);
    const draft = { id: null, path: 'src/app.ts', side: 'new', start: 12, end: 18, text: 'Check this.', quote: '+x' };
    const receipt = { ok: true, run_id: 'run-1', head_sha: 'abc', draft, ...patch };
    // The wire path is shortened; the draft must be keyed by the full path the sign-off page uses.
    const previews = ['preview-1', 'preview-2'].map((cardId) => ({ ...card, cardId, action: 'suggest_signoff_annotation' as const }));
    await showCards(fixture, ...previews);
    for (const [index, { cardId }] of previews.entries()) {
      confirmCard.mockResolvedValueOnce({ ok: true, data: { status: 'executed', receipt, replayed: index > 0 } });
      await store.confirmCard(cardId);
      expect(store.getSnapshot().messages[index + 2]).toMatchObject({ card: saved
        ? { status: 'executed' } : { status: 'failed', reason: 'DRAFT_NOT_SAVED' } });
    }
    expect([...data].map(([key, value]) => [key, JSON.parse(value)])).toEqual(saved
      ? [[draftKey(workspaceA.path, 'run-1', EDITS_PREFIX), { head_sha: 'abc', annotations: [draft] }]] : []);
    expect(request).not.toHaveBeenCalled();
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

describe('Quota freshness and popover reopen', () => {
  const base: AssistantQuota = {
    provider: 'first', source: 'none', remaining_percent: null, reset_at: null, cooldown_until: null,
    requests: null, monthly_cost_usd: null, unlimited: false, fetched_at: null, sync_failed: false,
    groups: [], local_ledger: null,
  };
  const windows: AssistantQuota = {
    ...base, source: 'stream_event', remaining_percent: 64, reset_at: 1_798_213_800, fetched_at: 1_797_861_000,
    groups: [{ id: 'default', windows: [
      { window: '5h', remaining_percent: 72, reset_at: 1_797_868_200 },
      { window: 'weekly', remaining_percent: 64, reset_at: 1_798_213_800 },
    ] }],
  };

  afterEach(() => { vi.restoreAllMocks(); });

  test('classifies the four freshness states from data presence and refresh failure', () => {
    const now = 1_000_000;
    const ledger = { ...base, source: 'local_ledger', local_ledger: {
      calls: 6, tokens: 84_000, estimated_cost_usd: 0.28, period: '7d' } } satisfies AssistantQuota;
    const zeroLedger = { ...base, local_ledger: { calls: 0, tokens: 0, estimated_cost_usd: 0, period: '7d' } };
    expect(quotaFreshness({ quota: windows, loading: false, error: false }, now)).toBe('ok_data');
    expect(quotaFreshness({ quota: ledger, loading: false, error: false }, now)).toBe('ok_data');
    expect(quotaFreshness({ quota: { ...base, groups: [{ id: 'default', windows: [
      { window: 'weekly', remaining_percent: 100, reset_at: null }] }] }, loading: false, error: false }, now)).toBe('ok_data');
    expect(quotaFreshness({ quota: { ...base, cooldown_until: now + 30 }, loading: false, error: false }, now))
      .toBe('ok_data');
    expect(quotaFreshness({ quota: { ...base, cooldown_until: now - 1 }, loading: false, error: false }, now))
      .toBe('ok_empty');
    expect(quotaFreshness({ quota: zeroLedger, loading: false, error: false }, now)).toBe('ok_empty');
    expect(quotaFreshness({ quota: base, loading: false, error: false }, now)).toBe('ok_empty');
    expect(quotaFreshness(undefined, now)).toBe('ok_empty');
    expect(quotaFreshness({ quota: windows, loading: false, error: true }, now)).toBe('failed_stale');
    expect(quotaFreshness({ quota: null, loading: false, error: true }, now)).toBe('failed_empty');
    expect(quotaFreshness({ quota: { ...base, sync_failed: true }, loading: false, error: true }, now))
      .toBe('failed_empty');
  });

  test('a failed refresh keeps the previous groups, ledger and success time', async () => {
    const { store, fetchQuota } = scriptedChats();
    const clock = vi.spyOn(Date, 'now').mockReturnValue(5_000_000);
    fetchQuota.mockResolvedValueOnce(windows);
    await store.refreshQuota('first');
    expect(store.getSnapshot().quotas.first?.syncedAt).toBe(5_000_000);

    clock.mockReturnValue(5_090_000);
    fetchQuota.mockResolvedValueOnce({ ...base, sync_failed: true });
    await store.refreshQuota('first', true);
    let entry = store.getSnapshot().quotas.first;
    expect(entry).toMatchObject({ error: true, syncedAt: 5_000_000,
      quota: { remaining_percent: 64, groups: windows.groups, fetched_at: windows.fetched_at, sync_failed: true } });
    expect(quotaFreshness(entry)).toBe('failed_stale');

    fetchQuota.mockRejectedValueOnce(new Error('offline'));
    await store.refreshQuota('first', true);
    entry = store.getSnapshot().quotas.first;
    expect(entry).toMatchObject({ error: true, syncedAt: 5_000_000, quota: { groups: windows.groups } });
    expect(quotaFreshness(entry)).toBe('failed_stale');

    const fresh = scriptedChats();
    fresh.fetchQuota.mockRejectedValueOnce(new Error('offline'));
    await fresh.store.refreshQuota('first');
    expect(fresh.store.getSnapshot().quotas.first?.syncedAt).toBeUndefined();
    expect(quotaFreshness(fresh.store.getSnapshot().quotas.first)).toBe('failed_empty');
  });

  test('a failed refresh adopts a ledger or groups the previous empty snapshot lacked', async () => {
    const { store, fetchQuota } = scriptedChats();
    const clock = vi.spyOn(Date, 'now').mockReturnValue(6_000_000);
    fetchQuota.mockResolvedValueOnce(base);
    await store.refreshQuota('first');
    const ledger = { calls: 6, tokens: 84_000, estimated_cost_usd: 0.28, period: '7d' };
    clock.mockReturnValue(6_090_000);
    fetchQuota.mockResolvedValueOnce({ ...base, source: 'local_ledger', fetched_at: 6_090, sync_failed: true,
      local_ledger: ledger });
    await store.refreshQuota('first', true);
    let entry = store.getSnapshot().quotas.first;
    expect(entry).toMatchObject({ error: true, syncedAt: 6_000_000,
      quota: { source: 'local_ledger', fetched_at: 6_090, local_ledger: ledger } });
    expect(quotaFreshness(entry)).toBe('failed_stale');

    // A rate-limit placeholder carries only a cooldown; failed groups still show beside it.
    clock.mockRestore();
    const placeholder = scriptedChats();
    // Automatic refreshes after the turn fail, so only the rate-limit placeholder remains.
    placeholder.fetchQuota.mockRejectedValue(new Error('offline'));
    placeholder.store.setConnection(fixtureConnection);
    const sent = placeholder.store.send('Hit the limit');
    placeholder.turns[0].emit({ type: 'error', session_id: sessionId, code: 'MODEL_ERROR', error: 'Rate limit',
      provider: 'first', retry_after_sec: 100 });
    placeholder.turns[0].finish();
    await sent;
    await placeholder.store.refreshQuota('first');
    const deadline = placeholder.store.getSnapshot().quotas.first?.quota?.cooldown_until;
    expect(deadline).toBeGreaterThan(Date.now() / 1000);
    placeholder.fetchQuota.mockResolvedValueOnce({ ...windows, sync_failed: true });
    await placeholder.store.refreshQuota('first', true);
    entry = placeholder.store.getSnapshot().quotas.first;
    expect(entry).toMatchObject({ error: true, quota: { groups: windows.groups, source: 'stream_event',
      fetched_at: windows.fetched_at, cooldown_until: deadline } });
    expect(entry?.syncedAt).toBeUndefined();
    expect(quotaFreshness(entry)).toBe('failed_stale');
  });

  test('reopening refetches only after 60 seconds since the last successful sync', async () => {
    const { store, fetchQuota } = scriptedChats();
    const clock = vi.spyOn(Date, 'now').mockReturnValue(10_000_000);
    fetchQuota.mockResolvedValue(windows);

    await store.reopenQuota('first');
    expect(fetchQuota).toHaveBeenCalledTimes(1);
    expect(fetchQuota).toHaveBeenLastCalledWith('first', false);

    clock.mockReturnValue(10_000_000 + QUOTA_REOPEN_TTL_MS);
    expect(await store.reopenQuota('first')).toEqual(windows);
    expect(fetchQuota).toHaveBeenCalledTimes(1);

    clock.mockReturnValue(10_000_001 + QUOTA_REOPEN_TTL_MS);
    await store.reopenQuota('first');
    expect(fetchQuota).toHaveBeenCalledTimes(2);
    expect(store.getSnapshot().quotas.first?.syncedAt).toBe(10_000_001 + QUOTA_REOPEN_TTL_MS);

    // A failed sync does not count as fresh, so the next reopen retries.
    const failing = scriptedChats();
    failing.fetchQuota.mockRejectedValueOnce(new Error('offline')).mockResolvedValueOnce(windows);
    await failing.store.reopenQuota('first');
    await failing.store.reopenQuota('first');
    expect(failing.fetchQuota).toHaveBeenCalledTimes(2);
    expect(quotaFreshness(failing.store.getSnapshot().quotas.first)).toBe('ok_data');
  });

  test('reopen joins an in-flight request and stale or cross-workspace results cannot overwrite newer state', async () => {
    const { store, fetchQuota } = scriptedChats();
    const clock = vi.spyOn(Date, 'now').mockReturnValue(20_000_000);
    const old = deferred<AssistantQuota>();
    const current = deferred<AssistantQuota>();
    fetchQuota.mockReturnValueOnce(old.promise).mockReturnValueOnce(current.promise);

    store.setCurrentWorkspace(workspaceA);
    const first = store.reopenQuota('first');
    expect(store.reopenQuota('first')).toBe(first);
    expect(store.refreshQuota('first', true)).toBe(first);
    await Promise.resolve();
    expect(fetchQuota).toHaveBeenCalledTimes(1);

    store.setCurrentWorkspace(workspaceB);
    const latest = store.reopenQuota('first');
    expect(latest).not.toBe(first);
    old.resolve({ ...windows, remaining_percent: 1 });
    expect(await first).toBeNull();
    expect(store.getSnapshot().quotas.first).toMatchObject({ quota: null, loading: true, error: false });
    expect(store.getSnapshot().quotas.first?.syncedAt).toBeUndefined();

    clock.mockReturnValue(20_000_500);
    current.resolve(windows);
    await latest;
    expect(store.getSnapshot().quotas.first).toMatchObject({
      quota: { remaining_percent: 64 }, loading: false, error: false, syncedAt: 20_000_500 });
    expect(fetchQuota).toHaveBeenCalledTimes(2);
  });
});

describe('Assistant question answers', () => {
  const question: QuestionView = {
    groupId: 'group-1', workspacePath: workspaceA.path, workspaceGeneration: workspaceA.generation, status: 'pending',
    questions: [
      { id: 'q_1', prompt: 'Which database?', allowCustom: true, options: [
        { id: 'opt_1', label: 'SQLite', recommended: true }, { id: 'opt_2', label: 'Postgres' },
      ] },
      { id: 'q_2', prompt: 'Add tests?', allowCustom: false, options: [
        { id: 'opt_1', label: 'Yes' }, { id: 'opt_2', label: 'No' },
      ] },
    ],
  };
  const answers: QuestionAnswer[] = [{ questionId: 'q_1', custom: '  DuckDB ' }, { questionId: 'q_2', optionId: 'opt_1' }];
  const sent = 'Which database?\n→ DuckDB\n\nAdd tests?\n→ Yes';

  async function asked() {
    const chats = scriptedChats();
    chats.store.setCurrentWorkspace(workspaceA);
    const answer = chats.store.send('Plan the storage');
    const turn = chats.turns.at(-1)!;
    turn.emit({ type: 'question', session_id: sessionId, question });
    finishTurn(turn, workspaceA, 'Two choices first.');
    await answer;
    chats.store.setDraft('half-written note');
    return chats;
  }

  function shown(store: ReturnType<typeof scriptedChats>['store']) {
    const item = store.getSnapshot().messages.find((message) => message.role === 'question');
    return item?.role === 'question' ? item.question : undefined;
  }

  function roles(store: ReturnType<typeof scriptedChats>['store']) {
    return store.getSnapshot().messages.map((message) => message.role);
  }

  test('composes the visible message only from a complete, allowed answer set', () => {
    expect(questionAnswerText(question, answers)).toBe(sent);
    expect(questionAnswerText(question, answers.slice(0, 1))).toBeNull();
    expect(questionAnswerText(question, [answers[0], answers[0]])).toBeNull();
    expect(questionAnswerText(question, [answers[0], { questionId: 'q_2', custom: 'Maybe' }])).toBeNull();
    expect(questionAnswerText(question, [answers[0], { questionId: 'q_2', optionId: 'opt_9' }])).toBeNull();
    expect(questionAnswerText(question, [{ questionId: 'q_1', custom: '   ' }, answers[1]])).toBeNull();
  });

  test('sends the shown text to the question workspace, keeps the draft and moves pending to answered', async () => {
    const { store, turns, startChat } = await asked();
    expect(roles(store)).toEqual(['user', 'assistant', 'question']);

    const result = store.answerQuestion('group-1', answers);
    expect(shown(store)).toMatchObject({ status: 'submitting', answers });
    expect(store.getSnapshot().draft).toBe('half-written note');
    expect(store.getSnapshot().messages.at(-1)).toEqual({ role: 'user', content: sent });
    expect(startChat.mock.calls[1][0]).toMatchObject({
      message: sent, session_id: sessionId,
      expected_workspace: { path: workspaceA.path, generation: workspaceA.generation },
    });
    await expect(store.answerQuestion('group-1', answers)).resolves.toBe('invalid');

    turns[1].emit({ type: 'status', session_id: sessionId, phase: 'starting', workspace: workspaceA });
    expect(shown(store)?.status).toBe('answered');
    finishTurn(turns[1], workspaceA, 'Using DuckDB.');
    await expect(result).resolves.toBe('sent');
    expect(store.getSnapshot().draft).toBe('half-written note');
    await expect(store.answerQuestion('group-1', answers)).resolves.toBe('invalid');
    expect(startChat).toHaveBeenCalledTimes(2);
  });

  test('refuses incomplete answers, busy turns, cooldowns and another workspace without sending', async () => {
    const { store, startChat, turns } = await asked();
    await expect(store.answerQuestion('missing', answers)).resolves.toBe('invalid');
    await expect(store.answerQuestion('group-1', answers.slice(1))).resolves.toBe('invalid');

    store.setConnection(fixtureConnection);
    const other = store.send('Something else');
    await expect(store.answerQuestion('group-1', answers)).resolves.toBe('busy');
    turns[1].emit({ type: 'error', session_id: sessionId, code: 'MODEL_ERROR', error: 'Rate limited',
      provider: 'first', retry_after_sec: 60 });
    turns[1].finish();
    await other;
    store.setDraft('half-written note');
    await expect(store.answerQuestion('group-1', answers)).resolves.toBe('cooldown');

    store.setCurrentWorkspace(workspaceB);
    await expect(store.answerQuestion('group-1', answers)).resolves.toBe('workspace_changed');
    store.setCurrentWorkspace({ ...workspaceA, generation: 9 });
    await expect(store.answerQuestion('group-1', answers)).resolves.toBe('workspace_changed');
    expect(startChat).toHaveBeenCalledTimes(2);
    expect(shown(store)?.status).toBe('pending');
    expect(store.getSnapshot().draft).toBe('half-written note');
  });

  test('keeps a detected secret out of transport and leaves the custom answer pending for editing', async () => {
    const { store, startChat } = await asked();
    const secret: QuestionAnswer[] = [{ questionId: 'q_1', custom: 'sk-fixture_0123456789' }, answers[1]];

    await expect(store.answerQuestion('group-1', secret)).resolves.toBe('secret');

    expect(startChat).toHaveBeenCalledTimes(1);
    expect(shown(store)).toMatchObject({ status: 'pending', answers: secret });
    expect(store.getSnapshot()).toMatchObject({ draft: 'half-written note', error: { code: 'SECRET_DETECTED' } });
    expect(roles(store)).toEqual(['user', 'assistant', 'question']);
  });

  test('rolls an unaccepted send back to pending with its answers, without touching the draft', async () => {
    const { store, turns } = await asked();
    const failed = store.answerQuestion('group-1', answers);
    turns[1].fail(new ApiError(503, 'Unavailable'));
    await expect(failed).resolves.toBe('failed');
    expect(shown(store)).toMatchObject({ status: 'pending', answers });
    expect(store.getSnapshot()).toMatchObject({ draft: 'half-written note', activeAnswer: null,
      error: { code: 'REQUEST_FAILED', message: 'Unavailable' } });
    expect(roles(store)).toEqual(['user', 'assistant', 'question']);

    const moved = store.answerQuestion('group-1', answers);
    turns[2].fail(new ApiError(409, 'Workspace changed', { code: 'WORKSPACE_CHANGED' }));
    await expect(moved).resolves.toBe('failed');
    expect(shown(store)?.status).toBe('pending');
    expect(store.getSnapshot()).toMatchObject({ draft: 'half-written note', error: { code: 'WORKSPACE_CHANGED' } });

    const stopped = store.answerQuestion('group-1', answers);
    await store.stop();
    await expect(stopped).resolves.toBe('failed');
    expect(shown(store)?.status).toBe('pending');
    expect(roles(store)).toEqual(['user', 'assistant', 'question']);
  });
});

describe('useQuotaCoolingDown', () => {
  afterEach(() => {
    unmountAll();
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  test('re-renders once on cooldown expiry via a single timeout instead of a 1s interval', async () => {
    vi.useFakeTimers({ toFake: ['Date', 'setTimeout', 'clearTimeout', 'setInterval', 'clearInterval'] });
    const start = 1_800_000_000;
    vi.setSystemTime(start * 1000);
    const quota: AssistantQuota = {
      provider: 'first', remaining_percent: null, reset_at: null,
      cooldown_until: start + 5, requests: null, monthly_cost_usd: null, unlimited: false,
    };
    const setIntervalSpy = vi.spyOn(globalThis, 'setInterval');
    let renders = 0;
    let latest = false;
    function Probe({ value }: { value: AssistantQuota | null }) {
      renders += 1;
      latest = useQuotaCoolingDown(value);
      return createElement('span', null, String(latest));
    }

    const { unmount } = await mount(createElement(Probe, { value: quota }));
    expect(latest).toBe(true);
    expect(renders).toBe(1);
    expect(setIntervalSpy).not.toHaveBeenCalled();

    await act(async () => { vi.advanceTimersByTime(4999); });
    expect(latest).toBe(true);
    expect(renders).toBe(1);

    await act(async () => { vi.advanceTimersByTime(1); });
    expect(latest).toBe(false);
    expect(renders).toBe(2);

    await act(async () => { vi.advanceTimersByTime(5000); });
    expect(renders).toBe(2);
    unmount();
  });

  test('clears its pending timeout on unmount', async () => {
    vi.useFakeTimers({ toFake: ['Date', 'setTimeout', 'clearTimeout'] });
    const start = 1_800_000_000;
    vi.setSystemTime(start * 1000);
    const clearTimeoutSpy = vi.spyOn(globalThis, 'clearTimeout');
    const quota: AssistantQuota = {
      provider: 'first', remaining_percent: null, reset_at: null,
      cooldown_until: start + 10, requests: null, monthly_cost_usd: null, unlimited: false,
    };
    function Probe() {
      return createElement('span', null, String(useQuotaCoolingDown(quota)));
    }

    const { unmount } = await mount(createElement(Probe));
    clearTimeoutSpy.mockClear();
    unmount();
    expect(clearTimeoutSpy).toHaveBeenCalledTimes(1);
  });
});
