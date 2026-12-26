import { expect, test } from 'vitest';
import { codex_only_3tier } from './codex_only_3tier';
import raw from '../../../../presets/codex_only_3tier.baton.json';

test('codex_only_3tier matches the repository preset', () => {
  expect(codex_only_3tier).toStrictEqual(raw);
});
