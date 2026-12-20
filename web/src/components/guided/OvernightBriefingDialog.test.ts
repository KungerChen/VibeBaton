/** Red-first contract tests for Studio Workbench Phase 6, Milestone 2 (Overnight Briefing view). */
import { act, createElement, type ComponentProps } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, assert, describe, expect, expectTypeOf, test, vi } from 'vitest';
import App from '../../App';
import {
  BatonApiClient,
  type BriefingResponse,
  type BriefingSeenResponse,
  type GuidedSession,
  type InboxItem,
} from '../../api/client';
import { type Locale } from '../../i18n/messages';
import { closeAllOverlays, openExclusiveOverlay } from '../../lib/overlay';
import { TestDocument, TestNode, collectElements, type TestElement } from '../../testSupport/reactDom';
import type { RunListItem } from '../../types/graph';
import { buildPaletteCommands, type PaletteContext, type PaletteHandlers } from '../palette/registry';
import { BriefingRunBlock } from './BriefingRunBlock';
import { DecisionInbox } from './DecisionInbox';
import { OvernightBriefingDialog, type OvernightBriefingDialogProps } from './OvernightBriefingDialog';

const { readFileSync } = await vi.importActual<{ readFileSync(path: URL, encoding: 'utf8'): string }>('node:fs');

vi.mock('../CanvasWorkspace', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../CanvasWorkspace')>()),
  CanvasWorkspace: () => null,
}));
vi.mock('../lab/LabHost', () => ({
  LabHost: ({ active, renderHeader }: { active: boolean; renderHeader(lab: { graphName: string; replayActive: boolean; onOpenGuide(): void }): unknown }) =>
    active ? renderHeader({ graphName: 'Lab', replayActive: false, onOpenGuide: () => {} }) : null,
}));

const COUNT_KEYS = [
  'run_completed',
  'run_failed',
  'run_paused',
  'run_resumed',
  'milestones_passed',
  'milestones_rejected',
  'tasks_passed',
  'tasks_failed',
  'tasks_escalated',
  'gate_passed',
  'gate_failed',
  'decisions_resolved',
  'other',
] as const;

const CURSOR_AT = 1764460800;

const WAITING_ITEM_A: InboxItem = {
  id: 'run-a|waiting_human|M1|T1',
  run_id: 'run-a',
  kind: 'waiting_human',
  severity: 'warning',
  title: 'Human decision required',
  message: 'Confirm retry for T1',
  target: { stage: 'build', milestone_id: 'M1', task_id: 'T1' },
  created_at: 1764461200,
};

function makeDigestBriefing(): BriefingResponse {
  const runCNotables = [
    ...Array.from({ length: 19 }, (_, idx) => ({
      event_id: 111 + idx,
      type: 'run_paused',
      kind: 'run_paused',
      created_at: 1764461700 + idx * 30,
      milestone_id: null,
      task_id: null,
      message: `Pause note ${String(idx + 1).padStart(2, '0')}`,
      exit_code: null,
    })),
    {
      event_id: 135,
      type: 'run_completed',
      kind: 'run_completed',
      created_at: 1764462900,
      milestone_id: null,
      task_id: null,
      message: 'Run completed cleanly',
      exit_code: null,
    },
  ];

  return {
    window: 20,
    cursor: { event_id: 100, at: CURSOR_AT },
    has_attention: true,
    runs: [
      {
        run_id: 'run-a',
        status: 'FAILED',
        since: { event_id: 100, at: CURSOR_AT },
        event_count: 5,
        first_event_id: 101,
        last_event_id: 105,
        first_event_at: 1764460900,
        last_event_at: 1764461200,
        counts: {
          run_completed: 0,
          run_failed: 1,
          run_paused: 0,
          run_resumed: 0,
          milestones_passed: 1,
          milestones_rejected: 0,
          tasks_passed: 1,
          tasks_failed: 1,
          tasks_escalated: 0,
          gate_passed: 0,
          gate_failed: 1,
          decisions_resolved: 0,
          other: 0,
        },
        notable_total: 3,
        notable: [
          {
            event_id: 102,
            type: 'task_failed',
            kind: 'task_failed',
            created_at: 1764461000,
            milestone_id: 'M1',
            task_id: 'T1',
            message: 'Task T1 failed unit check',
            exit_code: null,
          },
          {
            event_id: 103,
            type: 'gate_failed',
            kind: 'gate_receipt',
            created_at: 1764461100,
            milestone_id: 'M1',
            task_id: 'T1',
            message: 'Gate check failed',
            exit_code: 2,
          },
          {
            event_id: 105,
            type: 'run_failed',
            kind: 'run_failed',
            created_at: 1764461200,
            milestone_id: null,
            task_id: null,
            message: 'Run stopped after gate failure',
            exit_code: null,
          },
        ],
        waiting: [WAITING_ITEM_A],
        has_failure: true,
        has_waiting: true,
        target: { stage: 'build' },
      },
      {
        run_id: 'run-b',
        status: 'RUNNING',
        since: { event_id: 100, at: CURSOR_AT },
        event_count: 4,
        first_event_id: 106,
        last_event_id: 109,
        first_event_at: 1764461300,
        last_event_at: 1764461600,
        counts: {
          run_completed: 0,
          run_failed: 0,
          run_paused: 0,
          run_resumed: 1,
          milestones_passed: 0,
          milestones_rejected: 0,
          tasks_passed: 1,
          tasks_failed: 0,
          tasks_escalated: 0,
          gate_passed: 2,
          gate_failed: 0,
          decisions_resolved: 0,
          other: 0,
        },
        notable_total: 0,
        notable: [],
        waiting: [],
        has_failure: false,
        has_waiting: false,
        target: { stage: 'build' },
      },
      {
        run_id: 'run-c',
        status: 'COMPLETED',
        since: { event_id: 100, at: CURSOR_AT },
        event_count: 27,
        first_event_id: 110,
        last_event_id: 136,
        first_event_at: 1764461700,
        last_event_at: 1764463000,
        counts: {
          run_completed: 1,
          run_failed: 0,
          run_paused: 22,
          run_resumed: 0,
          milestones_passed: 1,
          milestones_rejected: 0,
          tasks_passed: 0,
          tasks_failed: 0,
          tasks_escalated: 0,
          gate_passed: 0,
          gate_failed: 0,
          decisions_resolved: 1,
          other: 2,
        },
        notable_total: 23,
        notable: runCNotables,
        waiting: [],
        has_failure: false,
        has_waiting: false,
        target: { stage: 'signoff' },
      },
    ],
  };
}

