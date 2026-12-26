import { expect, test } from 'vitest';
import type { EvidenceCriterion, GateReceipt, RunEvidenceResponse } from '../../api/client';
import { DEFAULT_EXPRESSION_STYLE } from '../../lib/expressionStyle';
import { receiptCases } from './gateReceipt.testSupport';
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

function criterionOutcome(receipts: GateReceipt[]) {
  return buildSignOffOutcome({ ...input, summary: { ...summary, deliverables: [] },
    evidence: { ...evidence, criteria: [{ ...evidence.criteria[0], receipts }] } });
}

test.each(receiptCases)('%s receipt with a reported pass', (_, receipts, state) => {
  const outcome = criterionOutcome(receipts);
  expect(outcome.completed).toHaveLength(state === 'passed' ? 1 : 0);
  expect(outcome.incomplete.map(item => item.reason)).toEqual(state === 'passed' ? []
    : [state === 'failed' ? 'The check failed' : 'Still needs a check or manual review.']);
});

test('a passing command in a different task cannot resolve a failed or unconfirmed receipt', () => {
  const failed = { ...passed, passed: false, exit_code: 1 };
  const other = { ...passed, event_id: 2, target_id: 'M1-T2' };
  const legacy: Partial<GateReceipt> = { ...passed };
  delete legacy.exit_code;
  expect(criterionOutcome([failed, other]).incomplete[0]?.reason).toBe('The check failed');
  expect(criterionOutcome([legacy as GateReceipt, other]).completed).toHaveLength(0);
  expect(criterionOutcome([{ ...passed, event_id: 3 }, failed, other]).completed).toHaveLength(1);
});

test('one-line titles drop Markdown emphasis instead of showing literal asterisks', () => {
  const marked: RunEvidenceResponse = {
    ...evidence,
    criteria: [{ index: 0, text: '**Single source**: locations come from one registry', state: 'not_linked', result: null, receipts: [], files: [] }],
  };
  const outcome = buildSignOffOutcome({ ...input, evidence: marked });
  expect(outcome.incomplete.map(({ title }) => title)).toContain('Single source: locations come from one registry');
  expect(outcome.incomplete.some(({ title }) => title.includes('**'))).toBe(false);
});

