import { expect, test } from 'vitest';
import { review_only_audit } from './review_only_audit';
import raw from '../../../../presets/review_only_audit.baton.json';

test('review_only_audit matches the repository preset', () => {
  expect(review_only_audit).toStrictEqual(raw);
});
