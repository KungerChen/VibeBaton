import { receiptCases } from './gateReceipt.testSupport';
import { act, Children, createElement, isValidElement, type ReactElement, type ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, assert, describe, expect, test, vi } from 'vitest';
import { ApiError, type GateLiveLog, type GateReceipt, type RelayTimelineResponse, type RunArtifactResponse } from '../../api/client';
import type { LiveOutputChunk } from '../../api/client';
import { MESSAGES } from '../../i18n/messages';
import { parseHash } from '../../lib/hashRoute';
import { dispatchLanding, setLandingNavigator, setLandingNotifier } from '../../lib/locationLanding';
import { collectElements, elements, findAncestor, mount, propsOf, unmountAll, type TestElement } from '../../testSupport/reactDom';
import type { LiveRunSnapshot } from '../../types/graph';
import {
  BottomDock,
  DEFAULT_DOCK_HEIGHT_PX,
  DOCK_HEIGHT_KEY,
  DOCK_OPEN_KEY,
  DOCK_TAB_KEY,
  LANDING_IDS,
  MAX_DOCK_HEIGHT_PX,
  MIN_DOCK_HEIGHT_PX,
  clampDockHeight,
  isDockMounted,
  modelCalls,
  type BottomDockProps,
} from './BottomDock';

function memoryStorage(initial: Record<string, string> = {}) {
  const values = new Map(Object.entries(initial));
  return {
    values,
    getItem: vi.fn((key: string) => values.get(key) ?? null),
    setItem: vi.fn((key: string, value: string) => { values.set(key, value); }),
  };
}

function useStorage(initial: Record<string, string> = {}) {
  const storage = memoryStorage(initial);
  vi.stubGlobal('window', { HTMLIFrameElement: class HTMLIFrameElement {}, localStorage: storage });
  return storage;
}

const copy = MESSAGES.en.guided.dock;
const relay = MESSAGES.en.guided.relay;

const snapshot: LiveRunSnapshot = {
  run: { id: 'run-abc123', status: 'RUNNING' },
  milestones: [], tasks: [], quotas: [],
  events: [
    { id: 1, kind: 'run_created', message: 'Run created in overnight mode', created_at: 100 },
    { id: 2, kind: 'role_invoked', actor: 'tactical_planner:sonnet', message: 'Invoking tactical_planner (claude_sub/sonnet)',
      payload_json: JSON.stringify({ artifact_key: 'plan_attempt_1' }), created_at: 101 },
    { id: 3, kind: 'role_invoked', actor: 'critical_executor:gpt-5@high', task_id: 'T1', milestone_id: 'M1',
      message: 'Invoking critical_executor (codex_sub/gpt-5@high)', payload: {}, created_at: 102 },
    { id: 4, kind: 'task_failed', task_id: 'T1', message: '测试失败', created_at: 103 },
  ],
};

function receipt(eventId: number, exitCode: number, extra: Partial<GateReceipt> = {}): GateReceipt {
  return { event_id: eventId, scope: 'task', target_id: 'T1', command: `npm test -- ${eventId}`, exit_code: exitCode,
    passed: exitCode === 0, duration_sec: 2.5, output_tail: `tail ${eventId}`, created_at: 100 + eventId, ...extra };
}

function props(extra: Partial<BottomDockProps> = {}): BottomDockProps {
  return { runId: 'run-abc123', snapshot, receipts: [], locale: 'en', loadArtifact: vi.fn(), ...extra };
}

function render(extra: Partial<BottomDockProps> = {}) {
  return renderToStaticMarkup(createElement(BottomDock, props(extra)));
}

afterEach(() => {
  unmountAll();
  dispatchLanding({ view: 'none' }, { local: true, onLab: false });
  setLandingNavigator();
  setLandingNotifier();
  vi.unstubAllGlobals();
});

describe('collapsed dock', () => {
  test.each(receiptCases)('%s receipt', (_, receipts, _state, flag) => {
    useStorage({ [DOCK_OPEN_KEY]: 'open', [DOCK_TAB_KEY]: 'gates' });
    const html = render({ receipts });
    expect(html.match(/data-passed="([^"]+)"/)?.[1]).toBe(flag);
  });
  test('is one line with the latest event and no tabs', () => {
    useStorage();
    const html = render();
    expect(html).toContain('data-dock-open="false"');
    expect(html).not.toContain('role="tablist"');
    expect(html).not.toContain('role="tabpanel"');
    const latest = /data-field="latest"[^>]*>([\s\S]*?)<\/p>/.exec(html)?.[1] ?? '';
    expect(latest).toContain(new Date(103000).toLocaleTimeString('en', { hour: '2-digit', minute: '2-digit', second: '2-digit' }));
    expect(latest).toContain('Task Failed');
    expect(latest).toContain('T1');
    expect(latest).toContain('Task execution failed');
    expect(latest).toContain('测试失败');
    expect(latest).not.toContain('Run Created');
    expect(html).toContain(`aria-expanded="false"`);
    expect(html).toContain(copy.expand);
  });

  test('the collapsed summary and tooltip expose an unrecognized event note in Chinese', () => {
    useStorage();
    const raw = 'Verification stopped after checking the configured files';
    const html = render({ locale: 'zh', snapshot: { ...snapshot, events: [
      { id: 5, kind: 'task_failed', message: raw, created_at: 105 },
    ] } });
    const latest = /<p class="bottom-dock__latest"[^>]*>[\s\S]*?<\/p>/.exec(html)?.[0] ?? '';
    expect(latest).toMatch(/title="[^"]*Verification stopped after checking the configured files/);
    expect(latest).toContain(new Date(105000).toLocaleTimeString('zh', { hour: '2-digit', minute: '2-digit', second: '2-digit' }));
    expect(latest).toContain('任务执行失败 · ' + raw);
    expect(latest).not.toContain('事件详情（英文原文）');
  });

  test('sign-off keeps the translated event on the status line and offers the source in the timeline', () => {
    useStorage({ [DOCK_OPEN_KEY]: 'open', [DOCK_TAB_KEY]: 'timeline' });
    const raw = 'Verification stopped after checking the configured files';
    const html = render({ signOff: true, locale: 'zh', snapshot: { ...snapshot, events: [
      { id: 5, kind: 'task_failed', message: raw, created_at: 105 },
    ] } });
    const latest = /<p class="bottom-dock__latest"[^>]*>[\s\S]*?<\/p>/.exec(html)?.[0] ?? '';
    expect(latest).toContain('任务执行失败');
    expect(latest).not.toContain(raw);
    expect(html).toContain(raw);
  });

  test('says there are no events yet, and shows the reconnect and loading states', () => {
    useStorage();
    const empty = render({ snapshot: { ...snapshot, events: [] } });
    expect(empty).toContain(copy.noEvents);
    expect(render({ reconnecting: true })).toContain(MESSAGES.en.inspector.reconnecting);
    expect(render({ syncStatus: 'loading' })).toContain(MESSAGES.en.inspector.runSyncing);
    expect(render({ syncStatus: 'error' })).toContain(MESSAGES.en.inspector.runSyncFailed);
    const synced = render({ syncStatus: 'synced' });
    expect(synced).not.toContain(MESSAGES.en.inspector.runSyncing);
    expect(synced).not.toContain(MESSAGES.en.inspector.reconnecting);
  });
});

