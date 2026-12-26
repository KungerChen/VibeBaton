import { act, createElement, isValidElement, type ComponentProps, type ReactElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, assert, describe, expect, test, vi } from 'vitest';
import App from '../../App';
import appSource from '../../App.tsx?raw';
import { MESSAGES } from '../../i18n/messages';
import { parseHash } from '../../lib/hashRoute';
import { dispatchLanding, setLandingNavigator } from '../../lib/locationLanding';
import { registerOverlayLandings } from '../../lib/overlayLanding';
import { createRunStore, type RunStore } from '../../state/runStore';
import { mount, propsOf, unmountAll, type TestElement } from '../../testSupport/reactDom';
import type { LiveRunSnapshot } from '../../types/graph';
import { HeaderBar } from '../HeaderBar';
import type { HeaderBarProps } from '../types';
import { DecisionInbox, openDecisionInbox, type InboxItem } from './DecisionInbox';
import briefingRunBlockSource from './BriefingRunBlock.tsx?raw';
import decisionInboxSource from './DecisionInbox.tsx?raw';

vi.mock('./index', async (importOriginal) => ({
  DecisionInbox: (await importOriginal<typeof import('./index')>()).DecisionInbox,
  GuidedWorkbench: () => null,
}));
vi.mock('../HeaderBar', () => ({ HeaderBar: vi.fn((_props: HeaderBarProps) => null) }));
vi.mock('../../state/runStore', async (importOriginal) => {
  const original = await importOriginal<typeof import('../../state/runStore')>();
  return { ...original, createRunStore: vi.fn(original.createRunStore) };
});

const RUN_ID = 'run-20261121-044454-3b1845';

const noop = () => {};

function makeItem(
  kind: InboxItem['kind'],
  runId: string,
  target: InboxItem['target'],
  overrides: Partial<InboxItem> = {},
): InboxItem {
  return {
    id: `${runId}:${kind}`,
    run_id: runId,
    kind,
    severity: kind === 'failed' ? 'error' : 'warning',
    title: `${kind} title`,
    message: `${kind} message`,
    target,
    created_at: 1_700_000_000,
    ...overrides,
  };
}

const FIVE_ITEMS: InboxItem[] = [
  makeItem('waiting_human', 'run-20261129-aa1122', { stage: 'build', milestone_id: 'M1', task_id: 'T2' }),
  makeItem('ready_for_final_gate', 'run-20261129-bb3344', { stage: 'signoff', milestone_id: null, task_id: null }),
  makeItem('failed', 'run-20261129-cc5566', { stage: 'build', milestone_id: 'M1', task_id: null }),
  makeItem('paused', 'run-20261129-dd7788', { stage: 'build', milestone_id: null, task_id: null }),
  makeItem('long_cooldown', 'run-20261129-ee9900', { stage: 'build', milestone_id: 'M2', task_id: 'T5' }),
];

const click = (target: TestElement) => act(async () => { target.dispatchEvent(new Event('click', { bubbles: true })); });

async function mountInbox(element: ReactElement) {
  let externalInput!: TestElement;
  const { doc, container, render } = await mount(element, { setup: ({ doc: document }) => {
    externalInput = document.createElement('input');
    document.body.appendChild(externalInput);
    externalInput.focus();
    Object.assign(document, { querySelector: (selector: string) => document.body.querySelectorAll(selector)[0] ?? null });
  } });
  return {
    container, doc, body: doc.body, externalInput, click, rerender: render,
    dispatchFrom: (target: TestElement, type: string, event: Record<string, unknown> = {}) => act(async () => {
      target.dispatchEvent(Object.assign(new Event(type, { bubbles: true, cancelable: true }), event));
    }),
    trigger(): TestElement {
      const btn = container.find('BUTTON', (node) => node.hasAttribute('aria-expanded'));
      assert(btn, 'Expected DecisionInbox trigger button with aria-expanded');
      return btn;
    },
  };
}

afterEach(() => {
  unmountAll();
  vi.unstubAllGlobals();
});

