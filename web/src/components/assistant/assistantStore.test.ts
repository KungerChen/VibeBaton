import { describe, expect, test, vi } from 'vitest';
import type { AssistantChat } from './api';
import { createAssistantStore } from './assistantStore';
import type { ChatEvent, ChatRequest, ContextDivider, Tier, TierDecision } from './types';
import { isStreamingTier, tierFromDecision } from './types';

function scriptedChats() {
  const turns: { emit(event: ChatEvent): void; finish(): void; chat: AssistantChat }[] = [];
  const startChat = vi.fn((_request: ChatRequest, emit: (event: ChatEvent) => void): AssistantChat => {
    let finish!: () => void;
    const finished = new Promise<void>((resolve) => { finish = resolve; });
    const chat = { finished, stop: vi.fn(async () => { finish(); return null; }) };
    turns.push({ emit, finish, chat });
    return chat;
  });
  return { store: createAssistantStore({ startChat }), turns, startChat };
}

const sessionId = 'session-1';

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

  test('keeps a detected credential out of both the transport and the transcript', async () => {
    const { store, startChat } = scriptedChats();

    await store.send('sk-fixture_0123456789');

    expect(startChat).not.toHaveBeenCalled();
    expect(store.getSnapshot()).toMatchObject({ messages: [], error: { code: 'SECRET_DETECTED' } });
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