function setupDomEnv(initialStorage: Record<string, string> = {}) {
  const doc = new TestDocument();
  const augmentedDoc = Object.assign(doc, {
    visibilityState: 'visible' as DocumentVisibilityState,
    querySelectorAll: () => [],
    getElementById: (id: string) => collectElements(doc, (el) => el.getAttribute('id') === id)[0] ?? null,
  });
  const stored = new Map<string, string>(Object.entries(initialStorage));
  const localStorage = {
    getItem: (key: string) => stored.get(key) ?? null,
    setItem: (key: string, value: string) => stored.set(key, value),
    removeItem: (key: string) => stored.delete(key),
  };
  const win = Object.assign(new TestNode(0, 'window'), {
    localStorage,
    HTMLIFrameElement: class {},
    location: { hash: '', search: '' },
    matchMedia: () => ({ matches: true }),
  });
  win.appendChild(doc);
  vi.stubGlobal('window', win);
  vi.stubGlobal('localStorage', localStorage);
  vi.stubGlobal('document', augmentedDoc);
  vi.stubGlobal(
    'StorageEvent',
    class extends Event {
      constructor(type: string, init: StorageEventInit) {
        super(type);
        Object.assign(this, init);
      }
    },
  );
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);

  const container = doc.createElement('div');
  doc.body.appendChild(container);
  const root = createRoot(container as unknown as HTMLElement);
  return { doc: augmentedDoc, win, container, root, stored };
}

function clickElement(target: TestElement) {
  act(() => {
    target.dispatchEvent(new Event('click', { bubbles: true, cancelable: true }));
  });
}

function dispatchKey(target: TestNode, key: string, extra: Record<string, unknown> = {}) {
  const event = Object.assign(new Event('keydown', { bubbles: true, cancelable: true }), {
    key,
    ctrlKey: false,
    metaKey: false,
    altKey: false,
    shiftKey: false,
    ...extra,
  });
  act(() => {
    target.dispatchEvent(event);
  });
  return event;
}

function assertFormattedCursorTimestamp(text: string, unixSeconds: number) {
  const d = new Date(unixSeconds * 1000);
  const year = String(d.getFullYear());
  const day = String(d.getDate());
  const minutes = `:${String(d.getMinutes()).padStart(2, '0')}`;
  expect(text).toContain(year);
  expect(text).toContain(day);
  expect(text).toContain(minutes);
  expect(text).not.toContain('1970');
  expect(text).not.toContain(String(unixSeconds));
}

function makePaletteHandlers(): PaletteHandlers {
  return {
    navigate: vi.fn(),
    backToWorkbench: vi.fn(),
    openSettings: vi.fn(),
    openDockTab: vi.fn(),
    openGlossary: vi.fn(),
    openBriefing: vi.fn(),
    setTermLens: vi.fn(),
    setTheme: vi.fn(),
    setLocale: vi.fn(),
    setSound: vi.fn(),
    setMotion: vi.fn(),
    setTypewriter: vi.fn(),
  };
}

function makePaletteContext(overrides: Partial<PaletteContext> = {}): PaletteContext {
  return {
    serverConnected: true,
    inLab: false,
    followedRun: null,
    dockMounted: false,
    prefs: {
      termLens: true,
      theme: 'dark',
      locale: 'en',
      sound: false,
      motion: 'system',
      typewriter: true,
    },
    ...overrides,
  };
}

