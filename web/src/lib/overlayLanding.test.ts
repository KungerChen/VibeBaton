import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest';
import { parseHash } from './hashRoute';
import {
  dispatchLanding,
  notifyLandingData,
  setLandingNavigator,
  setLandingNotifier,
} from './locationLanding';
import { LANDING_IDS, registerOverlayLandings, subscribeGlossaryTermRequests, type OverlayLandingOpeners } from './overlayLanding';

const localStudio = { local: true, onLab: false };
const labStudio = { local: true, onLab: true };
const historyState = { marker: { saved: true } };
const location = { hash: '#/blueprint?overlay=glossary' };
const navigate = vi.fn();
const note = vi.fn();
const replaceState = vi.fn();
const roots = new Map<string, FakeRoot>();
const unregisterOverlays: (() => void)[] = [];
const termSubscriptions: (() => void)[] = [];

const GLOSSARY = 'dialog.glossary-drawer[open]';
const BRIEFING = 'dialog[data-briefing-dialog="true"][open]';
const MEMORY = 'dialog[data-assistant-memory-drawer="true"][open]';
const INBOX = '[data-decision-inbox-popover="true"]';

type FakeRoot = {
  open: boolean;
  attributes: Map<string, string>;
  setAttribute(name: string, value: string): void;
  removeAttribute(name: string): void;
  getAttribute(name: string): string | null;
  scrollIntoView(): void;
};

function makeOpeners() {
  return {
    openGlossary: vi.fn(),
    openBriefing: vi.fn(),
    openAssistantMemory: vi.fn<OverlayLandingOpeners['openAssistantMemory']>(),
    openInbox: vi.fn<OverlayLandingOpeners['openInbox']>(),
  };
}

function register(openers: ReturnType<typeof makeOpeners>) {
  const unregister = registerOverlayLandings(openers);
  unregisterOverlays.push(unregister);
  return unregister;
}

function showRoot(selector: string, options: { open?: boolean; term?: string } = {}): FakeRoot {
  const attributes = new Map<string, string>();
  if (options.term) attributes.set('data-glossary-term', options.term);
  const root: FakeRoot = {
    open: options.open ?? true,
    attributes,
    setAttribute: (name, value) => { attributes.set(name, value); },
    removeAttribute: (name) => { attributes.delete(name); },
    getAttribute: (name) => attributes.get(name) ?? null,
    scrollIntoView: vi.fn(),
  };
  roots.set(selector, root);
  return root;
}

beforeEach(() => {
  vi.useFakeTimers();
  location.hash = '#/blueprint?overlay=glossary';
  vi.stubGlobal('window', { location, history: { state: historyState, replaceState } });
  vi.stubGlobal('document', {
    querySelector: (selector: string) => {
      const root = roots.get(selector);
      return root && (!selector.endsWith('[open]') || root.open) ? root : null;
    },
  });
  setLandingNavigator(navigate);
  setLandingNotifier(note);
});

