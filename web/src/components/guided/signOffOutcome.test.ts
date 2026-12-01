import { expect, test } from 'vitest';
import type { EvidenceCriterion, GateReceipt, RunEvidenceResponse } from '../../api/client';
import { DEFAULT_EXPRESSION_STYLE } from '../../lib/expressionStyle';
import type { SignOffSummary } from './GuidedSignOffPanel';
import { buildSignOffOutcome } from './signOffOutcome';

const passed: GateReceipt = {
  event_id: 1, scope: 'task', target_id: 'M1-T1', command: 'python -m unittest', exit_code: 0, passed: true,
  duration_sec: 0.1, output_tail: '', created_at: 1,
};
const evidence: RunEvidenceResponse = {
  run_id: 'test', rfc_available: true, run_level_receipts: [],
  file_tasks: { 'src/deep/search.ts': ['M1-T1'] },
  task_summaries: { 'M1-T1': 'Added a keyboard shortcut (commit a1b2c3d, exit_code=0, gate_receipt).' },
  criteria: [
    { index: 0, text: 'Keyboard shortcut works', state: 'receipt', result: 'passed', receipts: [passed], files: ['src/deep/search.ts'] },
    { index: 1, text: 'Works on phones', state: 'files_only', result: null, receipts: [], files: ['web/phone.ts'] },
    { index: 2, text: 'Works offline', state: 'not_linked', result: null, receipts: [], files: [] },
    { index: 3, text: 'Preserves old exports', state: 'receipt', result: 'failed',
      receipts: [{ ...passed, target_id: 'M1-T3', command: 'npm test', passed: false, exit_code: 1 }], files: [] },
    { index: 4, text: 'Search handles punctuation', state: 'bound_not_run', result: null, receipts: [], files: [],
      binding: { confirmed: true, gate_commands: ['npm run check-search'], source: 'human_confirmed', via: 'launch' } },
    { index: 5, text: 'Claim without a recorded check', state: 'receipt', result: 'passed', receipts: [], files: [] },
  ] satisfies EvidenceCriterion[],
  summary: { criteria: 6, passed: 2, failed: 1, files_only: 1, not_linked: 1, receipts: 2 },
};
const summary: SignOffSummary = {
  testsPassed: 1, testsTotal: 2, changedFiles: ['src/deep/search.ts', 'web/phone.ts'], reportUrl: '',
  deliverables: [
    { id: 'M1-T1', title: '[M1-T1] Add search', status: 'PASSED' },
    { id: 'M1T2', title: 'M1T2 - Settings shortcuts', status: 'COMPLETED' },
    { id: 'M1-T3', title: 'Export results', status: 'FAILED' },
    { id: 'M1-T4', title: 'Update help', status: 'PENDING' },
    { id: 'M1-T5', title: 'Index fixtures', status: 'RUNNING' },
  ],
};
const input = { summary, evidence, runStatus: 'RUNNING', style: DEFAULT_EXPRESSION_STYLE, locale: 'en' } as const;

test('derives completed work from task status and actual passing receipts and keeps every other item pending', () => {
  const outcome = buildSignOffOutcome(input);
  expect(outcome.completed.map(({ title }) => title)).toEqual(['Add search', 'Settings shortcuts', 'Keyboard shortcut works']);
  expect(outcome.incomplete.map(({ title }) => title)).toEqual([
    'Export results', 'Update help', 'Index fixtures', 'Works on phones', 'Works offline', 'Preserves old exports',
    'Search handles punctuation', 'Claim without a recorded check',
  ]);
  expect(outcome.incomplete.map(({ reason }) => reason)).toEqual(expect.arrayContaining([
    'Still running', 'The check failed', 'Related files changed. An automated check still needs to run.',
  ]));
  expect(outcome.checks).toContain('1/2');
  expect(outcome.changedCount).toBe(2);
  expect(buildSignOffOutcome({ ...input, runStatus: 'READY_FOR_FINAL_GATE' }).intro).not.toBe(outcome.intro);
});

test('expression settings expose only the evidence allowed by the requested level of detail', () => {
  const plain = buildSignOffOutcome(input);
  expect(plain.completed[0]).toMatchObject({ title: 'Add search', summary: 'Added a keyboard shortcut.', files: [], commands: [] });
  const balanced = buildSignOffOutcome({ ...input, style: { ...input.style, clarity: 'balanced', tone: 'friendly' } });
  expect(balanced.completed[0]).toMatchObject({ files: ['search.ts'], commands: [] });
  expect(balanced.intro).not.toBe(plain.intro);
  const technical = buildSignOffOutcome({ ...input, style: { ...input.style, clarity: 'technical', tone: 'strict', structure: 'detailed' } });
  expect(technical.intro).not.toBe(balanced.intro);
  expect(technical.completed[0]).toMatchObject({
    title: '[M1-T1] Add search', files: ['src/deep/search.ts'], commands: ['python -m unittest'],
  });
  expect(technical.incomplete[0].commands).toEqual(['npm test']);
  expect(technical.incomplete.find(({ title }) => title.endsWith('Search handles punctuation'))?.commands).toEqual(['npm run check-search']);
});