describe('DecisionInbox', () => {
  test('renders count badge hidden at 0, closed by default, and lists all 5 kinds with short run IDs and localized targets on open', async () => {
    const empty = await mountInbox(
      createElement(DecisionInbox, { items: [], locale: 'en', onOpen: vi.fn() }),
    );

    const emptyTrigger = empty.trigger();
    expect(emptyTrigger.getAttribute('aria-expanded')).toBe('false');
    expect(emptyTrigger.getAttribute('aria-label')).toBe(MESSAGES.en.guided.inbox.buttonAria(0));
    expect(emptyTrigger.textContent).not.toContain('0');
    unmountAll();

    const loaded = await mountInbox(
      createElement(DecisionInbox, { items: FIVE_ITEMS, locale: 'en', onOpen: vi.fn() }),
    );

    const trigger = loaded.trigger();
    expect(trigger.getAttribute('aria-expanded')).toBe('false');
    expect(trigger.getAttribute('aria-label')).toBe(MESSAGES.en.guided.inbox.buttonAria(5));
    expect(trigger.textContent).toContain('5');
    expect(loaded.container.textContent).not.toContain('aa1122');

    await loaded.click(trigger);
    expect(trigger.getAttribute('aria-expanded')).toBe('true');

    const text = loaded.body.textContent;
    for (const item of FIVE_ITEMS) {
      expect(text).toContain(MESSAGES.en.guided.inbox.kinds[item.kind]);
      expect(text).toContain(item.run_id.slice(-6));
    }
    expect(text).toContain(MESSAGES.en.guided.inbox.targetTask('T2'));
    expect(text).toContain(MESSAGES.en.guided.inbox.targetSignOff);
    expect(text).toContain(MESSAGES.en.guided.inbox.targetMilestone('M1'));
    expect(text).toContain(MESSAGES.en.guided.inbox.targetRun);
  });

  test('updates badge non-intrusively without opening popover or stealing focus', async () => {
    const onOpen = vi.fn();
    const mounted = await mountInbox(
      createElement(DecisionInbox, { items: FIVE_ITEMS.slice(0, 1), locale: 'en', onOpen }),
    );

    expect(mounted.trigger().textContent).toContain('1');
    expect(mounted.trigger().getAttribute('aria-expanded')).toBe('false');
    expect(mounted.doc.activeElement).toBe(mounted.externalInput);

    await mounted.rerender(
      createElement(DecisionInbox, { items: FIVE_ITEMS.slice(0, 2), locale: 'en', onOpen }),
    );

    expect(mounted.trigger().textContent).toContain('2');
    expect(mounted.trigger().getAttribute('aria-expanded')).toBe('false');
    expect(mounted.doc.activeElement).toBe(mounted.externalInput);
  });

  test('clicking an inbox row calls onOpen(item) and closes the popover', async () => {
    const onOpen = vi.fn();
    const mounted = await mountInbox(
      createElement(DecisionInbox, { items: FIVE_ITEMS.slice(0, 2), locale: 'en', onOpen }),
    );

    await mounted.click(mounted.trigger());
    expect(mounted.trigger().getAttribute('aria-expanded')).toBe('true');

    const targetItem = FIVE_ITEMS[1];
    const rowButton = mounted.body.find(
      'BUTTON',
      (node) => !node.hasAttribute('aria-expanded') && node.textContent.includes(targetItem.run_id.slice(-6)),
    );
    assert(rowButton, 'Expected an inbox row button matching the target run short ID');

    await mounted.click(rowButton);
    expect(onOpen).toHaveBeenCalledTimes(1);
    expect(onOpen).toHaveBeenCalledWith(targetItem);
    expect(mounted.trigger().getAttribute('aria-expanded')).toBe('false');
    expect(mounted.doc.activeElement).toBe(mounted.trigger());
  });

  test('renders sibling archive button when onArchive is passed and calls it without triggering onOpen', async () => {
    const onOpen = vi.fn();
    let release!: () => void;
    const onArchive = vi.fn(
      () => new Promise<void>((resolve) => {
        release = resolve;
      }),
    );
    const mounted = await mountInbox(
      createElement(DecisionInbox, { items: FIVE_ITEMS.slice(0, 2), locale: 'en', onOpen, onArchive }),
    );

    await mounted.click(mounted.trigger());
    const targetItem = FIVE_ITEMS[0];
    const archiveButton = mounted.body.find(
      'BUTTON',
      (node) => node.getAttribute('data-archive-run') === targetItem.run_id,
    );
    assert(archiveButton, 'Expected a sibling archive button for the inbox item');
    expect(archiveButton.parentNode?.nodeName).toBe('LI');
    expect(archiveButton.getAttribute('aria-label')).toBe(MESSAGES.en.guided.inbox.archiveAria(targetItem.run_id));

    await mounted.click(archiveButton);
    expect(onArchive).toHaveBeenCalledTimes(1);
    expect(onArchive).toHaveBeenCalledWith(targetItem);
    expect(onOpen).not.toHaveBeenCalled();
    expect(
      mounted.body.find('BUTTON', (node) => node.getAttribute('data-archive-run') === targetItem.run_id)?.getAttribute('disabled'),
    ).toBe('');

    await act(async () => { release(); });
    expect(
      mounted.body.find('BUTTON', (node) => node.getAttribute('data-archive-run') === targetItem.run_id)?.hasAttribute('disabled'),
    ).toBe(false);
  });

  test('lists each open decision of a run, archives the run once, and moves focus into the list', async () => {
    const runId = FIVE_ITEMS[0].run_id;
    const items = ['T1', 'T2'].map((task_id) => makeItem('waiting_human', runId,
      { stage: 'build', milestone_id: 'M1', task_id }, { id: `${runId}|${task_id}`, message: `Question about ${task_id}` }));
    const mounted = await mountInbox(createElement(DecisionInbox, { items, locale: 'en', onOpen: vi.fn(), onArchive: vi.fn() }));
    const rows = () => mounted.body.querySelectorAll('[data-inbox-run]');
    Object.assign(mounted.doc, { getElementById: (id: string) => {
      const panel = mounted.body.find('DIV', (node) => node.getAttribute('id') === id);
      return panel ? Object.assign(panel, { querySelector: () => rows()[0] ?? null }) : null;
    } });

    await mounted.click(mounted.trigger());
    expect(rows().map((row) => row.textContent)).toEqual([expect.stringContaining('Question about T1'), expect.stringContaining('Question about T2')]);
    expect(mounted.body.querySelectorAll('[data-archive-run]')).toHaveLength(1);
    expect(mounted.doc.activeElement).toBe(rows()[0]);
  });

  test('opens the popover for an external request and stays open when asked twice', async () => {
    const onOpen = vi.fn();
    expect(openDecisionInbox()).toBe('pending');
    const mounted = await mountInbox(
      createElement(DecisionInbox, { items: FIVE_ITEMS.slice(0, 2), locale: 'en', onOpen }),
    );
    const popovers = () => mounted.body.findAll('DIV', (node) => node.hasAttribute('data-decision-inbox-popover'));
    expect(popovers()).toHaveLength(0);

    await act(async () => { openDecisionInbox(); });

    expect(mounted.trigger().getAttribute('aria-expanded')).toBe('true');
    expect(popovers()).toHaveLength(1);
    const [popover] = popovers();
    expect(popover.textContent).toContain('aa1122');

    await act(async () => { openDecisionInbox(); });

    expect(mounted.trigger().getAttribute('aria-expanded')).toBe('true');
    expect(popovers()).toEqual([popover]);
    expect(onOpen).not.toHaveBeenCalled();

    await mounted.dispatchFrom(mounted.body, 'keydown', { key: 'Escape' });
    expect(mounted.trigger().getAttribute('aria-expanded')).toBe('false');
    expect(popovers()).toHaveLength(0);
    expect(mounted.doc.activeElement).toBe(mounted.trigger());
  });

  test('resumes a pending landing when the inbox subscribes and highlights the mounted popover', async () => {
    const navigate = vi.fn();
    setLandingNavigator(navigate);
    const unregister = registerOverlayLandings({
      openInbox: openDecisionInbox, openGlossary: noop, openBriefing: noop, openAssistantMemory: noop,
    });
    const cancel = dispatchLanding(parseHash('#/blueprint?overlay=inbox'), { local: true, onLab: false });
    try {
      expect(navigate).not.toHaveBeenCalled();
      const mounted = await mountInbox(createElement(DecisionInbox, { items: FIVE_ITEMS, locale: 'en', onOpen: noop }));
      const popover = mounted.body.find('DIV', (node) => node.hasAttribute('data-decision-inbox-popover'));

      expect(popover?.getAttribute('data-location-highlight')).toBe('true');
      expect(navigate).toHaveBeenCalledExactlyOnceWith({ view: 'blueprint' }, { replace: true, state: undefined });
    } finally {
      cancel?.();
      unregister();
      setLandingNavigator();
    }
  });

  test.each([
    ['en', 'claude_sub', 'claude auth login', null, 'Claude Code login has expired: run claude auth login in a terminal, then continue'],
    ['zh', 'anthropic_http', null, 'ANTHROPIC_API_KEY', 'Anthropic API 登录已失效：请检查 ANTHROPIC_API_KEY，再选「批准」'],
    ['en', 'my_custom_cli', null, null, 'my_custom_cli login has expired: sign in again, then continue'],
    ['zh', 'my_custom_cli', null, null, 'my_custom_cli 登录已失效：请重新登录，再选「批准」'],
  ] as const)('shows the sign-in notice for an auth-expired item in %s', async (locale, provider, loginCmd, apiKeyEnv, notice) => {
    const item = makeItem('waiting_human', 'run-20261129-ff1122', { stage: 'build', milestone_id: 'M1', task_id: 'T2' }, {
      reason: 'auth_expired', provider, login_cmd: loginCmd, api_key_env: apiKeyEnv,
    });
    const ordinary = makeItem('waiting_human', 'run-20261129-ff3344', { stage: 'build', milestone_id: 'M1', task_id: 'T3' });
    const mounted = await mountInbox(
      createElement(DecisionInbox, { items: [item, ordinary], locale, onOpen: vi.fn() }),
    );
    await mounted.click(mounted.trigger());

    expect(mounted.body.textContent).toContain(notice);
    expect(mounted.body.textContent).toContain(ordinary.message);
  });

  test.each([
    ['en', 'The gate command npm test could not start (FileNotFoundError: missing shell). Fix the cause, then continue.'],
    ['zh', '门禁命令 npm test 启动失败（FileNotFoundError: missing shell），请排除故障，再选「批准」。'],
  ] as const)('shows the gate environment error notice in %s', async (locale, notice) => {
    const item = makeItem('waiting_human', 'run-20261129-ff5566', { stage: 'build', milestone_id: 'M1', task_id: 'T2' }, {
      reason: 'gate_environment_error', command: 'npm test', environment_error: 'FileNotFoundError: missing shell',
    });
    const mounted = await mountInbox(
      createElement(DecisionInbox, { items: [item], locale, onOpen: vi.fn() }),
    );
    await mounted.click(mounted.trigger());

    expect(mounted.body.textContent).toContain(notice);
    expect(mounted.body.textContent).not.toContain('login has expired');
  });

  test.each([
    ['en', 'Holds up 3 tasks in this milestone, plus 2 later milestones with 7 tasks.'],
    ['zh', '阻塞本里程碑 3 个任务，后续还有 2 个里程碑、7 个任务等待执行'],
  ] as const)('says under an item how much work it holds up, and nothing for zero or missing counts (%s)', async (locale, sentence) => {
    const target = { stage: 'build', milestone_id: 'M1', task_id: 'T2' } as const;
    const items = [
      makeItem('waiting_human', 'run-20261212-ab0001', target, { blocked: { in_milestone: 3, later_milestones: 2, later_tasks: 7 } }),
      makeItem('paused', 'run-20261212-ab0002', target, { blocked: { in_milestone: 0, later_milestones: 0, later_tasks: 0 } }),
      // An older server sends no count.
      makeItem('failed', 'run-20261212-ab0003', target),
    ];
    const mounted = await mountInbox(createElement(DecisionInbox, { items, locale, onOpen: vi.fn() }));
    await mounted.click(mounted.trigger());

    const popover = mounted.body.find('DIV', (node) => node.hasAttribute('data-decision-inbox-popover'));
    assert(popover, 'Expected the open inbox popover');
    const rows = popover.findAll('BUTTON', (node) => node.hasAttribute('data-inbox-run'));
    expect(rows.map((row) => row.getAttribute('data-inbox-run'))).toEqual(items.map((item) => item.run_id));
    const lines = rows.map((row) => row.findAll('SPAN', (node) => node.getAttribute('data-field') === 'blocked').map((node) => node.textContent));
    expect(lines).toEqual([[sentence], [], []]);
    // The sentence is the row's last line, right under its message.
    expect((rows[0].childNodes as TestElement[]).slice(-2).map((node) => node.getAttribute('class')))
      .toEqual(['decision-inbox__message', 'decision-inbox__blocked']);
    expect(rows[0].textContent).toContain(items[0].message);
  });

  test('contains no mutating action imports or handlers (source-level action-free guarantee)', () => {
    const forbidden = [
      'finalizeRun',
      'resolveRun',
      'controlRun',
      'rollbackRun',
      'onApprove',
      'onReject',
      'onMerge',
    ];
    for (const identifier of forbidden) {
      expect(decisionInboxSource, `Unexpected action identifier ${identifier}`).not.toContain(identifier);
    }
    expect(decisionInboxSource).not.toMatch(/\b(approve|reject|merge)\b/i);
  });

  test('stays open for a click in the assistant or on a toast, while any other click outside closes it', async () => {
    const mounted = await mountInbox(createElement(DecisionInbox, { items: FIVE_ITEMS, locale: 'en', onOpen: vi.fn() }));
    await mounted.click(mounted.trigger());
    expect(mounted.trigger().getAttribute('aria-expanded')).toBe('true');

    for (const className of ['assistant-root', 'toast-host']) {
      const beside = mounted.doc.createElement('div');
      beside.className = className;
      mounted.body.appendChild(beside);
      await mounted.dispatchFrom(beside, 'pointerdown');
      expect(mounted.trigger().getAttribute('aria-expanded'), className).toBe('true');
    }

    await mounted.dispatchFrom(mounted.externalInput, 'pointerdown');
    expect(mounted.trigger().getAttribute('aria-expanded')).toBe('false');
  });
});

