import { act, createElement } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, describe, expect, test, vi } from 'vitest';
import { TYPEWRITER_STORAGE_KEY } from '../guided/typewriterStore';
import { TestDocument, collectElements, propsOf, type TestElement } from '../../testSupport/reactDom';
import type { AssistantChat } from './api';
import { AssistantPanel } from './AssistantPanel';
import { createAssistantStore, type AssistantStore } from './assistantStore';
import type { ChatEvent, ChatRequest } from './types';

const STREAM_CONNECTION = {
  channel: 'api',
  provider: 'custom',
  model: 'fixture-model',
  tierDecision: 'query_on_demand_stream',
  dataDestination: 'model.example',
} as const;

function scriptedChats() {
  const turns: { emit(event: ChatEvent): void; finish(): void; chat: AssistantChat }[] = [];
  const startChat = vi.fn((_request: ChatRequest, emit: (event: ChatEvent) => void): AssistantChat => {
    let finish!: () => void;
    const finished = new Promise<void>((resolve) => { finish = resolve; });
    const chat: AssistantChat = { finished, stop: vi.fn(async () => { finish(); return null; }) };
    turns.push({ emit, finish, chat });
    return chat;
  });
  return { store: createAssistantStore({ startChat }), turns, startChat };
}

function findButton(container: TestElement, label: string): TestElement | undefined {
  return collectElements(container, (element) => element.tagName === 'BUTTON' && element.textContent === label)[0];
}

function primaryLabels(container: TestElement): string[] {
  return collectElements(container, (element) => element.attributes['data-primary'] === 'true')
    .map((element) => element.textContent);
}

let root: Root | undefined;