describe('expanded dock', () => {
  test('offers Timeline, Terminal, Gates and Relay in that order and explains the 200-event timeline', () => {
    useStorage({ [DOCK_OPEN_KEY]: 'open' });
    const html = render();
    expect(html).toContain('data-dock-open="true"');
    expect(html).toContain('role="tablist"');
    const tabs = [...html.matchAll(/role="tab"[^>]*data-tab="([^"]+)"/g)].map((match) => match[1]);
    expect(tabs).toEqual(['timeline', 'terminal', 'gates', 'relay']);
    for (const label of Object.values(copy.tabs)) expect(html).toContain(label);
    const tabTag = (tab: string) => new RegExp(`<button[^>]*role="tab"[^>]*data-tab="${tab}"[^>]*>`).exec(html)?.[0] ?? '';
    expect(tabTag('timeline')).toContain('aria-selected="true"');
    expect(tabTag('gates')).toContain('aria-selected="false"');
    expect(html).toContain(copy.timelineLimit(200));
    expect(copy.timelineLimit(200)).toBe('Shows the latest 200 events only');
    expect(MESSAGES.zh.guided.dock.timelineLimit(200)).toBe('只显示最近 200 条事件');
    const order = [...html.matchAll(/data-event-id="(\d+)"/g)].map((match) => match[1]);
    expect(order).toEqual(['1', '2', '3', '4']);
    expect(html).toContain(MESSAGES.en.inspector.originalNote);
    expect(html).toContain('测试失败');
    // Even an empty timeline says how far it reaches.
    expect(render({ snapshot: { ...snapshot, events: [] } })).toContain(copy.timelineLimit(200));
  });

  test('the gates tab lists every receipt newest first; only exit code 0 passes', () => {
    useStorage({ [DOCK_OPEN_KEY]: 'open', [DOCK_TAB_KEY]: 'gates' });
    const html = render({ receipts: [receipt(10, 0), receipt(11, 1, { passed: true, scope: 'milestone', target_id: 'M1' })] });
    expect(html).toContain(copy.gatesNote);
    const rows = [...html.matchAll(/<li data-field="receipt" data-passed="(true|false)"[\s\S]*?<\/li>/g)];
    expect(rows.map((row) => row[1])).toEqual(['false', 'true']);
    expect(rows[0][0]).toContain('npm test -- 11');
    expect(rows[0][0]).toContain(relay.handoff.receiptFailed);
    expect(rows[0][0]).not.toContain(relay.handoff.receiptPassed);
    expect(rows[0][0]).toContain(relay.handoff.exitCode(1));
    expect(rows[0][0]).toContain(relay.handoff.scopes.milestone);
    expect(rows[0][0]).toContain('M1');
    expect(rows[0][0]).toContain('2.5s');
    // The newest receipt is auto-selected in the right detail pane, which renders its output tail.
    expect(html).toContain('tail 11');
    expect(rows[1][0]).toContain(relay.handoff.receiptPassed);
    // Right-aligned note sits in the tabs header and is linked via aria-describedby on the tabpanel.
    const noteMatch = /<p id="([^"]+)" class="bottom-dock__note"[^>]*>([^<]+)<\/p>/.exec(html);
    expect(noteMatch?.[2]).toBe(copy.gatesNote);
    expect(html).toContain(`aria-describedby="${noteMatch?.[1]}"`);
  });

  test('a startup failure names its reason instead of the exit code, while a normal 127 failure keeps it', () => {
    useStorage({ [DOCK_OPEN_KEY]: 'open', [DOCK_TAB_KEY]: 'gates' });
    const reason = 'FileNotFoundError: missing shell';
    const html = render({ receipts: [receipt(12, 127, { environment_error: reason }), receipt(13, 127)] });
    const rows = [...html.matchAll(/<li [^>]*data-field="receipt"[\s\S]*?<\/li>/g)].map((match) => match[0]);
    const environment = rows.find((row) => row.includes('npm test -- 12'));
    const failure = rows.find((row) => row.includes('npm test -- 13'));
    expect(environment).toContain(relay.handoff.couldNotRun(reason));
    expect(environment).not.toContain(relay.handoff.exitCode(127));
    expect(failure).toContain(relay.handoff.exitCode(127));
    expect(failure).not.toContain(relay.handoff.couldNotRun(reason));
  });

  test('no receipts, or an older server without them, says so in a neutral colour and never says passed', () => {
    useStorage({ [DOCK_OPEN_KEY]: 'open', [DOCK_TAB_KEY]: 'gates' });
    for (const receipts of [[], null] as const) {
      const html = render({ receipts: receipts === null ? [] : receipts });
      expect(html).toContain(relay.handoff.noReceipts);
      expect(html).not.toContain(relay.handoff.receiptPassed);
      expect(html).not.toContain('data-passed');
    }
    expect(render({ receipts: null, receiptsFailed: true })).toContain(copy.gatesFailed);
  });

  test('pins only open calls, pairs parallel tasks and retires superseded attempts', () => {
    useStorage({ [DOCK_OPEN_KEY]: 'open', [DOCK_TAB_KEY]: 'terminal' });
    const call = { kind: 'role_invoked', actor: 'critical_executor:gpt-5', milestone_id: 'M1' };
    const events = [
      { ...call, id: 1, task_id: 'T1' },
      { ...call, id: 2, task_id: 'T1' },
      { ...call, id: 3, task_id: 'T2' },
      { ...call, id: 4, task_id: 'T3' },
      { ...call, id: 5, task_id: 'T3', kind: 'role_completed' },
    ];
    const html = render({ locale: 'zh', snapshot: { ...snapshot, events } });
    expect(html).toContain('aria-label="2 条运行中"');
    expect([...html.matchAll(/data-call="(\d+)" data-running="true"/g)].map((m) => m[1])).toEqual(['3', '2']);
    expect(html.indexOf('data-call="2"')).toBeLessThan(html.indexOf('data-call="4"'));
    const ended = render({ snapshot: { ...snapshot, events, run: { ...snapshot.run, status: 'PAUSED' } } });
    expect(ended).not.toContain('data-running="true"');
  });

  test('the terminal tab lists each model call newest first and says what it covers', () => {
    useStorage({ [DOCK_OPEN_KEY]: 'open', [DOCK_TAB_KEY]: 'terminal' });
    expect(modelCalls(snapshot.events)).toEqual([
      { eventId: 3, artifactKey: null, role: 'critical_executor', model: 'gpt-5@high', scopeId: 'T1', at: 102 },
      { eventId: 2, artifactKey: 'plan_attempt_1', role: 'tactical_planner', model: 'sonnet', scopeId: null, at: 101 },
    ]);
    const html = render();
    expect(html).toContain(copy.terminalNote(200));
    const calls = [...html.matchAll(/data-call="(\d+)"/g)].map((match) => match[1]);
    expect(calls).toEqual(['3', '2']);
    expect(html).toContain('L2 Critical Executor');
    expect(html).toContain('gpt-5@high');
    expect(render({ snapshot: { ...snapshot, events: [snapshot.events[0]] } })).toContain(copy.noCalls);
  });
});