describe('App decision inbox', () => {
  test('replaces the workbench banner and preserves desktop notifications, sound and title blinking', () => {
    expect(appSource).toContain('<DecisionInbox');
    expect(appSource).not.toContain('guided-app__attention');
    expect(appSource).toContain('dispatchBrowserNotification(visibleAttentionAlert');
    expect(appSource).toContain('requestPermission={onEnableNotifications}');
    expect(appSource).toContain('playAttentionChime(visibleAttentionAlert.category');
    expect(appSource).toContain('formatAttentionDocumentTitle(baseTitle, visibleAttentionAlert');
    expect(appSource).toContain('window.setInterval(tick, 1000)');
    const labHostSection = /<LabHost[\s\S]*?\/>/.exec(appSource)?.[0] ?? '';
    expect(labHostSection).not.toContain('inbox=');
  });

  test('polling a decision for run B increments the badge while run A stays selected and viewed', async () => {
    const runB = 'run-20261129-aabbcc';
    const item: InboxItem = {
      id: `${runB}|waiting_human|M1|T1`, run_id: runB, kind: 'waiting_human', severity: 'warning',
      title: 'Human decision required', message: 'Confirm the build step.', created_at: 100,
      target: { stage: 'build', milestone_id: 'M1', task_id: 'T1' },
    };
    const runA: LiveRunSnapshot = {
      run: { id: RUN_ID, status: 'RUNNING' }, milestones: [], tasks: [], events: [], quotas: [],
    };
    let items: InboxItem[] = [];
    const fetchImpl = vi.fn<typeof fetch>(async (path) => {
      switch (path) {
        case '/api/health': return Response.json({ status: 'ok' });
        case '/api/attention/dismissed': return Response.json({ fingerprints: [] });
        case '/api/runs': return Response.json({ runs: [] });
        case `/api/runs/${RUN_ID}`: return Response.json(runA);
        case '/api/inbox-briefing': return Response.json({
          workspace: { path: '/repo', generation: 1 }, workspace_key: 'wk',
          inbox: { window: 20, items }, briefing: { window: 20, cursor: null, has_attention: false, runs: [] },
        });
        case '/api/inbox': return Response.json({ window: 20, items });
        default: throw new Error(`Unexpected request ${path}`);
      }
    });

    const location = { hash: `#/run/${RUN_ID}/build` };
    vi.useFakeTimers();
    vi.stubGlobal('fetch', fetchImpl);
    vi.stubGlobal('EventSource', class {
      addEventListener() {}
      removeEventListener() {}
      close() {}
    });

    const header = () => vi.mocked(HeaderBar).mock.lastCall?.[0];
    const renderInbox = () => renderToStaticMarkup(header()?.inbox);
    try {
      await mount(createElement(App), { setup: ({ win }) => { Object.assign(win, { location, setInterval, clearInterval }); } });
      const store: RunStore = vi.mocked(createRunStore).mock.results.at(-1)?.value;
      assert(store);
      await act(async () => { await store.selectRun(RUN_ID); });
      const selected = store.getState();
      expect(selected.selectedRunId).toBe(RUN_ID);
      expect(renderInbox()).toContain(MESSAGES.en.guided.inbox.buttonAria(0));

      items = [item];
      await act(async () => { await vi.advanceTimersByTimeAsync(5000); });

      const inbox = renderInbox();
      expect(inbox).toContain(MESSAGES.en.guided.inbox.buttonAria(1));
      expect(inbox).toContain('class="decision-inbox__count" aria-hidden="true">1</span>');
      expect(inbox).toContain('aria-expanded="false"');
      expect(store.getState()).toBe(selected);
      expect(location.hash).toBe(`#/run/${RUN_ID}/build`);
      expect(header()?.graphName).toBe(RUN_ID);

      const slot = header()?.inbox;
      assert(isValidElement<ComponentProps<typeof DecisionInbox>>(slot));
      await act(async () => slot.props.onOpen(item));
      expect(location.hash).toBe(`#/run/${runB}/build`);
    } finally {
      unmountAll();
      vi.useRealTimers();
    }
  });
});

