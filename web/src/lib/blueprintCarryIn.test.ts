import { expect, test, vi } from 'vitest';
import { dispatchBlueprintCarryIn, subscribeBlueprintCarryIn } from './blueprintCarryIn';

test('a carry-in counts as received only by a subscriber of the same workspace', () => {
  vi.stubGlobal('window', new EventTarget());
  const [receive, first, other] = [vi.fn(), { path: '/repo', generation: 1 }, { path: '/other', generation: 1 }];
  const unsubscribe = subscribeBlueprintCarryIn(first, receive);
  expect([dispatchBlueprintCarryIn('Idea', first), dispatchBlueprintCarryIn('Foreign', other)]).toEqual([true, false]);
  unsubscribe();
  expect(dispatchBlueprintCarryIn('Late', first)).toBe(false);
  expect(receive.mock.calls).toEqual([['Idea']]);
});
