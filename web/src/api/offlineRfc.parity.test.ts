import { expect, test } from 'vitest';
import sharedCases from '../../../tests/fixtures/rfc_readiness/cases.json';
import { checkRfcReadiness, extractVerificationCommands } from './offlineRfc';

interface ReadinessCase {
  id: string;
  markdown: string;
  expected: { safe_for_overnight: boolean; score: number; commands: string[] };
}

const cases: ReadinessCase[] = sharedCases;

test.each(cases)('$id', ({ markdown, expected }) => {
  const { safe_for_overnight, score } = checkRfcReadiness(markdown);
  expect({ safe_for_overnight, score, commands: extractVerificationCommands(markdown) }).toEqual(expected);
});
