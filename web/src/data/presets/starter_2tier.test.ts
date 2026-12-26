import { expect, test } from 'vitest';
import { starter_2tier } from './starter_2tier';
import raw from '../../../../presets/starter_2tier.baton.json';

test('starter_2tier matches the repository preset', () => {
  expect(starter_2tier).toStrictEqual(raw);
});
