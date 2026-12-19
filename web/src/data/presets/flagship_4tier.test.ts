import { expect, test } from 'vitest';
import { flagship_4tier } from './flagship_4tier';
import snapshot from './__tests__/before-migration.json';

test('flagship_4tier matches the repository preset', () => {
  expect(flagship_4tier).toStrictEqual(snapshot.flagship_4tier);
});
