import { act, createElement, type ReactElement } from 'react';
import { afterEach, assert, describe, expect, test, vi } from 'vitest';
import { TYPEWRITER_STORAGE_KEY } from '../guided/typewriterStore';
import type { Locale } from '../../i18n/messages';
import { subscribeBlueprintCarryIn } from '../../lib/blueprintCarryIn';
import { parseHash } from '../../lib/hashRoute';
import { dispatchLanding, setLandingNavigator, setLandingNotifier } from '../../lib/locationLanding';
import { registerOverlayLandings } from '../../lib/overlayLanding';
import { collectElements, mount, propsOf, unmountAll, type TestDocument, type TestElement } from '../../testSupport/reactDom';
import { assistantApi, type AssistantApiClient, type AssistantChat } from './api';
import { AssistantPanel, openAssistantMemory } from './AssistantPanel';
import { AssistantRoot } from './AssistantRoot';
import { createAssistantStore, type AssistantStore } from './assistantStore';
import { PANEL_COPY } from './panelCopy';
import { ASSISTANT_STRINGS } from './strings';
import type {
  AssistantProfileResponse, CardView, ChatEvent, ChatRequest, ConfirmCardResult, ConversationMode, DismissCardResult,
  RefreshCardResult,
} from './types';

const STREAM_CONNECTION = {
  channel: 'api', provider: 'custom', model: 'fixture-model', tierDecision: 'query_on_demand_stream', dataDestination: 'model.example',
} as const;

const WORKSPACE = { path: 'D:\\Projects\\first', generation: 7 };
// assistant._tool_answer stops running tools at advanced.tool_call_cap and asks the model to
// finish with a summary. Three keeps the transcript short while covering the reached-cap path.
const TOOL_CALL_CAP = 3;
const CAP_SUMMARY = 'Found the workspace. Run details are missing.';
const PREVIEW: CardView = {
  cardId: 'preview-1', action: 'set_budget_profile', scope: 'project', rows: [], notes: [],
  workspacePath: WORKSPACE.path, workspaceGeneration: WORKSPACE.generation,
  afterRepoRead: false, relaxing: false, status: 'pending',
};
const NEXT_PREVIEW = { ...PREVIEW, cardId: 'preview-2', action: 'set_project_limits' } as const;
const MODE_PAIRS: [ConversationMode, ConversationMode][] = [['project', 'temporary'], ['temporary', 'project']];

function scriptedChats() {
  const turns: { emit(event: ChatEvent): void; finish(): void; chat: AssistantChat }[] = [];
  const startChat = vi.fn((_request: ChatRequest, emit: (event: ChatEvent) => void): AssistantChat => {
    let finish!: () => void;
    const finished = new Promise<void>((resolve) => { finish = resolve; });
    const chat: AssistantChat = { finished, stop: vi.fn(async () => { finish(); return null; }) };
    turns.push({ emit, finish, chat });
    return chat;
  });
  const confirmCard = vi.fn<(id: string) => Promise<ConfirmCardResult>>();
  const dismissCard = vi.fn<(id: string) => Promise<DismissCardResult>>();
  const refreshCard = vi.fn<(id: string) => Promise<RefreshCardResult>>();
  const client = { startChat, confirmCard, dismissCard, refreshCard };
  return { store: createAssistantStore(client), turns, ...client };
}

function findButton(container: TestElement, label: string): TestElement | undefined {
  return collectElements(container, (element) => element.tagName === 'BUTTON' && (element.getAttribute('aria-label') ?? element.textContent) === label)[0];
}

function primaryLabels(container: TestElement): string[] {
  return collectElements(container, (element) => element.attributes['data-primary'] === 'true')
    .map((element) => element.getAttribute('aria-label') ?? element.textContent);
}

function continueControls(container: TestElement): TestElement[] {
  return collectElements(container, (el) => (el.tagName === 'BUTTON' || el.tagName === 'A') && /继续|continue|resume/i.test(el.textContent));
}

afterEach(() => { unmountAll(); vi.useRealTimers(); vi.unstubAllGlobals(); vi.restoreAllMocks(); });

async function mountPanel(store: AssistantStore, options: { typewriter?: boolean; reducedMotion?: boolean; locale?: Locale } = {}) {
  return mountAssistant(createElement(AssistantPanel, { store, locale: options.locale ?? 'en' }), options);
}

async function mountAssistant(
  element: ReactElement,
  options: { typewriter?: boolean; reducedMotion?: boolean } = {},
) {
  const { container, doc } = await mount(element, {
    setup: ({ doc: document, win }) => {
      if (options.typewriter === false) win.localStorage.setItem(TYPEWRITER_STORAGE_KEY, 'off');
      Object.assign(win, {
        matchMedia: () => ({ matches: false }),
        addEventListener: vi.fn(),
        removeEventListener: vi.fn(),
      });
      if (options.reducedMotion) document.documentElement.dataset.motion = 'reduced';
    },
  });
  return { container, document: doc };
}

function memoryDrawers(document: TestDocument): TestElement[] {
  return collectElements(document.body, (element) =>
    element.tagName === 'DIALOG' && element.getAttribute('data-assistant-memory-drawer') === 'true');
}

async function startTurn(store: AssistantStore, text: string): Promise<{ sending: Promise<void> }> {
  let sending!: Promise<void>;
  await act(async () => {
    sending = store.send(text);
  });
  return { sending };
}

async function showReply(fixture: ReturnType<typeof scriptedChats>, text: string, ...events: ChatEvent[]) {
  const { sending } = await startTurn(fixture.store, 'Show me the options');
  const turn = fixture.turns.at(-1)!;
  await act(async () => {
    for (const event of events) turn.emit(event);
    turn.emit({ type: 'done', session_id: 'session-1', text, stopped: false, tier: 'query_on_demand_stream',
      references: [], usage: null, reported_cost_usd: null, workspace: WORKSPACE });
    turn.finish();
    await sending;
  });
}

function clickButton(container: TestElement, label: string) {
  const button = findButton(container, label);
  assert(button && !button.hasAttribute('disabled'), `Missing enabled ${label} button`);
  return act(async () => { (propsOf(button).onClick as () => void)(); });
}

