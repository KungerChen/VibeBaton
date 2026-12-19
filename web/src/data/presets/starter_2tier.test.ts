import { expect, test } from 'vitest';
import { starter_2tier } from './starter_2tier';
import snapshot from './__tests__/before-migration.json';

test('starter_2tier matches the repository preset', () => {
  expect(starter_2tier).toStrictEqual(snapshot.starter_2tier);
});
