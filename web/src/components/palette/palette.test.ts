/** Red-first contract tests for Studio Workbench Phase 5, Milestones 1 & 2 (Ctrl+K Navigation Palette). */
import { SETTINGS_ENTRIES } from '../settings/searchIndex';
import { PaletteLauncher } from './PaletteLauncher';
import * as launcherModule from './PaletteLauncher';
import { act, createElement, lazy, StrictMode } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, assert, describe, expect, test, vi } from 'vitest';
import App from '../../App';
import { BatonApiClient, type GuidedSession, type InboxItem } from '../../api/client';
import { loadGlossary } from '../../data/glossary';
import { MESSAGES } from '../../i18n/messages';
import { formatRoute, parseHash } from '../../lib/hashRoute';
import { STUDIO_LOCATIONS } from '../../lib/locations.gen';
import { closeAllOverlays, openExclusiveOverlay } from '../../lib/overlay';
import { TestDocument, type TestElement, TestNode, collectElements, propsOf } from '../../testSupport/reactDom';
import type { RunListItem } from '../../types/graph';
import { assistantStore } from '../assistant/assistantStore';
import { assistantShortcutLabel } from '../assistant/shortcut';
import { isDockMounted, openDockTab } from '../guided/BottomDock';
import { stepFromRun } from '../guided/GuidedWorkbench';
import { isTermLensOn, markTermKnown, resetKnownTerms, setTermLensOn } from '../term/termStore';
import {
  CONFIRM_OPEN_ATTR,
  CommandPalette,
  PALETTE_COMMAND_DEFS,
  PALETTE_GROUP_ORDER,
  PALETTE_LIST_CAP,
  PALETTE_OVERLAY_ID,
  buildPaletteCommands,
  buildTermCommands,
  isPaletteBlocked,
  isPaletteShortcut,
  matchPaletteCommands,
  paletteShortcutAction,
  paletteShortcutLabel,
  type PaletteCommand,
  type PaletteContext,
  type PaletteHandlers,
  type PaletteInboxItem,
  type PaletteRunItem,
} from './index';
import { PALETTE_LOCATION_IDS, buildTaskCommands, type PaletteTasks } from './registry';

const { readFileSync } = await vi.importActual<{ readFileSync(path: URL, encoding: 'utf8'): string }>('node:fs');

// The canvas needs browser layout. Keep the surrounding run page and its dock mounted.
vi.mock('../CanvasWorkspace', () => ({ CanvasWorkspace: () => null }));

const paletteSources = import.meta.glob<string>('./**/*.{ts,tsx,css}', {
  query: '?raw',
  import: 'default',
  eager: true,
});

const productionPaletteFiles = Object.entries(paletteSources).filter(
  ([path]) => !/\.test\./.test(path),
);

const EXPECTED_COMMAND_IDS = [
  'nav.blueprint',
  'nav.build',
  'nav.signoff',
  'nav.lab',
  'nav.workbench',
  'settings.preferences',
  'settings.notifications',
  'settings.providers',
  'settings.assistant',
  'settings.appearance',
  'settings.personalization',
  'settings.data',
  'settings.remote',
  'settings.workflow',
  'dock.timeline',
  'dock.terminal',
  'dock.gates',
  'dock.relay',
  'nav.glossary',
  'nav.briefing',
  'switch.assistant',
] as const;

const REMOVED_COMMAND_IDS = [
  'switch.termLens',
  'switch.theme',
  'switch.language',
  'switch.sound',
  'switch.motion',
  'switch.typewriter',
];

const FORBIDDEN_ACTION_WORDS = /\b(start|pause|resume|abort|merge|revert|answer|approve|reject|launch|save|send|reset|delete|remove|stop)\b/i;

function makeHandlers(): PaletteHandlers {
  return {
    navigate: vi.fn(),
    backToWorkbench: vi.fn(),
    openSettings: vi.fn(),
    openDockTab: vi.fn(),
    openGlossary: vi.fn(),
    openBriefing: vi.fn(),
    toggleAssistant: vi.fn(),
  };
}

function makeContext(overrides: Partial<PaletteContext> = {}): PaletteContext {
  return {
    serverConnected: true,
    inLab: false,
    followedRun: null,
    dockMounted: false,
    ...overrides,
  };
}

