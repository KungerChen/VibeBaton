import { expect, test } from 'vitest';
import { solo_coder_3tier } from './solo_coder_3tier';
import snapshot from './__tests__/before-migration.json';

test('solo_coder_3tier matches the repository preset', () => {
  expect(solo_coder_3tier).toStrictEqual(snapshot.solo_coder_3tier);
});
