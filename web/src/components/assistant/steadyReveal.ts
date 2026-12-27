import { useEffect, useReducer, useRef } from 'react';

/** How often the displayed text grows. */
export const REVEAL_TICK_MS = 30;
/** Characters that may show without waiting, so a slow stream and the first words of a reply are never held back. */
export const REVEAL_BURST_CHARS = 24;
const BASE_CHARS_PER_SEC = 60;
/** The pace rises with the backlog so the display stays about this far behind a fast model. */
const MAX_LAG_MS = 1000;

export interface RevealState {
  /** Characters on screen. */
  shown: number;
  /** Characters that may show without waiting. */
  credit: number;
}

export interface RevealPace extends RevealState {
  key: number;
}

export function createRevealPace(key = 0): RevealPace {
  return { key, shown: 0, credit: REVEAL_BURST_CHARS };
}

/**
 * Advance a paced reveal of ``total`` received characters by ``elapsedMs``. Pass 0 when new text arrives:
 * saved credit shows its first characters at once.
 */
export function advanceReveal(state: RevealState, total: number, elapsedMs: number): RevealState {
  const backlog = total - state.shown;
  if (backlog <= 0) {
    const credit = Math.min(REVEAL_BURST_CHARS, state.credit + (BASE_CHARS_PER_SEC * elapsedMs) / 1000);
    return { shown: total, credit };
  }
  const charsPerSec = Math.max(BASE_CHARS_PER_SEC, (backlog * 1000) / MAX_LAG_MS);
  const credit = state.credit + (charsPerSec * elapsedMs) / 1000;
  const take = Math.min(backlog, Math.floor(credit));
  return { shown: state.shown + take, credit: credit - take };
}

/** The first ``shown`` characters of ``text``, extended by one when the cut would split a surrogate pair. */
export function revealedText(text: string, shown: number): string {
  if (shown >= text.length) return text;
  const last = text.charCodeAt(shown - 1);
  return text.slice(0, last >= 0xd800 && last <= 0xdbff ? shown + 1 : shown);
}

/**
 * How much of a streamed text to show. A fast model sends a reply in a few large chunks; this releases
 * them at typing speed. ``streamKey`` changes when a new reply starts; ``live`` is true while more text
 * may still arrive. With ``enabled`` false everything received shows at once.
 */
export function useSteadyReveal(
  text: string,
  streamKey: number,
  enabled: boolean,
  live: boolean,
  sharedPace?: { current: RevealPace },
): number {
  const localPace = useRef<RevealPace>(createRevealPace(streamKey));
  const pace = sharedPace ?? localPace;
  const received = useRef(0);
  const [, redraw] = useReducer((count: number) => count + 1, 0);

  const state = pace.current;
  if (state.key !== streamKey) Object.assign(state, createRevealPace(streamKey));
  // Nothing is held back while pacing is off, and nothing replays if it turns on in the middle of a reply.
  if (!enabled) state.shown = text.length;
  else Object.assign(state, advanceReveal(state, text.length, 0));
  received.current = text.length;

  const ticking = enabled && (live || state.shown < text.length);
  useEffect(() => {
    if (!ticking) return;
    const timer = globalThis.setInterval(() => {
      const before = pace.current.shown;
      Object.assign(pace.current, advanceReveal(pace.current, received.current, REVEAL_TICK_MS));
      if (pace.current.shown !== before) redraw();
    }, REVEAL_TICK_MS);
    return () => globalThis.clearInterval(timer);
  }, [ticking, pace]);

  return state.shown;
}
