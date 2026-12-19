import { expect, test } from 'vitest';
import { codex_only_3tier } from './codex_only_3tier';
import snapshot from './__tests__/before-migration.json';

test('codex_only_3tier matches the repository preset', () => {
  expect(codex_only_3tier).toStrictEqual(snapshot.codex_only_3tier);
});
