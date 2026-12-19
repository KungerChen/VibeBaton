import { expect, test } from 'vitest';
import { review_only_audit } from './review_only_audit';
import snapshot from './__tests__/before-migration.json';

test('review_only_audit matches the repository preset', () => {
  expect(review_only_audit).toStrictEqual(snapshot.review_only_audit);
});
