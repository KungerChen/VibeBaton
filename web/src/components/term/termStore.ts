import { useSyncExternalStore } from 'react';

const LENS = 'vibebaton.termLens';
const KNOWN = 'vibebaton.termLens.known';
const listeners = new Set<() => void>();
const unsaved = new Map<string, string>();

function read(key: string) {
  if (unsaved.has(key)) return unsaved.get(key)!;
  try { return window.localStorage.getItem(key); } catch { return null; }
}
function notify() {
  listeners.forEach((listener) => listener());
}
function write(key: string, value: string) {
  try {
    window.localStorage.setItem(key, value);
    unsaved.delete(key);
  } catch { unsaved.set(key, value); }
  notify();
}
function subscribe(listener: () => void) {
  if (listeners.size === 0) window.addEventListener?.('storage', notify);
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
    if (listeners.size === 0) window.removeEventListener?.('storage', notify);
  };
}
export function isTermLensOn() { return read(LENS) !== 'off'; }
export function setTermLensOn(on: boolean) { write(LENS, on ? 'on' : 'off'); }
export function toggleTermLens() { setTermLensOn(!isTermLensOn()); }

const empty: readonly string[] = Object.freeze([]);
let lastRaw: string | null = null;
let known: readonly string[] = empty;
export function getKnownTermIds(): readonly string[] {
  const raw = read(KNOWN);
  if (raw !== lastRaw) {
    lastRaw = raw;
    try {
      const ids: unknown = JSON.parse(raw ?? '[]');
      known = Array.isArray(ids) ? Object.freeze([...new Set(ids.filter((id): id is string => typeof id === 'string'))]) : empty;
    } catch { known = empty; }
  }
  return known;
}
export function markTermKnown(id: string) {
  const ids = getKnownTermIds();
  if (!ids.includes(id)) write(KNOWN, JSON.stringify([...ids, id]));
}
export function resetKnownTerms() { write(KNOWN, '[]'); }
// A server render has no DOM anchor. Keep the original prose until the client mounts.
export function useUnknownTerm(id: string) {
  return useSyncExternalStore(subscribe, () => isTermLensOn() && !getKnownTermIds().includes(id), () => false);
}
export function useTermLensStore() {
  const on = useSyncExternalStore(subscribe, isTermLensOn, isTermLensOn);
  const knownTermIds = useSyncExternalStore(subscribe, getKnownTermIds, getKnownTermIds);
  return { on, knownTermIds };
}
