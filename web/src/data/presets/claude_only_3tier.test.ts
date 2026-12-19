import { expect, test } from 'vitest';
import { claude_only_3tier } from './claude_only_3tier';
import snapshot from './__tests__/before-migration.json';

test('claude_only_3tier matches the repository preset', () => {
  expect(claude_only_3tier).toStrictEqual(snapshot.claude_only_3tier);
});
