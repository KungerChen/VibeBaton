import { expect, test } from 'vitest';
import { deepseek_bulk_factory } from './deepseek_bulk_factory';
import snapshot from './__tests__/before-migration.json';

test('deepseek_bulk_factory matches the repository preset', () => {
  expect(deepseek_bulk_factory).toStrictEqual(snapshot.deepseek_bulk_factory);
});
