import { afterEach, beforeEach, expect, test, vi } from 'vitest';

let deviceReducesMotion: typeof import('./motion').deviceReducesMotion;
let subscribeReducedMotion: typeof import('./motion').subscribeReducedMotion;
let trustSystemAnimations: typeof import('./motion').trustSystemAnimations;
let answerMotionQueries: typeof import('./motion').answerMotionQueries;
// What the server said about Windows is kept for the life of the page.
beforeEach(async () => {
  vi.resetModules();
  ({ answerMotionQueries, deviceReducesMotion, subscribeReducedMotion, trustSystemAnimations } = await import('./motion'));
});
afterEach(() => vi.unstubAllGlobals());

test('a library that asks the browser hears what Studio goes by', () => {
  const reduce = '(prefers-reduced-motion: reduce)';
  const matchMedia = vi.fn((query: string) => ({ matches: query === reduce || query === '(hover: hover)' }));
  const window = { matchMedia, localStorage: { getItem: () => null } };
  const dataset: { motion?: string } = {};
  vi.stubGlobal('window', window);
  vi.stubGlobal('document', { documentElement: { dataset } });
  answerMotionQueries();
  const hears = (query: string) => window.matchMedia(query).matches;
  dataset.motion = 'full';
  expect([hears(reduce), hears('(hover: hover)')]).toEqual([false, true]);
  dataset.motion = 'system';
  expect(hears(reduce)).toBe(true);
});

test('Windows outweighs a browser that read its setting too early, until the browser notices a change', () => {
  const query = Object.assign(new EventTarget(), { matches: true });
  let stored: string | null = null;
  vi.stubGlobal('window', {
    matchMedia: (asked: string) => asked.includes('reduce') ? query : new EventTarget(), localStorage: { getItem: () => stored },
  });
  vi.stubGlobal('document', { documentElement: { dataset: {} } });
  // It listens to the browser, not to what the page tells the libraries.
  answerMotionQueries();
  expect(deviceReducesMotion()).toBe(true);
  trustSystemAnimations();
  expect(deviceReducesMotion()).toBe(false);
  // Now somebody turns the animations of Windows off.
  query.dispatchEvent(new Event('change'));
  expect(deviceReducesMotion()).toBe(true);
  stored = 'reduced';
  trustSystemAnimations();
  expect(deviceReducesMotion()).toBe(true);
});

test('system preference follows live device changes and unsubscribes', () => {
  const events = new EventTarget();
  const query = Object.assign(events, { matches: true });
  const matchMedia = vi.fn(() => query);
  vi.stubGlobal('window', { matchMedia });
  vi.stubGlobal('document', { documentElement: { dataset: { motion: 'system' } } });
  expect(deviceReducesMotion()).toBe(true);
  expect(matchMedia).toHaveBeenCalledWith('(prefers-reduced-motion: reduce)');
  const notify = vi.fn();
  const unsubscribe = subscribeReducedMotion(notify);
  query.matches = false;
  events.dispatchEvent(new Event('change'));
  expect(deviceReducesMotion()).toBe(false);
  expect(notify).toHaveBeenCalledOnce();
  unsubscribe();
  events.dispatchEvent(new Event('change'));
  expect(notify).toHaveBeenCalledOnce();
});
