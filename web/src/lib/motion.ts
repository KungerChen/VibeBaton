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

function systemMotionQuery() {
  try {
    return typeof window === 'undefined' ? undefined : window.matchMedia?.('(prefers-reduced-motion: reduce)');
  } catch {
    return undefined;
  }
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