afterEach(() => {
  if (root) act(() => root!.unmount());
  root = undefined;
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

async function mountPanel(
  store: AssistantStore,
  options: { typewriter?: boolean; reducedMotion?: boolean } = {},
) {
  const document = new TestDocument();
  const values = new Map<string, string>();
  if (options.typewriter === false) values.set(TYPEWRITER_STORAGE_KEY, 'off');
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  vi.stubGlobal('document', document);
  vi.stubGlobal('window', {
    document,
    HTMLIFrameElement: class HTMLIFrameElement {},
    localStorage: {
      getItem: (key: string) => values.get(key) ?? null,
      setItem: (key: string, value: string) => { values.set(key, value); },
      removeItem: (key: string) => { values.delete(key); },
    },
    matchMedia: () => ({ matches: false }),
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
  });
  if (options.reducedMotion) document.documentElement.dataset.motion = 'reduced';

  const container = document.createElement('div');
  root = createRoot(container as unknown as HTMLElement);
  await act(async () => {
    root!.render(createElement(AssistantPanel, { store, locale: 'en' }));
  });
  return { container };
}

async function startTurn(store: AssistantStore, text: string): Promise<{ sending: Promise<void> }> {
  let sending!: Promise<void>;
  await act(async () => {
    sending = store.send(text);
  });
  return { sending };
}

describe('AssistantPanel', () => {
  test('shows the channel, model, tier label and data destination from the store', async () => {
    const store = createAssistantStore();
    store.setConnection(STREAM_CONNECTION);
    const { container } = await mountPanel(store);

    expect(container.textContent).toContain('Channel: api');
    expect(container.textContent).toContain('Model: fixture-model');
    expect(container.textContent).toContain('Can query the project on demand');
    expect(container.textContent).toContain('Data sent to model.example');
  });

  test('shows thinking and status before the first delta, then appends each streaming delta', async () => {
    const { store, turns } = scriptedChats();
    store.setConnection(STREAM_CONNECTION);
    const { container } = await mountPanel(store);
    const { sending } = await startTurn(store, 'What did the check report?');

    const thinking = () => collectElements(container, (element) => element.attributes['data-thinking'] === 'true');
    expect(thinking()).toHaveLength(1);
    expect(container.textContent).toContain('Getting ready');

    const turn = turns[0];
    await act(async () => {
      turn.emit({
        type: 'status', session_id: 'session-1', phase: 'answering', channel: 'api',
        tier: 'query_on_demand_stream', provider: 'custom', model: 'fixture-model',
      });
    });
    expect(container.textContent).toContain('Preparing an answer');
    expect(thinking()).toHaveLength(1);

    await act(async () => {
      turn.emit({ type: 'delta', session_id: 'session-1', text: 'Exit code ' });
    });
    expect(thinking()).toHaveLength(0);
    expect(container.textContent).toContain('Exit code');
    expect(container.textContent).not.toContain('Exit code 0');

    await act(async () => {
      turn.emit({ type: 'delta', session_id: 'session-1', text: '0' });
    });
    expect(container.textContent).toContain('Exit code 0');

    await act(async () => {
      turn.emit({
        type: 'done', session_id: 'session-1', text: 'Exit code 0', stopped: false,
        tier: 'query_on_demand_stream', references: [], usage: null, reported_cost_usd: null,
      });
      turn.finish();
      await sending;
    });
    expect(collectElements(container, (element) => element.attributes['data-role'] === 'assistant')).toHaveLength(1);
  });

  test('shows the full non-stream reply at once when the typewriter preference is off', async () => {
    const { store, turns } = scriptedChats();
    store.setConnection({ ...STREAM_CONNECTION, tierDecision: 'query_on_demand_typewriter' });
    const { container } = await mountPanel(store, { typewriter: false });
    const { sending } = await startTurn(store, 'Summarize the run');

    const turn = turns[0];
    await act(async () => {
      turn.emit({
        type: 'status', session_id: 'session-1', phase: 'answering', channel: 'api',
        tier: 'query_on_demand_typewriter', provider: 'custom', model: 'fixture-model',
      });
      turn.emit({ type: 'delta', session_id: 'session-1', text: 'A complete reply.' });
    });
    expect(container.textContent).toContain('A complete reply.');

    await act(async () => {
      turn.emit({
        type: 'done', session_id: 'session-1', text: 'A complete reply.', stopped: false,
        tier: 'query_on_demand_typewriter', references: [], usage: null, reported_cost_usd: null,
      });
      turn.finish();
      await sending;
    });

    expect(container.textContent).toContain('A complete reply.');
    expect(collectElements(container, (element) => element.attributes['data-role'] === 'assistant')).toHaveLength(1);
  });

  test('holds a non-stream full-text delta until done, then types the reply out', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    const { store, turns } = scriptedChats();
    store.setConnection({ ...STREAM_CONNECTION, tierDecision: 'query_on_demand_typewriter' });
    const { container } = await mountPanel(store);
    const { sending } = await startTurn(store, 'Summarize the run');

    const turn = turns[0];
    await act(async () => {
      turn.emit({
        type: 'status', session_id: 'session-1', phase: 'answering', channel: 'api',
        tier: 'query_on_demand_typewriter', provider: 'custom', model: 'fixture-model',
      });
    });
    await act(async () => {
      turn.emit({ type: 'delta', session_id: 'session-1', text: 'A complete reply.' });
    });

    expect(container.textContent).not.toContain('A complete reply.');
    expect(collectElements(container, (element) => element.attributes['data-thinking'] === 'true')).toHaveLength(1);

    await act(async () => {
      turn.emit({
        type: 'done', session_id: 'session-1', text: 'A complete reply.', stopped: false,
        tier: 'query_on_demand_typewriter', references: [], usage: null, reported_cost_usd: null,
      });
      turn.finish();
      await sending;
    });

    expect(collectElements(container, (element) => element.attributes['data-role'] === 'assistant')).toHaveLength(1);
    // The first typewriter frame is showing; the full text arrives only as later frames play.
    expect(container.textContent).not.toContain('A complete reply.');
    await act(async () => { await vi.advanceTimersByTimeAsync(5000); });
    expect(container.textContent).toContain('A complete reply.');
  });

  test('renders exactly one data-primary button per state: Stop while generating, Send otherwise', async () => {
    const { store, turns } = scriptedChats();
    store.setConnection(STREAM_CONNECTION);
    const { container } = await mountPanel(store);
    expect(primaryLabels(container)).toEqual(['Send']);

    const { sending } = await startTurn(store, 'Keep going');
    expect(primaryLabels(container)).toEqual(['Stop generating']);
    expect(findButton(container, 'Send')).toBeUndefined();

    const turn = turns[0];
    await act(async () => {
      turn.emit({ type: 'delta', session_id: 'session-1', text: 'Partial' });
      turn.emit({
        type: 'done', session_id: 'session-1', text: 'Partial', stopped: false,
        tier: 'query_on_demand_stream', references: [], usage: null, reported_cost_usd: null,
      });
      turn.finish();
      await sending;
    });
    expect(primaryLabels(container)).toEqual(['Send']);
  });

  test('blocks a detected secret before the send call and links the warning to assistant settings', async () => {
    const { store, startChat } = scriptedChats();
    const send = vi.spyOn(store, 'send');
    const { container } = await mountPanel(store);

    const textarea = collectElements(container, (element) => element.tagName === 'TEXTAREA')[0];
    await act(async () => {
      (propsOf(textarea).onChange as (event: { currentTarget: { value: string } }) => void)({
        currentTarget: { value: 'sk-project_0123456789' },
      });
    });

    const sendButton = findButton(container, 'Send');
    expect(sendButton).toBeDefined();
    await act(async () => {
      (propsOf(sendButton!).onClick as () => void)();
    });

    expect(send).not.toHaveBeenCalled();
    expect(startChat).not.toHaveBeenCalled();
    const alert = collectElements(container, (element) => element.attributes.role === 'alert')[0];
    expect(alert?.textContent).toContain('Remove the secret before sending.');
    const link = collectElements(
      container,
      (element) => element.tagName === 'A' && element.attributes.href === '#/settings/assistant',
    )[0];
    expect(link?.textContent).toBe('Set up the assistant');
  });

  test('Stop generating stops the chat and returns the primary action to Send', async () => {
    const { store, turns } = scriptedChats();
    const { container } = await mountPanel(store);
    const { sending } = await startTurn(store, 'Keep going');

    const stopButton = findButton(container, 'Stop generating');
    expect(stopButton).toBeDefined();
    await act(async () => {
      (propsOf(stopButton!).onClick as () => void)();
    });
    expect(turns[0].chat.stop).toHaveBeenCalledTimes(1);

    await act(async () => { await sending; });
    expect(findButton(container, 'Send')).toBeDefined();
    expect(findButton(container, 'Stop generating')).toBeUndefined();
  });

  test('New conversation resets the transcript in the store', async () => {
    const { store, turns } = scriptedChats();
    const { container } = await mountPanel(store, { typewriter: false });
    const { sending } = await startTurn(store, 'Hello there');

    const turn = turns[0];
    await act(async () => {
      turn.emit({
        type: 'done', session_id: 'session-1', text: 'Hello back', stopped: false,
        tier: 'query_on_demand_typewriter', references: [], usage: null, reported_cost_usd: null,
      });
      turn.finish();
      await sending;
    });
    expect(container.textContent).toContain('Hello back');

    const newConversation = findButton(container, 'New conversation');
    expect(newConversation).toBeDefined();
    await act(async () => {
      (propsOf(newConversation!).onClick as () => void)();
    });

    expect(store.getSnapshot().messages).toEqual([]);
    expect(store.getSnapshot().sessionId).toBeNull();
    expect(container.textContent).not.toContain('Hello back');
  });

  test('marks the thinking state as reduced when motion is reduced', async () => {
    const { store } = scriptedChats();
    const { container } = await mountPanel(store, { reducedMotion: true });
    const { sending } = await startTurn(store, 'Hello');

    const thinking = collectElements(container, (element) => element.attributes['data-thinking'] === 'true')[0];
    expect(thinking?.attributes['data-reduced-motion']).toBe('true');

    await act(async () => {
      await store.stop();
      await sending;
    });
  });
});
