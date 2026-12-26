import { useSyncExternalStore } from 'react';

export const MOTION_STORAGE_KEY = 'vibebaton.motion';
export type MotionPreference = 'system' | 'full' | 'reduced';

export function readMotionPreference(): MotionPreference {
  try {
    const raw = window.localStorage.getItem(MOTION_STORAGE_KEY);
    if (raw === 'reduced' || raw === 'full') return raw;
    return 'system';
  } catch {
    return 'system';
  }
}

const REDUCED = '(prefers-reduced-motion: reduce)';
/** What the browser itself says. The page's own matchMedia may say something else, see below. */
let askBrowser = (query: string) => window.matchMedia?.(query);

/** Libraries ask the browser instead of Studio. With animations on, dnd-kit would still let the rows jump to their places. */
export function answerMotionQueries() {
  const browser = window.matchMedia.bind(window);
  askBrowser = browser;
  window.matchMedia = (query) => browser(query === REDUCED && deviceForcesFullMotion() ? 'not all' : query);
}

function systemMotionQuery() {
  try {
    return typeof window === 'undefined' ? undefined : askBrowser(REDUCED);
  } catch {
    return undefined;
  }
}

let systemAnimates = false;

/** What the page follows for a preference. */
export const followedMotion = (preference: MotionPreference) => preference === 'system' && systemAnimates ? 'full' : preference;

/**
 * The server on this computer has asked Windows itself, and animations are on. A browser that Windows starts at sign-in
 * can read the setting too early, and then reports reduced motion until it is closed.
 */
export function trustSystemAnimations() {
  const follow = (animates: boolean) => {
    systemAnimates = animates;
    document.documentElement.dataset.motion = followedMotion(readMotionPreference());
  };
  follow(true);
  // Once the browser notices a change, it knows the setting itself.
  systemMotionQuery()?.addEventListener?.('change', () => follow(false), { once: true });
}

export function deviceReducesMotion(respectSystem = true) {
  const attr = globalThis.document?.documentElement?.dataset?.motion;
  const preference = attr || readMotionPreference();
  if (preference !== 'system') return preference === 'reduced';
  return respectSystem && !!systemMotionQuery()?.matches;
}

export function subscribeReducedMotion(notify: () => void) {
  const query = systemMotionQuery();
  query?.addEventListener?.('change', notify);
  const root = globalThis.document?.documentElement;
  const observer = root && typeof MutationObserver !== 'undefined' ? new MutationObserver(notify) : null;
  if (root) observer?.observe(root, { attributes: true, attributeFilter: ['data-motion'] });
  return () => {
    query?.removeEventListener?.('change', notify);
    observer?.disconnect();
  };
}

export function useReducedMotion() {
  return useSyncExternalStore(subscribeReducedMotion, deviceReducesMotion, () => true);
}

export function deviceForcesFullMotion() {
  const attr = globalThis.document?.documentElement?.dataset?.motion;
  if (attr === 'full') return true;
  if (attr === 'reduced' || attr === 'system') return false;
  return readMotionPreference() === 'full';
}
