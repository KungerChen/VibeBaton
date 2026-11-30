/** Red-first contract tests for Studio Workbench Phase 5, Milestone 1 (Ctrl+K Navigation Palette). */
import { act, createElement } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, assert, describe, expect, test, vi } from 'vitest';
import App from '../../App';
import { BatonApiClient, type GuidedSession } from '../../api/client';
import { I18nProvider, useI18n } from '../../i18n';
import { MESSAGES } from '../../i18n/messages';
import { closeAllOverlays, openExclusiveOverlay } from '../../lib/overlay';
import { TestDocument, type TestElement, TestNode, collectElements, propsOf } from '../../testSupport/reactDom';
import { ThemeProvider, useTheme } from '../../theme';
import { isDockMounted, openDockTab } from '../guided/BottomDock';
import { isTypewriterOn, setTypewriterOn, useTypewriterPref } from '../guided/typewriterStore';
import { Preferences } from '../settings/Preferences';
import { isTermLensOn, setTermLensOn, useTermLensStore } from '../term/termStore';
import {
  CONFIRM_OPEN_ATTR,
  CommandPalette,
  PALETTE_COMMAND_DEFS,
  PALETTE_GROUP_ORDER,
  PALETTE_OVERLAY_ID,
  buildPaletteCommands,
  isPaletteBlocked,
  isPaletteShortcut,
  matchPaletteCommands,
  paletteShortcutAction,
  paletteShortcutLabel,
  type PaletteCommand,
  type PaletteContext,
  type PaletteHandlers,
} from './index';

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
  'settings.project',
  'settings.data',
  'dock.timeline',
  'dock.terminal',
  'dock.gates',
  'dock.relay',
  'nav.glossary',
  'switch.termLens',
  'switch.theme',
  'switch.language',
  'switch.sound',
  'switch.motion',
  'switch.typewriter',
] as const;

const FORBIDDEN_ACTION_WORDS = /\b(start|pause|resume|abort|merge|revert|answer|approve|reject|launch|save|send|reset|delete|remove|stop)\b/i;

function makeHandlers(): PaletteHandlers {
  return {
    navigate: vi.fn(),
    backToWorkbench: vi.fn(),
    openSettings: vi.fn(),
    openDockTab: vi.fn(),
    openGlossary: vi.fn(),
    setTermLens: vi.fn(),
    setTheme: vi.fn(),
    setLocale: vi.fn(),
    setSound: vi.fn(),
    setMotion: vi.fn(),
    setTypewriter: vi.fn(),
  };
}