test('an environment error stays incomplete and blocks an all-satisfied summary', () => {
  const reason = 'PermissionError: Access is denied';
  const environmentError: EvidenceCriterion = {
    index: 9, text: 'The keyboard shortcut works', state: 'receipt', result: 'environment_error',
    receipts: [{ ...passed, command: 'npm test', passed: false, exit_code: 126, environment_error: reason }],
    files: [],
  };
  const mixed = buildSignOffOutcome({ ...input, evidence: { ...evidence, criteria: [evidence.criteria[0], environmentError] } });
  expect(mixed.completed.map(({ title }) => title)).not.toContain('The keyboard shortcut works');
  expect(mixed.incomplete.filter(({ key }) => key.startsWith('criterion-')).map(({ reason: itemReason }) => itemReason))
    .toEqual(['Checks could not run']);

  const chinese = buildSignOffOutcome({ ...input, locale: 'zh', evidence: { ...evidence, criteria: [environmentError] } });
  expect(chinese.completed.map(({ title }) => title)).not.toContain('The keyboard shortcut works');
  expect(chinese.incomplete.filter(({ key }) => key.startsWith('criterion-')).map(({ reason: itemReason }) => itemReason))
    .toEqual(['检查无法运行']);

  const onlyEnvironmentError = buildSignOffOutcome({ ...input, evidence: { ...evidence, criteria: [environmentError] } });
  expect(onlyEnvironmentError.completed.map(({ title }) => title)).not.toContain('The keyboard shortcut works');
  expect(onlyEnvironmentError.incomplete.filter(({ key }) => key.startsWith('criterion-'))).toHaveLength(1);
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

const historyTitle = 'Lineage contract: additive runs schema, SUPERSEDED status, git_ops signatures, test harness, golden test';
const historyCriterion = 'Opening a pre-existing SQLite database without the new columns migrates it additively with no data loss; running the migration twice is a no-op';

test.each(['plain', 'balanced', 'technical'] as const)('renders cross-language titles, notes and criteria in %s clarity', clarity => {
  for (const locale of ['zh', 'en'] as const) {
    const zh = locale === 'zh';
    const task = { id: 'M1-T1', status: 'PENDING',
      title: zh ? historyTitle : '修复设置里主题切换无动效与价格表高度',
      summary: zh ? 'Verify the database migration and test harness.' : '修复主题切换动画并调整价格表高度。',
    };
    const result = buildSignOffOutcome({ ...input, locale, style: { ...input.style, clarity },
      summary: { ...summary, deliverables: [task] }, evidence: { ...evidence, task_summaries: {},
        criteria: [{ ...evidence.criteria[1], text: zh ? historyCriterion : '验收下方终端输出按排版显示' }] } });
    for (const value of [result.intro, result.checks, ...result.incomplete.flatMap(i => [i.title, i.summary, i.reason])].filter(Boolean)) {
      expect(value).not.toMatch(zh ? /[a-z]/i : /\p{Script=Han}/u);
    }
    expect(result.incomplete[0].title).toMatch(zh ? /溯源|沿革|谱系/ : /theme/i);
    expect(result.incomplete[0].title).toMatch(zh ? /测试/ : /pric/i);
    expect(result.incomplete[1].title).toMatch(zh ? /数据库/ : /terminal/i);
    expect(result.incomplete[1].title).toMatch(zh ? /迁移/ : /format|layout/i);
  }
});

test('counts 27 finished tasks and 15 unverified criteria separately', () => {
  const result = buildSignOffOutcome({ ...input, locale: 'zh',
    summary: { ...summary, deliverables: Array.from({ length: 27 }, (_, i) => ({ id: String(i), title: 'Verify tests', status: 'PASSED' })) },
    evidence: { ...evidence, criteria: Array.from({ length: 15 }, (_, i) => ({ ...evidence.criteria[2], index: i + 1 })) },
  });
  expect(result.completed).toHaveLength(27);
  expect(result.incomplete).toHaveLength(15);
  expect(result.incomplete.every(item => item.reason)).toBe(true);
});

test('lists untranslated originals and uses model translations once they arrive', () => {
  const zh = { ...input, locale: 'zh' as const, evidence: { ...evidence, criteria: [evidence.criteria[2]] } };
  const before = buildSignOffOutcome(zh);
  expect(before.untranslated).toEqual(expect.arrayContaining(['Export results', 'Works offline']));
  expect(before.incomplete.map(item => item.title)).toContain('Export results');
  expect([...before.completed, ...before.incomplete].map(item => item.title).join('\n')).not.toMatch(/原始记录|涉及/);

  const after = buildSignOffOutcome({ ...zh, translations: new Map([['Export results', '导出结果'], ['Works offline', '离线可用']]) });
  expect(after.incomplete.map(item => item.title)).toEqual(expect.arrayContaining(['导出结果', '离线可用']));
  expect(after.untranslated).not.toContain('Export results');
});

test('a criterion naming its check is translated whole, never half swapped into Chinese', () => {
  const text = '`python hello.py` prints the greeting and exits successfully.';
  const criterion: EvidenceCriterion = { index: 0, text, state: 'receipt', result: 'passed', files: [],
    receipts: [{ ...passed, command: 'python hello.py' }] };
  const zh = { ...input, locale: 'zh' as const, evidence: { ...evidence, criteria: [criterion] } };
  const before = buildSignOffOutcome(zh);
  expect(before.completed.map(item => item.title)).toContain('python hello.py prints the greeting and exits successfully.');
  expect(before.untranslated).toEqual(expect.arrayContaining([text]));
  expect(before.untranslated.join(' | ')).not.toMatch(/自动检查/);

  const after = buildSignOffOutcome({ ...zh, translations: new Map([[text, '`python hello.py` 打印问候语并成功退出。']]) });
  expect(after.completed.map(item => item.title)).toContain('自动检查打印问候语并成功退出。');
});

test('a Markdown task summary keeps its line breaks so headings and lists still render', () => {
  const note = '## Done  \r\n- **Added** `search`\n- Fixed the export (commit a1b2c3d)\n\n\n\nAll checks passed .';
  const outcome = buildSignOffOutcome({ ...input, evidence: { ...evidence, task_summaries: { 'M1-T1': note } } });
  expect(outcome.completed[0].summary).toBe('## Done\n- **Added** `search`\n- Fixed the export\n\nAll checks passed.');
});
