import { useSyncExternalStore } from 'react';

export const EXPRESSION_STYLE_KEY = 'vibebaton.expressionStyle.v1';
const CHANGE = 'vibebaton:expression-style-change';

export interface ExpressionStyle {
  tone: 'direct' | 'friendly' | 'strict';
  clarity: 'plain' | 'balanced' | 'technical';
  structure: 'bullets' | 'compact' | 'detailed';
}

export const DEFAULT_EXPRESSION_STYLE: ExpressionStyle = {
  tone: 'direct',
  clarity: 'plain',
  structure: 'bullets',
};

const sessionOnly = new WeakMap<Window, ExpressionStyle>();
let lastRaw: string | null = null;
let lastStyle = DEFAULT_EXPRESSION_STYLE;

function readStyle(): ExpressionStyle {
  if (typeof window === 'undefined') return DEFAULT_EXPRESSION_STYLE;
  const unsaved = sessionOnly.get(window);
  if (unsaved) return unsaved;

  let raw: string | null;
  try {
    raw = window.localStorage.getItem(EXPRESSION_STYLE_KEY);
  } catch {
    return DEFAULT_EXPRESSION_STYLE;
  }
  if (raw === lastRaw) return lastStyle;

  lastRaw = raw;
  lastStyle = DEFAULT_EXPRESSION_STYLE;
  if (raw) {
    try {
      const saved = JSON.parse(raw) as Partial<ExpressionStyle> | null;
      const { tone, clarity, structure } = saved ?? {};
      lastStyle = {
        tone: tone === 'friendly' || tone === 'strict' ? tone : 'direct',
        clarity: clarity === 'balanced' || clarity === 'technical' ? clarity : 'plain',
        structure: structure === 'compact' || structure === 'detailed' ? structure : 'bullets',
      };
    } catch {
      // Fall back to defaults for an unreadable saved preference.
    }
  }
  return lastStyle;
}

export function setExpressionStyle(style: ExpressionStyle): void {
  if (typeof window === 'undefined') return;
  try {
    window.localStorage.setItem(EXPRESSION_STYLE_KEY, JSON.stringify(style));
    sessionOnly.delete(window);
  } catch {
    sessionOnly.set(window, style);
  }
  window.dispatchEvent?.(new Event(CHANGE));
}

function subscribe(listener: () => void) {
  if (typeof window === 'undefined') return () => {};
  const target = window;
  function storageChanged(event: StorageEvent) {
    if (event.key === EXPRESSION_STYLE_KEY || event.key === null) listener();
  }
  target.addEventListener?.('storage', storageChanged);
  target.addEventListener?.(CHANGE, listener);
  return () => {
    target.removeEventListener?.('storage', storageChanged);
    target.removeEventListener?.(CHANGE, listener);
  };
}

export function useExpressionStyle(): ExpressionStyle {
  return useSyncExternalStore(subscribe, readStyle, () => DEFAULT_EXPRESSION_STYLE);
}
