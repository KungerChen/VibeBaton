import { expect, test } from 'vitest';
import { flagship_4tier } from './flagship_4tier';
import raw from '../../../../presets/flagship_4tier.baton.json';

test('flagship_4tier matches the repository preset', () => {
  expect(flagship_4tier).toStrictEqual(raw);
});
