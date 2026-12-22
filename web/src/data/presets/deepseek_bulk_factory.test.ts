import { expect, test } from 'vitest';
import { deepseek_bulk_factory } from './deepseek_bulk_factory';
import raw from '../../../../presets/deepseek_bulk_factory.baton.json';

test('deepseek_bulk_factory matches the repository preset', () => {
  expect(deepseek_bulk_factory).toStrictEqual(raw);
});