function setupDomEnv(initialStorage: Record<string, string> = {}) {
  const doc = new TestDocument();
  const augmentedDoc = Object.assign(doc, {
    querySelectorAll: () => [],
    getElementById: () => null,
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
    location: { search: '' },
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
  return { doc, container, root, stored };
}

function dispatchKey(target: TestElement, key: string, extra: Record<string, unknown> = {}) {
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

function clickElement(target: TestElement) {
  act(() => {
    target.dispatchEvent(new Event('click', { bubbles: true, cancelable: true }));
  });
}

/** The panel as a cold import that arrives when released. */
function heldPalette() {
  let release!: () => void;
  const wait = new Promise<void>((resolve) => { release = resolve; });
  return { content: lazy(async () => { await wait; return { default: CommandPalette }; }), release };
}

async function typeInto(input: TestElement, value: string) {
  await act(async () => (propsOf(input).onChange as (event: unknown) => void)({ target: { value }, currentTarget: { value } }));
}

function runItem(id: string, status: string): RunListItem {
  return {
    id, status, mode: 'overnight', created_at: null, updated_at: null, finished_at: null, elapsed_sec: 12,
    passed_tasks: 1, total_tasks: 1, passed_milestones: 1, total_milestones: 1,
  };
}

describe('single settings', () => {
  test.each([['主题', 'appearance'], ['免打扰', 'notifications'], ['do not disturb', 'notifications'], ['模型单价', 'workflow'], ['无人值守', 'workflow'], ['数据存储目录', 'preferences']])(
    '%s is found by name and opens its group', (query, section) => {
      const handlers = makeHandlers();
      const commands = buildPaletteCommands(makeContext({ settings: SETTINGS_ENTRIES }), handlers);
      expect(matchPaletteCommands(commands, '').some(({ group }) => group === 'settings')).toBe(false);
      const hit = matchPaletteCommands(commands, query).find(({ group }) => group === 'settings');
      assert(hit, `No setting for ${query}`);
      hit.run();
      expect(handlers.openSettings).toHaveBeenCalledExactlyOnceWith(section, expect.any(Object));
    });
});

describe('1. Command inventory & bilingual labels', () => {
  test('declares the unique static commands in fixed order with valid groups and bilingual labels', () => {
    expect(PALETTE_GROUP_ORDER).toEqual(['inbox', 'navigation', 'settings', 'switches', 'tasks', 'runs', 'terms']);
    expect(PALETTE_COMMAND_DEFS).toHaveLength(EXPECTED_COMMAND_IDS.length);

    const ids = PALETTE_COMMAND_DEFS.map((def) => def.id);
    expect(ids).toEqual([...EXPECTED_COMMAND_IDS]);
    expect(new Set(ids).size).toBe(EXPECTED_COMMAND_IDS.length);

    const handlers = makeHandlers();
    const built = [
      ...buildPaletteCommands(makeContext({ dockMounted: true }), handlers),
      ...buildPaletteCommands(makeContext({ followedRun: { runId: 'run-1', stage: 'build' } }), handlers),
      ...buildPaletteCommands(makeContext({ inLab: true, followedRun: { runId: 'run-1', stage: 'signoff' } }), handlers),
    ];

    for (const def of PALETTE_COMMAND_DEFS) {
      expect(['navigation', 'switches']).toContain(def.group);
      const command = built.find(({ id }) => id === def.id);
      assert(command, `Missing ${def.id}`);
      expect(command.label.en.trim()).toMatch(/^[\x20-\x7E]+$/);
      expect(command.label.zh.trim()).not.toBe('');
    }

    for (const id of REMOVED_COMMAND_IDS) {
      expect(ids).not.toContain(id);
      expect(PALETTE_LOCATION_IDS).not.toHaveProperty([id]);
      expect(MESSAGES.en.palette.commands).not.toHaveProperty([id]);
      expect(MESSAGES.zh.palette.commands).not.toHaveProperty([id]);
    }
    expect(built.find(({ id }) => id === 'switch.assistant')).toMatchObject({
      label: { en: 'Open/Close assistant', zh: '打开/收起助手' }, shortcut: assistantShortcutLabel(),
    });
  });

  test('maps palette commands to existing registry locations and settings routes', () => {
    const locations = new Map(STUDIO_LOCATIONS.map((location) => [location.id, location] as const));

    for (const [commandId, locationId] of Object.entries(PALETTE_LOCATION_IDS)) {
      if (locationId === null) continue;
      expect(locations.has(locationId), `${commandId} -> ${locationId}`).toBe(true);
    }

    for (const { id: commandId } of PALETTE_COMMAND_DEFS) {
      if (!commandId.startsWith('settings.')) continue;
      const section = commandId.slice('settings.'.length);
      const locationId = PALETTE_LOCATION_IDS[commandId];
      assert(locationId, `Missing location for ${commandId}`);
      const location = locations.get(locationId);
      assert(location, `Missing registry location ${locationId}`);
      expect(location.route?.path).toBe(`/settings/${section}`);
    }
  });
});

describe('2. Availability per route & mode', () => {
  test('filters commands cleanly across demo mode, local mode, followedRun stages, inLab, and dockMounted', () => {
    const handlers = makeHandlers();

    const demoIds = buildPaletteCommands(
      makeContext({ serverConnected: false, followedRun: null, inLab: false, dockMounted: false }),
      handlers,
    ).filter((c) => c.group !== 'settings').map((c) => c.id);
    expect(demoIds).toEqual([
      'nav.blueprint',
      'nav.lab',
      'settings.preferences',
      'settings.notifications',
      'settings.providers',
      'settings.assistant',
      'settings.appearance',
  'settings.personalization',
      'settings.data',
      'settings.remote',
      'settings.workflow',
      'nav.glossary',
      'switch.assistant',
    ]);

    const demoWithRunIds = buildPaletteCommands(
      makeContext({ serverConnected: false, followedRun: { runId: 'r1', stage: 'build' }, dockMounted: true }),
      handlers,
    ).map((c) => c.id);
    expect(demoWithRunIds).not.toContain('nav.blueprint');
    expect(demoWithRunIds).not.toContain('nav.build');
    expect(demoWithRunIds).not.toContain('nav.signoff');
    expect(demoWithRunIds).not.toContain('dock.timeline');

    const localBuildIds = buildPaletteCommands(
      makeContext({ serverConnected: true, followedRun: { runId: 'r-build', stage: 'build' }, dockMounted: true }),
      handlers,
    ).map((c) => c.id);
    expect(localBuildIds).toContain('nav.build');
    expect(localBuildIds).not.toContain('nav.blueprint');
    expect(localBuildIds).not.toContain('nav.signoff');
    expect(localBuildIds).toContain('dock.timeline');
    expect(localBuildIds).toContain('dock.terminal');
    expect(localBuildIds).toContain('dock.gates');
    expect(localBuildIds).toContain('dock.relay');

    const localSignoffNoDockIds = buildPaletteCommands(
      makeContext({ serverConnected: true, followedRun: { runId: 'r-signoff', stage: 'signoff' }, dockMounted: false }),
      handlers,
    ).map((c) => c.id);
    expect(localSignoffNoDockIds).toContain('nav.signoff');
    expect(localSignoffNoDockIds).not.toContain('nav.build');
    expect(localSignoffNoDockIds).not.toContain('dock.timeline');

    const inLabIds = buildPaletteCommands(
      makeContext({ serverConnected: true, inLab: true, followedRun: { runId: 'r-build', stage: 'build' }, dockMounted: true }),
      handlers,
    ).map((c) => c.id);
    expect(inLabIds).toContain('nav.workbench');
    expect(inLabIds).not.toContain('nav.lab');
    expect(inLabIds).not.toContain('dock.timeline');
    expect(inLabIds).not.toContain('dock.terminal');
    expect(inLabIds).not.toContain('dock.gates');
    expect(inLabIds).not.toContain('dock.relay');
  });

  test('executes the matching handler for navigation, settings, dock, glossary, and switch commands', () => {
    const handlers = makeHandlers();
    const buildCmds = buildPaletteCommands(
      makeContext({ serverConnected: true, followedRun: { runId: 'r-1', stage: 'build' }, dockMounted: true }),
      handlers,
    );
    const byId = Object.fromEntries(buildCmds.map((c) => [c.id, c]));

    byId['nav.build'].run();
    expect(handlers.navigate).toHaveBeenCalledWith({ view: 'run', runId: 'r-1', stage: 'build' });
    byId['nav.lab'].run();
    expect(handlers.navigate).toHaveBeenCalledWith({ view: 'lab' });
    byId['settings.providers'].run();
    expect(handlers.openSettings).toHaveBeenCalledWith('providers');
    byId['dock.gates'].run();
    expect(handlers.openDockTab).toHaveBeenCalledWith('gates');
    byId['nav.glossary'].run();
    expect(handlers.openGlossary).toHaveBeenCalledWith();

    const labHandlers = makeHandlers();
    const labCmds = buildPaletteCommands(
      makeContext({
        serverConnected: true,
        inLab: true,
        followedRun: null,
      }),
      labHandlers,
    );
    const labById = Object.fromEntries(labCmds.map((c) => [c.id, c]));
    labById['nav.blueprint'].run();
    expect(labHandlers.navigate).toHaveBeenCalledWith({ view: 'blueprint' });
    labById['nav.workbench'].run();
    expect(labHandlers.backToWorkbench).toHaveBeenCalledOnce();
    labById['switch.assistant'].run();
    expect(labHandlers.toggleAssistant).toHaveBeenCalledOnce();
  });

  test('BottomDock exports openDockTab and isDockMounted', () => {
    expect(typeof openDockTab).toBe('function');
    expect(typeof isDockMounted).toBe('function');
    expect(isDockMounted()).toBe(false);
  });
});

describe('3. Matcher order & empty query', () => {
  const sampleCommands: readonly PaletteCommand[] = [
    {
      id: 'term.alpha',
      group: 'terms',
      label: { en: 'Alpha Term', zh: '术语甲' },
      keywords: ['alpha', 'assistant'],
      run: () => {},
    },
    {
      id: 'switch.assistant',
      group: 'switches',
      label: { en: 'Assistant', zh: '助手' },
      keywords: ['chat', 'help'],
      run: () => {},
    },
    {
      id: 'nav.settings',
      group: 'navigation',
      label: { en: 'Open Preferences', zh: '打开偏好' },
      keywords: ['assistant', 'settings'],
      run: () => {},
    },
    {
      id: 'inbox.item1',
      group: 'inbox',
      label: { en: 'Decision for run-9', zh: '待处理决定 run-9' },
      keywords: ['assistant', 'gate'],
      run: () => {},
    },
    {
      id: 'nav.glossary',
      group: 'navigation',
      label: { en: 'Glossary', zh: '术语表' },
      keywords: ['dictionary', 'terms'],
      run: () => {},
    },
    {
      id: 'switch.example',
      group: 'switches',
      label: { en: 'Term Example', zh: '术语示例' },
      keywords: ['glossary', 'alias'],
      run: () => {},
    },
  ];

  test('empty query returns inbox, navigation, then switches (excluding terms) without mutating input', () => {
    const snapshot = [...sampleCommands];
    expect(matchPaletteCommands(sampleCommands, '').map((c) => c.id)).toEqual([
      'inbox.item1',
      'nav.settings',
      'nav.glossary',
      'switch.assistant',
      'switch.example',
    ]);
    expect(matchPaletteCommands(sampleCommands, '   ').map((c) => c.id)).toEqual([
      'inbox.item1',
      'nav.settings',
      'nav.glossary',
      'switch.assistant',
      'switch.example',
    ]);
    expect(sampleCommands).toEqual(snapshot);
  });

  test('matches EN label, ZH label, and keywords case-insensitively and ranks prefix matches before substring/keyword matches', () => {
    // Prefix match on switches ("Assistant") beats keyword matches on inbox & navigation ("assistant")
    expect(matchPaletteCommands(sampleCommands, 'ASS').map((c) => c.id)).toEqual([
      'switch.assistant',
      'inbox.item1',
      'nav.settings',
      'term.alpha',
    ]);

    // Chinese prefix match on "术语表" / "术语示例" / "术语甲" preserves group order (navigation -> switches -> terms)
    expect(matchPaletteCommands(sampleCommands, '术语').map((c) => c.id)).toEqual([
      'nav.glossary',
      'switch.example',
      'term.alpha',
    ]);

    // Keyword-only match
    expect(matchPaletteCommands(sampleCommands, 'DICTIONARY').map((c) => c.id)).toEqual([
      'nav.glossary',
    ]);

    // No matches
    expect(matchPaletteCommands(sampleCommands, 'no-such-command-xyz')).toEqual([]);
  });

  test('separators never have to be typed, and several words may match in any order', () => {
    const command = (id: string, en: string, zh: string, keywords: string[] = [], value?: PaletteCommand['value']): PaletteCommand =>
      ({ id, group: 'navigation', label: { en, zh }, keywords, value, run: vi.fn() });
    const commands = [
      command('notify', 'Settings: Notifications', '设置：通知', ['alerts']),
      command('models', 'Settings: Models', '设置：模型'),
      command('run', 'run-12', 'run-12', [], { en: 'Failed', zh: '失败' }),
    ];
    const ids = (query: string) => matchPaletteCommands(commands, query).map(({ id }) => id);
    expect(ids('设置通知')).toEqual(['notify']);
    expect(ids('settings notifications')).toEqual(['notify']);
    expect(ids('通知 设置')).toEqual(['notify']);
    expect(ids('失败 run')).toEqual(['run']);
    expect(ids('设置')).toEqual(['notify', 'models']);
    expect(ids('通知 模型')).toEqual([]);
  });
});

describe('4. Shortcut, IME composition & confirmation dialog guard', () => {
  test('recognizes Ctrl+K / Cmd+K, ignores modifiers and IME composition, and swallows when blocked', () => {
    expect(PALETTE_OVERLAY_ID).toBe('palette');
    expect(CONFIRM_OPEN_ATTR).toBe('data-confirm-open');
    expect(paletteShortcutLabel().length).toBeGreaterThan(0);

    const ctrlK = { key: 'k', ctrlKey: true, metaKey: false, altKey: false, shiftKey: false };
    const cmdK = { key: 'K', ctrlKey: false, metaKey: true, altKey: false, shiftKey: false };
    const altK = { key: 'k', ctrlKey: false, metaKey: false, altKey: true, shiftKey: false };
    const ctrlShiftK = { key: 'K', ctrlKey: true, metaKey: false, altKey: false, shiftKey: true };

    expect(isPaletteShortcut(ctrlK)).toBe(true);
    expect(isPaletteShortcut(cmdK)).toBe(true);
    expect(isPaletteShortcut(altK)).toBe(false);
    expect(isPaletteShortcut(ctrlShiftK)).toBe(false);

    expect(paletteShortcutAction(ctrlK, false, false)).toBe('open');
    expect(paletteShortcutAction(cmdK, true, false)).toBe('close');
    expect(paletteShortcutAction(ctrlK, false, true)).toBe('swallow');
    expect(paletteShortcutAction(altK, false, false)).toBe('none');
    expect(paletteShortcutAction(ctrlShiftK, false, false)).toBe('none');

    // IME composition guards
    expect(paletteShortcutAction({ ...ctrlK, isComposing: true }, false, false)).toBe('none');
    expect(paletteShortcutAction({ ...cmdK, keyCode: 229 }, false, false)).toBe('none');
  });

  test('isPaletteBlocked blocks any non-empty, non-false confirmation marker', () => {
    const doc = new TestDocument();
    const confirm = doc.createElement('div');
    doc.body.appendChild(confirm);
    const body = doc.body as unknown as HTMLElement;

    expect(isPaletteBlocked(body)).toBe(false);
    for (const value of ['', ' ', 'false', ' false ']) {
      confirm.setAttribute(CONFIRM_OPEN_ATTR, value);
      expect(isPaletteBlocked(body), `value ${JSON.stringify(value)} must not block`).toBe(false);
    }
    for (const value of ['true', 'restart', 'retry_with_model', 'retry_with_scope', 'retry_with_gate_timeout', ' true ']) {
      confirm.setAttribute(CONFIRM_OPEN_ATTR, value);
      expect(isPaletteBlocked(body), `value ${JSON.stringify(value)} must block`).toBe(true);
    }
    confirm.removeAttribute(CONFIRM_OPEN_ATTR);
    expect(isPaletteBlocked(body)).toBe(false);
  });

  test('isPaletteBlocked ignores data-confirm-open inside [hidden] subtrees', () => {
    const doc = new TestDocument();
    const hiddenWrapper = doc.createElement('div');
    hiddenWrapper.setAttribute('hidden', '');
    for (const value of ['true', 'retry_with_model', 'retry_with_scope']) {
      const hiddenConfirm = doc.createElement('dialog');
      hiddenConfirm.setAttribute(CONFIRM_OPEN_ATTR, value);
      hiddenWrapper.appendChild(hiddenConfirm);
    }
    doc.body.appendChild(hiddenWrapper);

    expect(isPaletteBlocked(doc.body as unknown as HTMLElement)).toBe(false);

    const visibleConfirm = doc.createElement('dialog');
    visibleConfirm.setAttribute(CONFIRM_OPEN_ATTR, 'restart');
    doc.body.appendChild(visibleConfirm);

    expect(isPaletteBlocked(doc.body as unknown as HTMLElement)).toBe(true);
  });
});

describe('5. Dialog ARIA, keyboard navigation, focus trap & focus restoration', () => {
  let root: Root | undefined;

  afterEach(async () => {
    await act(async () => {
      root?.unmount();
    });
    root = undefined;
    closeAllOverlays();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  test.each(['confirm', 'down', 'up', 'ime', 'escape', 'close', 'edit'])('cold palette keyboard: %s', async (action) => {
    const env = setupDomEnv();
    root = env.root;
    const { content, release } = heldPalette();
    const run = vi.fn();
    const commands: PaletteCommand[] = ['home', 'alerts', 'other'].map((id) => ({
      id, group: 'navigation', keywords: [], label: { en: id, zh: id }, run: () => run(id),
    }));
    const onClose = vi.fn(() => env.root.render(null));
    await act(async () => env.root.render(createElement(StrictMode, null, createElement(PaletteLauncher, { content, commands, locale: 'en', onClose }))));
    const [input] = collectElements(env.container, (el) => el.tagName === 'INPUT');
    expect(env.doc.activeElement).toBe(input);
    const change = propsOf(input).onChange as (e: { currentTarget: { value: string } }) => void;
    if (action === 'down' || action === 'up') dispatchKey(input, action === 'down' ? 'ArrowDown' : 'ArrowUp');
    else act(() => change({ currentTarget: { value: 'alerts' } }));
    dispatchKey(input, 'Enter', { isComposing: action === 'ime' });
    if (action === 'confirm') dispatchKey(input, 'Enter', { repeat: true });
    if (action === 'escape') dispatchKey(input, 'Escape');
    if (action === 'close') act(() => env.root.render(null));
    if (action === 'edit') act(() => change({ currentTarget: { value: 'home' } }));
    expect(run).not.toHaveBeenCalled();
    await act(async () => { release(); });
    const confirmed = ['confirm', 'down', 'up'].includes(action);
    expect(run.mock.calls).toEqual(confirmed ? [[action === 'up' ? 'other' : 'alerts']] : []);
    expect(onClose).toHaveBeenCalledTimes(confirmed || action === 'escape' ? 1 : 0);
  });

  test.each([
    { scenario: 'insert', before: [200], after: [201, 200], down: false, expected: 200 },
    { scenario: 'remove', before: [200, 201], after: [201], down: false, expected: null },
    { scenario: 'reorder', before: [200, 201], after: [201, 200], down: true, expected: 201 },
    { scenario: 'no match', before: [100], after: [200], down: false, expected: null },
    { scenario: 'unchanged', before: [200, 201], after: null, down: true, expected: 201 },
  ])('cold palette inbox: $scenario', async ({ before, after, down, expected }) => {
    const env = setupDomEnv();
    root = env.root;
    const { content, release } = heldPalette();
    const handlers = makeHandlers();
    const onClose = vi.fn(() => env.root.render(null));
    const renderInbox = (ids: number[]) => {
      const commands = buildPaletteCommands(makeContext({
        inboxItems: ids.map((id) => ({
          id: `run-${id}:waiting_human`, run_id: `run-${id}`, kind: 'waiting_human', target: { stage: 'build' },
        })),
      }), handlers);
      env.root.render(createElement(StrictMode, null, createElement(PaletteLauncher, { content, commands, locale: 'en', onClose })));
    };
    await act(async () => renderInbox(before));
    const [input] = collectElements(env.container, (el) => el.tagName === 'INPUT');
    const change = propsOf(input).onChange as (e: { currentTarget: { value: string } }) => void;
    act(() => change({ currentTarget: { value: 'run-2' } }));
    if (down) dispatchKey(input, 'ArrowDown');
    dispatchKey(input, 'Enter');
    if (after) await act(async () => renderInbox(after));
    expect(handlers.navigate).not.toHaveBeenCalled();
    await act(async () => { release(); });
    expect(vi.mocked(handlers.navigate).mock.calls).toEqual(expected === null ? [] : [[
      { view: 'run', runId: `run-${expected}`, stage: 'build' },
    ]]);
    expect(onClose).toHaveBeenCalledTimes(expected === null ? 0 : 1);
  });

  test.each(['load', 'click', 'inbox click', 'enter then click'])('cold palette results: %s', async (action) => {
    const env = setupDomEnv();
    root = env.root;
    const { content, release } = heldPalette();
    const handlers = makeHandlers();
    const commands = buildPaletteCommands(makeContext({
      inboxItems: ['run-200', 'run-201'].map((run_id) => ({
        id: run_id, run_id, kind: 'waiting_human', target: { stage: 'build' },
      })),
    }), handlers);
    const onClose = vi.fn(() => env.root.render(null));
    await act(async () => env.root.render(createElement(StrictMode, null, createElement(PaletteLauncher, { content, commands, locale: 'en', onClose }))));
    const input = () => collectElements(env.container, (el) => el.tagName === 'INPUT')[0];
    const options = () => collectElements(env.container, (el) => el.hasAttribute('data-palette-option'));
    const search = (value: string) => act(() => {
      (propsOf(input()).onChange as (event: unknown) => void)({ currentTarget: { value } });
    });
    function check(ids: string[], selected = 0) {
      expect(options().map((el) => el.getAttribute('data-palette-option'))).toEqual(ids);
      expect(options().map((el) => el.getAttribute('aria-selected'))).toEqual(ids.map((_, i) => String(i === selected)));
      expect(collectElements(env.container, (el) => el.hasAttribute('data-palette-empty'))).toHaveLength(ids.length ? 0 : 1);
      expect(input().getAttribute('aria-activedescendant')).toBe(options()[selected]?.getAttribute('id') ?? null);
    }
    search('zzzzz999zzz');
    check([]);
    dispatchKey(input(), 'Enter');
    search('alerts');
    check(['settings.notifications']);
    if (action === 'click') {
      clickElement(options()[0]);
    } else {
      search('run-2');
      dispatchKey(input(), 'ArrowDown');
      check(['inbox.run-200', 'inbox.run-201'], 1);
      if (action === 'enter then click') {
        dispatchKey(input(), 'Enter');
        clickElement(options()[0]);
      }
      if (action === 'inbox click') clickElement(options()[1]);
    }
    await act(async () => { release(); });
    if (action === 'load') {
      check(['inbox.run-200', 'inbox.run-201'], 1);
      search('alerts');
      check(['settings.notifications']);
      search('zzzzz999zzz');
      check([]);
    }
    expect(onClose).toHaveBeenCalledTimes(action === 'load' ? 0 : 1);
    expect(vi.mocked(handlers.openSettings).mock.calls).toEqual(action === 'click' ? [['notifications']] : []);
    expect(vi.mocked(handlers.navigate).mock.calls).toEqual(['enter then click', 'inbox click'].includes(action) ? [[
      { view: 'run', runId: 'run-201', stage: 'build' },
    ]] : []);
  });

  test('manages dialog ARIA, option selection, Arrow/Tab/Enter/Escape keys, empty state, and focus restoration', async () => {
    const env = setupDomEnv();
    root = env.root;

    const priorButton = env.doc.createElement('button');
    env.doc.body.appendChild(priorButton);
    priorButton.focus();
    expect(env.doc.activeElement).toBe(priorButton);

    const trace: string[] = [];
    const cmds: PaletteCommand[] = [
      {
        id: 'nav.blueprint',
        group: 'navigation',
        label: { en: 'Blueprint', zh: '蓝图' },
        keywords: ['draft'],
        run: () => trace.push('run:blueprint'),
      },
      {
        id: 'switch.assistant',
        group: 'switches',
        label: { en: 'Assistant', zh: '助手' },
        keywords: ['chat'],
        value: { en: 'On', zh: '开' },
        shortcut: 'Ctrl+/',
        run: () => trace.push('run:assistant'),
      },
    ];
    const onClose = vi.fn(() => trace.push('close'));

    const renderPalette = (open: boolean) => act(async () => root!.render(
      createElement(CommandPalette, { open, commands: cmds, locale: 'en', exclusive: true, onClose }),
    ));

    await renderPalette(false);
    expect(collectElements(env.container, (el) => el.getAttribute('data-command-palette') === 'true')).toHaveLength(0);

    await renderPalette(true);
    const dialog = collectElements(env.container, (el) => el.tagName === 'DIALOG' && el.getAttribute('data-command-palette') === 'true')[0];
    assert(dialog, 'palette dialog missing');
    expect(dialog.open).toBe(true);
    expect(dialog.getAttribute('data-term-skip')).toBe('true');
    expect(dialog.getAttribute('role')).toBe('dialog');
    expect(dialog.getAttribute('aria-modal')).toBe('true');

    const input = collectElements(dialog, (el) => el.tagName === 'INPUT' && el.getAttribute('data-palette-input') === 'true')[0];
    assert(input, 'combobox input missing');
    expect(env.doc.activeElement).toBe(input);
    expect(input.getAttribute('role')).toBe('combobox');
    expect(input.getAttribute('aria-expanded')).toBe('true');

    const listbox = collectElements(dialog, (el) => el.getAttribute('role') === 'listbox')[0];
    assert(listbox, 'listbox missing');
    expect(input.getAttribute('aria-controls')).toBe(listbox.getAttribute('id'));

    const groups = collectElements(listbox, (el) => el.getAttribute('role') === 'group' && el.hasAttribute('data-palette-group'));
    expect(groups.map((g) => g.getAttribute('data-palette-group'))).toEqual(['navigation', 'switches']);

    const options = () => collectElements(listbox, (el) => el.getAttribute('role') === 'option' && el.hasAttribute('data-palette-option'));
    expect(options()).toHaveLength(2);
    expect(options()[0].getAttribute('aria-selected')).toBe('true');
    expect(options()[1].getAttribute('aria-selected')).toBe('false');
    expect(input.getAttribute('aria-activedescendant')).toBe(options()[0].getAttribute('id'));

    expect(collectElements(options()[1], (el) => el.getAttribute('data-palette-value') === 'true')[0]?.textContent).toBe('On');
    expect(collectElements(options()[1], (el) => el.getAttribute('data-palette-shortcut') === 'true')[0]?.textContent).toBe('Ctrl+/');

    // ArrowDown -> selects 2nd option; ArrowDown again wraps to 1st; ArrowUp wraps to 2nd
    dispatchKey(input, 'ArrowDown');
    expect(options()[1].getAttribute('aria-selected')).toBe('true');
    expect(input.getAttribute('aria-activedescendant')).toBe(options()[1].getAttribute('id'));

    dispatchKey(input, 'ArrowDown');
    expect(options()[0].getAttribute('aria-selected')).toBe('true');

    dispatchKey(input, 'ArrowUp');
    expect(options()[1].getAttribute('aria-selected')).toBe('true');

    // Tab is trapped inside palette
    const tabEvent = dispatchKey(input, 'Tab');
    expect(tabEvent.defaultPrevented).toBe(true);
    expect(env.doc.activeElement).toBe(input);

    // Enter executes active option after calling onClose
    dispatchKey(input, 'Enter');
    expect(trace).toEqual(['close', 'run:assistant']);

    // Option click executes option after calling onClose
    trace.length = 0;
    clickElement(options()[0]);
    expect(trace).toEqual(['close', 'run:blueprint']);

    // Clicking a non-input region (group heading) prevents focus loss and keeps combobox focused
    const heading = collectElements(dialog, (el) => el.attributes.class === 'command-palette__heading')[0];
    assert(heading, 'group heading missing');
    const headingDown = new Event('mousedown', { bubbles: true, cancelable: true });
    act(() => { heading.dispatchEvent(headingDown); });
    expect(headingDown.defaultPrevented).toBe(true);
    expect(env.doc.activeElement).toBe(input);

    // Typing an unmatched query renders empty status and sets aria-expanded="false"
    await typeInto(input, 'zzz-nothing-matches');
    expect(options()).toHaveLength(0);
    expect(input.getAttribute('aria-expanded')).toBe('false');
    const emptyStatus = collectElements(dialog, (el) => el.getAttribute('role') === 'status' && el.getAttribute('data-palette-empty') === 'true');
    expect(emptyStatus).toHaveLength(1);
    expect(emptyStatus[0].textContent.trim().length).toBeGreaterThan(0);

    // Escape calls onClose, and closing restores focus to prior activeElement
    const closeCountBeforeEscape = onClose.mock.calls.length;
    dispatchKey(input, 'Escape');
    expect(onClose).toHaveBeenCalledTimes(closeCountBeforeEscape + 1);

    await renderPalette(false);
    expect(env.doc.activeElement).toBe(priorButton);
  });

  test('PageDown and PageUp fall back to step 1 when row.offsetHeight is 0 instead of producing NaN', async () => {
    const env = setupDomEnv();
    root = env.root;
    const cmds: PaletteCommand[] = Array.from({ length: 6 }, (_, i) => ({
      id: `nav.item-${i}`,
      group: 'navigation',
      label: { en: `Item ${i}`, zh: `项目 ${i}` },
      keywords: [],
      run: vi.fn(),
    }));

    await act(async () => {
      root!.render(createElement(CommandPalette, {
        open: true,
        commands: cmds,
        locale: 'en',
        exclusive: true,
        onClose: vi.fn(),
      }));
    });

    const dialog = collectElements(env.container, (el) => el.tagName === 'DIALOG')[0];
    const input = collectElements(dialog, (el) => el.tagName === 'INPUT')[0];
    const listbox = collectElements(dialog, (el) => el.getAttribute('role') === 'listbox')[0];
    const options = () => collectElements(listbox, (el) => el.getAttribute('role') === 'option');

    Object.assign(dialog, {
      querySelector: (selector: string) => dialog.querySelectorAll(selector)[0] ?? null,
    });
    Object.assign(listbox, {
      querySelector: (selector: string) => listbox.querySelectorAll(selector)[0] ?? null,
      clientHeight: 0,
    });
    Object.assign(options()[0], { offsetHeight: 0 });

    const selectedIndex = () => options().findIndex((el) => el.getAttribute('aria-selected') === 'true');
    expect(selectedIndex()).toBe(0);

    dispatchKey(input, 'PageDown');
    expect(selectedIndex()).toBe(1);
    expect(input.getAttribute('aria-activedescendant')).toBe(options()[1].getAttribute('id'));

    dispatchKey(input, 'PageUp');
    expect(selectedIndex()).toBe(0);
    expect(input.getAttribute('aria-activedescendant')).toBe(options()[0].getAttribute('id'));

    // With non-zero layout dimensions, PageDown jumps by floor(clientHeight / offsetHeight) - 1
    Object.assign(listbox, { clientHeight: 200 });
    Object.assign(options()[0], { offsetHeight: 40 });
    dispatchKey(input, 'PageDown');
    expect(selectedIndex()).toBe(4);
    dispatchKey(input, 'PageUp');
    expect(selectedIndex()).toBe(0);
  });
});

describe('6. One overlay at a time (overlay.ts)', () => {
  let root: Root | undefined;

  afterEach(async () => {
    await act(async () => {
      root?.unmount();
    });
    root = undefined;
    closeAllOverlays();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  test('enforces single active overlay when exclusive=true and preserves settings when exclusive=false', async () => {
    const env = setupDomEnv();
    root = env.root;

    const closeGlossary = vi.fn();
    const closeInbox = vi.fn();
    const closeSettings = vi.fn();
    const onClosePalette = vi.fn();

    openExclusiveOverlay('glossary', closeGlossary);
    await act(async () => {
      root!.render(
        createElement(CommandPalette, {
          open: true,
          commands: [],
          locale: 'en',
          exclusive: true,
          onClose: onClosePalette,
        }),
      );
    });
    expect(closeGlossary).toHaveBeenCalledOnce();
    expect(onClosePalette).not.toHaveBeenCalled();

    openExclusiveOverlay('inbox', closeInbox);
    expect(onClosePalette).toHaveBeenCalledOnce();

    // Opening palette with exclusive=false over SettingsCentre does not close settings
    await act(async () => {
      root!.render(
        createElement(CommandPalette, {
          open: false,
          commands: [],
          locale: 'en',
          exclusive: false,
          onClose: onClosePalette,
        }),
      );
    });
    openExclusiveOverlay('settings', closeSettings);
    await act(async () => {
      root!.render(
        createElement(CommandPalette, {
          open: true,
          commands: [],
          locale: 'en',
          exclusive: false,
          onClose: onClosePalette,
        }),
      );
    });
    expect(closeSettings).not.toHaveBeenCalled();

    closeAllOverlays();
    expect(closeSettings).toHaveBeenCalledOnce();
  });
});

describe('8. Palette directory source scan', () => {
  test('contains the expected modules with zero network/client calls and zero forbidden mutating actions', () => {
    const filePaths = productionPaletteFiles.map(([path]) => path);
    expect(filePaths.length).toBeGreaterThanOrEqual(4);
    for (const required of ['./registry.ts', './matcher.ts', './shortcut.ts', './CommandPalette.tsx']) {
      expect(filePaths).toContain(required);
    }

    const forbiddenRegexes = [
      /\bfetch\s*\(/,
      /\b(XMLHttpRequest|EventSource|WebSocket|sendBeacon)\b/,
      /\b(BatonApiClient|client|runStore|useRunStore)\b/,
      /from\s+['"][^'"]*\/(api|state)\//,
      /\b(localStorage|sessionStorage|browserStorage)\b/,
      /\b(startRun|controlRun|finalizeRun|rollbackRun|resolveRunTask|stopAndReplan|saveGuidedSession|resetGuidedSession|testNotifications|saveLineupProfile|deleteLineupProfile)\b/,
    ];

    for (const [path, source] of productionPaletteFiles) {
      for (const pattern of forbiddenRegexes) {
        expect(source, `${path} must not match ${pattern}`).not.toMatch(pattern);
      }
    }

    const allCommands = buildPaletteCommands(
      makeContext({ serverConnected: true, followedRun: { runId: 'r-scan', stage: 'build' }, dockMounted: true }),
      makeHandlers(),
    );
    // A setting is named after what it controls, but choosing it only opens its page.
    for (const cmd of allCommands.filter(({ group }) => group !== 'settings')) {
      expect(cmd.id).not.toMatch(FORBIDDEN_ACTION_WORDS);
      expect(cmd.label.en).not.toMatch(FORBIDDEN_ACTION_WORDS);
      for (const kw of cmd.keywords) {
        expect(kw).not.toMatch(FORBIDDEN_ACTION_WORDS);
      }
    }
  });

  test('guards all confirmation and decision dialogs across Workbench, Settings, Sign-Off, and Lab with data-confirm-open', () => {
    const appSources = import.meta.glob<string>('../**/*.{ts,tsx}', {
      query: '?raw',
      import: 'default',
      eager: true,
    });
    const requiredConfirmSurfaces: readonly [string, number][] = [
      ['../guided/InstallConfirmPopover.tsx', 1],
      ['../guided/GuidedLaunchBar.tsx', 1],
      ['../guided/LineageTimeMachine.tsx', 1],
      // Reset and shared stop confirmation. GuidedWorkbench.test exercises both stop locations.
      ['../guided/GuidedWorkbench.tsx', 2],
      ['../settings/DesktopSettings.tsx', 1],
      ['../settings/DiagnosisDefaults.tsx', 1],
      ['../transfer/ImportTransferModal.tsx', 1],
    ];
    for (const [relPath, minCount] of requiredConfirmSurfaces) {
      const src = appSources[relPath] ?? '';
      const matches = src.match(/data-confirm-open="true"/g) ?? [];
      expect(matches.length, `${relPath} must mark ${minCount} confirmation surface(s)`).toBeGreaterThanOrEqual(minCount);
    }
    const tokenConfirmSurfaces: readonly [string, string][] = [
      ['../guided/FailureRecoverySection.tsx', 'data-confirm-open="retry_with_model"'],
      ['../guided/FailureDiagnosisSummary.tsx', 'data-confirm-open={confirmOpen.action}'],
    ];
    for (const [relPath, marker] of tokenConfirmSurfaces) {
      expect(appSources[relPath] ?? '', `${relPath} must keep ${marker}`).toContain(marker);
    }
    // Non-modal side decision drawer must NOT block Ctrl+K on a WAITING_HUMAN run page
    expect(appSources['../guided/GuidedDecisionDrawer.tsx'] ?? '').not.toContain('data-confirm-open="true"');
  });
});

async function settlePanel() {
  await act(async () => { await vi.dynamicImportSettled(); });
}

async function clickPanelControl(target: TestElement) {
  clickElement(target);
  await settlePanel();
}

async function mountApp({ hash = '#/blueprint', runId = null, runs = [], inboxItems = [], storage = {}, tasks = [] }: {
  hash?: string;
  runId?: string | null;
  runs?: RunListItem[] | Promise<RunListItem[]>;
  inboxItems?: InboxItem[];
  storage?: Record<string, string>;
  tasks?: Record<string, unknown>[];
} = {}) {
  const env = setupDomEnv({ 'vibebaton.locale': 'en', 'vibebaton.motion': 'system', ...storage });
  const location = { hash, search: '' };
  Object.assign(window, { location, setInterval, clearInterval, history: {
    state: null as unknown,
    replaceState(state: unknown, _: string, next: string) { this.state = state; location.hash = next; },
  } });
  vi.stubGlobal('EventSource', class extends EventTarget { close() {} });
  const session: GuidedSession = {
    schema_version: 1, active_stage: runId ? 'build' : 'blueprint', active_run_id: runId, workspace_path: '/repo',
    open_human_gate: null, open_drawer: null,
    brainstorm: { messages: [], checklist: [], latest_rfc_draft: '', selected_l0_model: null, has_online_draft: false },
    workflow: { mode: 'overnight', lineup: { roles: { brainstorm_and_final_gate: 'codex' }, model_overrides: {} },
      preset: null, panel_enabled: false, launch_request_id: null },
  };
  const api = BatonApiClient.prototype;
  vi.spyOn(api, 'init').mockResolvedValue('local');
  vi.spyOn(api, 'getGuidedSession').mockResolvedValue({ ...session, workspace: { path: '/repo', generation: 1 } });
  vi.spyOn(api, 'saveGuidedSession').mockResolvedValue(session);
  vi.spyOn(api, 'getDismissedAttention').mockResolvedValue([]);
  vi.spyOn(api, 'getInboxBriefing').mockResolvedValue({
    workspace: { path: '/repo', generation: 1 }, workspace_key: 'wk',
    inbox: { items: inboxItems, window: 20 },
    briefing: { window: 20, cursor: null, has_attention: false, runs: [] },
  });
  vi.spyOn(api, 'getInbox').mockResolvedValue({ items: inboxItems, window: 20 });
  vi.spyOn(api, 'listRuns').mockImplementation(async () => runs);
  vi.spyOn(api, 'getWorkspaceInfo').mockResolvedValue({ path: '/repo', is_git_repo: true, branch: 'main', has_commits: true, has_rfc: true });
  vi.spyOn(api, 'getCliRegistry').mockResolvedValue({ schema_version: 1, drivers: [], tags: [] });
  vi.spyOn(api, 'scanCliRegistry').mockResolvedValue({ scan: { drivers: [], http_api_keys_present: [], scanned_at: 1 },
    lineup: { ready: false, source: 'cli', roles: {}, notes_en: '', notes_zh: '' } });
  vi.spyOn(api, 'getL0Models').mockResolvedValue({ models: [], auto_selected: null });
  vi.spyOn(api, 'getRun').mockImplementation(async (id) => ({
    run: { id, status: (Array.isArray(runs) && runs.find((item) => item.id === id)?.status) || 'RUNNING',
      parent_run_id: null, base_ref: null, start_sha: null, result_sha: null },
    milestones: [], tasks, events: [], quotas: [],
  }));
  vi.spyOn(api, 'getRunHandoffs').mockImplementation(async (id) => ({ run_id: id, handoffs: [], receipts: [] }));
  await act(async () => env.root.render(createElement(App)));
  const find = (selector: string, within = env.container) => {
    const element = collectElements(within, (el) => el.closest(selector) === el)[0];
    assert(element, 'Missing ' + selector);
    return element;
  };
  const palette = () => collectElements(env.container, (el) => el.hasAttribute('data-command-palette'));
  return { ...env, find, palette };
}

describe('App navigation palette', () => {
  let root: Root | undefined;

  async function mount(hash: string, runId: string | null = null, runs: RunListItem[] | Promise<RunListItem[]> = []) {
    const env = await mountApp({ hash, runId, runs });
    root = env.root;
    if (hash.startsWith('#/settings/')) await settlePanel();
    return env;
  }

  afterEach(async () => {
    await act(async () => root?.unmount());
    root = undefined;
    assistantStore.setOpen(false);
    closeAllOverlays();
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  test('Ctrl+K captures a Blueprint textarea shortcut and returns focus to the same draft', async () => {
    const { find, palette, doc } = await mount('#/blueprint');
    const textarea = find('textarea.guided-brainstorm__input');
    textarea.focus();
    textarea.addEventListener('keydown', (event) => event.stopPropagation());
    expect(dispatchKey(textarea, 'k', { ctrlKey: true }).defaultPrevented).toBe(true);
    const firstInput = find('input', palette()[0]);
    expect(doc.activeElement).toBe(firstInput);
    const change = propsOf(firstInput).onChange as (event: { currentTarget: { value: string } }) => void;
    act(() => change({ currentTarget: { value: 'milestone' } }));
    await settlePanel();
    const input = find('[role="combobox"]', palette()[0]);
    expect(propsOf(input).value).toBe('milestone');
    find('[data-palette-option="term.milestone"]', palette()[0]);
    expect(doc.activeElement).toBe(input);
    expect(dispatchKey(input, 'k', { ctrlKey: true }).defaultPrevented).toBe(true);
    expect(palette()).toHaveLength(0);
    expect(doc.activeElement).toBe(textarea);
  });

  test('the header button displays the platform shortcut and opens the palette', async () => {
    const { find, palette, doc } = await mount('#/blueprint');
    const trigger = find('button[data-palette-trigger="true"]');
    trigger.focus();
    // The shortcut lives in the button's tooltip.
    const tooltips = () => collectElements(doc.body, (el) => el.getAttribute('role') === 'tooltip').map((el) => el.textContent);
    const anchor = propsOf(trigger.parentNode as TestElement) as Record<'onFocus' | 'onBlur', () => void>;
    vi.useFakeTimers();
    try {
      await act(async () => { anchor.onFocus(); });
      await act(async () => { await vi.advanceTimersByTimeAsync(450); });
      expect(tooltips()).toEqual([`${MESSAGES.en.palette.open} (${paletteShortcutLabel()})`]);
      await act(async () => { anchor.onBlur(); });
      await act(async () => { await vi.advanceTimersByTimeAsync(150); });
      expect(tooltips()).toEqual([]);
    } finally {
      vi.useRealTimers();
    }
    await clickPanelControl(trigger);
    expect(palette()[0]?.open).toBe(true);
    dispatchKey(find('[role="combobox"]', palette()[0]), 'Escape');
    expect(palette()).toHaveLength(0);
    expect(doc.activeElement).toBe(trigger);
  });

  test('a switch over Settings takes effect without closing Settings and restores focus there', async () => {
    const { find, palette, doc } = await mount('#/settings/appearance');
    await act(async () => assistantStore.setOpen(true));
    const settings = find('[data-settings-centre]');
    const reduced = collectElements(settings, (el) => el.tagName === 'BUTTON' && el.textContent === MESSAGES.en.settings.reduced)[0];
    reduced.focus();
    dispatchKey(reduced, 'k', { metaKey: true });
    await settlePanel();
    expect(settings.open).toBe(true);
    clickElement(find('[data-palette-option="switch.assistant"]'));
    expect(palette()).toHaveLength(0);
    expect(find('[data-settings-centre]')).toBe(settings);
    expect(settings.open).toBe(true);
    expect(window.location.hash).toBe('#/settings/appearance');
    expect(find('[data-assistant-launcher]').getAttribute('aria-expanded')).toBe('false');
    expect(doc.activeElement).toBe(reduced);
  });

  test('the assistant command opens and closes the floating surface while Settings stays open', async () => {
    const { find, palette } = await mount('#/settings/personalization');
    const settings = find('dialog[data-settings-centre]');
    const trigger = find('[data-settings-nav="personalization"]');

    async function chooseAssistant() {
      trigger.focus();
      dispatchKey(trigger, 'k', { ctrlKey: true });
      await settlePanel();
      const input = find('[role="combobox"]', palette()[0]);
      await act(async () => {
        const value = { value: 'assistant' };
        (propsOf(input).onChange as (event: { currentTarget: typeof value; target: typeof value }) => void)(
          { currentTarget: value, target: value },
        );
      });
      await act(async () => clickElement(find('[data-palette-option="switch.assistant"]')));
      expect(palette()).toHaveLength(0);
      expect(settings.open).toBe(true);
    }

    await chooseAssistant();
    expect(find('[data-assistant-launcher]').getAttribute('aria-expanded')).toBe('true');
    await chooseAssistant();
    expect(find('[data-assistant-launcher]').getAttribute('aria-expanded')).toBe('false');
  });

  test('a Settings term card survives IME composition and yields to the palette shortcut', async () => {
    const { find, palette, doc } = await mount('#/settings/personalization');
    const settings = find('[data-settings-centre]');
    clickElement(find('.term-mark', settings));
    const card = find('[data-term-popover="card"]', settings);
    expect(dispatchKey(card, 'k', { ctrlKey: true, isComposing: true }).defaultPrevented).toBe(false);
    expect(card.isConnected).toBe(true);
    expect(palette()).toHaveLength(0);
    dispatchKey(card, 'k', { ctrlKey: true });
    await settlePanel();
    expect(card.isConnected).toBe(false);
    expect(settings.open).toBe(true);
    expect(doc.activeElement).toBe(find('[role="combobox"]', palette()[0]));
    await act(async () => openExclusiveOverlay('other', () => {}));
    expect(settings.isConnected).toBe(false);
    expect(palette()).toHaveLength(0);
  });

  test.each(['navigate', 'dock', 'settings', 'cancel', 'loaded navigation'])('first palette click restores focus: %s', async (action) => {
    const { content, release } = heldPalette();
    const Launcher = launcherModule.PaletteLauncher;
    const loaded = action === 'loaded navigation';
    const navigate = action === 'navigate' || loaded;
    if (!loaded) vi.spyOn(launcherModule, 'PaletteLauncher').mockImplementation((props) => createElement(Launcher, { ...props, content }));
    const dock = action === 'dock';
    const history = [runItem('run-signoff-01', 'READY_FOR_FINAL_GATE')];
    const { find, doc, palette } = await mount(dock ? '#/run/run-a/build' : '#/blueprint',
      dock ? 'run-a' : null, history);
    const previous = find(dock ? '[data-palette-trigger]' : 'textarea.guided-brainstorm__input');
    previous.focus();
    dispatchKey(previous, 'k', { ctrlKey: true });
    if (loaded) await settlePanel();
    expect(palette()[0].getAttribute('aria-busy')).toBe(loaded ? null : 'true');
    const input = find('[data-palette-input]');
    if (action === 'cancel') dispatchKey(input, 'Escape');
    else {
      if (navigate) act(() => {
        (propsOf(input).onChange as (event: unknown) => void)({ currentTarget: { value: 'run-signoff-01' } });
      });
      const id = dock ? 'dock.gates' : action === 'settings' ? 'settings.notifications' : 'run.run-signoff-01';
      clickElement(find(`[data-palette-option="${id}"]`));
    }
    expect(palette()).toHaveLength(0);
    const checkFocus = () => {
      if (navigate) expect(window.location.hash).toBe('#/run/run-signoff-01/signoff');
      const expected = dock ? find('[role="tab"][data-tab="gates"]')
        : navigate ? find('[data-palette-trigger]')
        : action === 'settings' ? find('[data-settings-nav="notifications"]') : previous;
      expect(doc.activeElement === expected).toBe(true);
      expect(expected.isConnected).toBe(true);
    };
    if (action !== 'settings') checkFocus();
    await act(async () => { release(); });
    await settlePanel();
    checkFocus();
  });

  test('Dock: Gates expands the run dock, selects Gates and remembers both choices', async () => {
    const { find, palette, stored } = await mount('#/run/run-a/build', 'run-a');
    const dock = find('.bottom-dock[data-run="run-a"]');
    expect(dock.getAttribute('data-dock-open')).toBe('false');
    expect(isDockMounted()).toBe(true);
    await clickPanelControl(find('[data-palette-trigger]'));
    clickElement(find('[data-palette-option="dock.gates"]'));
    expect(palette()).toHaveLength(0);
    expect(dock.getAttribute('data-dock-open')).toBe('true');
    expect(find('[role="tab"][data-tab="gates"]', dock).getAttribute('aria-selected')).toBe('true');
    find('[role="tabpanel"][data-tab="gates"]', dock);
    expect(stored.get('vibebaton.dock.open')).toBe('open');
    expect(stored.get('vibebaton.dock.tab')).toBe('gates');
  });

  test('while viewing history, the open palette tracks the followed run as its recorded stage arrives', async () => {
    let receiveHistory!: (runs: RunListItem[]) => void;
    const history = new Promise<RunListItem[]>((resolve) => { receiveHistory = resolve; });
    const { find, container } = await mount('#/run/older/build', 'followed', history);
    find('.bottom-dock[data-run="older"]');
    await clickPanelControl(find('[data-palette-trigger]'));
    find('[data-palette-option="nav.build"]');
    await act(async () => receiveHistory([runItem('followed', 'READY_FOR_FINAL_GATE')]));
    expect(collectElements(container, (el) => el.getAttribute('data-palette-option') === 'nav.build')).toHaveLength(0);
    await act(async () => clickElement(find('[data-palette-option="nav.signoff"]')));
    expect(BatonApiClient.prototype.getRun).toHaveBeenCalledWith('followed');
  });

  test('choosing Glossary or a Settings section from the palette hands focus cleanly to the destination dialog', async () => {
    const { find, palette, doc } = await mount('#/blueprint');
    const trigger = find('button[data-palette-trigger="true"]');
    trigger.focus();

    await clickPanelControl(trigger);
    await clickPanelControl(find('[data-palette-option="nav.glossary"]'));
    expect(palette()).toHaveLength(0);
    const glossaryDialog = find('dialog.glossary-drawer');
    const glossarySearch = find('input', glossaryDialog);
    expect(doc.activeElement).toBe(glossarySearch);

    dispatchKey(glossarySearch, 'k', { ctrlKey: true });
    await settlePanel();
    expect(palette()[0]?.open).toBe(true);
    // Pressing Escape after Ctrl+K closed GlossaryDrawer does not focus inside the closed dialog; falls back to visible trigger
    dispatchKey(find('[role="combobox"]', palette()[0]), 'Escape');
    expect(palette()).toHaveLength(0);
    expect(glossaryDialog.open).toBe(false);
    expect(doc.activeElement).toBe(trigger);

    // Re-open palette and jump into Settings: Notifications -> lands on Notifications nav button
    dispatchKey(trigger, 'k', { ctrlKey: true });
    await settlePanel();
    await clickPanelControl(find('[data-palette-option="settings.notifications"]'));
    expect(palette()).toHaveLength(0);
    const notifNav = find('button[data-settings-nav="notifications"]');
    expect(doc.activeElement).toBe(notifNav);
  });

  test('pressing Escape after opening palette from a Settings term card restores focus inside the open Settings dialog', async () => {
    const { find, palette, doc } = await mount('#/settings/personalization');
    const settings = find('[data-settings-centre]');
    clickElement(find('.term-mark', settings));
    const card = find('[data-term-popover="card"]', settings);
    expect(doc.activeElement).toBe(card);

    dispatchKey(card, 'k', { ctrlKey: true });
    await settlePanel();
    expect(card.isConnected).toBe(false);
    expect(palette()[0]?.open).toBe(true);

    dispatchKey(find('[role="combobox"]', palette()[0]), 'Escape');
    expect(palette()).toHaveLength(0);
    expect(settings.open).toBe(true);
    expect(doc.activeElement).toBe(find('button[data-settings-nav="personalization"]', settings));
  });
});

describe('9. Recent-run & inbox commands (unit + route parity + cap + offline guard)', () => {
  const sampleRuns: readonly PaletteRunItem[] = [
    { id: 'run-running', status: 'RUNNING' },
    { id: 'run-gate', status: 'READY_FOR_FINAL_GATE' },
    { id: 'run-done', status: 'COMPLETED' },
    { id: 'run-paused-default', status: 'PAUSED' },
    { id: 'run-paused-shown', status: 'PAUSED' },
    { id: 'run-paused-followed', status: 'PAUSED' },
    { id: 'run-custom', status: 'CUSTOM_STATE' },
  ];

  const sampleInbox: readonly PaletteInboxItem[] = [
    {
      id: 'inb-waiting',
      run_id: 'run-running',
      kind: 'waiting_human',
      target: { stage: 'build' },
    },
    {
      id: 'inb-signoff',
      run_id: 'run-gate',
      kind: 'ready_for_final_gate',
      target: { stage: 'signoff' },
    },
  ];

  test('emits zero run.* and zero inbox.* commands when serverConnected is false', () => {
    const handlers = makeHandlers();
    const cmds = buildPaletteCommands(
      makeContext({
        serverConnected: false,
        recentRuns: sampleRuns,
        inboxItems: sampleInbox,
      }),
      handlers,
    );

    expect(cmds.filter((c) => c.id.startsWith('run.') || c.group === 'runs')).toEqual([]);
    expect(cmds.filter((c) => c.id.startsWith('inbox.') || c.group === 'inbox')).toEqual([]);
  });

  test('builds run.* commands with mono: true, localized status values, and route parity with RunHistorySelect', () => {
    const handlers = makeHandlers();
    const cmds = buildPaletteCommands(
      makeContext({
        serverConnected: true,
        shownRun: { runId: 'run-paused-shown', stage: 'signoff' },
        followedRun: { runId: 'run-paused-followed', stage: 'signoff' },
        recentRuns: sampleRuns,
      }),
      handlers,
    );
    const byId = Object.fromEntries(cmds.map((c) => [c.id, c]));

    const expectedRoutes: readonly [string, string, 'build' | 'signoff'][] = [
      ['run-running', 'RUNNING', 'build'],
      ['run-gate', 'READY_FOR_FINAL_GATE', 'signoff'],
      ['run-done', 'COMPLETED', 'signoff'],
      ['run-paused-default', 'PAUSED', 'build'],
      ['run-paused-shown', 'PAUSED', 'signoff'],
      ['run-paused-followed', 'PAUSED', 'signoff'],
    ];

    expect(stepFromRun('RUNNING')).toBe('live');
    expect(stepFromRun('READY_FOR_FINAL_GATE')).toBe('signoff');
    expect(stepFromRun('COMPLETED')).toBe('signoff');
    expect(stepFromRun('PAUSED')).toBe('live');

    for (const [runId, status, stage] of expectedRoutes) {
      const cmd = byId[`run.${runId}`];
      assert(cmd, `Missing command run.${runId}`);
      expect(cmd.group).toBe('runs');
      expect(cmd.mono).toBe(true);
      expect(cmd.label).toEqual({ en: runId, zh: runId });
      expect(cmd.value).toEqual({
        en: MESSAGES.en.inspector.runStatuses[status],
        zh: MESSAGES.zh.inspector.runStatuses[status],
      });
      expect(cmd.keywords).toEqual(
        expect.arrayContaining([
          'run',
          'runs',
          status,
          MESSAGES.en.inspector.runStatuses[status],
          MESSAGES.zh.inspector.runStatuses[status],
        ]),
      );
      cmd.run();
      expect(handlers.navigate).toHaveBeenLastCalledWith({ view: 'run', runId, stage });
    }

    const customCmd = byId['run.run-custom'];
    assert(customCmd, 'Missing command run.run-custom');
    expect(customCmd.value).toEqual({ en: 'CUSTOM_STATE', zh: 'CUSTOM_STATE' });
  });

  test('builds inbox.* commands with mono: true, localized kind values, first group order, and target route', () => {
    const handlers = makeHandlers();
    const cmds = buildPaletteCommands(
      makeContext({
        serverConnected: true,
        recentRuns: sampleRuns,
        inboxItems: sampleInbox,
      }),
      handlers,
    );

    const ordered = matchPaletteCommands(cmds, '');
    expect(ordered.slice(0, 2).map((c) => c.id)).toEqual(['inbox.inb-waiting', 'inbox.inb-signoff']);
    expect(ordered[0].group).toBe('inbox');
    expect(ordered[1].group).toBe('inbox');

    const waitingCmd = ordered[0];
    expect(waitingCmd.mono).toBe(true);
    expect(waitingCmd.label).toEqual({ en: 'run-running', zh: 'run-running' });
    expect(waitingCmd.value).toEqual({
      en: MESSAGES.en.guided.inbox.kinds.waiting_human,
      zh: MESSAGES.zh.guided.inbox.kinds.waiting_human,
    });
    expect(waitingCmd.keywords).toEqual(
      expect.arrayContaining([
        'inbox',
        'waiting',
        'waiting_human',
        MESSAGES.en.guided.inbox.kinds.waiting_human,
        MESSAGES.zh.guided.inbox.kinds.waiting_human,
      ]),
    );
    waitingCmd.run();
    expect(handlers.navigate).toHaveBeenCalledWith({ view: 'run', runId: 'run-running', stage: 'build' });

    const signoffCmd = ordered[1];
    expect(signoffCmd.mono).toBe(true);
    expect(signoffCmd.value).toEqual({
      en: MESSAGES.en.guided.inbox.kinds.ready_for_final_gate,
      zh: MESSAGES.zh.guided.inbox.kinds.ready_for_final_gate,
    });
    signoffCmd.run();
    expect(handlers.navigate).toHaveBeenCalledWith({ view: 'run', runId: 'run-gate', stage: 'signoff' });

    // Querying by inbox keyword / ZH kind label finds the inbox item
    expect(matchPaletteCommands(cmds, 'waiting').map((c) => c.id)).toContain('inbox.inb-waiting');
    expect(matchPaletteCommands(cmds, MESSAGES.zh.guided.inbox.kinds.ready_for_final_gate).map((c) => c.id)).toContain(
      'inbox.inb-signoff',
    );
  });

  test('caps recent runs at PALETTE_LIST_CAP (8) on empty and broad queries while still finding run-12 when typed', () => {
    expect(PALETTE_LIST_CAP).toBe(8);
    const twelveRuns: PaletteRunItem[] = Array.from({ length: 12 }, (_, idx) => ({
      id: `run-${String(idx + 1).padStart(2, '0')}`,
      status: 'RUNNING',
    }));
    const cmds = buildPaletteCommands(
      makeContext({ serverConnected: true, recentRuns: twelveRuns }),
      makeHandlers(),
    );

    const emptyRuns = matchPaletteCommands(cmds, '').filter((c) => c.group === 'runs');
    expect(emptyRuns).toHaveLength(PALETTE_LIST_CAP);

    const broadRuns = matchPaletteCommands(cmds, 'run').filter((c) => c.group === 'runs');
    expect(broadRuns).toHaveLength(PALETTE_LIST_CAP);

    const targeted = matchPaletteCommands(cmds, 'run-12');
    expect(targeted.map((c) => c.id)).toEqual(['run.run-12']);
  });
});

describe('10. Term lookup (bilingual, alias, cap at 8, independent of Term Lens & known words)', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  test('returns [] for empty or whitespace queries', () => {
    const openTerm = vi.fn();
    expect(buildTermCommands('', openTerm)).toEqual([]);
    expect(buildTermCommands('   ', openTerm)).toEqual([]);
    expect(openTerm).not.toHaveBeenCalled();
  });

  test('finds terms in English, Chinese, and by alias, capped at 8 with one-line descriptions', async () => {
    const entries = await loadGlossary();
    const byId = Object.fromEntries(entries.map((entry) => [entry.id, entry]));
    const openTerm = vi.fn();

    const indexOnlyRfc = buildTermCommands('rfc', openTerm);
    expect(indexOnlyRfc[0]?.id).toBe('term.rfc');
    expect(indexOnlyRfc[0]?.description).toBeUndefined();

    const rfcCmds = buildTermCommands('rfc', openTerm, 'en', entries);
    expect(rfcCmds.length).toBeGreaterThan(0);
    expect(rfcCmds[0].id).toBe('term.rfc');
    expect(rfcCmds[0].group).toBe('terms');
    expect(rfcCmds[0].label).toEqual({ en: 'RFC', zh: 'RFC' });
    expect(rfcCmds[0].description).toEqual({
      en: byId.rfc!.oneLiner_en,
      zh: byId.rfc!.oneLiner_zh,
    });
    rfcCmds[0].run();
    expect(openTerm).toHaveBeenCalledWith('rfc');

    const milestoneZh = buildTermCommands('里程碑', openTerm, 'en', entries);
    expect(milestoneZh[0]?.id).toBe('term.milestone');
    expect(milestoneZh[0]?.description?.zh).toBe(byId.milestone!.oneLiner_zh);
    milestoneZh[0]?.run();
    expect(openTerm).toHaveBeenCalledWith('milestone');

    const briefZh = buildTermCommands('任务书', openTerm, 'en', entries);
    expect(briefZh.map((c) => c.id)).toContain('term.rfc');

    const aliasMatches = buildTermCommands('task map', openTerm, 'en', entries);
    expect(aliasMatches[0]?.id).toBe('term.plan-dag');

    // Exact alias match in searchGlossary stays ahead of mere label-prefix terms through matchPaletteCommands (B2)
    const prTerms = matchPaletteCommands(
      [
        {
          id: 'term.pull-request',
          group: 'terms',
          label: { en: 'Pull Request', zh: '合并请求' },
          keywords: ['pull-request', 'pr'],
          run: () => {},
        },
        {
          id: 'term.provider',
          group: 'terms',
          label: { en: 'Provider', zh: '模型服务商' },
          keywords: ['provider'],
          run: () => {},
        },
      ],
      'pr',
    );
    expect(prTerms.map((c) => c.id)).toEqual(['term.pull-request', 'term.provider']);

    // Broad single-letter queries keep every group contiguous (at most one heading per group, B1)
    const fullCmds = [
      ...buildPaletteCommands(
        makeContext({
          serverConnected: true,
          recentRuns: [
            { id: 'run-alpha', status: 'RUNNING' },
            { id: 'other-m-run', status: 'COMPLETED' },
          ],
          inboxItems: [{ id: 'inb-m', run_id: 'run-alpha', kind: 'waiting_human', target: { stage: 'build' } }],
        }),
        makeHandlers(),
      ),
      ...buildTermCommands('m', openTerm),
    ];
    for (const q of ['m', 'r', 'e']) {
      const matched = matchPaletteCommands(
        [...fullCmds.filter((c) => c.group !== 'terms'), ...buildTermCommands(q, openTerm)],
        q,
      );
      const groupTransitions: string[] = [];
      for (const item of matched) {
        if (groupTransitions.at(-1) !== item.group) groupTransitions.push(item.group);
      }
      expect(new Set(groupTransitions).size, `duplicate group heading for query "${q}"`).toBe(groupTransitions.length);
    }

    const broadMatches = buildTermCommands('e', openTerm);
    expect(broadMatches).toHaveLength(PALETTE_LIST_CAP);

    // matchPaletteCommands excludes terms when empty and caps terms at 8 after matching
    const manyTerms: PaletteCommand[] = Array.from({ length: 12 }, (_, idx) => ({
      id: `term.item-${idx + 1}`,
      group: 'terms',
      label: { en: `Term ${idx + 1}`, zh: `术语 ${idx + 1}` },
      keywords: ['shared-term-key'],
      run: () => {},
    }));
    expect(matchPaletteCommands(manyTerms, '')).toEqual([]);
    expect(matchPaletteCommands(manyTerms, 'shared-term-key')).toHaveLength(PALETTE_LIST_CAP);
  });

  test('works identically when Term Lens is off and terms are marked known', async () => {
    setupDomEnv();
    const entries = await loadGlossary();
    const openTermDefault = vi.fn();
    const openTermHidden = vi.fn();

    const baselineEn = buildTermCommands('rfc', openTermDefault, 'en', entries).map((c) => ({
      id: c.id,
      label: c.label,
      description: c.description,
    }));
    const baselineZh = buildTermCommands('里程碑', openTermDefault, 'en', entries).map((c) => ({
      id: c.id,
      label: c.label,
      description: c.description,
    }));

    setTermLensOn(false);
    markTermKnown('rfc');
    markTermKnown('milestone');
    expect(isTermLensOn()).toBe(false);

    const hiddenEn = buildTermCommands('rfc', openTermHidden, 'en', entries);
    const hiddenZh = buildTermCommands('里程碑', openTermHidden, 'en', entries);

    expect(hiddenEn.map((c) => ({ id: c.id, label: c.label, description: c.description }))).toEqual(baselineEn);
    expect(hiddenZh.map((c) => ({ id: c.id, label: c.label, description: c.description }))).toEqual(baselineZh);

    hiddenEn[0]?.run();
    expect(openTermHidden).toHaveBeenCalledWith('rfc');

    setTermLensOn(true);
    resetKnownTerms();
  });
});

describe('11. Mounted CommandPalette & App Milestone 2 integration', () => {
  let root: Root | undefined;

  async function mountAppM2(options: Parameters<typeof mountApp>[0] = {}) {
    const env = await mountApp(options);
    root = env.root;
    return env;
  }

  afterEach(async () => {
    await act(async () => root?.unmount());
    root = undefined;
    closeAllOverlays();
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  test('inbox.* and run.* commands navigate to the exact same hash as DecisionInbox and RunHistorySelect', async () => {
    const runs: RunListItem[] = [
      runItem('run-build-1', 'RUNNING'),
      runItem('run-signoff-2', 'READY_FOR_FINAL_GATE'),
    ];
    const inboxItems: InboxItem[] = [
      {
        id: 'run-build-1:waiting_human',
        run_id: 'run-build-1',
        kind: 'waiting_human',
        severity: 'warning',
        title: 'Decision needed',
        message: 'Check task',
        target: { stage: 'build', milestone_id: 'M1', task_id: 'T1' },
        created_at: 1700000000,
      },
      {
        id: 'run-signoff-2:ready_for_final_gate',
        run_id: 'run-signoff-2',
        kind: 'ready_for_final_gate',
        severity: 'warning',
        title: 'Ready for final gate',
        message: 'Approve merge',
        target: { stage: 'signoff', milestone_id: null, task_id: null },
        created_at: 1700000001,
      },
    ];

    const first = await mountAppM2({ runs, inboxItems });

    // Click inbox item via DecisionInbox UI (portaled to document.body)
    const inboxTrigger = first.find('button', first.find('.decision-inbox'));
    clickElement(inboxTrigger);
    await act(async () => clickElement(first.find('[data-inbox-run="run-signoff-2"]', first.doc.body)));
    const inboxUiHash = window.location.hash;
    expect(inboxUiHash).toBe('#/run/run-signoff-2/signoff');

    // Navigate away via another inbox.* palette command, then return via the matching inbox.* command
    await clickPanelControl(first.find('button[data-palette-trigger="true"]'));
    await act(async () => clickElement(first.find('[data-palette-option="inbox.run-build-1:waiting_human"]')));
    expect(window.location.hash).toBe('#/run/run-build-1/build');

    await clickPanelControl(first.find('button[data-palette-trigger="true"]'));
    await act(async () => clickElement(first.find('[data-palette-option="inbox.run-signoff-2:ready_for_final_gate"]')));
    expect(window.location.hash).toBe(inboxUiHash);

    await act(async () => root?.unmount());
    root = undefined;
    closeAllOverlays();
    vi.restoreAllMocks();
    vi.unstubAllGlobals();

    // Fresh mount for RunHistorySelect vs run.* route parity
    const second = await mountAppM2({ runs, inboxItems: [] });
    const historySelect = second.find('select.context-drawer__select', second.find('.guided-workbench__history'));
    await typeInto(historySelect, 'run-signoff-2');
    const historyUiHash = window.location.hash;
    expect(historyUiHash).toBe('#/run/run-signoff-2/signoff');

    await clickPanelControl(second.find('button[data-palette-trigger="true"]'));
    await act(async () => clickElement(second.find('[data-palette-option="run.run-build-1"]')));
    expect(window.location.hash).toBe('#/run/run-build-1/build');

    await clickPanelControl(second.find('button[data-palette-trigger="true"]'));
    await act(async () => clickElement(second.find('[data-palette-option="run.run-signoff-2"]')));
    expect(window.location.hash).toBe(historyUiHash);
  });

  test('opens GlossaryDrawer directly to Milestone when term.milestone is chosen despite Term Lens off & known', async () => {
    const { find, palette } = await mountAppM2({
      storage: { 'vibebaton.termLens': 'off' },
    });
    await act(async () => { markTermKnown('milestone'); });

    await clickPanelControl(find('button[data-palette-trigger="true"]'));
    const input = find('[role="combobox"]', palette()[0]);
    await typeInto(input, 'milestone');

    await clickPanelControl(find('[data-palette-option="term.milestone"]', palette()[0]));
    expect(palette()).toHaveLength(0);

    const glossaryDialog = find('dialog.glossary-drawer');
    expect(glossaryDialog.open).toBe(true);
    expect(find('.glossary-drawer__term', glossaryDialog).textContent).toBe('Milestone');

    // Close and verify Chinese query also lands on Milestone
    dispatchKey(glossaryDialog, 'Escape');
    expect(glossaryDialog.open).toBe(false);

    await clickPanelControl(find('button[data-palette-trigger="true"]'));
    const input2 = find('[role="combobox"]', palette()[0]);
    await typeInto(input2, '里程碑');
    clickElement(find('[data-palette-option="term.milestone"]', palette()[0]));
    expect(palette()).toHaveLength(0);
    expect(glossaryDialog.open).toBe(true);
    expect(find('.glossary-drawer__term', glossaryDialog).textContent).toBe('Milestone');

    // Closing GlossaryDrawer and re-opening via nav.glossary (no termId) resets to the default first entry
    dispatchKey(glossaryDialog, 'Escape');
    expect(glossaryDialog.open).toBe(false);
    await clickPanelControl(find('button[data-palette-trigger="true"]'));
    clickElement(find('[data-palette-option="nav.glossary"]', palette()[0]));
    expect(glossaryDialog.open).toBe(true);
    expect(find('.glossary-drawer__term', glossaryDialog).textContent).toBe('RFC');
  });

  test('renders monospace codes, term one-liners, empty status with onOpenTerm, and zero --status-passed CSS', async () => {
    const cssSource = readFileSync(new URL('./CommandPalette.css', import.meta.url), 'utf8');
    expect(cssSource.length).toBeGreaterThan(0);
    expect(cssSource).not.toContain('--status-passed');

    const env = setupDomEnv();
    root = env.root;
    const cmds = buildPaletteCommands(
      makeContext({
        serverConnected: true,
        recentRuns: [{ id: 'run-42', status: 'RUNNING' }],
        inboxItems: [{ id: 'inb-42', run_id: 'run-42', kind: 'waiting_human', target: { stage: 'build' } }],
      }),
      makeHandlers(),
    );
    const onOpenTerm = vi.fn();

    await act(async () => {
      root!.render(
        createElement(CommandPalette, {
          open: true,
          commands: cmds,
          locale: 'en',
          onOpenTerm,
          onClose: vi.fn(),
        }),
      );
    });

    const dialog = collectElements(env.container, (el) => el.getAttribute('data-command-palette') === 'true')[0];
    assert(dialog, 'palette dialog missing');

    const inboxOption = collectElements(dialog, (el) => el.getAttribute('data-palette-option') === 'inbox.inb-42')[0];
    assert(inboxOption, 'inbox.inb-42 option missing');
    const inboxCode = collectElements(inboxOption, (el) => el.tagName === 'CODE' && el.getAttribute('data-palette-code') === 'true')[0];
    expect(inboxCode?.textContent).toBe('run-42');

    const runOption = collectElements(dialog, (el) => el.getAttribute('data-palette-option') === 'run.run-42')[0];
    assert(runOption, 'run.run-42 option missing');
    const runCode = collectElements(runOption, (el) => el.tagName === 'CODE' && el.getAttribute('data-palette-code') === 'true')[0];
    expect(runCode?.textContent).toBe('run-42');

    const input = collectElements(dialog, (el) => el.getAttribute('data-palette-input') === 'true')[0];
    assert(input, 'palette input missing');

    await typeInto(input, 'rfc');

    const termOption = collectElements(dialog, (el) => el.getAttribute('data-palette-option') === 'term.rfc')[0];
    assert(termOption, 'term.rfc option missing');
    const termMeta = collectElements(termOption, (el) => el.tagName === 'SPAN' && el.getAttribute('data-palette-meta') === 'true')[0];
    const entries = await loadGlossary();
    const rfc = entries.find((entry) => entry.id === 'rfc');
    expect(termMeta?.textContent).toBe(rfc!.oneLiner_en);

    await typeInto(input, 'zzz-no-match-anywhere');

    const emptyStatus = collectElements(dialog, (el) => el.getAttribute('data-palette-empty') === 'true');
    expect(emptyStatus).toHaveLength(1);
    expect(collectElements(dialog, (el) => el.hasAttribute('data-palette-option'))).toHaveLength(0);
  });

  test('choosing a run navigation command from a Blueprint textarea anchors focus on the persistent palette trigger instead of dropping to body', async () => {
    const runs: RunListItem[] = [
      runItem('run-signoff-01', 'READY_FOR_FINAL_GATE'),
    ];
    const env = await mountAppM2({ hash: '#/blueprint', runs });

    const textarea = env.find('textarea.guided-brainstorm__input');
    await act(async () => { textarea.focus(); });
    expect(env.doc.activeElement).toBe(textarea);

    await act(async () => { dispatchKey(textarea, 'k', { ctrlKey: true }); });
    await settlePanel();
    const dialog = env.find('dialog[data-command-palette="true"]');
    const input = env.find('input[data-palette-input="true"]', dialog);

    await typeInto(input, 'run-signoff-01');
    await act(async () => { dispatchKey(dialog, 'Enter'); });

    expect(window.location.hash).toBe('#/run/run-signoff-01/signoff');
    const trigger = env.find('button[data-palette-trigger="true"]');
    expect(env.doc.activeElement).toBe(trigger);
  });

  test('ArrowDown/ArrowUp and pointer hover selection updates do not re-run paletteMatches when query and inputs are unchanged', async () => {
    const env = setupDomEnv();
    root = env.root;
    const cmds = buildPaletteCommands(makeContext({ serverConnected: true }), makeHandlers());
    const onOpenTerm = vi.fn();
    const onClose = vi.fn();
    const spy = vi.spyOn(launcherModule, 'paletteMatches');

    try {
      await act(async () => {
        root!.render(
          createElement(CommandPalette, {
            open: true,
            commands: cmds,
            locale: 'en',
            onOpenTerm,
            onClose,
          }),
        );
      });

      const dialog = collectElements(env.container, (el) => el.getAttribute('data-command-palette') === 'true')[0];
      assert(dialog, 'palette dialog missing');
      const input = collectElements(dialog, (el) => el.getAttribute('data-palette-input') === 'true')[0];
      assert(input, 'palette input missing');

      const afterMountCalls = spy.mock.calls.length;
      expect(afterMountCalls).toBeGreaterThan(0);

      // Keyboard navigation should update aria-activedescendant without recomputing matches
      const firstActive = input.getAttribute('aria-activedescendant');
      await act(async () => { dispatchKey(dialog, 'ArrowDown'); });
      const secondActive = input.getAttribute('aria-activedescendant');
      expect(secondActive).not.toBe(firstActive);
      await act(async () => { dispatchKey(dialog, 'ArrowUp'); });
      expect(input.getAttribute('aria-activedescendant')).toBe(firstActive);
      expect(spy.mock.calls.length).toBe(afterMountCalls);

      // Pointer hover selection should also reuse memoized matches
      const options = collectElements(dialog, (el) => el.hasAttribute('data-palette-option'));
      expect(options.length).toBeGreaterThan(2);
      await act(async () => {
        (propsOf(options[2]).onMouseMove as (e: { movementX: number; movementY: number }) => void)({ movementX: 1, movementY: 0 });
      });
      expect(input.getAttribute('aria-activedescendant')).toBe(options[2].getAttribute('id'));
      expect(spy.mock.calls.length).toBe(afterMountCalls);

      // Changing the query should re-run paletteMatches
      await typeInto(input, 'rfc');
      expect(spy.mock.calls.length).toBe(afterMountCalls + 1);
    } finally {
      spy.mockRestore();
    }
  });
});

describe('12. Tasks of the run on screen', () => {
  let root: Root | undefined;

  afterEach(async () => {
    await act(async () => root?.unmount());
    root = undefined;
    closeAllOverlays();
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  const rows = [
    { id: 'M1-T1', title: 'Repair login', status: 'PASSED' },
    { id: 'M1-T2', title: '修复登录页', status: 'IN_PROGRESS' },
    { id: 'M2-T1', title: 'Repair login', status: 'CUSTOM_STATE' },
  ];
  const makeTasks = (overrides: Partial<PaletteTasks> = {}, status: unknown = 'RUNNING', tasks: Record<string, unknown>[] = rows): PaletteTasks => ({
    route: { view: 'run', runId: 'run-a', stage: 'build' }, snapshot: { run: { id: 'run-a', status }, tasks }, navigate: vi.fn(), ...overrides,
  });
  const search = (query: string, tasks: PaletteTasks | null, commands: PaletteCommand[] = []) =>
    launcherModule.paletteMatches({ commands, tasks, locale: 'en', onOpenTerm: vi.fn() }, query);
  const foundTasks = (query: string, tasks: PaletteTasks | null) =>
    search(query, tasks).filter(({ group }) => group === 'tasks').map(({ label }) => label.en);

  test.each([
    ['m1-t2', ['M1-T2']], ['M1', ['M1-T1', 'M1-T2']], ['repair', ['M1-T1', 'M2-T1']], ['登录', ['M1-T2']],
    ['in_progress', ['M1-T2']], ['In progress', ['M1-T2']], ['已通过', ['M1-T1']], ['custom_state', ['M2-T1']],
    ['login 已通过', ['M1-T1']], ['进行中 m1', ['M1-T2']], ['login zzz', []], ['', []], ['  ', []], [' - ', []],
  ])('query %j finds %j', (query, expected) => {
    expect(foundTasks(query, makeTasks())).toEqual(expected);
  });

  test('tasks leave every other result, count and order as it was', () => {
    const commands = buildPaletteCommands(makeContext({
      settings: SETTINGS_ENTRIES, dockMounted: true, followedRun: { runId: 'run-a', stage: 'build' },
      recentRuns: Array.from({ length: 12 }, (_, i) => ({ id: `run-m${i}`, status: 'FAILED' })),
      inboxItems: [{ id: 'i', run_id: 'run-m1', kind: 'failed', target: { stage: 'build' } }],
    }), makeHandlers());
    const tasks = makeTasks({}, 'RUNNING', [...rows, { id: 'run-model', title: 'Settings: gate', status: 'FAILED' }]);
    for (const query of ['', ' ', 'm', 'run', 'failed', '失败', 'gate', 'settings', '设置']) {
      const others = search(query, tasks, commands).filter(({ group }) => group !== 'tasks');
      expect(others.map(({ id }) => id), query).toEqual(search(query, null, commands).map(({ id }) => id));
    }
  });

  test('an exact ID comes first and survives the cap', () => {
    const ids = [...Array.from({ length: 10 }, (_, i) => `M1-T1${i}`), 'M11', 'M1-1', 'M1-T1'];
    const tasks = makeTasks({}, 'RUNNING', ids.map((id) => ({ id, title: 'Same', status: 'PENDING' })));
    expect(foundTasks('m1-t1', tasks)).toEqual(['M1-T1', ...ids.slice(0, 7)]);
    expect(foundTasks('M1-1', tasks)).toEqual(['M1-1', 'M11']);
    expect(foundTasks('same', tasks)).toEqual(ids.slice(0, PALETTE_LIST_CAP));
  });

  test.each([['RUNNING', 'build'], ['PAUSED', 'build'], ['READY_FOR_FINAL_GATE', 'signoff'], ['COMPLETED', 'signoff']] as const)(
    'a %s run opens the task on %s with its workspace and nothing else', (status, stage) => {
      const tasks = makeTasks({ route: {
        view: 'run', runId: 'run-a', stage: 'signoff', workspaceKey: 'wk', decisionId: 'old', policyVersion: 3, params: { dialog: 'export-case' },
      } }, status, [{ id: 'T 1/&?', title: '<b>x</b>', status: null }]);
      const [command] = buildTaskCommands('t', tasks);
      expect(command).toMatchObject({ description: { en: '<b>x</b>' }, value: { en: 'Unknown', zh: '未知状态' } });
      command.run();
      const [target] = vi.mocked(tasks.navigate).mock.calls[0];
      expect(formatRoute(target)).toBe(`#/run/run-a/${stage}?ws=wk&task=T+1%2F%26%3F`);
      expect(parseHash(formatRoute(target))).toEqual({
        view: 'run', runId: 'run-a', stage, workspaceKey: 'wk', location: `run.${stage}.task`, params: { task: 'T 1/&?' },
      });
    });

  test('another run, a missing status and unusable IDs offer nothing', () => {
    expect(buildTaskCommands('m', null)).toEqual([]);
    expect(buildTaskCommands('m', makeTasks({ snapshot: { run: null, tasks: rows } }))).toEqual([]);
    expect(buildTaskCommands('m', makeTasks({ snapshot: { run: { id: 'run-b', status: 'RUNNING' }, tasks: rows } }))).toEqual([]);
    expect(buildTaskCommands('m', makeTasks({}, undefined))).toHaveLength(3);
    expect(buildTaskCommands('m', makeTasks({}, null))).toEqual([]);
    expect(buildTaskCommands('m', makeTasks({}, 'RUNNING', [{ id: ' ' }, { id: 7 }, { title: 'm' }]))).toEqual([]);
  });

  test.each(['same run', 'other run', 'other workspace'])('a task confirmed while the panel loads: %s', async (after) => {
    const env = setupDomEnv();
    root = env.root;
    const { content, release } = heldPalette();
    const navigate = vi.fn();
    const render = (runId: string, workspaceKey: string, tasks: Record<string, unknown>[]) => act(async () => env.root.render(
      createElement(PaletteLauncher, { content, commands: [], locale: 'en', onClose: vi.fn(), tasks: {
        route: { view: 'run', runId, stage: 'build', workspaceKey }, snapshot: { run: { id: runId, status: 'RUNNING' }, tasks }, navigate,
      } })));
    await render('run-a', 'wk', rows);
    const [input] = collectElements(env.container, (el) => el.tagName === 'INPUT');
    await typeInto(input, 'login');
    dispatchKey(input, 'ArrowDown');
    dispatchKey(input, 'Enter');
    await render(after === 'other run' ? 'run-b' : 'run-a', after === 'other workspace' ? 'wk2' : 'wk', [...rows].reverse());
    await act(async () => { release(); });
    expect(navigate.mock.calls.map(([route]) => [route.runId, route.params.task])).toEqual(after === 'same run' ? [['run-a', 'M2-T1']] : []);
  });

  test('the picked task stays picked when live updates reorder the list', async () => {
    const env = setupDomEnv();
    root = env.root;
    const tasks = makeTasks();
    const render = (next: PaletteTasks) => act(async () => env.root.render(
      createElement(CommandPalette, { open: true, commands: [], locale: 'zh', onClose: vi.fn(), tasks: next })));
    await render(tasks);
    const [input] = collectElements(env.container, (el) => el.tagName === 'INPUT');
    await typeInto(input, 'login');
    dispatchKey(input, 'ArrowDown');
    await render({ ...tasks, snapshot: { ...tasks.snapshot, tasks: [rows[2], rows[0]] } });
    dispatchKey(input, 'Enter');
    expect(tasks.navigate).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ params: { task: 'M2-T1' } }));
    expect(collectElements(env.container, (el) => el.className === 'command-palette__heading')[0].textContent).toBe('本次运行的任务');
  });

  test.each([['RUNNING', 'build'], ['READY_FOR_FINAL_GATE', 'signoff']])('App lands on the chosen task of a %s run', async (status, stage) => {
    const env = await mountApp({ hash: `#/run/run-a/${stage}`, runId: 'run-a', runs: [runItem('run-a', status), runItem('run-b', status)], tasks: rows });
    root = env.root;
    const workbench = env.find('.guided-workbench');
    Object.assign(workbench, { querySelector: (selector: string) => workbench.querySelectorAll(selector)[0] ?? null });
    const options = () => collectElements(env.container, (el) => el.getAttribute('data-palette-option')?.startsWith('task.') === true);
    async function open(query: string) {
      await clickPanelControl(env.find('[data-palette-trigger]'));
      expect(options()).toHaveLength(0);
      await typeInto(env.find('[data-palette-input]'), query);
    }
    for (const id of ['M1-T2', 'M2-T1']) {
      await open(id);
      expect(options()).toHaveLength(1);
      await act(async () => { dispatchKey(env.find('[data-palette-input]'), 'Enter'); });
      expect(env.palette()).toHaveLength(0);
      expect(window.location.hash).toBe(`#/run/run-a/${stage}`);
      if (stage === 'signoff') expect(env.find('.node-detail-drawer').textContent).toContain(id);
      else expect(assistantStore.getSnapshot().view).toMatchObject({ run_id: 'run-a', task_id: id });
    }

    // Settings covers the run. While the next run loads, the previous run's tasks are gone.
    vi.mocked(BatonApiClient.prototype.getRun).mockReturnValue(new Promise(() => {}));
    for (const destination of ['settings.notifications', 'run.run-b']) {
      await open(destination === 'run.run-b' ? 'run-b' : 'notifications');
      await clickPanelControl(env.find(`[data-palette-option="${destination}"]`));
      await open('M1');
      expect(options()).toHaveLength(0);
      dispatchKey(env.find('[data-palette-input]'), 'Escape');
    }
    expect(window.location.hash).toContain('#/run/run-b/');
  });
});