describe('AssistantPanel', () => {
  test('exposes the verified channel, model, tier and data destination', async () => {
    const store = createAssistantStore();
    store.setConnection(STREAM_CONNECTION);
    const { container } = await mountPanel(store);

    // Connection metadata remains available alongside the compact controls.
    const chip = collectElements(container, (element) => element.attributes['data-assistant-model'] === 'true')[0];
    assert(chip, 'Missing the model chip');
    expect(chip.attributes['data-assistant-channel']).toBe('api');
    expect(chip.attributes['data-assistant-destination']).toBe('true');
    expect(chip.attributes.title).toBe('Data sent to model.example');
    expect(chip.textContent).toContain('model.example');
    expect(chip.textContent).toContain('fixture-model');
    expect(container.textContent).toContain('Can query the project on demand');
    expect(chip.parentNode).toMatchObject({ className: 'assistant-panel__sr-only' });
  });

  test('shows thinking and status before the first delta, then appends each streaming delta', async () => {
    const { store, turns } = scriptedChats();
    store.setConnection(STREAM_CONNECTION);
    const { container } = await mountPanel(store);
    const { sending } = await startTurn(store, 'What did the check report?');

    const thinking = () => collectElements(container, (element) => element.attributes['data-thinking'] === 'true');
    expect(thinking()).toHaveLength(1);
    // Phase 15 acceptance 13: a thinking animation shows before the first token.
    expect(collectElements(thinking()[0], (element) => element.attributes.class === 'assistant-panel__dot')).toHaveLength(3);
    expect(container.textContent).toContain('Thinking');

    const turn = turns[0];
    await act(async () => {
      turn.emit({
        type: 'status', session_id: 'session-1', phase: 'answering', channel: 'api',
        tier: 'query_on_demand_stream', provider: 'custom', model: 'fixture-model',
      });
    });
    expect(container.textContent).toContain('Thinking');
    expect(thinking()).toHaveLength(1);
    // A running tool names what it is doing; plain thinking otherwise.
    await act(async () => {
      turn.emit({ type: 'status', session_id: 'session-1', phase: 'tool', name: 'get_run_state' });
    });
    expect(container.textContent).toContain('Checking the run status');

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

  test('paces a streamed burst at typing speed and keeps pacing after the stream ends', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    const { store, turns } = scriptedChats();
    store.setConnection(STREAM_CONNECTION);
    const { container } = await mountPanel(store);
    const { sending } = await startTurn(store, 'Explain a relay race');
    // A fast model sends a whole reply within a few network chunks.
    const reply = `${'Each runner carries the baton for one leg. '.repeat(6)}The last runner finishes the race.`;
    const ending = 'finishes the race.';

    const turn = turns[0];
    await act(async () => {
      turn.emit({
        type: 'status', session_id: 'session-1', phase: 'answering', channel: 'api',
        tier: 'query_on_demand_stream', provider: 'custom', model: 'fixture-model',
      });
      turn.emit({ type: 'delta', session_id: 'session-1', text: reply });
    });
    // The first words show at once, so a reply never waits behind the pacing.
    expect(collectElements(container, (element) => element.attributes['data-thinking'] === 'true')).toHaveLength(0);
    expect(container.textContent).toContain('Each runner');
    expect(container.textContent).not.toContain(ending);

    await act(async () => { await vi.advanceTimersByTimeAsync(300); });
    expect(container.textContent).toContain('Each runner carries the baton for one leg. Each');
    expect(container.textContent).not.toContain(ending);

    await act(async () => {
      turn.emit({
        type: 'done', session_id: 'session-1', text: reply, stopped: false,
        tier: 'query_on_demand_stream', references: [], usage: null, reported_cost_usd: null,
      });
      turn.finish();
      await sending;
    });
    // The finished message continues from where the stream was, without jumping to the end or starting over.
    expect(collectElements(container, (element) => element.attributes['data-role'] === 'assistant')).toHaveLength(1);
    expect(container.textContent).toContain('Each runner carries the baton for one leg. Each');
    expect(container.textContent).not.toContain(ending);

    await act(async () => { await vi.advanceTimersByTimeAsync(5000); });
    expect(container.textContent).toContain(ending);
  });

  test.each([
    ['the typewriter preference is off', { typewriter: false }],
    ['motion is reduced', { reducedMotion: true }],
  ])('shows a streamed burst at once when %s', async (_name, options) => {
    const { store, turns } = scriptedChats();
    store.setConnection(STREAM_CONNECTION);
    const { container } = await mountPanel(store, options);
    const { sending } = await startTurn(store, 'Explain a relay race');
    const reply = `${'Each runner carries the baton for one leg. '.repeat(6)}The last runner finishes the race.`;

    await act(async () => {
      turns[0].emit({ type: 'delta', session_id: 'session-1', text: reply });
    });
    expect(container.textContent).toContain('finishes the race.');

    await act(async () => {
      await store.stop();
      await sending;
    });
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

  test.each(['en', 'zh'] as const)(
    'a turn that reaches the tool-call cap finishes without a continue control (%s)',
    async (locale) => {
      const fixture = scriptedChats();
      fixture.store.setConnection(STREAM_CONNECTION);
      const { container } = await mountPanel(fixture.store, { locale, typewriter: false });
      const tools = Array.from({ length: TOOL_CALL_CAP }, (_, index) => `studio_tool_${index + 1}`);
      const toolEvents = tools.flatMap((name): ChatEvent[] => [
        { type: 'status', session_id: 'session-1', phase: 'tool', name },
        { type: 'tool', session_id: 'session-1', name, ok: true },
      ]);

      await showReply(fixture, CAP_SUMMARY, ...toolEvents);

      expect(container.textContent).toContain(CAP_SUMMARY);
      expect(collectElements(container, (element) => element.attributes['data-thinking'] === 'true')).toHaveLength(0);
      expect(continueControls(container).map((element) => element.textContent)).toEqual([]);
    },
  );

  test('renders each answer before its cards and links in transcript order', async () => {
    const fixture = scriptedChats();
    const { container } = await mountPanel(fixture.store, { typewriter: false });
    await showReply(fixture, 'The first answer.',
      { type: 'card', session_id: 'session-1', card: PREVIEW },
      { type: 'boundary', session_id: 'session-1', boundary: {
        code: 'BOUNDARY_CREDENTIALS', title: 'Credentials are protected', reason: 'Keys are private.',
        alternative: 'Manage them in settings.', entryRoute: { view: 'settings', section: 'providers' },
      } },
      { type: 'navigate', session_id: 'session-1', navigate: { label: 'Blueprint', route: { view: 'blueprint' } } },
    );
    await showReply(fixture, 'The second answer.', { type: 'card', session_id: 'session-1', card: NEXT_PREVIEW });

    const messages = collectElements(container, (el) => el.tagName === 'LI' && el.hasAttribute('data-role'));
    expect(messages.map((el) => el.getAttribute('data-role'))).toEqual([
      'user', 'assistant', 'card', 'boundary', 'navigate', 'user', 'assistant', 'card',
    ]);
    expect(messages.map((el) => el.textContent)).toEqual([
      'Show me the options', 'The first answer.Carry into blueprint', expect.stringContaining('Change budget profile'),
      expect.stringContaining('Credentials are protected'), 'Open Blueprint',
      'Show me the options', 'The second answer.Carry into blueprint', expect.stringContaining('Change project limits'),
    ]);
    expect(collectElements(container, (el) => el.tagName === 'A').map((el) => el.getAttribute('href')))
      .toEqual(['#/settings/providers', '#/blueprint']);
  });

  test('joins adjacent attachments without changing the transcript structure', async () => {
    const fixture = scriptedChats();
    const { container } = await mountPanel(fixture.store, { typewriter: false });
    await showReply(fixture, 'The first answer.',
      { type: 'card', session_id: 'session-1', card: PREVIEW },
      { type: 'card', session_id: 'session-1', card: NEXT_PREVIEW },
      { type: 'navigate', session_id: 'session-1', navigate: { label: 'Blueprint', route: { view: 'blueprint' } } },
    );
    await showReply(fixture, 'The second answer.',
      { type: 'navigate', session_id: 'session-1', navigate: { label: 'Providers', route: { view: 'settings', section: 'providers' } } });

    const [list] = collectElements(container, (el) => el.tagName === 'OL' && el.hasAttribute('aria-live'));
    expect(list.getAttribute('aria-live')).toBe('polite');
    const messages = collectElements(list, (el) => el.tagName === 'LI' && el.hasAttribute('data-role'));
    expect(messages.every((el) => el.parentNode === list)).toBe(true);
    expect(messages.map((el) => [el.getAttribute('data-role'), el.getAttribute('data-attachment-group')])).toEqual([
      ['user', null], ['assistant', null], ['card', 'start'], ['card', 'middle'], ['navigate', 'end'],
      ['user', null], ['assistant', null], ['navigate', null],
    ]);
    const links = collectElements(container, (el) => el.tagName === 'A' && el.getAttribute('class') === 'assistant-navigate-link');
    expect(links.map((el) => el.getAttribute('href'))).toEqual(['#/blueprint', '#/settings/providers']);
    expect(collectElements(container, (el) => el.tagName === 'TH' && el.getAttribute('scope') === 'row').length)
      .toBe(collectElements(container, (el) => el.tagName === 'TBODY').reduce((rows, body) =>
        rows + collectElements(body, (el) => el.tagName === 'TR').length, 0));
  });

  test('answers a question card with one visible message bound to its workspace', async () => {
    const fixture = scriptedChats();
    fixture.store.setCurrentWorkspace(WORKSPACE);
    const { container } = await mountPanel(fixture.store, { typewriter: false });
    await showReply(fixture, 'One choice first.', { type: 'question', session_id: 'session-1', question: {
      groupId: 'group-1', workspacePath: WORKSPACE.path, workspaceGeneration: WORKSPACE.generation, status: 'pending',
      questions: [{ id: 'q_1', prompt: 'Which database?', allowCustom: true, options: [
        { id: 'opt_1', label: 'SQLite' }, { id: 'opt_2', label: 'Postgres' },
      ] }],
    } });
    await act(async () => { fixture.store.setDraft('half-written note'); });

    const [item] = collectElements(container, (el) => el.tagName === 'LI' && el.getAttribute('data-role') === 'question');
    expect(item.textContent).toContain('Which database?');
    const [option] = collectElements(item, (el) => el.getAttribute('data-question-option') === 'opt_2');
    await act(async () => { (propsOf(option).onClick as () => void)(); });

    expect(fixture.startChat).toHaveBeenCalledTimes(2);
    expect(fixture.startChat.mock.calls[1][0]).toMatchObject({
      message: 'Which database?\n→ Postgres',
      expected_workspace: { path: WORKSPACE.path, generation: WORKSPACE.generation },
    });
    expect(fixture.store.getSnapshot().draft).toBe('half-written note');
    const roles = collectElements(container, (el) => el.tagName === 'LI' && el.hasAttribute('data-role'))
      .map((el) => el.getAttribute('data-role'));
    expect(roles).toEqual(['user', 'assistant', 'question', 'user', 'assistant']);
    const [card] = collectElements(container, (el) => el.getAttribute('data-question-card') === 'true');
    expect(card.getAttribute('data-status')).toBe('submitting');
    expect(collectElements(card, (el) => el.hasAttribute('data-question-option'))
      .every((el) => el.hasAttribute('disabled') || propsOf(el).disabled === true)).toBe(true);
  });

  test('gives only the latest pending card the primary style and locks conflicting controls while confirming', async () => {
    const fixture = scriptedChats();
    const { confirmCard, dismissCard, store } = fixture;
    let finishConfirm!: (receipt: ConfirmCardResult) => void;
    confirmCard.mockReturnValue(new Promise((resolve) => { finishConfirm = resolve; }));
    dismissCard.mockResolvedValue({ ok: true, data: { status: 'dismissed' } });
    const { container } = await mountPanel(store, { typewriter: false });
    expect(primaryLabels(container)).toEqual(['Send']);

    await showReply(fixture, 'The budget preview.', { type: 'card', session_id: 'session-1', card: PREVIEW });
    const primary = () => collectElements(container, (el) => el.getAttribute('data-primary') === 'true');
    const cards = () => collectElements(container, (el) => el.hasAttribute('data-card-status'));
    expect(primaryLabels(container)).toEqual(['Confirm']);
    expect(cards()[0].contains(primary()[0])).toBe(true);
    expect(findButton(container, 'Send')?.hasAttribute('data-primary')).toBe(false);

    await showReply(fixture, 'The limits preview.', { type: 'card', session_id: 'session-1', card: NEXT_PREVIEW });
    expect(primaryLabels(container)).toEqual(['Confirm']);
    expect(cards()[1].contains(primary()[0])).toBe(true);

    await clickButton(cards()[1], 'Confirm');
    expect(confirmCard).toHaveBeenCalledExactlyOnceWith(NEXT_PREVIEW.cardId);
    expect(cards()[1].getAttribute('data-card-status')).toBe('executing');
    expect(findButton(cards()[1], 'Confirm')?.hasAttribute('disabled')).toBe(true);
    expect(findButton(cards()[1], 'Cancel')?.hasAttribute('disabled')).toBe(true);
    expect(findButton(cards()[0], 'Cancel')?.hasAttribute('disabled')).toBe(true);
    expect(findButton(container, 'Send')?.hasAttribute('disabled')).toBe(true);
    expect(findButton(container, PANEL_COPY.en.enableTemporary)?.hasAttribute('disabled')).toBe(true);
    expect(collectElements(container, (element) => element.tagName === 'TEXTAREA')[0].hasAttribute('disabled')).toBe(true);
    expect(primaryLabels(container)).toEqual([]);

    await act(async () => { finishConfirm({ ok: true, data: { status: 'executed', receipt: { limit: 5 } } }); });
    expect(cards()[1].getAttribute('data-card-status')).toBe('executed');
    expect(primaryLabels(container)).toEqual(['Confirm']);
    expect(cards()[0].contains(primary()[0])).toBe(true);

    await clickButton(cards()[0], 'Cancel');
    expect(dismissCard).toHaveBeenCalledExactlyOnceWith(PREVIEW.cardId);
    expect(cards()[0].getAttribute('data-card-status')).toBe('dismissed');
    expect(primaryLabels(container)).toEqual(['Send']);
  });

  test('disables confirm, cancel and refresh during generation and refreshes the same preview slot afterward', async () => {
    const fixture = scriptedChats();
    const { store, confirmCard, refreshCard } = fixture;
    confirmCard.mockResolvedValue({ ok: false, status: 409, code: 'CARD_STALE', reason: 'state_changed' });
    refreshCard.mockResolvedValue({ ok: true, data: { ...PREVIEW, cardId: 'refreshed' } });
    const { container } = await mountPanel(store, { typewriter: false });
    await showReply(fixture, 'Two previews.', { type: 'card', session_id: 'session-1', card: PREVIEW },
      { type: 'card', session_id: 'session-1', card: NEXT_PREVIEW });
    await clickButton(container, 'Confirm');

    const { sending } = await startTurn(store, 'Tell me more');
    for (const label of ['Confirm', 'Cancel', 'Refresh preview']) {
      expect(findButton(container, label)?.hasAttribute('disabled'), label).toBe(true);
    }
    expect(primaryLabels(container)).toEqual(['Stop generating']);
    expect(findButton(container, 'Stop generating')?.hasAttribute('disabled')).toBe(false);

    await act(async () => { await store.stop(); await sending; });
    await clickButton(container, 'Refresh preview');
    expect(refreshCard).toHaveBeenCalledExactlyOnceWith(PREVIEW.cardId);
    expect(store.getSnapshot().messages[2]).toMatchObject({ role: 'card', card: { cardId: 'refreshed', status: 'pending' } });
    expect(primaryLabels(container)).toEqual(['Confirm']);
    const cards = collectElements(container, (element) => element.getAttribute('data-card-status') === 'pending');
    expect(cards).toHaveLength(2);
    expect(primaryLabels(cards[0])).toEqual(['Confirm']);
    expect(primaryLabels(cards[1])).toEqual([]);
  });

  test('shows the answer origin above its text after a workspace change', async () => {
    const fixture = scriptedChats();
    const { container } = await mountPanel(fixture.store, { typewriter: false });
    await showReply(fixture, 'Answer about the first project.');
    const origins = () => collectElements(container, (el) => el.hasAttribute('data-assistant-from-project'));
    expect(origins()).toHaveLength(0);
    expect(findButton(container, 'Carry into blueprint')).toBeDefined();

    await act(async () => { fixture.store.setCurrentWorkspace({ path: '/projects/second/', generation: 8 }); });
    const answer = collectElements(container, (el) => el.getAttribute('data-role') === 'assistant')[0];
    expect(answer.firstChild === origins()[0]).toBe(true);
    expect(answer.textContent).toBe('From project firstAnswer about the first project.');
    expect(collectElements(container, (el) => el.hasAttribute('data-assistant-project'))[0]?.textContent).toBe('second');
  });

  test.each(['en', 'zh'] as const)('carries the selection inside a reply, else the whole reply, and says when no blueprint took it (%s)', async locale => {
    const fixture = scriptedChats();
    const copy = PANEL_COPY[locale].carryIn;
    const { container } = await mountPanel(fixture.store, { typewriter: false, locale });
    await showReply(fixture, 'Keep **this** part.');
    for (const name of ['addEventListener', 'removeEventListener']) Reflect.deleteProperty(window, name);
    const button = findButton(container, copy.action)!;
    const [reply] = button.parentNode!.childNodes;
    const carry = (anchorNode: unknown, focusNode: unknown) => act(async () => {
      Object.assign(window, { getSelection: () => ({ anchorNode, focusNode, toString: () => 'this' }) });
      (propsOf(button).onClick as (event: object) => void)({ currentTarget: { previousElementSibling: reply } });
    });
    await carry(null, null);
    expect(container.textContent).toContain(copy.failed);
    const receive = vi.fn();
    subscribeBlueprintCarryIn(WORKSPACE, receive);
    await carry(reply.firstChild, reply);
    await carry(reply.firstChild, container);
    expect(receive.mock.calls).toEqual([['this'], ['Keep **this** part.']]);
    expect(container.textContent).toContain(copy.done);
    expect(container.textContent).not.toContain(copy.failed);
  });

  test('reports a confirmation transport failure and retries with the same card ID', async () => {
    const fixture = scriptedChats();
    fixture.confirmCard.mockRejectedValueOnce(new TypeError('Connection lost'))
      .mockResolvedValueOnce({ ok: true, data: { status: 'executed', receipt: { profile: 'eco' }, replayed: true } });
    const { container } = await mountPanel(fixture.store, { typewriter: false });
    await showReply(fixture, 'Here is a preview.', { type: 'card', session_id: 'session-1', card: PREVIEW });

    await clickButton(container, 'Confirm');
    const card = collectElements(container, (el) => el.getAttribute('data-card-status') === 'pending')[0];
    expect(card?.textContent).toContain('The confirmation result is unknown.');
    await clickButton(card, 'Confirm');
    expect(fixture.confirmCard.mock.calls).toEqual([[PREVIEW.cardId], [PREVIEW.cardId]]);
    expect(card.getAttribute('data-card-status')).toBe('executed');
    expect(card.textContent).not.toContain('The confirmation result is unknown.');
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
    expect(alert?.textContent).toContain('This message seems to contain a secret and was not sent.');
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

  test('shows the VibeBaton title and refreshes the custom persona when its profile loads', async () => {
    const profile = { name: 'Mira', avatar: 'robot', personality: 'warm_companion' } as const;
    let finishProfile!: (response: AssistantProfileResponse) => void;
    const fetchProfile = vi.fn<AssistantApiClient['fetchProfile']>(
      () => new Promise<AssistantProfileResponse>((resolve) => { finishProfile = resolve; }),
    );
    const store = createAssistantStore({ startChat: vi.fn<AssistantApiClient['startChat']>(), fetchProfile });
    const { container } = await mountPanel(store, { locale: 'zh' });
    const heading = () => collectElements(container, (element) => element.tagName === 'H2')[0];
    const avatars = () => collectElements(container, (element) =>
      element.attributes.role === 'img' && element.attributes['aria-label'] === '米拉');

    expect(heading()?.textContent).toBe('VibeBaton');
    expect(fetchProfile).toHaveBeenCalledExactlyOnceWith('zh');

    await act(async () => {
      finishProfile({ profile: { ...profile, name: '米拉' }, path_available: true, scope: 'local' });
      await Promise.resolve();
    });
    expect(heading()?.textContent).toBe('VibeBaton');
    expect(heading()?.getAttribute('title')).toBe('米拉');
    expect(avatars()).toHaveLength(1);
  });

  test('shows a short request id in the empty stage and preserves the complete run id on hover', async () => {
    const store = scriptedChats().store;
    const id = 'run-request-' + 'a'.repeat(58) + '71d30b';
    store.setCurrentWorkspace({ path: '/fixture', generation: 1 });
    store.setView({ run_id: id });
    const liveSnapshot = {
      run: { id, status: 'COMPLETED', repo_path: '/fixture' },
      milestones: [], tasks: [], quotas: [], events: [],
    };
    const { container } = await mountAssistant(createElement(AssistantPanel, { store, locale: 'zh', liveSnapshot }));
    const summary = collectElements(container, (el) => el.tagName === 'P' && el.getAttribute('title')?.includes(id) === true)[0];
    expect(summary.textContent).toBe('run-71d30b · 已完成');
    expect(store.getSnapshot().view.run_id).toBe(id);
    act(() => { store.newConversation('temporary'); });
    expect(container.textContent).not.toContain('71d30b');
    expect(collectElements(container, (el) => !!el.getAttribute('title')?.includes(id))).toHaveLength(0);
  });

  test('shows the matching run status and relative time only in the project empty stage', async () => {
    const store = scriptedChats().store;
    store.setCurrentWorkspace({ path: '/fixture', generation: 3 });
    store.setView({ run_id: 'run-fixture' });
    const lastUpdate = Date.now() / 1000 - 7200;
    const liveSnapshot = {
      run: { id: 'run-fixture', status: 'PAUSED', updated_at: lastUpdate, repo_path: '/fixture' },
      milestones: [], tasks: [], quotas: [], events: [{ kind: 'milestone_rejected', milestone_id: 'M3', created_at: lastUpdate }],
    };
    const { container } = await mountAssistant(createElement(AssistantPanel, { store, locale: 'zh', liveSnapshot }));
    expect(container.textContent).toMatch(/run-fixture · M3 已退回 · 2\s*小时前/);
    expect(container.textContent).toContain('M3 为何被退回');
    act(() => store.setView({ run_id: 'other-run' }));
    expect(container.textContent).not.toContain('M3');
    act(() => store.setView({ run_id: 'run-fixture' }));
    act(() => { store.newConversation('temporary'); });
    const stage = collectElements(container, (el) => el.className === 'assistant-empty-stage__intro')[0];
    expect(stage.textContent).not.toContain('M3');
    expect(stage.textContent).not.toContain('run-fixture');
  });

  test.each(MODE_PAIRS)(
    'switching from %s to %s starts a new conversation and updates the temporary marker',
    async (from, to) => {
      const fixture = scriptedChats();
      fixture.store.newConversation(from);
      const { container } = await mountPanel(fixture.store, { typewriter: false });
      await showReply(fixture, 'Answered.');
      expect(fixture.store.getSnapshot().messages).toHaveLength(2);

      const newConversation = vi.spyOn(fixture.store, 'newConversation');
      const copy = ASSISTANT_STRINGS.en.conversationMode;
      const markers = () => collectElements(container, (element) =>
        element.attributes['data-assistant-temporary'] === 'true');
      expect(markers().map((element) => element.textContent))
        .toEqual(from === 'temporary' ? [PANEL_COPY.en.temporaryBadge] : []);
      const switchLabel = (mode: ConversationMode) =>
        mode === 'temporary' ? PANEL_COPY.en.disableTemporary : PANEL_COPY.en.enableTemporary;
      const hintFor = (mode: ConversationMode) => mode === 'temporary' ? copy.temporaryHint : copy.projectHint;
      const describedBy = findButton(container, switchLabel(from))?.getAttribute('aria-describedby');
      const hint = () => collectElements(container, (el) => el.getAttribute('id') === describedBy)[0]?.textContent;
      expect(hint()).toBe(hintFor(from));

      await clickButton(container, switchLabel(from));

      expect(newConversation).toHaveBeenCalledExactlyOnceWith(to);
      expect(fixture.store.getSnapshot()).toMatchObject({ mode: to, sessionId: null, messages: [] });
      expect(findButton(container, switchLabel(to))?.getAttribute('aria-pressed')).toBe(String(to === 'temporary'));
      expect(markers().map((element) => element.textContent))
        .toEqual(to === 'temporary' ? [PANEL_COPY.en.temporaryBadge] : []);
      expect(hint()).toBe(hintFor(to));
      expect(collectElements(container, (el) => el.hasAttribute('data-assistant-empty-stage'))).toHaveLength(1);
      expect(primaryLabels(container)).toEqual(['Send']);
    },
  );

  test('disables the mode switch while an answer is generating', async () => {
    const { store } = scriptedChats();
    const { container } = await mountPanel(store);
    const { sending } = await startTurn(store, 'Keep going');
    const labels = [PANEL_COPY.en.enableTemporary];

    for (const label of labels) {
      expect(findButton(container, label)?.hasAttribute('disabled'), label).toBe(true);
    }

    await act(async () => { await store.stop(); await sending; });
    for (const label of labels) {
      expect(findButton(container, label)?.hasAttribute('disabled'), label).toBe(false);
    }
  });

  test('keeps the reading position as the transcript grows and jumps to the previous turn end', async () => {
    let dispatchResize: (() => void) | undefined;
    vi.stubGlobal('ResizeObserver', class ResizeObserver {
      constructor(readonly update: () => void) {}
      observe(target: TestElement) {
        if (target.className === 'assistant-panel__messages') dispatchResize = this.update;
      }
      disconnect() {}
    });

    const fixture = scriptedChats();
    const { container } = await mountPanel(fixture.store, { typewriter: false });
    for (const reply of ['One', 'Two', 'Three']) await showReply(fixture, reply);
    const viewport = collectElements(container, (el) => el.className === 'assistant-panel__viewport')[0];
    const elements = collectElements(container, (el) => el.getAttribute('data-turn-end') === 'true');
    const geometry = { scrollTop: 0, scrollHeight: 1100, clientHeight: 250 };
    Object.defineProperties(viewport, {
      scrollTop: {
        get: () => geometry.scrollTop,
        set: (top: number) => { geometry.scrollTop = Math.min(Math.max(top, 0), geometry.scrollHeight - geometry.clientHeight); },
      },
      scrollHeight: { get: () => geometry.scrollHeight },
      clientHeight: { get: () => geometry.clientHeight },
    });
    expect(elements).toHaveLength(3);
    elements.forEach((element, index) => {
      element.getBoundingClientRect = () => ({
        ...element.rect,
        bottom: viewport.rect.top + [300, 650, 1000][index] - geometry.scrollTop,
      });
    });

    await act(async () => { dispatchResize?.(); });
    expect(geometry.scrollTop).toBe(850);
    expect(findButton(container, ASSISTANT_STRINGS.en.toLatest)?.hasAttribute('inert')).toBe(true);

    await act(async () => {
      geometry.scrollTop = 450;
      viewport.dispatchEvent(new Event('scroll'));
    });
    expect(findButton(container, PANEL_COPY.en.previousTurn)?.hasAttribute('inert')).toBe(false);
    expect(findButton(container, ASSISTANT_STRINGS.en.toLatest)?.hasAttribute('inert')).toBe(false);

    await act(async () => {
      geometry.scrollHeight = 1300;
      dispatchResize?.();
    });
    expect(geometry.scrollTop).toBe(450);

    await clickButton(container, PANEL_COPY.en.previousTurn);
    expect(geometry.scrollTop).toBe(114);
    await clickButton(container, ASSISTANT_STRINGS.en.toLatest);
    expect(geometry.scrollTop).toBe(1050);
    await act(async () => {
      geometry.scrollHeight = 1450;
      dispatchResize?.();
    });
    expect(geometry.scrollTop).toBe(1200);
  });


  test('pauses the temporary toast during hover and restores the previous transcript on undo', async () => {
    vi.useFakeTimers();
    const fixture = scriptedChats();
    const { container, document } = await mountPanel(fixture.store, { typewriter: false });
    await showReply(fixture, 'An answer to keep.');
    await act(async () => { fixture.store.setDraft('Draft to keep'); });

    await clickButton(container, PANEL_COPY.en.enableTemporary);
    const toast = collectElements(container, (el) => el.className === 'assistant-panel__toast')[0];
    expect(toast.getAttribute('data-open')).toBe('true');
    expect(fixture.store.getSnapshot()).toMatchObject({ mode: 'temporary', messages: [], draft: '' });
    expect(container.textContent).toContain(PANEL_COPY.en.temporaryQuestions[0]);
    await act(async () => { vi.advanceTimersByTime(3000); });
    await act(async () => { (propsOf(toast).onMouseEnter as () => void)(); });
    await act(async () => { vi.advanceTimersByTime(5000); });
    expect(toast.getAttribute('data-open')).toBe('true');
    await act(async () => { (propsOf(toast).onMouseLeave as () => void)(); });
    await act(async () => { vi.advanceTimersByTime(500); });

    const undo = findButton(toast, PANEL_COPY.en.undo);
    assert(undo);
    undo.focus();
    await clickButton(toast, PANEL_COPY.en.undo);
    expect(fixture.store.getSnapshot()).toMatchObject({ mode: 'project', sessionId: 'session-1', draft: 'Draft to keep' });
    expect(container.textContent).toContain('An answer to keep.');
    expect(toast.hasAttribute('inert')).toBe(true);
    expect(document.activeElement).toBe(findButton(container, PANEL_COPY.en.enableTemporary));

    await clickButton(container, PANEL_COPY.en.enableTemporary);
    await act(async () => { vi.advanceTimersByTime(4000); });
    expect(toast.getAttribute('aria-hidden')).toBe('true');
    expect(toast.hasAttribute('inert')).toBe(true);
    expect(fixture.store.getSnapshot().mode).toBe('temporary');
  });

  test('offers up to three follow-up drafts and lets Tab accept the prediction without sending', async () => {
    const fixture = scriptedChats();
    const { container } = await mountPanel(fixture.store, { typewriter: false });
    const { sending } = await startTurn(fixture.store, 'What changed?');
    await act(async () => {
      fixture.turns[0].emit({
        type: 'done', session_id: 'session-1', text: 'The gate was updated.', stopped: false,
        tier: 'query_on_demand_stream', references: [], usage: null, reported_cost_usd: null,
        suggestions: ['Explain the gate', 'Show the diff', 'Check tests', 'Ignore fourth item'],
      });
      fixture.turns[0].finish();
      await sending;
    });
    const chips = collectElements(container, (el) => el.className === 'assistant-suggestion');
    expect(chips.map((el) => el.textContent)).toEqual(['↳ Explain the gate', '↳ Show the diff', '↳ Check tests']);

    const input = collectElements(container, (el) => el.tagName === 'TEXTAREA')[0];
    Object.assign(input, { selectionStart: 0, selectionEnd: 0 });
    const dispatchInput = (handler: string, event = {}) =>
      act(async () => { (propsOf(input)[handler] as (event: object) => void)({ currentTarget: input, ...event }); });
    const visible = () => input.getAttribute('data-assistant-ghost') === 'true';

    await dispatchInput('onFocus');
    expect(visible()).toBe(true);
    expect(input.getAttribute('placeholder')).toBe('');

    const preventDefault = vi.fn();
    await dispatchInput('onKeyDown', { key: 'Tab', shiftKey: true, preventDefault });
    expect(preventDefault).not.toHaveBeenCalled();
    expect(fixture.store.getSnapshot().draft).toBe('');

    await dispatchInput('onCompositionStart');
    expect(visible()).toBe(false);
    await dispatchInput('onKeyDown', { key: 'Enter', preventDefault });
    expect(preventDefault).not.toHaveBeenCalled();
    await dispatchInput('onCompositionEnd');
    expect(visible()).toBe(true);

    await dispatchInput('onKeyDown', { key: 'Tab', preventDefault });
    expect(preventDefault).toHaveBeenCalledOnce();
    expect(fixture.store.getSnapshot().draft).toBe('Explain the gate');
    expect(fixture.startChat).toHaveBeenCalledOnce();
    expect(visible()).toBe(false);

    await act(async () => { (propsOf(chips[1]).onClick as () => void)(); });
    expect(fixture.store.getSnapshot().draft).toBe('Show the diff');
    expect(fixture.startChat).toHaveBeenCalledOnce();
  });

  test('dismisses a visible prediction with Escape and hides it while selecting or blurred', async () => {
    const fixture = scriptedChats();
    const { container } = await mountPanel(fixture.store, { typewriter: false });
    const { sending } = await startTurn(fixture.store, 'Read this');
    await act(async () => {
      const turn = fixture.turns[0];
      turn.emit({ type: 'done', session_id: 'session-1', text: 'Read.',
        stopped: false, tier: 'query_on_demand_stream', references: [], usage: null, reported_cost_usd: null,
        suggestions: ['Read the tests'] });
      turn.finish();
      await sending;
      fixture.store.setDraft('Read');
    });
    const input = collectElements(container, (el) => el.tagName === 'TEXTAREA')[0];
    const visible = () => input.getAttribute('data-assistant-ghost') === 'true';
    const run = (eventName: string, extras = {}) =>
      act(async () => { (propsOf(input)[eventName] as (event: object) => void)({ currentTarget: input, ...extras }); });

    Object.assign(input, { selectionStart: 1, selectionEnd: 4 });
    await run('onFocus');
    expect(visible()).toBe(false);
    Object.assign(input, { selectionStart: 4, selectionEnd: 4 });
    await run('onSelect');
    expect(visible()).toBe(true);
    await run('onBlur');
    expect(visible()).toBe(false);
    await run('onFocus');
    expect(visible()).toBe(true);

    const stopPropagation = vi.fn();
    await run('onKeyDown', { key: 'Escape', preventDefault: vi.fn(), stopPropagation });
    expect(stopPropagation).toHaveBeenCalledOnce();
    expect(visible()).toBe(false);
    expect(input.getAttribute('placeholder')).toBe(PANEL_COPY.en.inputPlaceholder);
    expect(fixture.store.getSnapshot().draft).toBe('Read');
  });


  test.each(['project', 'temporary'] as const)('opens the current project drawer and adds memory in %s mode', async (mode) => {
    const { store, startChat } = scriptedChats();
    const copy = ASSISTANT_STRINGS.en;
    store.setCurrentWorkspace(WORKSPACE);
    if (mode === 'temporary') store.newConversation(mode);
    const text = 'Use one topic per commit';
    const item = {
      id: 'memory-1', content: text, created_at: '2026-12-07T10:00:00Z', updated_at: '2026-12-07T10:00:00Z',
      tags: [], source_session_id: null,
    };
    const read = vi.spyOn(assistantApi, 'fetchMemory').mockResolvedValue({
      items: [], used_chars: 0, limit_chars: 3000, skipped_count: 0, workspace: WORKSPACE,
    });
    vi.spyOn(assistantApi, 'fetchLogs').mockResolvedValue([]);
    const add = vi.spyOn(assistantApi, 'addMemory').mockResolvedValue({ item });
    const { container, document } = await mountPanel(store);
    const dialogs = () => collectElements(document.body, (element) => element.tagName === 'DIALOG');
    expect(dialogs()).toHaveLength(0);

    const memoryButton = findButton(container, copy.memoryDrawer.title);
    memoryButton?.focus(); // A real click focuses the button; the test DOM does not.
    await clickButton(container, copy.memoryDrawer.title);
    await act(async () => { await vi.dynamicImportSettled(); });
    expect(dialogs()).toHaveLength(1);
    const [drawer] = dialogs();
    expect(drawer.open).toBe(true);
    expect(drawer.textContent).toContain('Project first');
    const [draft] = collectElements(drawer, (element) => element.tagName === 'TEXTAREA');
    await act(async () => {
      (propsOf(draft).onChange as (event: object) => void)({ currentTarget: { value: text } });
    });
    read.mockResolvedValue({ items: [item], used_chars: text.length, limit_chars: 3000, skipped_count: 0, workspace: WORKSPACE });
    await clickButton(drawer, copy.memory.add);
    expect(add).toHaveBeenCalledExactlyOnceWith({ content: text }, WORKSPACE);
    expect(drawer.textContent).toContain(text);
    expect(store.getSnapshot()).toMatchObject({ mode, sessionId: null, messages: [] });
    expect(startChat).not.toHaveBeenCalled();

    const close = collectElements(drawer, (element) =>
      element.tagName === 'BUTTON' && element.attributes['aria-label'] === copy.memoryDrawer.close)[0];
    assert(close);
    await act(async () => { (propsOf(close).onClick as () => void)(); });
    expect(dialogs()).toHaveLength(0);
    expect(document.activeElement === memoryButton).toBe(true);
  });

  test('opens the memory drawer for repeated external requests without sending a message', async () => {
    const { store, startChat } = scriptedChats();
    vi.spyOn(assistantApi, 'fetchMemory').mockResolvedValue({
      items: [], used_chars: 0, limit_chars: 3000, skipped_count: 0, workspace: WORKSPACE,
    });
    vi.spyOn(assistantApi, 'fetchLogs').mockResolvedValue([]);
    const { document } = await mountPanel(store);
    expect(memoryDrawers(document)).toHaveLength(0);

    await act(async () => { openAssistantMemory(); });
    await act(async () => { await vi.dynamicImportSettled(); });

    expect(store.getSnapshot().open).toBe(true);
    const [drawer] = memoryDrawers(document);
    expect(drawer.open).toBe(true);
    expect(drawer.textContent).toContain(ASSISTANT_STRINGS.en.memoryDrawer.title);

    await act(async () => { openAssistantMemory(); });

    expect(memoryDrawers(document)).toEqual([drawer]);
    expect(startChat).not.toHaveBeenCalled();
  });

  test('opens a closed local assistant and consumes the memory request when its panel mounts', async () => {
    const { store } = scriptedChats();
    const client = {
      fetchWorkspaceInfo: vi.fn().mockResolvedValue(WORKSPACE),
      getConfig: vi.fn().mockRejectedValue(new Error('No model configured')),
      getModels: vi.fn().mockResolvedValue({ workspace: WORKSPACE, readiness: [] }),
    };
    vi.spyOn(assistantApi, 'fetchMemory').mockResolvedValue({
      items: [], used_chars: 0, limit_chars: 3000, skipped_count: 0, workspace: WORKSPACE,
    });
    const { document } = await mountAssistant(createElement(AssistantRoot, { store, client, locale: 'en' }));
    expect(store.getSnapshot().open).toBe(false);

    await act(async () => { openAssistantMemory(); });
    await act(async () => { await vi.dynamicImportSettled(); });

    expect(store.getSnapshot().open).toBe(true);
    expect(memoryDrawers(document)).toHaveLength(1);
    await act(async () => { store.setOpen(false); });
    await act(async () => { store.setOpen(true); });
    expect(memoryDrawers(document)).toHaveLength(0);
  });

  test('reports an unavailable memory landing when the demo assistant only offers the offline guide', async () => {
    const { store } = scriptedChats();
    const { document } = await mountAssistant(createElement(AssistantRoot, { store, locale: 'en' }));
    const notice = vi.fn();
    const navigate = vi.fn();
    setLandingNotifier(notice);
    setLandingNavigator(navigate);
    const unregister = registerOverlayLandings({
      openAssistantMemory, openGlossary: vi.fn(), openBriefing: vi.fn(), openInbox: vi.fn(),
    });
    const route = parseHash('#/lab?overlay=memory');
    try {
      await act(async () => { dispatchLanding(route, { local: false, onLab: true }); });

      expect(store.getSnapshot().open).toBe(false);
      expect(memoryDrawers(document)).toHaveLength(0);
      expect(notice).toHaveBeenCalledExactlyOnceWith({ route, locationId: 'overlay.memory', reason: 'needs_local' });
      expect(navigate).toHaveBeenCalledExactlyOnceWith({ view: 'lab' }, { replace: true, state: undefined });
    } finally {
      dispatchLanding({ view: 'none' }, { local: false, onLab: true });
      unregister();
      setLandingNavigator();
      setLandingNotifier();
    }
  });

  test('marks the thinking state as reduced when motion is reduced', async () => {
    const { store } = scriptedChats();
    const { container } = await mountPanel(store, { reducedMotion: true });
    const { sending } = await startTurn(store, 'Hello');

    const thinking = collectElements(container, (element) => element.attributes['data-thinking'] === 'true')[0];
    expect(thinking?.attributes['data-reduced-motion']).toBe('true');
    // The dots stay (still, by CSS) so the waiting state keeps its shape; they are decoration for readers.
    const dots = collectElements(thinking!, (element) => element.attributes['data-thinking-dots'] === 'true')[0];
    expect(dots?.attributes['aria-hidden']).toBe('true');

    await act(async () => {
      await store.stop();
      await sending;
    });
  });

  test('streams thinking in an expanded box during answering, auto-collapses on done, and stays toggleable', async () => {
    const { store, turns } = scriptedChats();
    store.setConnection(STREAM_CONNECTION);
    const { container } = await mountPanel(store, { typewriter: false });
    const { sending } = await startTurn(store, 'Explain why');

    const turn = turns[0];
    await act(async () => {
      turn.emit({
        type: 'status', session_id: 'session-1', phase: 'answering', channel: 'api',
        tier: 'query_on_demand_stream', provider: 'custom', model: 'fixture-model',
      });
      turn.emit({ type: 'thinking_delta', session_id: 'session-1', text: 'First step. ' });
      turn.emit({ type: 'thinking_delta', session_id: 'session-1', text: 'Second step.' });
    });

    const activeBox = collectElements(container, (el) => el.attributes['data-assistant-thinking-box'] === 'true')[0];
    assert(activeBox, 'Expected expanded thinking box while generating');
    expect(activeBox.attributes['data-expanded']).toBe('true');
    expect(activeBox.textContent).toContain('First step. Second step.');

    await act(async () => {
      turn.emit({ type: 'delta', session_id: 'session-1', text: 'Final answer.' });
      turn.emit({
        type: 'done', session_id: 'session-1', text: 'Final answer.', thinking: 'First step. Second step.',
        stopped: false, tier: 'query_on_demand_stream', references: [], usage: null, reported_cost_usd: null,
        workspace: WORKSPACE,
      });
      turn.finish();
      await sending;
    });

    const doneBox = collectElements(container, (el) => el.attributes['data-assistant-thinking-box'] === 'true')[0];
    assert(doneBox, 'Expected thinking box to remain attached to finished reply');
    expect(doneBox.attributes['data-expanded']).toBe('false');
    expect(collectElements(doneBox, (el) => el.attributes['data-assistant-thinking-body'] === 'true')).toHaveLength(0);
    expect(container.textContent).toContain('Final answer.');

    const toggle = collectElements(doneBox, (el) => el.attributes['data-assistant-thinking-toggle'] === 'true')[0];
    assert(toggle, 'Expected thinking toggle button');
    await act(async () => { (propsOf(toggle).onClick as () => void)(); });
    expect(doneBox.attributes['data-expanded']).toBe('true');
    expect(doneBox.textContent).toContain('First step. Second step.');

    await act(async () => { (propsOf(toggle).onClick as () => void)(); });
    expect(doneBox.attributes['data-expanded']).toBe('false');
  });
});

describe('AssistantReply', () => {
  test('types a reply out once; remounting it, as reopening the panel does, shows it in full', async () => {
    const { renderToStaticMarkup } = await import('react-dom/server');
    const { AssistantReply } = await import('./AssistantPanel');
    const text = 'First line of a long enough reply.\n\nSecond paragraph that the typewriter would reveal later.';
    const reply = { role: 'assistant', content: text };
    const first = renderToStaticMarkup(createElement(AssistantReply, { text, animate: true, replyKey: reply }));
    expect(first).not.toContain('Second paragraph');
    const again = renderToStaticMarkup(createElement(AssistantReply, { text, animate: true, replyKey: reply }));
    expect(again).toContain('Second paragraph');
  });

  test('offers takeover and convention recipes with state, mode and locale rules', async () => {
    const { EmptyStage } = await import('./EmptyStage');
    const { PANEL_COPY } = await import('./panelCopy');
    expect(PANEL_COPY.en.runRecipes).toHaveLength(3);
    expect(PANEL_COPY.zh.runRecipes).toHaveLength(3);
    for (const locale of ['en', 'zh'] as const) {
      expect(PANEL_COPY[locale].conventionsRecipe.startsWith(locale === 'zh' ? '梳理项目约定' : 'Check project conventions')).toBe(true);
      expect(PANEL_COPY[locale].takeoverRecipe).toBeTruthy();
    }
    for (const recipe of [...PANEL_COPY.en.runRecipes, PANEL_COPY.en.takeoverRecipe, PANEL_COPY.en.conventionsRecipe]) {
      expect(/^[\x20-\x7e]+$/.test(recipe)).toBe(true);
    }

    const picked: string[] = [];
    const snap = (status: string, id = 'run-123') => ({ run: { id, status }, milestones: [], tasks: [], quotas: [], events: [] });
    const stage = (locale: 'en' | 'zh', run: string | null, extra: Record<string, unknown> = {}) => createElement(EmptyStage, {
      locale, temporary: false, dimmed: false, run, disabled: false, onPick: (text: string) => { picked.push(text); }, ...extra,
    } as never);
    const { container: host, render } = await mount(stage('en', 'run-123'), {
      setup: ({ win }) => { Object.assign(win, { location: { hash: '' } }); },
    });
    const group = (label: string) => collectElements(host, (el) => el.attributes['aria-label'] === label)[0];
    const texts = (label: string) => collectElements(group(label), (el) => el.tagName === 'BUTTON').map((el) => el.textContent);
    const arrows = (items: readonly string[]) => items.map((item) => '↳ ' + item);
    const project = [...PANEL_COPY.en.projectQuestions, PANEL_COPY.en.conventionsRecipe];
    try {
      expect(texts(PANEL_COPY.en.quickPrompts)).toEqual(arrows(project));
      expect(texts(PANEL_COPY.en.quickPrompts)).toHaveLength(4);
      expect(texts(PANEL_COPY.en.runRecipesLabel)).toEqual(arrows(PANEL_COPY.en.runRecipes));
      expect(texts(PANEL_COPY.en.runRecipesLabel)).toHaveLength(3);
      const chips = collectElements(group(PANEL_COPY.en.runRecipesLabel), (el) => el.tagName === 'BUTTON');
      await act(async () => { (propsOf(chips[0]).onClick as () => void)(); });
      expect(picked).toEqual([PANEL_COPY.en.runRecipes[0]]);
      for (const status of ['FAILED', 'PAUSED', 'WAITING_HUMAN', 'HALTED', 'RUNNING', 'COMPLETED']) {
        await render(stage('en', 'run-123', { snapshot: snap(status) }));
        const handoff = ['FAILED', 'PAUSED', 'WAITING_HUMAN', 'HALTED'].includes(status);
        expect(texts(PANEL_COPY.en.runRecipesLabel)).toEqual(arrows(handoff ? [PANEL_COPY.en.takeoverRecipe, ...PANEL_COPY.en.runRecipes] : PANEL_COPY.en.runRecipes));
      }
      await render(stage('en', 'run-123', { snapshot: snap('FAILED') }));
      const takeoverChips = collectElements(group(PANEL_COPY.en.runRecipesLabel), (el) => el.tagName === 'BUTTON');
      expect(takeoverChips).toHaveLength(4);
      await act(async () => { (propsOf(takeoverChips[0]).onClick as () => void)(); });
      expect(picked.at(-1)).toBe(PANEL_COPY.en.takeoverRecipe);
      await render(stage('en', 'other-run', { snapshot: snap('FAILED') }));
      expect(texts(PANEL_COPY.en.runRecipesLabel)).toEqual(arrows(PANEL_COPY.en.runRecipes));
      await render(stage('zh', 'run-123'));
      expect(texts(PANEL_COPY.zh.runRecipesLabel)).toEqual(arrows(PANEL_COPY.zh.runRecipes));
      expect(texts(PANEL_COPY.zh.quickPrompts)).toEqual(arrows([...PANEL_COPY.zh.projectQuestions, PANEL_COPY.zh.conventionsRecipe]));
      await render(stage('en', 'run-123', { temporary: true }));
      expect(group(PANEL_COPY.en.runRecipesLabel)).toBeUndefined();
      expect(texts(PANEL_COPY.en.quickPrompts)).toEqual(arrows(PANEL_COPY.en.temporaryQuestions));
      await render(stage('en', null));
      expect(group(PANEL_COPY.en.runRecipesLabel)).toBeUndefined();
      expect(texts(PANEL_COPY.en.quickPrompts)).toEqual(arrows(project));
    } finally {
      unmountAll();
      vi.unstubAllGlobals();
    }
  });
});