describe('Since-you-left section and paused in-flight review (#09)', () => {
  const sampleDigest = {
    run_id: 'run-overnight-1',
    status: 'PAUSED' as const,
    since: { event_id: 1, at: 1764460800 },
    event_count: 2,
    first_event_id: 2,
    last_event_id: 3,
    first_event_at: 1764460801,
    last_event_at: 1764460802,
    counts: {
      run_completed: 0, run_failed: 0, run_paused: 1, run_resumed: 0,
      milestones_passed: 0, milestones_rejected: 0, tasks_passed: 1, tasks_failed: 0,
      tasks_escalated: 0, gate_passed: 1, gate_failed: 0, decisions_resolved: 0, other: 0,
    },
    notable_total: 0, notable: [], waiting: [], has_failure: false, has_waiting: false,
    target: { stage: 'build' as const },
  };

  async function openInbox(props: ComponentProps<typeof DecisionInbox>) {
    const { container, doc } = await mount(createElement(DecisionInbox, props));
    await click(container.find('button')!);
    const findAttr = (attr: string, value?: string) => doc.body.findAll('*', (node) => {
      const got = node.attributes[attr] ?? propsOf(node)[attr];
      return value === undefined ? got !== undefined : got === value;
    });
    return { body: doc.body, findAttr };
  }

  test('renders digest, mark-all secondary button, loading/error/empty states, and #09 in-flight review', async () => {
    const onMarkRead = vi.fn();
    const pausedItem = makeItem('paused', 'run-p1', { stage: 'build', milestone_id: 'M1', task_id: null }, {
      in_flight_review: { status: 'running', target_id: 'M1', role: 'milestone_reviewer', call_id: 'c1', started_at: 10 },
    });
    const plainPaused = makeItem('paused', 'run-p2', { stage: 'build', milestone_id: 'M2', task_id: null }, {
      in_flight_review: null,
    });
    const { body, findAttr } = await openInbox({
      locale: 'en',
      items: [pausedItem, plainPaused],
      onOpen: vi.fn(),
      briefing: {
        attention: true,
        data: { window: 20, cursor: { event_id: 1, at: 1764460800 }, has_attention: true, runs: [sampleDigest] },
        onOpenRun: vi.fn(),
        onMarkRead,
      },
    });
    expect(findAttr('data-briefing-run', 'run-overnight-1')).toHaveLength(1);
    expect(body.textContent).toContain('Independent review still running (M1)');
    expect(findAttr('data-in-flight-review')).toHaveLength(1);
    expect(findAttr('data-primary', 'true')).toHaveLength(0);
    const markAll = findAttr('data-briefing-mark-all', 'true')[0];
    expect(markAll).toBeTruthy();
    await click(markAll);
    expect(onMarkRead).toHaveBeenCalledTimes(1);

    unmountAll();
    const errMounted = await openInbox({
      locale: 'en', items: [], onOpen: vi.fn(),
      briefing: { attention: false, failed: true, data: null },
    });
    expect(errMounted.findAttr('data-briefing-state', 'error')).toHaveLength(1);

    unmountAll();
    const emptyMounted = await openInbox({
      locale: 'en', items: [], onOpen: vi.fn(),
      briefing: { attention: false, data: { window: 20, cursor: { event_id: 1, at: 1764460800 }, has_attention: false, runs: [] } },
    });
    expect(emptyMounted.findAttr('data-briefing-state', 'empty')).toHaveLength(1);
    expect(emptyMounted.findAttr('data-briefing-mark-all', 'true')).toHaveLength(0);

    unmountAll();
    const noCursor = await openInbox({
      locale: 'en', items: [], onOpen: vi.fn(),
      briefing: { attention: false, data: { window: 20, cursor: null, has_attention: false, runs: [] } },
    });
    expect(noCursor.findAttr('data-briefing-state', 'no-cursor')).toHaveLength(1);
    expect(noCursor.findAttr('data-briefing-mark-all', 'true')).toHaveLength(0);
  });

  test('openDecisionInbox("briefing") from closed state focuses and scrolls briefing section instead of first item', async () => {
    const scrollIntoView = vi.fn();
    const mounted = await mountInbox(createElement(DecisionInbox, {
      items: FIVE_ITEMS.slice(0, 2),
      locale: 'en',
      onOpen: vi.fn(),
      briefing: {
        attention: true,
        data: { window: 20, cursor: { event_id: 1, at: 1764460800 }, has_attention: true, runs: [] },
      },
    }));
    const origCreateElement = mounted.doc.createElement.bind(mounted.doc);
    mounted.doc.createElement = ((tag: string) => {
      const el = origCreateElement(tag);
      if (tag.toLowerCase() === 'section') {
        Object.assign(el, { scrollIntoView });
      }
      return el;
    }) as typeof mounted.doc.createElement;
    const rows = () => mounted.body.querySelectorAll('[data-inbox-run]');
    Object.assign(mounted.doc, { getElementById: (id: string) => {
      const panel = mounted.body.find('DIV', (node) => node.getAttribute('id') === id);
      return panel ? Object.assign(panel, { querySelector: () => rows()[0] ?? null }) : null;
    } });

    await act(async () => { openDecisionInbox('briefing'); });

    const briefingSection = mounted.body.find('SECTION', (node) => node.getAttribute('data-briefing-section') === 'true');
    assert(briefingSection, 'Expected briefing section to be mounted');
    expect(mounted.doc.activeElement).toBe(briefingSection);
    expect(mounted.doc.activeElement).not.toBe(rows()[0]);
    expect(scrollIntoView).toHaveBeenCalledWith({ block: 'nearest' });

    // Calling openDecisionInbox('briefing') while already open also scrolls and focuses the briefing section directly.
    rows()[0].focus();
    expect(mounted.doc.activeElement).toBe(rows()[0]);
    scrollIntoView.mockClear();

    await act(async () => { openDecisionInbox('briefing'); });
    expect(mounted.doc.activeElement).toBe(briefingSection);
    expect(scrollIntoView).toHaveBeenCalledWith({ block: 'nearest' });
  });

  test('source-scan guard: DecisionInbox and BriefingRunBlock stay free of run mutations and Term imports', () => {
    for (const src of [decisionInboxSource, briefingRunBlockSource]) {
      expect(src).not.toMatch(/finalizeRun|rollbackRun|startRun|pauseRun|resumeRun|fetch\(/);
      expect(src).not.toMatch(/from\s+['"][^'"]*term\//);
    }
  });
});