function makeContext(overrides: Partial<PaletteContext> = {}): PaletteContext {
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

describe('1. Command inventory & bilingual labels', () => {
  test('declares all 21 unique static commands in fixed order with valid groups and bilingual labels', () => {
    expect(PALETTE_GROUP_ORDER).toEqual(['inbox', 'navigation', 'switches', 'runs', 'terms']);
    expect(PALETTE_COMMAND_DEFS).toHaveLength(21);

    const ids = PALETTE_COMMAND_DEFS.map((def) => def.id);
    expect(ids).toEqual([...EXPECTED_COMMAND_IDS]);
    expect(new Set(ids).size).toBe(21);

    const enCommands = (MESSAGES.en as unknown as { palette: { commands: Record<string, string> } }).palette.commands;
    const zhCommands = (MESSAGES.zh as unknown as { palette: { commands: Record<string, string> } }).palette.commands;

    for (const def of PALETTE_COMMAND_DEFS) {
      expect(['navigation', 'switches']).toContain(def.group);
      const enLabel = enCommands[def.id];
      const zhLabel = zhCommands[def.id];
      expect(typeof enLabel).toBe('string');
      expect(enLabel.trim().length).toBeGreaterThan(0);
      expect(enLabel).toMatch(/^[\x20-\x7E]+$/);
      expect(typeof zhLabel).toBe('string');
      expect(zhLabel.trim().length).toBeGreaterThan(0);
    }

    const built = buildPaletteCommands(
      makeContext({ followedRun: { runId: 'run-1', stage: 'build' }, dockMounted: true }),
      makeHandlers(),
    );
    const termLensCmd = built.find((cmd) => cmd.id === 'switch.termLens');
    expect(termLensCmd?.shortcut).toBe('Alt+T');
  });
});

describe('2. Availability per route & mode', () => {
  test('filters commands cleanly across demo mode, local mode, followedRun stages, inLab, and dockMounted', () => {
    const handlers = makeHandlers();

    const demoIds = buildPaletteCommands(
      makeContext({ serverConnected: false, followedRun: null, inLab: false, dockMounted: false }),
      handlers,
    ).map((c) => c.id);
    expect(demoIds).toEqual([
      'nav.blueprint',
      'nav.lab',
      'settings.preferences',
      'settings.notifications',
      'settings.providers',
      'settings.project',
      'settings.data',
      'nav.glossary',
      'switch.termLens',
      'switch.theme',
      'switch.language',
      'switch.sound',
      'switch.motion',
      'switch.typewriter',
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
    byId['switch.theme'].run();
    expect(handlers.setTheme).toHaveBeenCalledWith('light');
    expect(byId['switch.language'].value).toEqual({ en: 'English', zh: 'English' });
    byId['switch.language'].run();
    expect(handlers.setLocale).toHaveBeenCalledWith('zh');

    const labHandlers = makeHandlers();
    const labCmds = buildPaletteCommands(
      makeContext({
        serverConnected: true,
        inLab: true,
        followedRun: null,
        prefs: { termLens: false, theme: 'light', locale: 'zh', sound: true, motion: 'reduced', typewriter: false },
      }),
      labHandlers,
    );
    const labById = Object.fromEntries(labCmds.map((c) => [c.id, c]));
    labById['nav.blueprint'].run();
    expect(labHandlers.navigate).toHaveBeenCalledWith({ view: 'blueprint' });
    labById['nav.workbench'].run();
    expect(labHandlers.backToWorkbench).toHaveBeenCalledOnce();
    expect(labById['switch.language'].value).toEqual({ en: '中文', zh: '中文' });
    labById['switch.termLens'].run();
    expect(labHandlers.setTermLens).toHaveBeenCalledWith(true);
    labById['switch.theme'].run();
    expect(labHandlers.setTheme).toHaveBeenCalledWith('dark');
    labById['switch.language'].run();
    expect(labHandlers.setLocale).toHaveBeenCalledWith('en');
    labById['switch.sound'].run();
    expect(labHandlers.setSound).toHaveBeenCalledWith(false);
    labById['switch.motion'].run();
    expect(labHandlers.setMotion).toHaveBeenCalledWith('system');
    labById['switch.typewriter'].run();
    expect(labHandlers.setTypewriter).toHaveBeenCalledWith(true);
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
      keywords: ['alpha', 'theme'],
      run: () => {},
    },
    {
      id: 'switch.theme',
      group: 'switches',
      label: { en: 'Theme', zh: '主题' },
      keywords: ['dark', 'light'],
      run: () => {},
    },
    {
      id: 'nav.settings',
      group: 'navigation',
      label: { en: 'Open Preferences', zh: '打开偏好' },
      keywords: ['theme', 'settings'],
      run: () => {},
    },
    {
      id: 'inbox.item1',
      group: 'inbox',
      label: { en: 'Decision for run-9', zh: '待处理决定 run-9' },
      keywords: ['theme', 'gate'],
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
      id: 'switch.termLens',
      group: 'switches',
      label: { en: 'Term Lens', zh: '术语透视' },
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
      'switch.theme',
      'switch.termLens',
    ]);
    expect(matchPaletteCommands(sampleCommands, '   ').map((c) => c.id)).toEqual([
      'inbox.item1',
      'nav.settings',
      'nav.glossary',
      'switch.theme',
      'switch.termLens',
    ]);
    expect(sampleCommands).toEqual(snapshot);
  });

  test('matches EN label, ZH label, and keywords case-insensitively and ranks prefix matches before substring/keyword matches', () => {
    // Prefix match on switches ("Theme") beats substring/keyword matches on inbox & navigation ("theme")
    expect(matchPaletteCommands(sampleCommands, 'TH').map((c) => c.id)).toEqual([
      'switch.theme',
      'inbox.item1',
      'nav.settings',
      'term.alpha',
    ]);

    // Chinese prefix match on "术语表" / "术语透视" / "术语甲" preserves group order (navigation -> switches -> terms)
    expect(matchPaletteCommands(sampleCommands, '术语').map((c) => c.id)).toEqual([
      'nav.glossary',
      'switch.termLens',
      'term.alpha',
    ]);

    // Keyword-only match
    expect(matchPaletteCommands(sampleCommands, 'DICTIONARY').map((c) => c.id)).toEqual([
      'nav.glossary',
    ]);

    // No matches
    expect(matchPaletteCommands(sampleCommands, 'no-such-command-xyz')).toEqual([]);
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

  test('isPaletteBlocked detects visible data-confirm-open="true" and ignores [hidden] subtrees', () => {
    const doc = new TestDocument();
    const hiddenWrapper = doc.createElement('div');
    hiddenWrapper.setAttribute('hidden', '');
    const hiddenConfirm = doc.createElement('dialog');
    hiddenConfirm.setAttribute(CONFIRM_OPEN_ATTR, 'true');
    hiddenWrapper.appendChild(hiddenConfirm);
    doc.body.appendChild(hiddenWrapper);

    expect(isPaletteBlocked(doc.body as unknown as HTMLElement)).toBe(false);

    const visibleConfirm = doc.createElement('dialog');
    visibleConfirm.setAttribute(CONFIRM_OPEN_ATTR, 'true');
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
        id: 'switch.termLens',
        group: 'switches',
        label: { en: 'Term Lens', zh: '术语透视' },
        keywords: ['glossary'],
        value: { en: 'On', zh: '开' },
        shortcut: 'Alt+T',
        run: () => trace.push('run:termLens'),
      },
    ];
    const onClose = vi.fn(() => trace.push('close'));

    const renderPalette = (open: boolean) =>
      act(async () => {
        root!.render(
          createElement(CommandPalette, {
            open,
            commands: cmds,
            locale: 'en',
            exclusive: true,
            onClose,
          }),
        );
      });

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
    expect(collectElements(options()[1], (el) => el.getAttribute('data-palette-shortcut') === 'true')[0]?.textContent).toBe('Alt+T');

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
    expect(trace).toEqual(['close', 'run:termLens']);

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
    await act(async () => {
      (propsOf(input).onChange as (e: { target: { value: string }; currentTarget: { value: string } }) => void)({
        target: { value: 'zzz-nothing-matches' },
        currentTarget: { value: 'zzz-nothing-matches' },
      });
    });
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

describe('7. Switch parity with Settings Preferences', () => {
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

  test('all 6 switches read/write identical storage keys and sync immediately with Preferences UI', async () => {
    const env = setupDomEnv({
      'vibebaton.termLens': 'on',
      'vibebaton.theme': 'dark',
      'vibebaton.locale': 'en',
      'vibebaton.soundEnabled': 'false',
      'vibebaton.motion': 'system',
      'vibebaton.guided.typewriter': 'on',
    });
    root = env.root;

    let latestCommands: PaletteCommand[] = [];
    function Harness() {
      const { locale, setLocale } = useI18n();
      const { theme, setTheme, motionPreference, setMotionPreference, soundEnabled, setSoundEnabled } = useTheme();
      const { on: termLens } = useTermLensStore();
      const typewriter = useTypewriterPref();

      latestCommands = buildPaletteCommands(
        {
          serverConnected: false,
          inLab: false,
          followedRun: null,
          dockMounted: false,
          prefs: {
            termLens,
            theme,
            locale,
            sound: soundEnabled,
            motion: motionPreference,
            typewriter,
          },
        },
        {
          ...makeHandlers(),
          setTermLens: setTermLensOn,
          setTheme: (next) => setTheme(next),
          setLocale,
          setSound: setSoundEnabled,
          setMotion: setMotionPreference,
          setTypewriter: setTypewriterOn,
        },
      );

      return createElement(Preferences);
    }

    await act(async () => {
      root!.render(createElement(ThemeProvider, null, createElement(I18nProvider, null, createElement(Harness))));
    });

    const cmd = (id: string) => {
      const found = latestCommands.find((c) => c.id === id);
      assert(found, `Missing command ${id}`);
      return found;
    };
    const find = (pred: (el: TestElement) => boolean) => {
      const el = collectElements(env.container, pred)[0];
      assert(el, 'Missing Preferences control');
      return el;
    };
    const clickPref = async (el: TestElement) => {
      await act(async () => {
        (propsOf(el).onClick as (e: { currentTarget: TestElement }) => void)({ currentTarget: el });
      });
    };

    // 1. Term Lens
    expect(isTermLensOn()).toBe(true);
    await act(async () => cmd('switch.termLens').run());
    expect(env.stored.get('vibebaton.termLens')).toBe('off');
    expect(find((el) => propsOf(el)['aria-label'] === MESSAGES.en.settings.lens).getAttribute('aria-checked')).toBe('false');
    await clickPref(find((el) => propsOf(el)['aria-label'] === MESSAGES.en.settings.lens));
    expect(env.stored.get('vibebaton.termLens')).toBe('on');
    expect(isTermLensOn()).toBe(true);

    // 2. Theme
    await act(async () => cmd('switch.theme').run());
    expect(env.stored.get('vibebaton.theme')).toBe('light');
    expect(find((el) => el.getAttribute('data-pref-theme') === 'light').getAttribute('aria-pressed')).toBe('true');
    await clickPref(find((el) => el.getAttribute('data-pref-theme') === 'dark'));
    expect(env.stored.get('vibebaton.theme')).toBe('dark');

    // 3. Language
    await act(async () => cmd('switch.language').run());
    expect(env.stored.get('vibebaton.locale')).toBe('zh');
    expect(find((el) => el.getAttribute('data-pref-locale') === 'zh').getAttribute('aria-pressed')).toBe('true');
    await clickPref(find((el) => el.getAttribute('data-pref-locale') === 'en'));
    expect(env.stored.get('vibebaton.locale')).toBe('en');

    // 4. Sound
    await act(async () => cmd('switch.sound').run());
    expect(env.stored.get('vibebaton.soundEnabled')).toBe('true');
    expect(find((el) => propsOf(el)['aria-label'] === MESSAGES.en.header.soundToggleLabel).getAttribute('aria-checked')).toBe('true');
    await clickPref(find((el) => propsOf(el)['aria-label'] === MESSAGES.en.header.soundToggleLabel));
    expect(env.stored.get('vibebaton.soundEnabled')).toBe('false');

    // 5. Motion
    await act(async () => cmd('switch.motion').run());
    expect(env.stored.get('vibebaton.motion')).toBe('reduced');
    expect(find((el) => el.tagName === 'BUTTON' && el.textContent === MESSAGES.en.settings.reduced).getAttribute('aria-pressed')).toBe('true');
    await clickPref(find((el) => el.tagName === 'BUTTON' && el.textContent === MESSAGES.en.settings.system));
    expect(env.stored.get('vibebaton.motion')).toBe('system');

    // 6. Typewriter
    expect(isTypewriterOn()).toBe(true);
    await act(async () => cmd('switch.typewriter').run());
    expect(env.stored.get('vibebaton.guided.typewriter')).toBe('off');
    expect(find((el) => propsOf(el)['aria-label'] === MESSAGES.en.guided.brainstorm.typewriter).getAttribute('aria-checked')).toBe('false');
    await clickPref(find((el) => propsOf(el)['aria-label'] === MESSAGES.en.guided.brainstorm.typewriter));
    expect(env.stored.get('vibebaton.guided.typewriter')).toBe('on');
    expect(isTypewriterOn()).toBe(true);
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
    for (const cmd of allCommands) {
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
      ['../guided/GuidedDecisionModal.tsx', 1],
      ['../guided/InstallConfirmPopover.tsx', 1],
      ['../guided/GuidedLaunchBar.tsx', 1],
      ['../guided/LineageTimeMachine.tsx', 1],
      ['../guided/GuidedWorkbench.tsx', 3],
      ['../settings/DataSection.tsx', 1],
      ['../transfer/ImportTransferModal.tsx', 1],
    ];
    for (const [relPath, minCount] of requiredConfirmSurfaces) {
      const src = appSources[relPath] ?? '';
      const matches = src.match(/data-confirm-open="true"/g) ?? [];
      expect(matches.length, `${relPath} must mark ${minCount} confirmation surface(s)`).toBeGreaterThanOrEqual(minCount);
    }
    // Non-modal side decision drawer must NOT block Ctrl+K on a WAITING_HUMAN run page
    expect(appSources['../guided/GuidedDecisionDrawer.tsx'] ?? '').not.toContain('data-confirm-open="true"');
  });
});

describe('App navigation palette', () => {
  let root: Root | undefined;

  type RunHistory = Awaited<ReturnType<BatonApiClient['listRuns']>>;

  async function mount(hash: string, runId: string | null = null, history: Promise<RunHistory> = Promise.resolve([])) {
    const env = setupDomEnv({ 'vibebaton.locale': 'en', 'vibebaton.motion': 'system' });
    root = env.root;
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
    vi.spyOn(api, 'getGuidedSession').mockResolvedValue(session);
    vi.spyOn(api, 'saveGuidedSession').mockResolvedValue(session);
    vi.spyOn(api, 'getDismissedAttention').mockResolvedValue([]);
    vi.spyOn(api, 'getInbox').mockResolvedValue({ items: [], window: 20 });
    vi.spyOn(api, 'listRuns').mockReturnValue(history);
    vi.spyOn(api, 'getWorkspaceInfo').mockResolvedValue({ path: '/repo', is_git_repo: true, branch: 'main', has_commits: true, has_rfc: true });
    vi.spyOn(api, 'getCliRegistry').mockResolvedValue({ schema_version: 1, drivers: [], tags: [] });
    vi.spyOn(api, 'scanCliRegistry').mockResolvedValue({ scan: { drivers: [], http_api_keys_present: [], scanned_at: 1 },
      lineup: { ready: false, source: 'cli', roles: {}, notes_en: '', notes_zh: '' } });
    vi.spyOn(api, 'getL0Models').mockResolvedValue({ models: [], auto_selected: null });
    vi.spyOn(api, 'getRun').mockImplementation(async (id) => ({
      run: { id, status: 'RUNNING', parent_run_id: null, base_ref: null, start_sha: null, result_sha: null },
      milestones: [], tasks: [], events: [], quotas: [],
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

  afterEach(async () => {
    await act(async () => root?.unmount());
    root = undefined;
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
    const input = find('[role="combobox"]', palette()[0]);
    expect(doc.activeElement).toBe(input);
    expect(dispatchKey(input, 'k', { ctrlKey: true }).defaultPrevented).toBe(true);
    expect(palette()).toHaveLength(0);
    expect(doc.activeElement).toBe(textarea);
  });

  test('the header button displays the platform shortcut and opens the palette', async () => {
    const { find, palette, doc } = await mount('#/blueprint');
    const trigger = find('button[data-palette-trigger="true"]');
    expect(find('kbd', trigger).textContent).toBe(paletteShortcutLabel());
    trigger.focus();
    clickElement(trigger);
    expect(palette()[0]?.open).toBe(true);
    dispatchKey(find('[role="combobox"]', palette()[0]), 'Escape');
    expect(palette()).toHaveLength(0);
    expect(doc.activeElement).toBe(trigger);
  });

  test('a switch over Settings updates the mounted preference and restores focus there', async () => {
    const { find, palette, doc, stored } = await mount('#/settings/preferences');
    const settings = find('[data-settings-centre]');
    const reduced = collectElements(settings, (el) => el.tagName === 'BUTTON' && el.textContent === MESSAGES.en.settings.reduced)[0];
    expect(reduced.getAttribute('aria-pressed')).toBe('false');
    reduced.focus();
    dispatchKey(reduced, 'k', { metaKey: true });
    expect(settings.open).toBe(true);
    clickElement(find('[data-palette-option="switch.motion"]'));
    expect(palette()).toHaveLength(0);
    expect(find('[data-settings-centre]')).toBe(settings);
    expect(settings.open).toBe(true);
    expect(window.location.hash).toBe('#/settings/preferences');
    expect(reduced.getAttribute('aria-pressed')).toBe('true');
    expect(stored.get('vibebaton.motion')).toBe('reduced');
    expect(doc.activeElement).toBe(reduced);
  });

  test('Settings Data blocks the shortcut only while the reset confirmation is visible', async () => {
    const { find, palette } = await mount('#/settings/data');
    const settings = find('[data-settings-centre]');
    const copy = MESSAGES.en.guided.m3.session;
    const button = (label: string) => collectElements(settings, (el) => el.tagName === 'BUTTON' && el.textContent === label)[0];
    clickElement(button(copy.reset));
    find('[data-confirm-open="true"]', settings);
    expect(dispatchKey(button(copy.cancel), 'k', { ctrlKey: true }).defaultPrevented).toBe(true);
    expect(palette()).toHaveLength(0);
    clickElement(button(copy.cancel));
    dispatchKey(button(copy.reset), 'k', { ctrlKey: true });
    expect(palette()[0]?.open).toBe(true);
  });

  test('a Settings term card survives IME composition and yields to the palette shortcut', async () => {
    const { find, palette, doc } = await mount('#/settings/preferences');
    const settings = find('[data-settings-centre]');
    clickElement(find('.term-mark', settings));
    const card = find('[data-term-popover="card"]', settings);
    expect(dispatchKey(card, 'k', { ctrlKey: true, isComposing: true }).defaultPrevented).toBe(false);
    expect(card.isConnected).toBe(true);
    expect(palette()).toHaveLength(0);
    dispatchKey(card, 'k', { ctrlKey: true });
    expect(card.isConnected).toBe(false);
    expect(settings.open).toBe(true);
    expect(doc.activeElement).toBe(find('[role="combobox"]', palette()[0]));
    await act(async () => openExclusiveOverlay('other', () => {}));
    expect(settings.isConnected).toBe(false);
    expect(palette()).toHaveLength(0);
  });

  test('Dock: Gates expands the run dock, selects Gates and remembers both choices', async () => {
    const { find, palette, stored } = await mount('#/run/run-a/build', 'run-a');
    const dock = find('.bottom-dock[data-run="run-a"]');
    expect(dock.getAttribute('data-dock-open')).toBe('false');
    expect(isDockMounted()).toBe(true);
    clickElement(find('[data-palette-trigger]'));
    clickElement(find('[data-palette-option="dock.gates"]'));
    expect(palette()).toHaveLength(0);
    expect(dock.getAttribute('data-dock-open')).toBe('true');
    expect(find('[role="tab"][data-tab="gates"]', dock).getAttribute('aria-selected')).toBe('true');
    find('[role="tabpanel"][data-tab="gates"]', dock);
    expect(stored.get('vibebaton.dock.open')).toBe('open');
    expect(stored.get('vibebaton.dock.tab')).toBe('gates');
  });

  test('while viewing history, the open palette tracks the followed run as its recorded stage arrives', async () => {
    let receiveHistory!: (runs: RunHistory) => void;
    const history = new Promise<RunHistory>((resolve) => { receiveHistory = resolve; });
    const { find, container } = await mount('#/run/older/build', 'followed', history);
    find('.bottom-dock[data-run="older"]');
    clickElement(find('[data-palette-trigger]'));
    find('[data-palette-option="nav.build"]');
    await act(async () => receiveHistory([{
      id: 'followed', status: 'READY_FOR_FINAL_GATE', mode: 'overnight',
      created_at: null, updated_at: null, finished_at: null, elapsed_sec: 0,
      passed_tasks: 0, total_tasks: 0, passed_milestones: 0, total_milestones: 0,
    }]));
    expect(collectElements(container, (el) => el.getAttribute('data-palette-option') === 'nav.build')).toHaveLength(0);
    await act(async () => clickElement(find('[data-palette-option="nav.signoff"]')));
    expect(BatonApiClient.prototype.getRun).toHaveBeenCalledWith('followed');
  });

  test('choosing Glossary or a Settings section from the palette hands focus cleanly to the destination dialog', async () => {
    const { find, palette, doc } = await mount('#/blueprint');
    const trigger = find('button[data-palette-trigger="true"]');
    trigger.focus();

    clickElement(trigger);
    clickElement(find('[data-palette-option="nav.glossary"]'));
    expect(palette()).toHaveLength(0);
    const glossaryDialog = find('dialog.glossary-drawer');
    const glossarySearch = find('input', glossaryDialog);
    expect(doc.activeElement).toBe(glossarySearch);

    dispatchKey(glossarySearch, 'k', { ctrlKey: true });
    expect(palette()[0]?.open).toBe(true);
    // Pressing Escape after Ctrl+K closed GlossaryDrawer does not focus inside the closed dialog; falls back to visible trigger
    dispatchKey(find('[role="combobox"]', palette()[0]), 'Escape');
    expect(palette()).toHaveLength(0);
    expect(glossaryDialog.open).toBe(false);
    expect(doc.activeElement).toBe(trigger);

    // Re-open palette and jump into Settings: Notifications -> lands on Notifications nav button
    dispatchKey(trigger, 'k', { ctrlKey: true });
    clickElement(find('[data-palette-option="settings.notifications"]'));
    expect(palette()).toHaveLength(0);
    const notifNav = find('button[data-settings-nav="notifications"]');
    expect(doc.activeElement).toBe(notifNav);
  });

  test('pressing Escape after opening palette from a Settings term card restores focus inside the open Settings dialog', async () => {
    const { find, palette, doc } = await mount('#/settings/preferences');
    const settings = find('[data-settings-centre]');
    clickElement(find('.term-mark', settings));
    const card = find('[data-term-popover="card"]', settings);
    expect(doc.activeElement).toBe(card);

    dispatchKey(card, 'k', { ctrlKey: true });
    expect(card.isConnected).toBe(false);
    expect(palette()[0]?.open).toBe(true);

    dispatchKey(find('[role="combobox"]', palette()[0]), 'Escape');
    expect(palette()).toHaveLength(0);
    expect(settings.open).toBe(true);
    expect(doc.activeElement).toBe(find('button[data-settings-nav="preferences"]', settings));
  });
});
