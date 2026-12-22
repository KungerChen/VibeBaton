import { expect, test } from 'vitest';
import { solo_coder_3tier } from './solo_coder_3tier';
import raw from '../../../../presets/solo_coder_3tier.baton.json';

test('solo_coder_3tier matches the repository preset', () => {
  expect(solo_coder_3tier).toStrictEqual(raw);
});