afterEach(() => {
  dispatchLanding({ view: 'none' }, localStudio);
  unregisterOverlays.splice(0).forEach((unregister) => unregister());
  termSubscriptions.splice(0).forEach((unsubscribe) => unsubscribe());
  roots.clear();
  setLandingNavigator();
  setLandingNotifier();
  vi.clearAllMocks();
  vi.clearAllTimers();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe('overlay landings', () => {
  test('declares the five global overlay ids', () => {
    expect(LANDING_IDS).toEqual([
      'overlay.glossary',
      'overlay.glossary.term',
      'overlay.briefing',
      'overlay.memory',
      'overlay.inbox',
    ]);
  });

  test('opens the glossary and forwards a known term', () => {
    const openers = makeOpeners();
    register(openers);
    const drawer = showRoot(GLOSSARY, { term: 'rfc' });

    dispatchLanding(parseHash('#/blueprint?overlay=glossary&term=rfc'), localStudio);

    expect(openers.openGlossary).toHaveBeenCalledExactlyOnceWith('rfc');
    expect(openers.openBriefing).not.toHaveBeenCalled();
    expect(drawer.attributes.get('data-location-highlight')).toBe('true');
    expect(navigate).toHaveBeenCalledExactlyOnceWith({ view: 'blueprint' }, { replace: true, state: historyState });
  });

  test('opens the glossary without a term when none is requested', () => {
    const openers = makeOpeners();
    register(openers);
    showRoot(GLOSSARY);

    dispatchLanding(parseHash(location.hash), localStudio);

    expect(openers.openGlossary).toHaveBeenCalledOnce();
    expect(openers.openGlossary.mock.calls[0]).toEqual([]);
    expect(navigate).toHaveBeenCalledOnce();
  });

  test('stays pending until the owning component opens its root', () => {
    const openers = makeOpeners();
    register(openers);
    dispatchLanding(parseHash(location.hash), localStudio);

    expect(openers.openGlossary).toHaveBeenCalledOnce();
    expect(navigate).not.toHaveBeenCalled();

    const drawer = showRoot(GLOSSARY);
    notifyLandingData();

    expect(drawer.attributes.get('data-location-highlight')).toBe('true');
    expect(navigate).toHaveBeenCalledExactlyOnceWith({ view: 'blueprint' }, { replace: true, state: historyState });
  });

  test('a mounted but closed glossary still counts as pending', () => {
    register(makeOpeners());
    const drawer = showRoot(GLOSSARY, { open: false });
    dispatchLanding(parseHash(location.hash), localStudio);
    expect(navigate).not.toHaveBeenCalled();

    drawer.open = true;
    notifyLandingData();

    expect(drawer.attributes.get('data-location-highlight')).toBe('true');
    expect(navigate).toHaveBeenCalledOnce();
  });

  test('selects a requested term again when the drawer already shows another one', () => {
    const openers = makeOpeners();
    register(openers);
    const selected = vi.fn();
    termSubscriptions.push(subscribeGlossaryTermRequests(selected));
    const drawer = showRoot(GLOSSARY, { term: 'plan-dag' });

    dispatchLanding(parseHash('#/blueprint?overlay=glossary&term=rfc'), localStudio);

    expect(openers.openGlossary).toHaveBeenCalledWith('rfc');
    expect(selected).toHaveBeenCalledWith('rfc');
    expect(drawer.attributes.has('data-location-highlight')).toBe(false);
    expect(navigate).not.toHaveBeenCalled();

    drawer.attributes.set('data-glossary-term', 'rfc');
    notifyLandingData();

    expect(drawer.attributes.get('data-location-highlight')).toBe('true');
    expect(navigate).toHaveBeenCalledOnce();
  });

  test('retries the memory opener after the assistant panel mounts late', () => {
    const openers = makeOpeners();
    openers.openAssistantMemory.mockReturnValue('pending');
    register(openers);
    dispatchLanding(parseHash('#/blueprint?overlay=memory'), localStudio);

    expect(openers.openAssistantMemory).toHaveBeenCalledOnce();
    expect(navigate).not.toHaveBeenCalled();

    openers.openAssistantMemory.mockReturnValue(undefined);
    notifyLandingData();
    expect(openers.openAssistantMemory).toHaveBeenCalledTimes(2);

    const drawer = showRoot(MEMORY);
    notifyLandingData();

    expect(drawer.attributes.get('data-location-highlight')).toBe('true');
    expect(navigate).toHaveBeenCalledOnce();
  });

  test('times out at ten seconds when the inbox never subscribes', () => {
    const openers = makeOpeners();
    openers.openInbox.mockReturnValue('pending');
    register(openers);
    const route = parseHash('#/blueprint?overlay=inbox');
    dispatchLanding(route, localStudio);

    vi.advanceTimersByTime(9_999);
    expect(note).not.toHaveBeenCalled();
    expect(navigate).not.toHaveBeenCalled();

    vi.advanceTimersByTime(1);
    expect(note).toHaveBeenCalledExactlyOnceWith({ route, locationId: 'overlay.inbox', reason: 'timeout' });
    expect(navigate).toHaveBeenCalledOnce();

    const popover = showRoot(INBOX);
    openers.openInbox.mockReturnValue(undefined);
    notifyLandingData();
    expect(popover.attributes.has('data-location-highlight')).toBe(false);
    expect(openers.openInbox).toHaveBeenCalledOnce();
  });

  test('opens assistant memory and the decision inbox and highlights their roots', () => {
    const openers = makeOpeners();
    register(openers);
    const drawer = showRoot(MEMORY);

    dispatchLanding(parseHash('#/blueprint?overlay=memory'), localStudio);
    expect(openers.openAssistantMemory).toHaveBeenCalledExactlyOnceWith();
    expect(drawer.attributes.get('data-location-highlight')).toBe('true');
    expect(navigate).toHaveBeenCalledOnce();

    navigate.mockClear();
    const popover = showRoot(INBOX);
    dispatchLanding(parseHash('#/blueprint?overlay=inbox'), localStudio);
    expect(openers.openInbox).toHaveBeenCalledExactlyOnceWith();
    expect(popover.attributes.get('data-location-highlight')).toBe('true');
    expect(navigate).toHaveBeenCalledOnce();
  });

  test('a cancelled landing does not open its overlay after the component mounts', () => {
    const openers = makeOpeners();
    register(openers);
    const cancel = dispatchLanding(parseHash('#/blueprint?overlay=memory'), localStudio);
    expect(cancel).toBeTypeOf('function');
    cancel?.();

    const drawer = showRoot(MEMORY);
    notifyLandingData();
    vi.advanceTimersByTime(10_000);

    expect(drawer.attributes.has('data-location-highlight')).toBe(false);
    expect(navigate).not.toHaveBeenCalled();
  });

  test('opens the briefing in a local session', () => {
    const openers = makeOpeners();
    register(openers);
    const dialog = showRoot(BRIEFING);

    dispatchLanding(parseHash('#/blueprint?overlay=briefing'), localStudio);

    expect(openers.openBriefing).toHaveBeenCalledExactlyOnceWith();
    expect(dialog.attributes.get('data-location-highlight')).toBe('true');
    expect(navigate).toHaveBeenCalledOnce();
  });

  test('opens the briefing once while it waits for the dialog', () => {
    const openers = makeOpeners();
    register(openers);
    dispatchLanding(parseHash('#/blueprint?overlay=briefing'), localStudio);
    expect(openers.openBriefing).toHaveBeenCalledOnce();
    expect(navigate).not.toHaveBeenCalled();

    notifyLandingData();
    vi.advanceTimersByTime(50);
    expect(openers.openBriefing).toHaveBeenCalledOnce();

    const dialog = showRoot(BRIEFING, { open: false });
    vi.advanceTimersByTime(50);
    expect(navigate).not.toHaveBeenCalled();

    dialog.open = true;
    vi.advanceTimersByTime(50);

    expect(dialog.attributes.get('data-location-highlight')).toBe('true');
    expect(openers.openBriefing).toHaveBeenCalledOnce();
    expect(navigate).toHaveBeenCalledOnce();
  });

  test('the briefing requires a local session', () => {
    const openers = makeOpeners();
    register(openers);
    const route = parseHash('#/blueprint?overlay=briefing');

    dispatchLanding(route, { local: false, onLab: false });

    expect(openers.openBriefing).not.toHaveBeenCalled();
    expect(note).toHaveBeenCalledExactlyOnceWith({ route, locationId: 'overlay.briefing', reason: 'needs_local' });
    expect(navigate).toHaveBeenCalledOnce();
  });

  test.each([
    ['#/blueprint?overlay=inbox', { local: false, onLab: false }, 'needs_local'],
    ['#/lab?overlay=inbox', labStudio, 'not_in_lab'],
  ] as const)('the inbox obeys its route requirement for %s', (hash, env, reason) => {
    const openers = makeOpeners();
    register(openers);
    const route = parseHash(hash);

    dispatchLanding(route, env);

    expect(openers.openInbox).not.toHaveBeenCalled();
    expect(note).toHaveBeenCalledExactlyOnceWith({ route, locationId: 'overlay.inbox', reason });
    expect(navigate).toHaveBeenCalledOnce();
  });

  test('an unknown term is rejected before the glossary opens', () => {
    const openers = makeOpeners();
    register(openers);
    const route = parseHash('#/blueprint?overlay=glossary&term=not-a-term');

    dispatchLanding(route, localStudio);

    expect(openers.openGlossary).not.toHaveBeenCalled();
    expect(note).toHaveBeenCalledExactlyOnceWith({ route, reason: 'invalid_params' });
  });

  test('unregisters all five landings together', () => {
    const openers = makeOpeners();
    const unregister = register(openers);
    unregister();

    dispatchLanding(parseHash(location.hash), localStudio);

    expect(openers.openGlossary).not.toHaveBeenCalled();
    expect(navigate).not.toHaveBeenCalled();
  });
});
