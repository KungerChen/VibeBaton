import { expect, test } from 'vitest';
import { claude_only_3tier } from './claude_only_3tier';
import raw from '../../../../presets/claude_only_3tier.baton.json';

test('claude_only_3tier matches the repository preset', () => {
  expect(claude_only_3tier).toStrictEqual(raw);
});
