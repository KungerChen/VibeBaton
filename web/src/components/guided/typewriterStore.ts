import { useSyncExternalStore } from 'react';

export type KeyValueStore = Pick<Storage, 'getItem' | 'setItem' | 'removeItem'>;

export const TYPEWRITER_STORAGE_KEY = 'vibebaton.guided.typewriter';
export const TYPEWRITER_CHANGE = 'vibebaton:typewriter-change';

export function browserStorage(): KeyValueStore | null {
  try {
    return typeof window !== 'undefined' ? window.localStorage : null;
  } catch {
    return null;
  }
}

/** The typing effect is on unless the user turned it off. */
export function loadTypewriterPref(storage: KeyValueStore | null): boolean {
  try {
    return storage?.getItem(TYPEWRITER_STORAGE_KEY) !== 'off';
  } catch {
    return true;
  }
}

export function saveTypewriterPref(storage: KeyValueStore | null, enabled: boolean): void {
  try {
    storage?.setItem(TYPEWRITER_STORAGE_KEY, enabled ? 'on' : 'off');
  } catch {
    // Preference just is not remembered.
  }
  if (typeof window !== 'undefined' && typeof CustomEvent === 'function') {
    window.dispatchEvent?.(new CustomEvent(TYPEWRITER_CHANGE, { detail: enabled }));
  }
}

const listeners = new Set<() => void>();
let unsaved: boolean | undefined;

function notify() {
  listeners.forEach((listener) => listener());
}

function onStorage(event: StorageEvent) {
  if (event.key != null && event.key !== TYPEWRITER_STORAGE_KEY) return;
  unsaved = undefined;
  notify();
}

function onCustomChange() {
  unsaved = undefined;
  notify();
}

function subscribe(listener: () => void) {
  const target = typeof window === 'undefined' ? undefined : window;
  if (listeners.size === 0) {
    target?.addEventListener?.('storage', onStorage);
    target?.addEventListener?.(TYPEWRITER_CHANGE, onCustomChange);
  }
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
    if (listeners.size === 0) {
      target?.removeEventListener?.('storage', onStorage);
      target?.removeEventListener?.(TYPEWRITER_CHANGE, onCustomChange);
    }
  };
}

export function isTypewriterOn(): boolean {
  return unsaved ?? loadTypewriterPref(browserStorage());
}

export function setTypewriterOn(on: boolean): void {
  saveTypewriterPref(browserStorage(), on);
  unsaved = loadTypewriterPref(browserStorage()) === on ? undefined : on;
  notify();
}

export function useTypewriterPref(): boolean {
  return useSyncExternalStore(subscribe, isTypewriterOn, isTypewriterOn);
}
