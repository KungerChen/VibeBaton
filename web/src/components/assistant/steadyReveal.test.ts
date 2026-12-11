import { describe, expect, test } from 'vitest';
import { REVEAL_BURST_CHARS, REVEAL_TICK_MS, advanceReveal, revealedText } from './steadyReveal';

function ticksToShow(total: number): number {
  let state = advanceReveal({ shown: 0, credit: REVEAL_BURST_CHARS }, total, 0);
  let ticks = 0;
  while (state.shown < total) {
    state = advanceReveal(state, total, REVEAL_TICK_MS);
    ticks += 1;
    if (ticks > 10_000) throw new Error('The reveal never finished');
  }
  return ticks;
}

describe('advanceReveal', () => {
  test('shows a short first delta at once', () => {
    expect(advanceReveal({ shown: 0, credit: REVEAL_BURST_CHARS }, 10, 0)).toEqual({ shown: 10, credit: REVEAL_BURST_CHARS - 10 });
  });

  test('holds the rest of a long burst back and releases it tick by tick', () => {
    const first = advanceReveal({ shown: 0, credit: REVEAL_BURST_CHARS }, 200, 0);
    expect(first.shown).toBe(REVEAL_BURST_CHARS);
    const next = advanceReveal(first, 200, REVEAL_TICK_MS);
    expect(next.shown).toBeGreaterThan(first.shown);
    expect(next.shown).toBeLessThan(200);
  });

  test('a stream of small fast deltas is paced too', () => {
    // Ten characters every tick is far above typing speed; the display must fall behind, not keep up.
    let state = { shown: 0, credit: REVEAL_BURST_CHARS };
    let received = 0;
    for (let tick = 0; tick < 20; tick += 1) {
      received += 10;
      state = advanceReveal(advanceReveal(state, received, 0), received, REVEAL_TICK_MS);
    }
    expect(state.shown).toBeLessThan(received);
  });

  test('a short reply types out in under a second and a long one in a few seconds', () => {
    expect(ticksToShow(60) * REVEAL_TICK_MS).toBeLessThan(1000);
    expect(ticksToShow(60) * REVEAL_TICK_MS).toBeGreaterThan(300);
    // The pace rises with the backlog, so a long reply does not take minutes.
    expect(ticksToShow(4000) * REVEAL_TICK_MS).toBeLessThan(6000);
  });

  test('saves up to one burst while idle', () => {
    let state = { shown: 40, credit: 0 };
    for (let tick = 0; tick < 100; tick += 1) state = advanceReveal(state, 40, REVEAL_TICK_MS);
    expect(state).toEqual({ shown: 40, credit: REVEAL_BURST_CHARS });
  });

  test('follows a final text that is shorter than what was shown', () => {
    expect(advanceReveal({ shown: 50, credit: 3 }, 30, REVEAL_TICK_MS).shown).toBe(30);
  });
});

describe('revealedText', () => {
  test('never cuts a character in half', () => {
    const text = 'ok 😀 done';
    const cut = text.indexOf('😀') + 1;
    expect(revealedText(text, cut)).toBe('ok 😀');
    expect(revealedText(text, text.length + 5)).toBe(text);
  });
});
