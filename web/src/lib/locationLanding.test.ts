import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest';
import { parseHash } from './hashRoute';
import {
  dispatchLanding,
  highlightElement,
  landingParentLabel,
  notifyLandingData,
  registerLanding,
  setLandingNavigator,
  setLandingNotifier,
  type LandingContext,
  type LandingResult,
} from './locationLanding';

const localStudio = { local: true, onLab: false };
const historyState = { settingsBase: '#/lab', marker: { saved: true } };
const location = { hash: '' };
const navigate = vi.fn();
const note = vi.fn();
const replaceState = vi.fn();
const unregisterHandlers: (() => void)[] = [];

function register(id: string, handler: Parameters<typeof registerLanding>[1]) {
  const unregister = registerLanding(id, handler);
  unregisterHandlers.push(unregister);
  return unregister;
}

beforeEach(() => {
  vi.useFakeTimers();
  location.hash = '#/blueprint?panel=setup';
  vi.stubGlobal('window', { location, history: { state: historyState, replaceState } });
  setLandingNavigator(navigate);
  setLandingNotifier(note);
});

afterEach(() => {
  dispatchLanding({ view: 'none' }, localStudio);
  unregisterHandlers.splice(0).forEach((unregister) => unregister());
  setLandingNavigator();
  setLandingNotifier();
  vi.clearAllMocks();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe('dispatchLanding', () => {
  test.each([
    ['local', '#/settings/providers?group=scan', { local: false, onLab: false }, 'settings.preferences.advanced', 'needs_local'],
    ['not_lab', '#/lab?overlay=inbox', { local: true, onLab: true }, 'overlay.inbox', 'not_in_lab'],
  ] as const)('reports an unmet %s requirement immediately', (_requirement, hash, env, id, reason) => {
    const route = parseHash(hash);
    const handler = vi.fn(() => 'done' as const);
    register(id, handler);

    dispatchLanding(route, env);

    expect(handler).not.toHaveBeenCalled();
    expect(note).toHaveBeenCalledExactlyOnceWith({ route, locationId: id, reason });
    expect(navigate).toHaveBeenCalledOnce();
  });

  test('settles pending at ten seconds even if data notifications arrive', () => {
    const route = parseHash(location.hash);
    const handler = vi.fn(() => 'pending' as const);
    register('blueprint.setup', handler);

    dispatchLanding(route, localStudio);
    vi.advanceTimersByTime(5_000);
    notifyLandingData();
    expect(handler).toHaveBeenCalledTimes(2);
    vi.advanceTimersByTime(4_999);
    expect(note).not.toHaveBeenCalled();
    expect(navigate).not.toHaveBeenCalled();

    vi.advanceTimersByTime(1);
    expect(note).toHaveBeenCalledExactlyOnceWith({ route, locationId: 'blueprint.setup', reason: 'timeout' });
    expect(navigate).toHaveBeenCalledExactlyOnceWith({ view: 'blueprint' }, { replace: true, state: historyState });
  });

  test('strips once through the injected navigator with the current history state', () => {
    const route = parseHash('#/run/build-7/build?workspace=C%3A%5Cproject&dock=timeline');
    const handler = vi.fn(() => 'done' as const);
    register('run.build.dock.timeline', handler);

    dispatchLanding(route, localStudio);
    notifyLandingData();
    vi.advanceTimersByTime(10_000);

    expect(handler).toHaveBeenCalledExactlyOnceWith({
      route, locationId: 'run.build.dock.timeline', params: { dock: 'timeline' }, reason: expect.any(Function),
    });
    expect(navigate).toHaveBeenCalledExactlyOnceWith(
      { view: 'run', runId: 'build-7', stage: 'build', workspacePath: 'C:\\project' },
      { replace: true, state: historyState },
    );
    expect(navigate.mock.calls[0][1].state).toBe(historyState);
    expect(replaceState).not.toHaveBeenCalled();
    expect(note).not.toHaveBeenCalled();
  });

  test('runs coexisting locations in registry order and retries only pending handlers', () => {
    const visited: string[] = [];
    let setupReady = false;
    const glossary = vi.fn(({ locationId }: LandingContext): LandingResult => {
      visited.push(locationId);
      return 'done';
    });
    register('overlay.glossary', glossary);
    register('blueprint.setup', ({ locationId }) => {
      visited.push(locationId);
      return setupReady ? 'done' : 'pending';
    });

    dispatchLanding(parseHash('#/blueprint?overlay=glossary&panel=setup'), localStudio);
    expect(visited).toEqual(['blueprint.setup', 'overlay.glossary']);
    expect(navigate).not.toHaveBeenCalled();

    setupReady = true;
    notifyLandingData();
    expect(visited).toEqual(['blueprint.setup', 'overlay.glossary', 'blueprint.setup']);
    expect(glossary).toHaveBeenCalledOnce();
    expect(navigate).toHaveBeenCalledExactlyOnceWith({ view: 'blueprint' }, { replace: true, state: historyState });
  });

  test('uses the page handler reason when the requested item is unavailable', () => {
    const route = parseHash('#/run/run-7/signoff?section=evidence&criterion=2');
    register('run.signoff.criterion', ({ reason }) => {
      reason('item_missing');
      return 'unavailable';
    });
    dispatchLanding(route, localStudio);

    expect(note).toHaveBeenCalledExactlyOnceWith({
      route, locationId: 'run.signoff.criterion', reason: 'item_missing',
    });
    expect(navigate).toHaveBeenCalledOnce();
  });

  test('reports invalid parameters and strips the route without calling a handler', () => {
    const route = parseHash('#/blueprint?panel=setup&extra=1');
    const handler = vi.fn(() => 'done' as const);
    register('blueprint.setup', handler);

    dispatchLanding(route, localStudio);

    expect(note).toHaveBeenCalledExactlyOnceWith({ route, reason: 'invalid_params' });
    expect(handler).not.toHaveBeenCalled();
    expect(navigate).toHaveBeenCalledExactlyOnceWith({ view: 'blueprint' }, { replace: true, state: historyState });
  });

  test('drops a pending landing when the hash changes before React commits', () => {
    const handler = vi.fn(() => 'pending' as const);
    register('blueprint.setup', handler);
    dispatchLanding(parseHash(location.hash), localStudio);

    location.hash = '#/lab';
    notifyLandingData();
    vi.advanceTimersByTime(10_000);

    expect(handler).toHaveBeenCalledOnce();
    expect(note).not.toHaveBeenCalled();
    expect(navigate).not.toHaveBeenCalled();
  });

  test('an older unmount leaves the replacement handler registered', () => {
    const outdated = vi.fn(() => 'unavailable' as const);
    const mounted = vi.fn(() => 'done' as const);
    const unregister = register('blueprint.setup', outdated);
    register('blueprint.setup', mounted);
    unregister();

    dispatchLanding(parseHash(location.hash), localStudio);

    expect(outdated).not.toHaveBeenCalled();
    expect(mounted).toHaveBeenCalledOnce();
  });
});

test('landing notes use the nearest registry parent in each locale and fall back to the page', () => {
  const route = { view: 'run', runId: 'run-7', stage: 'signoff' } as const;
  expect(landingParentLabel(route, 'run.signoff.criterion', 'en')).toBe('Evidence matrix');
  expect(landingParentLabel(route, 'run.signoff.criterion', 'zh')).toBe('证据矩阵');
  expect(landingParentLabel({ view: 'blueprint' }, 'overlay.glossary.term', 'en')).toBe('Glossary');
  expect(landingParentLabel({ view: 'blueprint' }, 'overlay.inbox', 'en')).toBe('Blueprint');
  expect(landingParentLabel({ view: 'blueprint' }, undefined, 'zh')).toBe('蓝图');
});

test('highlight scrolls to the element and lasts two seconds from the latest request', () => {
  const attributes = new Map<string, string>();
  const element = {
    setAttribute: (name: string, value: string) => attributes.set(name, value),
    removeAttribute: (name: string) => attributes.delete(name),
    scrollIntoView: vi.fn(),
  };
  const target = element as unknown as Element;

  highlightElement(target);
  expect(attributes.get('data-location-highlight')).toBe('true');
  expect(element.scrollIntoView).toHaveBeenCalledOnce();
  vi.advanceTimersByTime(1_000);
  highlightElement(target);
  vi.advanceTimersByTime(1_999);
  expect(attributes.get('data-location-highlight')).toBe('true');
  vi.advanceTimersByTime(1);
  expect(attributes.has('data-location-highlight')).toBe(false);
});