describe('dock interactions', () => {
  async function mountDock(extra: Partial<BottomDockProps> = {}) {
    const localStorage = (globalThis.window as unknown as { localStorage?: unknown } | undefined)?.localStorage;
    let view: ReactNode;
    let dockProps = props(extra);
    const renderBottomDock = (BottomDock as unknown as { type: (p: BottomDockProps) => ReactNode }).type;
    function Probe() { view = renderBottomDock(dockProps); return null; }
    const { render } = await mount(createElement(Probe), {
      setup: ({ win }) => { if (localStorage) Object.assign(win, { localStorage }); },
    });
    const find = (predicate: (node: ReactElement<Record<string, unknown>>) => boolean) => {
      const node = elements(view).find(predicate);
      assert(node, 'Expected a matching dock element');
      return node;
    };
    const click = async (node: ReactElement<Record<string, unknown>>) => {
      await act(async () => { (node.props.onClick as () => void)(); });
    };
    const text = () => renderToStaticMarkup(createElement('div', null, view));
    const rerender = async (next: Partial<BottomDockProps>) => {
      dockProps = { ...dockProps, ...next };
      await render(createElement(Probe));
    };
    return { find, click, text, rerender };
  }

  test.each([
    ['{"verdict":"PASS","summary":"**Checks passed**"}', '<strong>Checks passed</strong>', '  &quot;verdict&quot;: &quot;PASS&quot;'],
    ['["first","second"]', '', '  &quot;second&quot;'],
    ['{"summary":" ","result":"**Fallback summary**"}', '<strong>Fallback summary</strong>', '  &quot;result&quot;:'],
  ])('formats JSON artifacts and Markdown prompts, and can return both to raw text', async (output, summary, indentedJson) => {
    useStorage({ [DOCK_OPEN_KEY]: 'open', [DOCK_TAB_KEY]: 'terminal' });
    const prompt = '## Instructions\n\n- One step\n\n<img src=x onerror=alert(1)> [bad](javascript:alert(1))';
    const artifact: RunArtifactResponse = { run_id: 'run-abc123', artifact_key: 'plan_attempt_1',
      output: { text: output, truncated: false, bytes: output.length },
      prompt: { text: prompt, truncated: false, bytes: prompt.length } };
    const dock = await mountDock({ loadArtifact: vi.fn().mockResolvedValue(artifact) });
    await dock.click(dock.find((node) => node.props['data-call'] === 2));

    const formatted = dock.text();
    expect(formatted.match(/data-artifact-view="markdown"/g)).toHaveLength(2);
    expect(formatted).toMatch(/<pre><code>[\s\S]*?<\/code><\/pre>/);
    expect(formatted.replace(/<span data-code="\w+">([\s\S]*?)<\/span>/g, '$1')).toContain('\n' + indentedJson);
    if (summary) expect(formatted).toContain(summary);
    expect(formatted).toContain('<h2>Instructions</h2>');
    expect(formatted).toContain('<li>One step</li>');
    expect(formatted).toContain('&lt;img src=x onerror=alert(1)&gt;');
    expect(formatted).not.toMatch(/<img|href="javascript:/);
    expect(formatted.match(/aria-label="Output display mode"/g)).toHaveLength(2);
    await dock.click(dock.find((node) => node.type === 'button' && node.props.children === 'Raw'));
    expect(dock.text().match(/<pre[^>]*data-artifact-view="raw"/g)).toHaveLength(2);
    expect(dock.text()).toContain('## Instructions');
    expect(dock.text()).toContain(output.replaceAll('"', '&quot;'));
    await dock.click(dock.find((node) => node.type === 'button' && node.props.children === 'Formatted'));
    expect(dock.text()).toContain('<h2>Instructions</h2>');
  });

  test('only the user\'s own expand and tab choice are stored; collapsed and Timeline by default', async () => {
    const storage = useStorage();
    const dock = await mountDock();
    expect(dock.find((node) => node.props.className === 'bottom-dock__toggle').props['aria-expanded']).toBe(false);
    expect(storage.setItem).not.toHaveBeenCalled();
    await dock.click(dock.find((node) => node.props.className === 'bottom-dock__toggle'));
    expect(storage.setItem).toHaveBeenCalledWith(DOCK_OPEN_KEY, 'open');
    expect(dock.find((node) => node.props['data-tab'] === 'timeline' && node.props.role === 'tab').props['aria-selected']).toBe(true);
    await dock.click(dock.find((node) => node.props['data-tab'] === 'gates' && node.props.role === 'tab'));
    expect(storage.setItem).toHaveBeenLastCalledWith(DOCK_TAB_KEY, 'gates');
    expect(storage.setItem).toHaveBeenCalledTimes(2);
    expect(dock.find((node) => node.props.role === 'tabpanel').props['data-tab']).toBe('gates');
    await dock.click(dock.find((node) => node.props.className === 'bottom-dock__toggle'));
    expect(storage.values.get(DOCK_OPEN_KEY)).toBe('closed');
  });

  test('loads the Relay tab on selection and refreshes it when the latest event or run status changes', async () => {
    useStorage();
    const emptyTimeline: RelayTimelineResponse = { run_id: 'run-abc123', calls: 0, lanes: [], range: null };
    let finishFirst!: (value: RelayTimelineResponse) => void;
    const first = new Promise<RelayTimelineResponse>((resolve) => { finishFirst = resolve; });
    const loadRelayTimeline = vi.fn<() => Promise<RelayTimelineResponse>>()
      .mockReturnValueOnce(first)
      .mockRejectedValueOnce(new Error('Read failed'))
      .mockResolvedValue(emptyTimeline);
    const dock = await mountDock({ loadRelayTimeline });
    const toggle = () => dock.find((node) => node.props.className === 'bottom-dock__toggle');
    const tab = (name: string) => dock.find((node) => node.props.role === 'tab' && node.props['data-tab'] === name);

    expect(toggle().props['aria-expanded']).toBe(false);
    expect(loadRelayTimeline).not.toHaveBeenCalled();
    await dock.click(toggle());
    expect(tab('timeline').props['aria-selected']).toBe(true);
    expect(loadRelayTimeline).not.toHaveBeenCalled();
    await dock.click(tab('relay'));
    expect(loadRelayTimeline).toHaveBeenCalledOnce();
    expect(dock.text()).toContain(copy.relayNote);
    expect(dock.text()).toContain(relay.handoff.loading);
    await act(async () => finishFirst(emptyTimeline));
    expect(dock.text()).toContain(copy.noCalls);

    await dock.rerender({ snapshot: { ...snapshot, events: [...snapshot.events] } });
    expect(loadRelayTimeline).toHaveBeenCalledOnce();
    const events = [...snapshot.events, { id: 5, kind: 'task_progress' }];
    await dock.rerender({ snapshot: { ...snapshot, events } });
    expect(loadRelayTimeline).toHaveBeenCalledTimes(2);
    expect(dock.text()).toContain(copy.relayFailed);
    await dock.rerender({ snapshot: { ...snapshot, events, run: { ...snapshot.run, status: 'PAUSED' } } });
    expect(loadRelayTimeline).toHaveBeenCalledTimes(3);
    expect(dock.text()).toContain(copy.noCalls);

    await dock.click(toggle());
    await dock.rerender({ snapshot });
    expect(loadRelayTimeline).toHaveBeenCalledTimes(3);
  });

  test('a call without an artifact key, a 404 and a missing part all read "Not recorded"; a cut text says so', async () => {
    useStorage({ [DOCK_OPEN_KEY]: 'open', [DOCK_TAB_KEY]: 'terminal' });
    const artifact: RunArtifactResponse = { run_id: 'run-abc123', artifact_key: 'plan_attempt_1',
      prompt: null, output: { text: 'The plan output', truncated: true, bytes: 900000 } };
    const missing = vi.fn<(key: string) => Promise<RunArtifactResponse>>().mockRejectedValue(new ApiError(404, 'not found'));
    let dock = await mountDock({ loadArtifact: missing });
    const call = (id: number) => dock.find((node) => node.props['data-call'] === id);

    await dock.click(call(3));
    expect(missing).not.toHaveBeenCalled();
    expect(dock.text()).toContain(relay.notRecorded);

    await dock.click(call(2));
    expect(missing).toHaveBeenCalledWith('plan_attempt_1');
    expect(dock.text()).toContain(relay.notRecorded);
    expect(dock.text()).not.toContain('not found');
    unmountAll();
    const found = vi.fn<(key: string) => Promise<RunArtifactResponse>>().mockResolvedValue(artifact);
    dock = await mountDock({ loadArtifact: found });
    await dock.click(call(2));
    expect(found).toHaveBeenCalledWith('plan_attempt_1');
    const html = dock.text();
    expect(html).toContain('The plan output');
    expect(html).toContain(relay.handoff.truncated);
    expect(html).toContain(copy.output);
    expect(html).toContain(copy.prompt);
    // The prompt was not saved for this call.
    expect(html).toContain(relay.notRecorded);
  });

  test('opening a call again reads its output once the call has saved it', async () => {
    useStorage({ [DOCK_OPEN_KEY]: 'open', [DOCK_TAB_KEY]: 'terminal' });
    const prompt = { text: 'Build it', truncated: false, bytes: 8 };
    const loadArtifact = vi.fn<(key: string) => Promise<RunArtifactResponse>>()
      .mockResolvedValueOnce({ run_id: 'run-abc123', artifact_key: 'plan_attempt_1', prompt, output: null })
      .mockResolvedValue({ run_id: 'run-abc123', artifact_key: 'plan_attempt_1', prompt,
        output: { text: 'Saved reply', truncated: false, bytes: 11 } });
    const dock = await mountDock({ loadArtifact });
    const call = () => dock.find((node) => node.props['data-call'] === 2);

    await dock.click(call());
    expect(dock.text()).toContain(relay.notRecorded);
    await dock.click(call());
    expect(loadArtifact).toHaveBeenCalledTimes(2);
    expect(dock.text()).toContain('Saved reply');
    await dock.click(call());
    expect(loadArtifact).toHaveBeenCalledTimes(2);
  });

  async function renderDock(stored: Record<string, string>, extra: Partial<BottomDockProps> = {}) {
    const storage = memoryStorage(stored);
    let dockProps = props(extra);
    const { container, render } = await mount(createElement(BottomDock, dockProps), {
      innerHeight: 0,
      setup: ({ win }) => { Object.assign(win, { localStorage: storage }); },
    });
    const rerender = async (next: Partial<BottomDockProps>) => {
      dockProps = { ...dockProps, ...next };
      await render(createElement(BottomDock, dockProps));
    };
    const one = (predicate: (el: TestElement) => boolean) => {
      const node = collectElements(container, predicate)[0];
      assert(node, 'Expected a matching dock element');
      return node;
    };
    return { container, rerender, one, storage };
  }

  test('the timeline follows new events only while the user is at its bottom, and reopens at the bottom', async () => {
    const dock = await renderDock({ [DOCK_OPEN_KEY]: 'open', [DOCK_TAB_KEY]: 'timeline' });
    let events = snapshot.events;
    const push = async (id: number) => {
      events = [...events, { id, kind: 'task_progress', created_at: 100 + id }];
      await dock.rerender({ snapshot: { ...snapshot, events } });
    };
    type Scrollable = TestElement & { scrollTop: number; scrollHeight: number; clientHeight: number };
    const scroll = (list: Scrollable, scrollTop: number) => {
      list.scrollTop = scrollTop;
      act(() => { (propsOf(list).onScroll as (event: { currentTarget: Scrollable }) => void)({ currentTarget: list }); });
    };
    const timeline = () => dock.one((el) => el.tagName === 'OL') as Scrollable;

    const list = Object.assign(timeline(), { scrollHeight: 1000, clientHeight: 200, scrollTop: 800 });
    // Scrolled up to read an older event: new events leave the position alone.
    scroll(list, 300);
    list.scrollHeight = 1100;
    await push(5);
    expect(list.scrollTop).toBe(300);
    // Back within a few lines of the bottom: the newest event is followed again.
    scroll(list, 880);
    list.scrollHeight = 1200;
    await push(6);
    expect(list.scrollTop).toBe(1200);

    // Collapsing and reopening starts at the newest event even after scrolling up.
    scroll(list, 100);
    const toggle = () => dock.one((el) => el.className === 'bottom-dock__toggle');
    await act(async () => { (propsOf(toggle()).onClick as () => void)(); });
    await act(async () => { (propsOf(toggle()).onClick as () => void)(); });
    const reopened = Object.assign(timeline(), { scrollHeight: 1300, clientHeight: 200, scrollTop: 0 });
    await push(7);
    expect(reopened.scrollTop).toBe(1300);
  });

  test('counts events by ID while scrolled up, past the event limit, and starts over on return, reopening or another run', async () => {
    /** The latest 200 events, the newest being `last`. */
    const page = (last: number) => ({ ...snapshot,
      events: Array.from({ length: 200 }, (_, index) => ({ id: last - 199 + index, kind: 'task_progress' })) });
    const dock = await renderDock({ [DOCK_OPEN_KEY]: 'open' }, { snapshot: page(200) });
    const show = (last: number, extra: Partial<BottomDockProps> = {}) => dock.rerender({ snapshot: page(last), ...extra });
    type Scrollable = TestElement & { scrollTop: number; scrollHeight: number; clientHeight: number };
    const list = () => dock.one((el) => el.tagName === 'OL') as Scrollable;
    const scroll = (scrollTop: number) => {
      const target = Object.assign(list(), { scrollHeight: 1000, clientHeight: 200, scrollTop });
      act(() => { (propsOf(target).onScroll as (event: { currentTarget: Scrollable }) => void)({ currentTarget: target }); });
    };
    const button = () => collectElements(dock.container, (el) => el.className === 'bottom-dock__unread')[0];
    const press = (el: TestElement) => act(async () => { (propsOf(el).onClick as () => void)(); });

    scroll(760);
    expect(button()).toBeUndefined();
    scroll(759);
    expect(button().textContent).toBe('↓ 0');
    // The list stays at 200 events while its oldest are dropped; reading the same events again adds nothing.
    await show(203);
    await show(203);
    expect(button().textContent).toBe('↓ 3');
    expect(button().getAttribute('aria-label')).toBe(copy.newestEvent(3));
    await show(353);
    await show(503);
    expect(button().textContent).toBe('↓ 303');
    expect(list().scrollTop).toBe(759);
    expect(dock.container.ownerDocument.activeElement).not.toBe(list());

    await press(button());
    expect(list().scrollTop).toBe(1000);
    expect(button()).toBeUndefined();
    expect(dock.container.ownerDocument.activeElement).toBe(list());
    await show(504);
    expect(button()).toBeUndefined();

    const tab = (name: string) => dock.one((el) => el.getAttribute('role') === 'tab' && el.getAttribute('data-tab') === name);
    const toggle = () => dock.one((el) => el.className === 'bottom-dock__toggle');
    for (const leave of [
      async () => { await press(tab('gates')); await press(tab('timeline')); },
      async () => { await press(toggle()); await press(toggle()); },
      () => show(505, { runId: 'run-other' }),
    ]) {
      scroll(100);
      expect(button()).toBeTruthy();
      await leave();
      expect(button()).toBeUndefined();
    }
  });

  test('shows the action it is given; a disabled one stays focusable, says why and does nothing', async () => {
    const onAct = vi.fn();
    const dock = await renderDock({}, { action: { label: 'Go', primary: true, onAct } });
    const button = () => dock.one((el) => el.className === 'bottom-dock__action');
    const press = () => act(async () => { (propsOf(button()).onClick as () => void)(); });
    await press();
    expect(onAct).toHaveBeenCalledOnce();
    expect(propsOf(button())['data-primary']).toBe('true');

    await dock.rerender({ action: { label: 'Go', primary: false, disabledReason: 'Not yet', onAct } });
    await press();
    expect(onAct).toHaveBeenCalledOnce();
    expect(propsOf(button())).toMatchObject({ 'aria-disabled': true, title: 'Not yet' });
    expect(propsOf(button()).disabled).toBeUndefined();
    expect(propsOf(button())['data-primary']).toBeUndefined();
    const reasonId = propsOf(button())['aria-describedby'];
    expect(dock.one((el) => propsOf(el).id === reasonId).textContent).toBe('Not yet');

    await dock.rerender({ action: null });
    expect(collectElements(dock.container, (el) => el.className === 'bottom-dock__action')).toEqual([]);
  });

  test('a new snapshot does not reformat the output and prompt already on screen', async () => {
    const output = '{"verdict":"PASS","summary":"Checks passed"}';
    const artifact: RunArtifactResponse = { run_id: 'run-abc123', artifact_key: 'plan_attempt_1',
      output: { text: output, truncated: false, bytes: output.length },
      prompt: { text: '{"step":1}', truncated: false, bytes: 10 } };
    const dock = await renderDock({ [DOCK_OPEN_KEY]: 'open', [DOCK_TAB_KEY]: 'terminal' },
      { loadArtifact: vi.fn().mockResolvedValue(artifact) });
    const call = dock.one((el) => el.getAttribute('data-call') === '2');
    await act(async () => { (propsOf(call).onClick as () => void)(); });
    expect(dock.container.textContent).toContain('Checks passed');

    const stringify = vi.spyOn(JSON, 'stringify');
    try {
      await dock.rerender({ snapshot: { ...snapshot, events: [...snapshot.events, { id: 5, kind: 'task_progress' }] } });
      expect(stringify.mock.calls.filter((args) => args[2] === 2)).toEqual([]);
    } finally {
      stringify.mockRestore();
    }
    expect(dock.container.textContent).toContain('Checks passed');
  });

  test.each(['toString', 'constructor', '__proto__'])('fetches and renders artifacts with prototype-colliding key %s without crashing', async (protoKey) => {
    useStorage({ [DOCK_OPEN_KEY]: 'open', [DOCK_TAB_KEY]: 'terminal' });
    let resolveArtifact!: (value: RunArtifactResponse) => void;
    const loadArtifact = vi.fn(() => new Promise<RunArtifactResponse>((resolve) => { resolveArtifact = resolve; }));
    const protoSnapshot: LiveRunSnapshot = {
      ...snapshot,
      events: [
        { id: 10, kind: 'role_invoked', actor: 'tactical_planner:sonnet', message: 'Invoking tactical_planner',
          payload: { artifact_key: protoKey }, created_at: 200 },
      ],
    };
    const dock = await mountDock({ snapshot: protoSnapshot, loadArtifact });
    await dock.click(dock.find((node) => node.props['data-call'] === 10));
    expect(loadArtifact).toHaveBeenCalledWith(protoKey);
    expect(dock.text()).toContain(relay.handoff.loading);

    await act(async () => resolveArtifact({
      run_id: 'run-abc123',
      artifact_key: protoKey,
      prompt: { text: `Prompt for ${protoKey}`, truncated: false, bytes: 20 },
      output: { text: `Output for ${protoKey}`, truncated: false, bytes: 20 },
    }));
    expect(dock.text()).toContain(`Output for ${protoKey}`);
    expect(dock.text()).toContain(`Prompt for ${protoKey}`);
  });

  test('a landing waits for the dock to mount, then opens and highlights the requested tab', async () => {
    const navigate = vi.fn();
    const note = vi.fn();
    setLandingNavigator(navigate);
    setLandingNotifier(note);
    expect(isDockMounted()).toBe(false);

    const route = parseHash('#/run/run-abc123/build?dock=gates');
    const cancel = dispatchLanding(route, { local: true, onLab: false });
    try {
      expect(note).not.toHaveBeenCalled();
      expect(navigate).not.toHaveBeenCalled();

      const dock = await renderDock({});
      const tab = dock.one((el) => el.className === 'bottom-dock__tab' && el.getAttribute('data-tab') === 'gates');
      expect(tab.getAttribute('aria-selected')).toBe('true');
      expect(tab.attributes['data-location-highlight']).toBe('true');
      expect(note).not.toHaveBeenCalled();
      expect(navigate).toHaveBeenCalledOnce();
      expect(navigate.mock.calls[0][0]).toEqual({ view: 'run', runId: 'run-abc123', stage: 'build' });
    } finally {
      cancel?.();
    }
  });

  test('a landing on an already open dock selects and highlights the requested tab', async () => {
    const dock = await renderDock({ [DOCK_OPEN_KEY]: 'open', [DOCK_TAB_KEY]: 'timeline' });
    const navigate = vi.fn();
    const note = vi.fn();
    setLandingNavigator(navigate);
    setLandingNotifier(note);

    await act(async () => {
      dispatchLanding(parseHash('#/run/run-abc123/signoff?dock=relay'), { local: true, onLab: false });
    });

    const tab = dock.one((el) => el.className === 'bottom-dock__tab' && el.getAttribute('data-tab') === 'relay');
    expect(tab.getAttribute('aria-selected')).toBe('true');
    expect(tab.attributes['data-location-highlight']).toBe('true');
    expect(note).not.toHaveBeenCalled();
    expect(navigate).toHaveBeenCalledOnce();
    expect(navigate.mock.calls[0][0]).toEqual({ view: 'run', runId: 'run-abc123', stage: 'signoff' });
  });

  test("a landing for another run waits for that run's dock and leaves this one untouched", async () => {
    const dock = await renderDock({ [DOCK_OPEN_KEY]: 'open', [DOCK_TAB_KEY]: 'timeline' });
    const navigate = vi.fn();
    const note = vi.fn();
    setLandingNavigator(navigate);
    setLandingNotifier(note);
    const tab = (target: Awaited<ReturnType<typeof renderDock>>, name: string) =>
      target.one((el) => el.className === 'bottom-dock__tab' && el.getAttribute('data-tab') === name);

    await act(async () => {
      dispatchLanding(parseHash('#/run/run-other/build?dock=gates'), { local: true, onLab: false });
    });

    // This dock belongs to run-abc123: run-other's request must not select Gates or store choices here.
    expect(dock.storage.setItem).not.toHaveBeenCalled();
    expect(tab(dock, 'gates').getAttribute('aria-selected')).toBe('false');
    expect(tab(dock, 'gates').attributes['data-location-highlight']).toBeUndefined();
    expect(navigate).not.toHaveBeenCalled();
    expect(note).not.toHaveBeenCalled();

    // The requested run's dock mounts and completes the still-pending landing.
    unmountAll();
    const next = await renderDock({}, {
      runId: 'run-other',
      snapshot: { ...snapshot, run: { id: 'run-other', status: 'RUNNING' } },
    });
    expect(tab(next, 'gates').getAttribute('aria-selected')).toBe('true');
    expect(tab(next, 'gates').attributes['data-location-highlight']).toBe('true');
    expect(next.storage.values.get(DOCK_OPEN_KEY)).toBe('open');
    expect(next.storage.values.get(DOCK_TAB_KEY)).toBe('gates');
    expect(note).not.toHaveBeenCalled();
    expect(navigate).toHaveBeenCalledOnce();
    expect(navigate.mock.calls[0][0]).toEqual({ view: 'run', runId: 'run-other', stage: 'build' });
  });

  test('a landing with no dock mounted stays pending without writing dock preferences', () => {
    const storage = useStorage();
    const navigate = vi.fn();
    const note = vi.fn();
    setLandingNavigator(navigate);
    setLandingNotifier(note);
    expect(isDockMounted()).toBe(false);

    const cancel = dispatchLanding(parseHash('#/run/run-abc123/build?dock=gates'), { local: true, onLab: false });
    try {
      expect(storage.setItem).not.toHaveBeenCalled();
      expect(navigate).not.toHaveBeenCalled();
      expect(note).not.toHaveBeenCalled();
    } finally {
      cancel?.();
    }
    // Cancelling the request leaves the collapsed Timeline choice exactly as the user left it.
    expect(storage.setItem).not.toHaveBeenCalled();
  });

  test('an unmounted dock leaves a landing pending without writing preferences', async () => {
    const dock = await renderDock({ [DOCK_OPEN_KEY]: 'open' });
    unmountAll();
    const navigate = vi.fn();
    const note = vi.fn();
    setLandingNavigator(navigate);
    setLandingNotifier(note);

    act(() => {
      dispatchLanding(parseHash('#/run/run-abc123/build?dock=relay'), { local: true, onLab: false });
    });

    expect(dock.storage.setItem).not.toHaveBeenCalled();
    expect(navigate).not.toHaveBeenCalled();
    expect(note).not.toHaveBeenCalled();
  });

  describe('live output of a running call', () => {
    afterEach(() => { vi.useRealTimers(); });

    const live = MESSAGES.en.guided.liveOutput;
    const savedReply: RunArtifactResponse = { run_id: 'run-abc123', artifact_key: 'plan_attempt_1',
      output: { text: 'Saved reply', truncated: false, bytes: 11 }, prompt: null };

    function liveChunk(text: string, offset: number, extra: Partial<LiveOutputChunk> = {}): LiveOutputChunk {
      return {
        call: { id: 2, artifact_key: 'plan_attempt_1', role: 'tactical_planner', model: 'sonnet', task_id: null,
          milestone_id: null, started_at: 101 },
        running: true, available: true, offset, text, eof: true, reset: false, capped: false, ...extra,
      };
    }

    /** A dock on the Terminal tab whose live answers the test hands out one by one. */
    async function liveDock(extra: Partial<BottomDockProps> = {}) {
      vi.useFakeTimers();
      const waiting: { resolve(value: LiveOutputChunk): void; reject(reason: Error): void }[] = [];
      const loadLiveOutput = vi.fn((_call: number, _offset: number, _raw: boolean) =>
        new Promise<LiveOutputChunk>((resolve, reject) => { waiting.push({ resolve, reject }); }));
      const loadArtifact = vi.fn().mockResolvedValue(savedReply);
      const dock = await renderDock({ [DOCK_OPEN_KEY]: 'open', [DOCK_TAB_KEY]: 'terminal' },
        { loadArtifact, loadLiveOutput, ...extra });
      const all = (predicate: (el: TestElement) => boolean) => collectElements(dock.container, predicate);
      const press = async (el: TestElement) => { await act(async () => { (propsOf(el).onClick as () => void)(); }); };
      return {
        ...dock, loadLiveOutput, loadArtifact, press,
        open: (eventId: number) => press(dock.one((el) => el.getAttribute('data-call') === String(eventId))),
        row: (eventId: number) => dock.one((el) => el.getAttribute('data-call') === String(eventId)),
        async answer(value: LiveOutputChunk | Error) {
          const next = waiting.shift();
          assert(next, 'Expected a live request on its way');
          await act(async () => { if (value instanceof Error) next.reject(value); else next.resolve(value); });
        },
        tick: (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms); }),
        artifact: () => dock.one((el) => el.getAttribute('data-field') === 'artifact'),
        liveView: () => all((el) => el.getAttribute('data-field') === 'live-output')[0],
        liveText: () => all((el) => el.getAttribute('data-field') === 'live-output-text')[0],
        tabs: () => all((el) => el.getAttribute('role') === 'tab').map((el) => el.getAttribute('data-tab')),
      };
    }

    test('opening a running call follows its output inside the Terminal panel and reads no saved output', async () => {
      const dock = await liveDock();
      expect(dock.loadLiveOutput).not.toHaveBeenCalled();

      await dock.open(2);
      expect(dock.loadLiveOutput.mock.calls).toEqual([[2, 0, false]]);
      expect(dock.row(2).getAttribute('aria-pressed')).toBe('true');
      expect(dock.artifact().textContent).toBe(relay.handoff.loading);
      expect(dock.liveView()).toBeUndefined();

      // The call runs: the view takes over and reads the call itself, every two seconds.
      await dock.answer(liveChunk('thinking\n', 9));
      expect(dock.loadLiveOutput.mock.calls.at(-1)).toEqual([2, 0, false]);
      await dock.answer(liveChunk('thinking\n', 9));
      const view = dock.liveView();
      assert(view, 'Expected the live output');
      expect(view.getAttribute('data-mode')).toBe('call');
      expect(dock.liveText()?.textContent).toBe('thinking\n');
      // It sits in the output area of the Terminal tab's own panel, beside the list of calls.
      expect(dock.artifact().contains(view)).toBe(true);
      const panel = findAncestor(view, (el) => el.getAttribute('role') === 'tabpanel');
      expect(panel?.getAttribute('data-tab')).toBe('terminal');
      expect(dock.container.contains(dock.row(2))).toBe(true);

      await dock.tick(2000);
      expect(dock.loadLiveOutput.mock.calls.at(-1)).toEqual([2, 9, false]);
      await dock.answer(liveChunk('writing the plan\n', 26));
      expect(dock.liveText()?.textContent).toBe('thinking\nwriting the plan\n');

      expect(dock.loadArtifact).not.toHaveBeenCalled();
      expect(dock.tabs()).toEqual(['timeline', 'terminal', 'gates', 'relay']);
    });

    test('an ended call with saved output switches automatically to the saved output view', async () => {
      const dock = await liveDock();
      await dock.open(2);
      await dock.answer(liveChunk('', 0));
      await dock.answer(liveChunk('last line\n', 10));
      await dock.tick(2000);
      // The call succeeded and its live file was removed.
      await dock.answer(liveChunk('', 10, { running: false, available: false }));
      expect(dock.loadArtifact.mock.calls).toEqual([['plan_attempt_1']]);
      expect(dock.liveView()).toBeUndefined();
      expect(dock.artifact().textContent).toContain('Saved reply');
      // Polling stops automatically once the saved output takes over.
      await dock.tick(60_000);
      expect(dock.loadLiveOutput).toHaveBeenCalledTimes(3);
    });

    test('a followed running call switches to its saved output as soon as role_completed arrives', async () => {
      const dock = await liveDock();
      await dock.open(2);
      await dock.answer(liveChunk('', 0));
      await dock.answer(liveChunk('working...\n', 11));
      expect(dock.liveText()?.textContent).toBe('working...\n');
      expect(dock.loadArtifact).not.toHaveBeenCalled();

      await dock.rerender({
        snapshot: {
          ...snapshot,
          events: [
            ...snapshot.events,
            { id: 5, kind: 'role_completed', actor: 'tactical_planner:sonnet', message: 'Completed', created_at: 105 },
          ],
        },
      });
      expect(dock.loadArtifact.mock.calls).toEqual([['plan_attempt_1']]);
      expect(dock.liveView()).toBeUndefined();
      expect(dock.artifact().textContent).toContain('Saved reply');
    });

    test('an ended call without an artifact key keeps its ended live output', async () => {
      const dock = await liveDock();
      const call3 = { ...liveChunk('', 0).call!, id: 3, artifact_key: null };
      await dock.open(3);
      await dock.answer(liveChunk('', 0, { call: call3 }));
      await dock.answer(liveChunk('ephemeral output\n', 17, { call: call3 }));
      await dock.tick(2000);
      await dock.answer(liveChunk('', 17, { call: call3, running: false, available: false }));
      expect(dock.loadArtifact).not.toHaveBeenCalled();
      expect(dock.liveView()?.getAttribute('data-phase')).toBe('ended');
      expect(dock.liveText()?.textContent).toBe('ephemeral output\n');
    });

    test('a call still running when opened again stays on its live output', async () => {
      const dock = await liveDock();
      await dock.open(2);
      await dock.answer(liveChunk('', 0));
      await dock.answer(liveChunk('step 1\n', 7));
      const text = dock.liveText();
      await dock.open(2);
      expect(dock.liveText()).toBe(text);
      await dock.answer(liveChunk('step 1\n', 7));
      // The same view goes on from where it was; it is not started over.
      expect(dock.liveText()).toBe(text);
      expect(dock.loadArtifact).not.toHaveBeenCalled();
      await dock.tick(2000);
      expect(dock.loadLiveOutput.mock.calls.at(-1)).toEqual([2, 7, false]);
    });

    test.each([
      ['is not running', liveChunk('', 0, { running: false, available: false })],
      ['is over and its output can still be read', liveChunk('all of it\n', 10, { running: false })],
      ['cannot be asked about', new Error('live output is not served')],
    ])('opening a call that %s reads its saved output', async (_case, answer) => {
      const dock = await liveDock();
      await dock.open(2);
      expect(dock.loadArtifact).not.toHaveBeenCalled();
      await dock.answer(answer);
      expect(dock.loadArtifact.mock.calls).toEqual([['plan_attempt_1']]);
      expect(dock.artifact().textContent).toContain('Saved reply');
      expect(dock.liveView()).toBeUndefined();
      expect(dock.row(2).getAttribute('aria-pressed')).toBe('true');
      await dock.tick(60_000);
      expect(dock.loadLiveOutput).toHaveBeenCalledTimes(1);
    });

    test.each([
      ['that it runs', liveChunk('late\n', 5)],
      ['that it does not run', liveChunk('', 0, { running: false, available: false })],
    ])('an answer %s about a call left for another is dropped', async (_case, late) => {
      const dock = await liveDock();
      await dock.open(2);
      await dock.open(3);
      expect(dock.loadLiveOutput.mock.calls).toEqual([[2, 0, false], [3, 0, false]]);
      // Call 2 answers late, but call 3 is the one on screen and still being asked about.
      await dock.answer(late);
      expect(dock.liveView()).toBeUndefined();
      expect(dock.row(3).getAttribute('aria-pressed')).toBe('true');
      expect(dock.row(2).getAttribute('aria-pressed')).toBe('false');
      expect(dock.artifact().textContent).toBe(relay.handoff.loading);
      expect(dock.loadArtifact).not.toHaveBeenCalled();
      await dock.answer(liveChunk('', 0, { running: false, available: false }));
      // Call 3 recorded no saved output, as before.
      expect(dock.artifact().textContent).toBe(relay.notRecorded);
      expect(dock.loadArtifact).not.toHaveBeenCalled();
      expect(dock.loadLiveOutput).toHaveBeenCalledTimes(2);
    });

    test('leaving the Terminal tab stops the reading, and the call is opened afresh on return', async () => {
      const dock = await liveDock();
      await dock.open(2);
      await dock.answer(liveChunk('', 0));
      await dock.answer(liveChunk('step 1\n', 7));
      const tab = (name: string) => dock.one((el) => el.getAttribute('role') === 'tab' && el.getAttribute('data-tab') === name);

      await dock.press(tab('gates'));
      expect(dock.liveView()).toBeUndefined();
      await dock.tick(60_000);
      expect(dock.loadLiveOutput).toHaveBeenCalledTimes(2);

      await dock.press(tab('terminal'));
      expect(dock.liveView()).toBeUndefined();
      expect(dock.row(2).getAttribute('aria-pressed')).toBe('false');
      expect(dock.artifact().textContent).toBe('');
      await dock.tick(60_000);
      expect(dock.loadLiveOutput).toHaveBeenCalledTimes(2);

      // A call asked about when the tab was left is not shown later either.
      await dock.open(2);
      await dock.press(tab('gates'));
      await dock.answer(liveChunk('step 1\nstep 2\n', 14));
      await dock.press(tab('terminal'));
      expect(dock.liveView()).toBeUndefined();
      expect(dock.row(2).getAttribute('aria-pressed')).toBe('false');
    });

    test('a saved output opened without the live loader is unchanged by the tab', async () => {
      const loadArtifact = vi.fn().mockResolvedValue(savedReply);
      const dock = await renderDock({ [DOCK_OPEN_KEY]: 'open', [DOCK_TAB_KEY]: 'terminal' }, { loadArtifact });
      const press = async (el: TestElement) => { await act(async () => { (propsOf(el).onClick as () => void)(); }); };
      const tab = (name: string) => dock.one((el) => el.getAttribute('role') === 'tab' && el.getAttribute('data-tab') === name);
      await press(dock.one((el) => el.getAttribute('data-call') === '2'));
      expect(loadArtifact.mock.calls).toEqual([['plan_attempt_1']]);
      await press(tab('gates'));
      await press(tab('terminal'));
      // The selection and the text read earlier are still there, as before this change.
      expect(dock.one((el) => el.getAttribute('data-call') === '2').getAttribute('aria-pressed')).toBe('true');
      expect(dock.container.textContent).toContain('Saved reply');
      expect(collectElements(dock.container, (el) => el.getAttribute('data-field') === 'live-output')).toEqual([]);
    });

    test('freezes the gate clock on pause, resumes it and stops polling on replacement', async () => {
      vi.useFakeTimers();
      vi.setSystemTime(1744000);
      const loadGateLog = vi.fn().mockResolvedValue({ text: 'building', finished: false });
      const at = (status: string) => ({
        ...snapshot, run: { ...snapshot.run, status, updated_at: 135 }, tasks: [{ id: 'T1', status: 'GATE_CHECKING' }],
        events: [{ id: 5, kind: 'gate_started', created_at: 110, payload: { scope: 'task', target_id: 'T1', log_key: 'log' } }],
      });
      const dock = await renderDock({ [DOCK_OPEN_KEY]: 'open', [DOCK_TAB_KEY]: 'gates' }, { snapshot: at('PAUSED'), loadGateLog });
      expect(dock.container.textContent).toContain('Elapsed 25s');
      await dock.rerender({ snapshot: at('RUNNING'), nowSec: 210 });
      expect(dock.container.textContent).toContain('Elapsed 1m 40s');
      expect(loadGateLog).toHaveBeenCalledTimes(1);
      await dock.rerender({ snapshot: at('SUPERSEDED'), nowSec: undefined });
      expect(dock.container.textContent).not.toContain('Running check');
      await act(async () => { await vi.advanceTimersByTimeAsync(3001); });
      expect(loadGateLog).toHaveBeenCalledTimes(1);
    });

    test.each([
      [true, '1 passed in 15.2s', 'Passed'],
      [false, 'Ran 0 tests in 0.1s', 'Failed'],
    ] as const)('gates tab hands live output to the receipt and announces passed=%s', async (passed, output_tail, label) => {
      vi.useFakeTimers();
      const log: GateLiveLog = {
        run_id: 'run-abc123', log_key: 'task-T1-k-1', text: 'running test_one...\n', size: 20,
        truncated: false, finished: false, exit_code: null,
      };
      const loadGateLog = vi.fn().mockResolvedValue(log);
      const liveSnapshot: LiveRunSnapshot = {
        ...snapshot,
        tasks: [{ id: 'T1', status: 'GATE_CHECKING' }],
        events: [
          ...snapshot.events,
          {
            id: 10, kind: 'gate_started', created_at: 200,
            payload_json: JSON.stringify({
              scope: 'task', target_id: 'T1', index: 1, total: 2,
              command: 'pytest -q', timeout_sec: 120, log_key: 'task-T1-k-1',
            }),
          },
        ],
      };
      const dock = await renderDock(
        { [DOCK_OPEN_KEY]: 'open', [DOCK_TAB_KEY]: 'gates' },
        { snapshot: liveSnapshot, receipts: [receipt(5, 0)], loadGateLog, nowSec: 215 },
      );
      await act(async () => { await vi.advanceTimersByTimeAsync(0); });

      expect(loadGateLog).toHaveBeenCalledWith('run-abc123', 'task-T1-k-1');
      // Running count badge appears on the Gates tab button.
      const gatesTab = dock.one((el) => el.getAttribute('role') === 'tab' && el.getAttribute('data-tab') === 'gates');
      expect(gatesTab.textContent).toContain('1');
      // Live gate row is pinned above completed receipts and its live output appears in the detail pane.
      const detail = dock.one((el) => el.getAttribute('data-field') === 'gate-detail');
      expect(detail.textContent).toContain('pytest -q');
      expect(detail.textContent).toContain('running test_one...');

      // When the running gate finishes and its receipt arrives, selection stays on that receipt without jumping.
      const completedReceipt = receipt(11, 0, { command: 'pytest -q', passed, output_tail });
      await dock.rerender({
        snapshot: { ...liveSnapshot, tasks: [{ id: 'T1', status: 'PASSED' }] },
        receipts: [receipt(5, 0), completedReceipt],
      });
      const updatedDetail = dock.one((el) => el.getAttribute('data-field') === 'gate-detail');
      expect(updatedDetail.textContent).toContain(output_tail);
      expect(updatedDetail.textContent).toContain(label);
      expect(dock.one((el) => el.getAttribute('role') === 'status').textContent).toContain(label);
      expect(dock.one((el) => el.getAttribute('role') === 'status').textContent).toContain('T1');
    });
  });

  describe('vertical resizing', () => {
    test('clampDockHeight enforces bounds and handles non-finite inputs', () => {
      expect(clampDockHeight(Number.NaN)).toBe(DEFAULT_DOCK_HEIGHT_PX);
      expect(clampDockHeight(50)).toBe(MIN_DOCK_HEIGHT_PX);
      expect(clampDockHeight(9999)).toBe(MAX_DOCK_HEIGHT_PX);
      expect(clampDockHeight(349.6)).toBe(350);
    });

    test('renders no separator when collapsed and shows the separator with default height when expanded', async () => {
      const collapsed = await renderDock({});
      expect(collectElements(collapsed.container, (el) => el.getAttribute('role') === 'separator')).toEqual([]);
      unmountAll();

      const expanded = await renderDock({ [DOCK_OPEN_KEY]: 'open' });
      const separator = expanded.one((el) => el.getAttribute('role') === 'separator');
      expect(separator.getAttribute('aria-orientation')).toBe('horizontal');
      expect(separator.getAttribute('aria-valuenow')).toBe(String(DEFAULT_DOCK_HEIGHT_PX));
      expect(separator.getAttribute('aria-valuemin')).toBe(String(MIN_DOCK_HEIGHT_PX));
      expect(separator.getAttribute('aria-valuemax')).toBe(String(MAX_DOCK_HEIGHT_PX));
      const section = expanded.one((el) => el.tagName === 'SECTION');
      expect(propsOf(section).style).toEqual({ '--bottom-dock-body-height': `${DEFAULT_DOCK_HEIGHT_PX}px` });
    });

    test('drags up and down to resize, clamps bounds, and persists height', async () => {
      const dock = await renderDock({ [DOCK_OPEN_KEY]: 'open' });
      const separator = () => dock.one((el) => el.getAttribute('role') === 'separator');
      const section = () => dock.one((el) => el.tagName === 'SECTION');
      const setPointerCapture = vi.fn();
      const releasePointerCapture = vi.fn();
      const target = Object.assign(separator(), {
        setPointerCapture,
        hasPointerCapture: () => true,
        releasePointerCapture,
      });

      await act(async () => {
        (propsOf(separator()).onPointerDown as (event: object) => void)({
          button: 0, pointerId: 1, clientY: 500, currentTarget: target,
        });
      });
      expect(separator().getAttribute('data-dragging')).toBe('true');
      expect(setPointerCapture).toHaveBeenCalledWith(1);

      // Dragging upward (smaller clientY) grows the dock.
      await act(async () => {
        (propsOf(separator()).onPointerMove as (event: object) => void)({
          pointerId: 1, clientY: 420, currentTarget: target,
        });
      });
      expect(separator().getAttribute('aria-valuenow')).toBe('360');
      expect(propsOf(section()).style).toEqual({ '--bottom-dock-body-height': '360px' });
      expect(dock.storage.values.get(DOCK_HEIGHT_KEY)).toBe('360');

      // Dragging far downward clamps at MIN_DOCK_HEIGHT_PX.
      await act(async () => {
        (propsOf(separator()).onPointerMove as (event: object) => void)({
          pointerId: 1, clientY: 950, currentTarget: target,
        });
      });
      expect(separator().getAttribute('aria-valuenow')).toBe(String(MIN_DOCK_HEIGHT_PX));
      expect(dock.storage.values.get(DOCK_HEIGHT_KEY)).toBe(String(MIN_DOCK_HEIGHT_PX));

      // Dragging far upward clamps at MAX_DOCK_HEIGHT_PX.
      await act(async () => {
        (propsOf(separator()).onPointerMove as (event: object) => void)({
          pointerId: 1, clientY: -500, currentTarget: target,
        });
      });
      expect(separator().getAttribute('aria-valuenow')).toBe(String(MAX_DOCK_HEIGHT_PX));
      expect(dock.storage.values.get(DOCK_HEIGHT_KEY)).toBe(String(MAX_DOCK_HEIGHT_PX));

      await act(async () => {
        (propsOf(separator()).onPointerUp as (event: object) => void)({
          pointerId: 1, currentTarget: target,
        });
      });
      expect(separator().getAttribute('data-dragging')).toBe('false');
      expect(releasePointerCapture).toHaveBeenCalledWith(1);
    });

    test('supports keyboard resizing and double-click reset', async () => {
      const dock = await renderDock({ [DOCK_OPEN_KEY]: 'open' });
      const separator = () => dock.one((el) => el.getAttribute('role') === 'separator');
      const pressKey = async (key: string) => {
        const preventDefault = vi.fn();
        await act(async () => {
          (propsOf(separator()).onKeyDown as (event: object) => void)({ key, preventDefault });
        });
        expect(preventDefault).toHaveBeenCalledOnce();
      };

      await pressKey('ArrowUp');
      expect(separator().getAttribute('aria-valuenow')).toBe('304');
      await pressKey('ArrowDown');
      expect(separator().getAttribute('aria-valuenow')).toBe('280');
      await pressKey('Home');
      expect(separator().getAttribute('aria-valuenow')).toBe(String(MIN_DOCK_HEIGHT_PX));
      await pressKey('End');
      expect(separator().getAttribute('aria-valuenow')).toBe(String(MAX_DOCK_HEIGHT_PX));

      await act(async () => {
        (propsOf(separator()).onDoubleClick as () => void)();
      });
      expect(separator().getAttribute('aria-valuenow')).toBe(String(DEFAULT_DOCK_HEIGHT_PX));
      expect(dock.storage.values.get(DOCK_HEIGHT_KEY)).toBe(String(DEFAULT_DOCK_HEIGHT_PX));
    });

    test('restores stored height on mount and ignores invalid stored values', async () => {
      const restored = await renderDock({ [DOCK_OPEN_KEY]: 'open', [DOCK_HEIGHT_KEY]: '410' });
      expect(restored.one((el) => el.getAttribute('role') === 'separator').getAttribute('aria-valuenow')).toBe('410');
      unmountAll();

      const invalid = await renderDock({ [DOCK_OPEN_KEY]: 'open', [DOCK_HEIGHT_KEY]: 'not-a-number' });
      expect(invalid.one((el) => el.getAttribute('role') === 'separator').getAttribute('aria-valuenow'))
        .toBe(String(DEFAULT_DOCK_HEIGHT_PX));
    });

    test('syncs --bottom-dock-body-height on documentElement and removes it on unmount', async () => {
      const dock = await renderDock({ [DOCK_OPEN_KEY]: 'open' });
      const { style } = dock.container.ownerDocument.documentElement;
      expect(style['--bottom-dock-body-height']).toBe(`${DEFAULT_DOCK_HEIGHT_PX}px`);

      const separator = dock.one((el) => el.getAttribute('role') === 'separator');
      await act(async () => {
        (propsOf(separator).onKeyDown as (event: object) => void)({ key: 'ArrowUp', preventDefault: vi.fn() });
      });
      expect(style['--bottom-dock-body-height']).toBe('304px');

      unmountAll();
      expect(style['--bottom-dock-body-height']).toBeUndefined();
    });

    test('skips re-formatting unchanged timeline rows on nowSec ticks and resize drags while keeping derivations intact', async () => {
      const dock = await renderDock({ [DOCK_OPEN_KEY]: 'open', [DOCK_TAB_KEY]: 'timeline' }, {
        nowSec: 1000,
        receipts: [receipt(10, 0), receipt(11, 1)],
      });
      const initialIds = collectElements(dock.container, (el) => el.className === 'bottom-dock__event')
        .map((el) => el.getAttribute('data-event-id'));
      expect(initialIds).toEqual(['1', '2', '3', '4']);

      const timeSpy = vi.spyOn(Date.prototype, 'toLocaleTimeString');
      try {
        // A clock tick reuses both the latest summary and the timeline rows.
        await dock.rerender({ nowSec: 1001 });
        expect(timeSpy).not.toHaveBeenCalled();

        // Resize height change must also skip re-rendering unchanged TimelineRow entries.
        timeSpy.mockClear();
        const separator = dock.one((el) => el.getAttribute('role') === 'separator');
        await act(async () => {
          (propsOf(separator).onKeyDown as (event: object) => void)({ key: 'ArrowUp', preventDefault: vi.fn() });
        });
        expect(timeSpy).not.toHaveBeenCalled();

        // Appending 1 new event formats only the new TimelineRow plus latestItem (2 calls, not 6).
        timeSpy.mockClear();
        const nextEvents = [...snapshot.events, { id: 5, kind: 'task_progress', message: 'Halfway', created_at: 104 }];
        await dock.rerender({ snapshot: { ...snapshot, events: nextEvents }, nowSec: 1002 });
        expect(timeSpy).toHaveBeenCalledTimes(2);
        timeSpy.mockClear();
        await dock.rerender({ snapshot: { ...snapshot, events: nextEvents }, locale: 'zh' });
        expect(timeSpy).toHaveBeenCalledTimes(nextEvents.length + 1);
      } finally {
        timeSpy.mockRestore();
      }

      const updatedIds = collectElements(dock.container, (el) => el.className === 'bottom-dock__event')
        .map((el) => el.getAttribute('data-event-id'));
      expect(updatedIds).toEqual(['1', '2', '3', '4', '5']);
    });

    test('ticks the live gate elapsed clock internally without parent re-renders when nowSec is omitted', async () => {
      vi.useFakeTimers();
      vi.setSystemTime(200_000);
      const loadGateLog = vi.fn().mockResolvedValue({
        run_id: 'run-abc123', log_key: 'log-1', text: 'running...', size: 10,
        truncated: false, finished: false, exit_code: null,
      });
      const liveSnapshot: LiveRunSnapshot = {
        ...snapshot,
        run: { ...snapshot.run, status: 'RUNNING' },
        tasks: [{ id: 'T1', status: 'GATE_CHECKING' }],
        events: [
          { id: 5, kind: 'gate_started', created_at: 190, payload: { scope: 'task', target_id: 'T1', log_key: 'log-1' } },
        ],
      };
      try {
        const dock = await renderDock(
          { [DOCK_OPEN_KEY]: 'open', [DOCK_TAB_KEY]: 'gates' },
          { snapshot: liveSnapshot, loadGateLog },
        );
        expect(dock.container.textContent).toContain('Elapsed 10s');
        await act(async () => { await vi.advanceTimersByTimeAsync(2000); });
        expect(dock.container.textContent).toContain('Elapsed 12s');
      } finally {
        vi.useRealTimers();
      }
    });

    test('skips re-rendering BottomDock via React.memo when props are referentially unchanged', async () => {
      const dock = await renderDock({ [DOCK_OPEN_KEY]: 'open', [DOCK_TAB_KEY]: 'timeline' });
      const timeSpy = vi.spyOn(Date.prototype, 'toLocaleTimeString');
      try {
        await dock.rerender({});
        expect(timeSpy).not.toHaveBeenCalled();
      } finally {
        timeSpy.mockRestore();
      }
    });
  });
});

test('exports the eight dock landing ids in registry order', () => {
  expect([...LANDING_IDS]).toEqual([
    'run.build.dock.timeline',
    'run.build.dock.terminal',
    'run.build.dock.gates',
    'run.build.dock.relay',
    'run.signoff.dock.timeline',
    'run.signoff.dock.terminal',
    'run.signoff.dock.gates',
    'run.signoff.dock.relay',
  ]);
});

test('BottomDock.css defines dynamic pass/fail receipt status classes', async () => {
  const { readFileSync } = await vi.importActual<{ readFileSync(path: URL, encoding: 'utf8'): string }>('node:fs');
  const css = readFileSync(new URL('./BottomDock.css', import.meta.url), 'utf8');
  expect(css).toContain('.bottom-dock__pass');
  expect(css).toContain('.bottom-dock__fail');
});