describe('1. Exports, API client, DecisionInbox & palette contract', () => {
  let root: Root | undefined;

  afterEach(async () => {
    await act(async () => {
      root?.unmount();
    });
    root = undefined;
    closeAllOverlays();
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  test('exports OvernightBriefingDialog with locked prop shape and BriefingRunBlock', () => {
    expect(typeof OvernightBriefingDialog).toBe('function');
    expect(typeof BriefingRunBlock).toBe('function');
    expectTypeOf<ComponentProps<typeof OvernightBriefingDialog>>().toEqualTypeOf<OvernightBriefingDialogProps>();
    expectTypeOf<OvernightBriefingDialogProps>().toEqualTypeOf<{
      open: boolean;
      locale: Locale;
      briefing: BriefingResponse | null;
      onClose(): void;
      onOpenRun(runId: string, stage: 'build' | 'signoff'): void;
      onOpenItem(item: InboxItem): void;
      onMarkRead(runId?: string): void | Promise<void>;
    }>();
  });

  test('BatonApiClient implements getBriefing, markBriefingSeen, and recordBriefingLeave in local and demo modes', async () => {
    const digest = makeDigestBriefing();
    const seenAll: BriefingSeenResponse = { cursor: { event_id: 136, at: 1764463100 }, run_id: null };
    const seenRun: BriefingSeenResponse = { cursor: { event_id: 100, at: 1764460800 }, run_id: 'run-a' };

    const localFetch = vi.fn<typeof fetch>()
      .mockResolvedValueOnce(Response.json({ status: 'ok', version: 'test' }))
      .mockResolvedValueOnce(Response.json(digest))
      .mockResolvedValueOnce(Response.json(seenAll))
      .mockResolvedValueOnce(Response.json(seenRun))
      .mockResolvedValueOnce(Response.json(seenAll));

    const localClient = new BatonApiClient('', localFetch);
    await expect(localClient.init()).resolves.toBe('local');
    await expect(localClient.getBriefing()).resolves.toEqual(digest);
    await expect(localClient.markBriefingSeen()).resolves.toEqual(seenAll);
    const workspace = { path: '/project', generation: 2 };
    await expect(localClient.markBriefingSeen('run-a')).resolves.toEqual(seenRun);
    localClient.recordBriefingLeave();
    expect(localFetch).toHaveBeenCalledTimes(4);
    localClient.recordBriefingLeave(workspace);

    expect(localFetch.mock.calls.slice(1, 4)).toEqual([
      ['/api/briefing', { method: 'GET' }],
      ['/api/briefing/seen', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({}) }],
      ['/api/briefing/seen', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ run_id: 'run-a' }) }],
    ]);

    const [leaveUrl, leaveInit] = localFetch.mock.calls[4];
    expect(leaveUrl).toBe('/api/briefing/seen');
    expect(leaveInit).toEqual({
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ expected_workspace: workspace }),
      keepalive: true,
    });

    const demoFetch = vi.fn<typeof fetch>();
    const demoClient = new BatonApiClient('', demoFetch);
    await expect(demoClient.getBriefing()).resolves.toEqual({
      window: 20,
      cursor: null,
      has_attention: false,
      runs: [],
    });
    await expect(demoClient.markBriefingSeen()).resolves.toBeDefined();
    await expect(demoClient.markBriefingSeen('run-a')).resolves.toBeDefined();
    demoClient.recordBriefingLeave();
    expect(demoFetch).not.toHaveBeenCalled();
  });

  test('DecisionInbox handles omitted briefing, attention=true mark+entry, and attention=false entry without mark', async () => {
    const env = setupDomEnv();
    root = env.root;

    const findTrigger = () => {
      const btn = collectElements(env.container, (el) => el.tagName === 'BUTTON' && el.hasAttribute('aria-expanded'))[0];
      assert(btn, 'DecisionInbox trigger missing');
      return btn;
    };

    // 1. Omitted briefing prop: no mark and no entry
    await act(async () => {
      root!.render(createElement(DecisionInbox, { locale: 'en', items: [], onOpen: vi.fn() }));
    });
    expect(collectElements(env.container, (el) => el.hasAttribute('data-briefing-mark'))).toHaveLength(0);
    clickElement(findTrigger());
    expect(collectElements(env.container, (el) => el.hasAttribute('data-briefing-entry'))).toHaveLength(0);

    // 2. briefing={{ attention: true, onOpen }}: visible text mark inside trigger + entry closes popover and opens briefing
    const onOpenAttention = vi.fn();
    await act(async () => {
      root!.render(
        createElement(DecisionInbox, {
          locale: 'en',
          items: [],
          onOpen: vi.fn(),
          briefing: { attention: true, onOpen: onOpenAttention },
        }),
      );
    });
    // Ensure popover is closed first
    if (findTrigger().getAttribute('aria-expanded') === 'true') clickElement(findTrigger());
    const mark = collectElements(findTrigger(), (el) => el.tagName === 'SPAN' && el.getAttribute('data-briefing-mark') === 'true')[0];
    assert(mark, 'Expected <span data-briefing-mark="true"> inside DecisionInbox trigger');
    expect(mark.textContent.trim().length).toBeGreaterThan(0);

    clickElement(findTrigger());
    expect(findTrigger().getAttribute('aria-expanded')).toBe('true');
    const entryBtn = collectElements(env.container, (el) => el.tagName === 'BUTTON' && el.getAttribute('data-briefing-entry') === 'true')[0];
    assert(entryBtn, 'Expected <button data-briefing-entry="true"> inside DecisionInbox popover');
    clickElement(entryBtn);
    expect(onOpenAttention).toHaveBeenCalledOnce();
    expect(findTrigger().getAttribute('aria-expanded')).toBe('false');

    // 3. briefing={{ attention: false, onOpen }}: no mark on trigger, entry still rendered in popover
    const onOpenQuiet = vi.fn();
    await act(async () => {
      root!.render(
        createElement(DecisionInbox, {
          locale: 'en',
          items: [],
          onOpen: vi.fn(),
          briefing: { attention: false, onOpen: onOpenQuiet },
        }),
      );
    });
    expect(collectElements(findTrigger(), (el) => el.hasAttribute('data-briefing-mark'))).toHaveLength(0);
    clickElement(findTrigger());
    const quietEntry = collectElements(env.container, (el) => el.tagName === 'BUTTON' && el.getAttribute('data-briefing-entry') === 'true')[0];
    assert(quietEntry, 'Expected [data-briefing-entry="true"] when attention=false');
    clickElement(quietEntry);
    expect(onOpenQuiet).toHaveBeenCalledOnce();
    expect(findTrigger().getAttribute('aria-expanded')).toBe('false');
  });

  test('buildPaletteCommands includes nav.briefing only when serverConnected is true', () => {
    const handlers = makePaletteHandlers();
    const localCommands = buildPaletteCommands(makePaletteContext({ serverConnected: true }), handlers);
    const briefingCmd = localCommands.find((cmd) => cmd.id === 'nav.briefing');
    assert(briefingCmd, 'Expected nav.briefing command when serverConnected=true');
    expect(briefingCmd.group).toBe('navigation');
    expect(briefingCmd.label.en.trim().length).toBeGreaterThan(0);
    expect(briefingCmd.label.zh.trim().length).toBeGreaterThan(0);
    briefingCmd.run();
    expect(handlers.openBriefing).toHaveBeenCalledOnce();

    const offlineCommands = buildPaletteCommands(makePaletteContext({ serverConnected: false }), makePaletteHandlers());
    expect(offlineCommands.find((cmd) => cmd.id === 'nav.briefing')).toBeUndefined();
  });
});

