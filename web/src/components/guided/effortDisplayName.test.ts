import { expect, test } from 'vitest';
import { effortDisplayName } from './GuidedSetupStep';

test('effort levels read in the interface language and unknown levels keep the catalog label', () => {
  expect(effortDisplayName('medium', 'Medium', 'zh')).toBe('中');
  expect(effortDisplayName('xhigh', 'XHigh', 'zh')).toBe('超高');
  expect(effortDisplayName('medium', 'Medium', 'en')).toBe('Medium');
  expect(effortDisplayName('turbo', 'Turbo', 'zh')).toBe('Turbo');
});
