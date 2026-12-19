import { afterEach, expect, test, vi } from 'vitest';
import { deviceReducesMotion, subscribeReducedMotion } from './motion';

afterEach(() => vi.unstubAllGlobals());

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