describe('2. OvernightBriefingDialog & BriefingRunBlock DOM contract', () => {
  let root: Root | undefined;

  afterEach(async () => {
    await act(async () => {
      root?.unmount();
    });
    root = undefined;
    closeAllOverlays();
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  function renderDialog(
    env: ReturnType<typeof setupDomEnv>,
    props: Partial<OvernightBriefingDialogProps> & Pick<OvernightBriefingDialogProps, 'open' | 'locale' | 'briefing'>,
  ) {
    return act(async () => {
      root!.render(
        createElement(OvernightBriefingDialog, {
          onClose: vi.fn(),
          onOpenRun: vi.fn(),
          onOpenItem: vi.fn(),
          onMarkRead: vi.fn(),
          ...props,
        }),
      );
    });
  }

  function getDialog(container: TestElement): TestElement {
    const dialog = collectElements(
      container,
      (el) => el.tagName === 'DIALOG' && el.getAttribute('data-briefing-dialog') === 'true',
    )[0];
    assert(dialog, 'Expected <dialog data-briefing-dialog="true">');
    return dialog;
  }

  test('renders null when closed, loading when briefing=null, and bilingual headings', async () => {
    const env = setupDomEnv();
    root = env.root;

    await renderDialog(env, { open: false, locale: 'en', briefing: makeDigestBriefing() });
    expect(collectElements(env.container, (el) => el.hasAttribute('data-briefing-dialog'))).toHaveLength(0);

    await renderDialog(env, { open: true, locale: 'en', briefing: null });
    const enDialog = getDialog(env.container);
    expect(enDialog.open).toBe(true);
    expect(enDialog.getAttribute('data-briefing-state')).toBe('loading');
    expect(enDialog.getAttribute('data-term-skip')).toBe('true');
    expect(collectElements(enDialog, (el) => el.tagName === 'H2')[0]?.textContent.trim()).toBe('Since you left');

    await renderDialog(env, { open: true, locale: 'zh', briefing: null });
    const zhDialog = getDialog(env.container);
    expect(zhDialog.getAttribute('data-briefing-state')).toBe('loading');
    expect(zhDialog.getAttribute('data-term-skip')).toBe('true');
    expect(collectElements(zhDialog, (el) => el.tagName === 'H2')[0]?.textContent.trim()).toBe('离开期间');
  });

  test('renders no-cursor and empty states with cursor date/time and zero run blocks or mark-all button', async () => {
    const env = setupDomEnv();
    root = env.root;

    // no-cursor state
    await renderDialog(env, {
      open: true,
      locale: 'en',
      briefing: { window: 20, cursor: null, has_attention: false, runs: [] },
    });
    const noCursorDialog = getDialog(env.container);
    expect(noCursorDialog.getAttribute('data-briefing-state')).toBe('no-cursor');
    expect(noCursorDialog.textContent).toMatch(/no time away is recorded/i);
    expect(collectElements(noCursorDialog, (el) => el.hasAttribute('data-briefing-run'))).toHaveLength(0);
    expect(collectElements(noCursorDialog, (el) => el.hasAttribute('data-briefing-mark-all'))).toHaveLength(0);

    // empty state
    await renderDialog(env, {
      open: true,
      locale: 'en',
      briefing: { window: 20, cursor: { event_id: 10, at: CURSOR_AT }, has_attention: false, runs: [] },
    });
    const emptyDialog = getDialog(env.container);
    expect(emptyDialog.getAttribute('data-briefing-state')).toBe('empty');
    assertFormattedCursorTimestamp(emptyDialog.textContent, CURSOR_AT);
    expect(emptyDialog.textContent.trim().length).toBeGreaterThan(0);
    expect(collectElements(emptyDialog, (el) => el.hasAttribute('data-briefing-run'))).toHaveLength(0);
    expect(collectElements(emptyDialog, (el) => el.hasAttribute('data-briefing-mark-all'))).toHaveLength(0);
  });

  test('renders digest state with exact server order, all 13 counts, notable overflow, honest status colours, zero cost, and action callbacks', async () => {
    const env = setupDomEnv();
    root = env.root;
    const digest = makeDigestBriefing();
    const onOpenRun = vi.fn();
    const onOpenItem = vi.fn();
    const onMarkRead = vi.fn();

    await renderDialog(env, {
      open: true,
      locale: 'en',
      briefing: digest,
      onOpenRun,
      onOpenItem,
      onMarkRead,
    });

    const dialog = getDialog(env.container);
    expect(dialog.getAttribute('data-briefing-state')).toBe('digest');
    expect(dialog.getAttribute('data-term-skip')).toBe('true');
    assertFormattedCursorTimestamp(dialog.textContent, CURSOR_AT);

    // No cost or currency anywhere in dialog
    expect(dialog.textContent).not.toContain('$');
    expect(dialog.textContent).not.toMatch(/\bcost\b/i);
    expect(dialog.textContent).not.toContain('费用');

    const markAllBtn = collectElements(dialog, (el) => el.getAttribute('data-briefing-mark-all') === 'true')[0];
    assert(markAllBtn, 'Expected [data-briefing-mark-all="true"] button');

    const runBlocks = collectElements(dialog, (el) => el.hasAttribute('data-briefing-run'));
    expect(runBlocks.map((el) => el.getAttribute('data-briefing-run'))).toEqual(['run-a', 'run-b', 'run-c']);
    const [runA, runB, runC] = runBlocks;

    // All 13 count entries per run block, zero shown as "0", "other" labelled "Other events"
    for (const [idx, block] of runBlocks.entries()) {
      const expectedCounts = digest.runs[idx].counts;
      for (const key of COUNT_KEYS) {
        const countEl = collectElements(block, (el) => el.getAttribute('data-briefing-count') === key)[0];
        assert(countEl, `Missing [data-briefing-count="${key}"] in ${digest.runs[idx].run_id}`);
        expect(countEl.textContent).toContain(String(expectedCounts[key]));
        if (key === 'other') {
          expect(countEl.textContent).toContain('Other events');
        }
      }
    }

    // Notable events rendered in order + gate_failed shows non-zero exit code
    const runAText = runA.textContent;
    const pos1 = runAText.indexOf('Task T1 failed unit check');
    const pos2 = runAText.indexOf('Gate check failed');
    const pos3 = runAText.indexOf('Run stopped after gate failure');
    expect(pos1).toBeGreaterThanOrEqual(0);
    expect(pos2).toBeGreaterThan(pos1);
    expect(pos3).toBeGreaterThan(pos2);
    expect(runAText).toContain('2');

    // Run C renders 20 notables in order and states both 20 and 23 in overflow note
    const runCText = runC.textContent;
    const firstPauseIdx = runCText.indexOf('Pause note 01');
    const lastPauseIdx = runCText.indexOf('Pause note 19');
    const completedIdx = runCText.indexOf('Run completed cleanly');
    expect(firstPauseIdx).toBeGreaterThanOrEqual(0);
    expect(lastPauseIdx).toBeGreaterThan(firstPauseIdx);
    expect(completedIdx).toBeGreaterThan(lastPauseIdx);
    expect(runCText).toContain('20');
    expect(runCText).toContain('23');

    // Status colours & honesty: Run B gate_passed has status-passed; Run C has zero status-passed anywhere
    const runBGatePassed = collectElements(runB, (el) => el.getAttribute('data-briefing-count') === 'gate_passed')[0];
    assert(runBGatePassed);
    const runBGateClasses = [
      runBGatePassed.className,
      ...collectElements(runBGatePassed, () => true).map((el) => el.className),
    ].join(' ');
    expect(runBGateClasses).toMatch(/status-passed/);

    const runCStatusPassedNodes = collectElements(
      runC,
      (el) => /status-passed/.test(el.className) || Object.values(el.attributes).some((v) => /status-passed/.test(v)),
    );
    expect(runCStatusPassedNodes).toHaveLength(0);

    // Action callbacks: open run, open waiting item, mark single run, mark all
    const openRunA = collectElements(runA, (el) => el.getAttribute('data-briefing-open') === 'true')[0];
    assert(openRunA, 'Missing [data-briefing-open="true"] on run-a');
    clickElement(openRunA);
    expect(onOpenRun).toHaveBeenLastCalledWith('run-a', 'build');

    const openRunC = collectElements(runC, (el) => el.getAttribute('data-briefing-open') === 'true')[0];
    assert(openRunC, 'Missing [data-briefing-open="true"] on run-c');
    clickElement(openRunC);
    expect(onOpenRun).toHaveBeenLastCalledWith('run-c', 'signoff');

    const waitingBtn = collectElements(runA, (el) => el.getAttribute('data-briefing-waiting') === WAITING_ITEM_A.id)[0];
    assert(waitingBtn, 'Missing [data-briefing-waiting] button on run-a');
    clickElement(waitingBtn);
    expect(onOpenItem).toHaveBeenCalledWith(WAITING_ITEM_A);

    const markRunA = collectElements(runA, (el) => el.getAttribute('data-briefing-mark-run') === 'true')[0];
    assert(markRunA, 'Missing [data-briefing-mark-run="true"] on run-a');
    clickElement(markRunA);
    expect(onMarkRead).toHaveBeenLastCalledWith('run-a');

    clickElement(markAllBtn);
    expect(onMarkRead).toHaveBeenLastCalledWith();

    // ZH localization checks: "离开期间", "其他事件", no billing text
    await renderDialog(env, {
      open: true,
      locale: 'zh',
      briefing: digest,
      onOpenRun,
      onOpenItem,
      onMarkRead,
    });
    const zhDialog = getDialog(env.container);
    expect(collectElements(zhDialog, (el) => el.tagName === 'H2')[0]?.textContent.trim()).toBe('离开期间');
    expect(zhDialog.textContent).not.toContain('$');
    expect(zhDialog.textContent).not.toMatch(/\bcost\b/i);
    expect(zhDialog.textContent).not.toContain('费用');
    const zhOtherEl = collectElements(zhDialog, (el) => el.getAttribute('data-briefing-count') === 'other')[0];
    expect(zhOtherEl?.textContent).toContain('其他事件');
  });

  test('shows policy counts independently and looks up close-out receipts beyond the notable window', async () => {
    const env = setupDomEnv();
    root = env.root;
    const briefing = makeDigestBriefing();
    const digest = briefing.runs[2];
    const run = { ...digest, human_approvals: 1, policy_auto_handled: 3, open_scope_deferrals: 1,
      counts: { ...digest.counts, decisions_resolved: 2, scope_deferred: 2, scope_deferred_resolved: 1,
        auto_approved: 1, policy_updated: 3 } };
    const deferral = { milestone_id: 'M1', source_task_id: 'T2', criterion_refs: ['2'],
      items: [{ missing_behavior: 'Check workbook calculation mode' }] };
    const fetcher = vi.fn(async (path: string) => Response.json(path.startsWith('/api/briefing?') ? {
      run_id: 'run-c', scope_deferrals: [
        { ...deferral, deferral_id: 'closed', resolved_event_id: 109, gate_receipt_event_id: 108 },
        { ...deferral, deferral_id: 'open', resolved_event_id: null, gate_receipt_event_id: null },
      ],
    } : {
      run_id: 'run-c', receipts: [{ event_id: 108, scope: 'milestone', target_id: 'M1', exit_code: 0, command: 'npm test' }],
    }));
    vi.stubGlobal('fetch', fetcher);
    await renderDialog(env, { open: true, locale: 'en', briefing: { ...briefing, runs: [run] } });
    const dialog = getDialog(env.container);
    expect(fetcher.mock.calls.map(([path]) => path)).toEqual(['/api/briefing?run_id=run-c', '/api/runs/run-c/handoffs']);
    expect(dialog.textContent).toContain('Decisions resolved2');
    expect(dialog.textContent).toContain('Human approval1');
    expect(dialog.textContent).toContain('Policy auto-handled3');
    expect(dialog.textContent).toContain('Open scope deferrals1');
    const deferrals = collectElements(dialog, (node) => node.hasAttribute('data-scope-deferral'));
    expect(deferrals.map((node) => node.getAttribute('data-deferral-status'))).toEqual(['closed', 'open']);
    const links = collectElements(dialog, (node) => node.hasAttribute('data-deferral-receipt'));
    expect(links).toHaveLength(1);
    const [receipt] = collectElements(dialog, (node) => node.getAttribute('data-milestone-receipt') === '108');
    expect(links[0].getAttribute('href')).toBe(`#${encodeURIComponent(receipt.getAttribute('id')!)}`);
    expect(receipt.textContent).toContain('npm test');
  });
});

describe('3. Mounted <App /> briefing integration', () => {
  let root: Root | undefined;

  async function mountApp(options: {
    mode?: 'local' | 'demo';
    hash?: string;
    runs?: RunListItem[];
    inboxItems?: InboxItem[];
    briefing?: BriefingResponse;
  } = {}) {
    const {
      mode = 'local',
      hash = '#/blueprint',
      runs = [],
      inboxItems = [],
      briefing = makeDigestBriefing(),
    } = options;
    const env = setupDomEnv({ 'vibebaton.locale': 'en', 'vibebaton.motion': 'system' });
    root = env.root;
    const location = { hash, search: '' };
    Object.assign(window, {
      location,
      setInterval,
      clearInterval,
      history: {
        state: null as unknown,
        replaceState(state: unknown, _: string, next: string) {
          this.state = state;
          location.hash = next;
        },
      },
    });
    vi.stubGlobal('EventSource', class extends EventTarget { close() {} });

    const session: GuidedSession = {
      schema_version: 1,
      active_stage: 'blueprint',
      active_run_id: null,
      workspace_path: '/repo',
      open_human_gate: null,
      open_drawer: null,
      brainstorm: { messages: [], checklist: [], latest_rfc_draft: '', selected_l0_model: null, has_online_draft: false },
      workflow: {
        mode: 'overnight',
        lineup: { roles: { brainstorm_and_final_gate: 'codex' }, model_overrides: {} },
        preset: null,
        panel_enabled: false,
        launch_request_id: null,
      },
    };

    const api = BatonApiClient.prototype;
    vi.spyOn(api, 'init').mockResolvedValue(mode);
    vi.spyOn(api, 'getGuidedSession').mockResolvedValue(session);
    vi.spyOn(api, 'saveGuidedSession').mockResolvedValue(session);
    vi.spyOn(api, 'getDismissedAttention').mockResolvedValue([]);
    vi.spyOn(api, 'getInbox').mockResolvedValue({ items: inboxItems, window: 20 });
    const getBriefingSpy = vi.spyOn(api, 'getBriefing').mockResolvedValue(briefing);
    const markBriefingSeenSpy = vi.spyOn(api, 'markBriefingSeen').mockImplementation(async (runId) => ({
      cursor: { event_id: 200, at: 1764464000 },
      run_id: runId ?? null,
    }));
    const recordLeaveSpy = vi.spyOn(api, 'recordBriefingLeave').mockImplementation(() => {});
    vi.spyOn(api, 'listRuns').mockResolvedValue(runs);
    vi.spyOn(api, 'getWorkspaceInfo').mockResolvedValue({
      path: '/repo',
      is_git_repo: true,
      branch: 'main',
      has_commits: true,
      has_rfc: true,
    });
    vi.spyOn(api, 'getCliRegistry').mockResolvedValue({ schema_version: 1, drivers: [], tags: [] });
    vi.spyOn(api, 'scanCliRegistry').mockResolvedValue({
      scan: { drivers: [], http_api_keys_present: [], scanned_at: 1 },
      lineup: { ready: false, source: 'cli', roles: {}, notes_en: '', notes_zh: '' },
    });
    vi.spyOn(api, 'getL0Models').mockResolvedValue({ models: [], auto_selected: null });
    vi.spyOn(api, 'getRun').mockImplementation(async (id) => ({
      run: {
        id,
        status: runs.find((item) => item.id === id)?.status
          ?? briefing.runs.find((item) => item.run_id === id)?.status ?? 'RUNNING',
        parent_run_id: null,
        base_ref: null,
        start_sha: null,
        result_sha: null,
      },
      milestones: [],
      tasks: [],
      events: [],
      quotas: [],
    }));
    vi.spyOn(api, 'getRunHandoffs').mockImplementation(async (id) => ({ run_id: id, handoffs: [], receipts: [] }));

    await act(async () => {
      env.root.render(createElement(App));
    });

    const find = (selector: string, within = env.container) => {
      const element = collectElements(within, (el) => el.closest(selector) === el)[0];
      assert(element, `Missing ${selector}`);
      return element;
    };
    const briefings = () => collectElements(env.container, (el) => el.getAttribute('data-briefing-dialog') === 'true');
    const palettes = () => collectElements(env.container, (el) => el.getAttribute('data-command-palette') === 'true');

    return {
      ...env,
      find,
      briefings,
      palettes,
      getBriefingSpy,
      markBriefingSeenSpy,
      recordLeaveSpy,
    };
  }

  afterEach(async () => {
    await act(async () => {
      root?.unmount();
    });
    root = undefined;
    closeAllOverlays();
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  test('never opens automatically on mount and enforces the single-overlay rule with Glossary and Ctrl+K palette', async () => {
    const app = await mountApp({ briefing: makeDigestBriefing() });
    expect(app.briefings()).toHaveLength(0);

    // Opening briefing closes any active exclusive overlay
    const closeGlossarySpy = vi.fn();
    await act(async () => openExclusiveOverlay('glossary', closeGlossarySpy));

    const inboxTrigger = app.find('button[aria-expanded]', app.find('.decision-inbox'));
    clickElement(inboxTrigger);
    await act(async () => clickElement(app.find('button[data-briefing-entry="true"]')));

    expect(closeGlossarySpy).toHaveBeenCalledOnce();
    expect(app.briefings()).toHaveLength(1);
    const dialog = app.briefings()[0];
    expect(dialog.open).toBe(true);

    // Pressing Ctrl+K while briefing is open closes briefing and opens palette
    dispatchKey(dialog, 'k', { ctrlKey: true });
    expect(app.briefings()).toHaveLength(0);
    expect(app.palettes()).toHaveLength(1);
    expect(app.palettes()[0].open).toBe(true);
  });

  test('navigates to the exact same hash route as DecisionInbox when opening a waiting item or run block', async () => {
    const app = await mountApp({
      inboxItems: [WAITING_ITEM_A],
      briefing: makeDigestBriefing(),
    });

    // 1. DecisionInbox route for WAITING_ITEM_A
    const inboxTrigger = app.find('button[aria-expanded]', app.find('.decision-inbox'));
    clickElement(inboxTrigger);
    await act(async () => clickElement(app.find('[data-inbox-run="run-a"]')));
    const inboxHash = window.location.hash;
    expect(inboxHash).toBe('#/run/run-a/build');

    // Navigate away so we observe briefing navigation clearly
    clickElement(app.find('button[data-palette-trigger="true"]'));
    await act(async () => clickElement(app.find('[data-palette-option="nav.lab"]')));
    expect(window.location.hash).toBe('#/lab');

    // Return to workbench via palette and open briefing
    clickElement(app.find('button[data-palette-trigger="true"]'));
    await act(async () => clickElement(app.find('[data-palette-option="nav.workbench"]')));
    clickElement(app.find('button[data-palette-trigger="true"]'));
    await act(async () => clickElement(app.find('[data-palette-option="nav.briefing"]')));
    expect(app.briefings()).toHaveLength(1);

    // Click waiting item inside briefing -> exact same hash as DecisionInbox and dialog closes
    await act(async () => clickElement(app.find(`[data-briefing-waiting="${WAITING_ITEM_A.id}"]`, app.briefings()[0])));
    expect(window.location.hash).toBe(inboxHash);
    expect(app.briefings()).toHaveLength(0);

    // Reopen briefing and click run-c block -> #/run/run-c/signoff and dialog closes
    clickElement(app.find('button[aria-expanded]', app.find('.decision-inbox')));
    clickElement(app.find('button[data-briefing-entry="true"]'));
    const runC = app.find('[data-briefing-run="run-c"]', app.briefings()[0]);
    await act(async () => clickElement(app.find('[data-briefing-open="true"]', runC)));
    expect(window.location.hash).toBe('#/run/run-c/signoff');
    expect(app.briefings()).toHaveLength(0);
  });

  test('mark as read updates one run and mark all clears the inbox briefing mark', async () => {
    const initial = makeDigestBriefing();
    const afterSingleRun: BriefingResponse = {
      ...initial,
      runs: initial.runs.filter((run) => run.run_id !== 'run-a'),
      has_attention: false,
    };
    const afterAllRuns: BriefingResponse = {
      window: 20,
      cursor: { event_id: 200, at: 1764464000 },
      has_attention: false,
      runs: [],
    };

    const app = await mountApp({ briefing: initial });
    const inboxContainer = app.find('.decision-inbox');
    expect(collectElements(inboxContainer, (el) => el.getAttribute('data-briefing-mark') === 'true')).toHaveLength(1);

    // Open briefing dialog
    clickElement(app.find('button[aria-expanded]', inboxContainer));
    clickElement(app.find('button[data-briefing-entry="true"]'));

    const initialGetCount = app.getBriefingSpy.mock.calls.length;
    app.getBriefingSpy.mockResolvedValueOnce(afterSingleRun);

    const runA = app.find('[data-briefing-run="run-a"]', app.briefings()[0]);
    await act(async () => {
      app.find('[data-briefing-mark-run="true"]', runA).dispatchEvent(new Event('click', { bubbles: true, cancelable: true }));
    });
    expect(app.markBriefingSeenSpy).toHaveBeenCalledWith('run-a', undefined);
    expect(app.getBriefingSpy.mock.calls.length).toBeGreaterThan(initialGetCount);

    // Mark all as read clears the inbox mark
    const countBeforeAll = app.getBriefingSpy.mock.calls.length;
    app.getBriefingSpy.mockResolvedValueOnce(afterAllRuns);
    await act(async () => {
      app.find('[data-briefing-mark-all="true"]', app.briefings()[0]).dispatchEvent(
        new Event('click', { bubbles: true, cancelable: true }),
      );
    });
    expect(app.markBriefingSeenSpy).toHaveBeenLastCalledWith(undefined, undefined);
    expect(app.getBriefingSpy.mock.calls.length).toBeGreaterThan(countBeforeAll);
    expect(collectElements(app.find('.decision-inbox'), (el) => el.hasAttribute('data-briefing-mark'))).toHaveLength(0);
  });

  test('renders no inbox, no briefing entry, no nav.briefing, and records zero leaves in offline demo mode', async () => {
    const app = await mountApp({ mode: 'demo', hash: '#/blueprint' });

    expect(collectElements(app.container, (el) => el.className.split(/\s+/).includes('decision-inbox'))).toHaveLength(0);
    expect(collectElements(app.container, (el) => el.hasAttribute('data-briefing-entry'))).toHaveLength(0);

    clickElement(app.find('button[data-palette-trigger="true"]'));
    expect(app.palettes()).toHaveLength(1);
    expect(collectElements(app.palettes()[0], (el) => el.getAttribute('data-palette-option') === 'nav.briefing')).toHaveLength(0);

    app.doc.visibilityState = 'hidden';
    act(() => {
      app.doc.dispatchEvent(new Event('visibilitychange'));
      app.win.dispatchEvent(new Event('pagehide'));
    });
    expect(app.recordLeaveSpy).not.toHaveBeenCalled();
  });

  test('deduplicates visibilitychange(hidden) + pagehide to one leave call per hide cycle in local mode', async () => {
    const app = await mountApp({ mode: 'local', hash: '#/blueprint' });
    expect(app.recordLeaveSpy).not.toHaveBeenCalled();

    app.doc.visibilityState = 'hidden';
    act(() => {
      app.doc.dispatchEvent(new Event('visibilitychange'));
      app.win.dispatchEvent(new Event('pagehide'));
    });
    expect(app.recordLeaveSpy).toHaveBeenCalledTimes(1);

    app.doc.visibilityState = 'visible';
    act(() => {
      app.doc.dispatchEvent(new Event('visibilitychange'));
    });
    expect(app.recordLeaveSpy).toHaveBeenCalledTimes(1);

    app.doc.visibilityState = 'hidden';
    act(() => {
      app.doc.dispatchEvent(new Event('visibilitychange'));
    });
    expect(app.recordLeaveSpy).toHaveBeenCalledTimes(2);
  });

  test('BriefingRunBlock renders historical runs with null or NaN created_at timestamps without RangeError', () => {
    const doc = new TestDocument();
    vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
    vi.stubGlobal('document', doc);
    vi.stubGlobal('window', { HTMLIFrameElement: class HTMLIFrameElement {}, document: doc });
    const container = doc.createElement('div');
    const testRoot = createRoot(container as unknown as HTMLElement);
    const digest = makeDigestBriefing().runs[0];
    const historicalDigest = {
      ...digest,
      first_event_at: null as unknown as number,
      last_event_at: Number.NaN,
      since: { event_id: 1, at: undefined as unknown as number },
      notable: [
        { ...digest.notable[0], event_id: 901, created_at: null as unknown as number },
        { ...digest.notable[1], event_id: 902, created_at: Number.NaN },
      ],
    };

    try {
      expect(() => {
        act(() => {
          testRoot.render(createElement(BriefingRunBlock, {
            run: historicalDigest,
            cursorEventId: 100,
            locale: 'en',
            onOpenRun: vi.fn(),
            onOpenItem: vi.fn(),
            onMarkRead: vi.fn(),
          }));
        });
      }).not.toThrow();
      expect(container.textContent).toContain('Task T1 failed unit check');
    } finally {
      act(() => testRoot.unmount());
    }
  });
});

describe('4. Static source-scan guard for briefing components', () => {
  const FORBIDDEN_IDENTIFIERS = [
    'startRun',
    'controlRun',
    'finalizeRun',
    'rollbackRun',
    'resolveRunTask',
    'stopAndReplan',
    'saveGuidedSession',
  ] as const;
  const FORBIDDEN_ACTION_WORDS = /\b(start|pause|resume|abort|merge|revert|approve|reject)\b/i;

  test('OvernightBriefingDialog.tsx and BriefingRunBlock.tsx contain no run-mutating actions or Term imports', () => {
    const files = [
      ['OvernightBriefingDialog.tsx', readFileSync(new URL('./OvernightBriefingDialog.tsx', import.meta.url), 'utf8')],
      ['BriefingRunBlock.tsx', readFileSync(new URL('./BriefingRunBlock.tsx', import.meta.url), 'utf8')],
    ] as const;

    for (const [name, source] of files) {
      for (const identifier of FORBIDDEN_IDENTIFIERS) {
        expect(source, `${name} must not contain ${identifier}`).not.toContain(identifier);
      }
      expect(source, `${name} must not contain forbidden action words`).not.toMatch(FORBIDDEN_ACTION_WORDS);
      expect(source, `${name} must not import Term or TermScope`).not.toMatch(/\b(Term|TermScope)\b/);
    }
  });
});
