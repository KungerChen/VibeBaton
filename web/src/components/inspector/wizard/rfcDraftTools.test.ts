import { describe, expect, test } from 'vitest';
import readinessCases from '../../../../../tests/fixtures/rfc_readiness/cases.json';
import {
  appendMissingSections,
  buildFormatPrompt,
  mergeDraftIntoComposer,
  RFC_TEMPLATE,
  shouldShowDraftActions,
} from './rfcDraftTools';

const FIVE_HEADINGS = [
  'Goals',
  'Constraints',
  'Non-Goals',
  'Architecture & Deliverables',
  'Verification & Acceptance Criteria',
];

describe('appendMissingSections', () => {
  test.each(['zh', 'en'] as const)('fills an empty %s draft with the shared five-section template', (locale) => {
    const fixture = readinessCases.find(({ id }) => id === `${locale}-five-section-template`);

    expect(RFC_TEMPLATE[locale]).toBe(fixture?.markdown);
    expect(appendMissingSections('', locale)).toEqual({
      text: fixture?.markdown,
      appended: FIVE_HEADINGS,
      emptyHeadings: [],
    });
  });

  test('preserves a Chinese draft, including CRLF and trailing spaces, and reports empty headings', () => {
    const draft = '# 导入表格\r\n\r\n## 目标\r\n显示错误行号。\r\n\r\n## 非目标\r\n\r\n'
      + '## 验收标准\r\n1. 无效单元格会显示行号。  ';

    const result = appendMissingSections(draft, 'zh');

    expect(result.appended).toEqual(['Constraints', 'Architecture & Deliverables']);
    expect(result.emptyHeadings).toEqual(['非目标']);
    expect(result.text.slice(0, draft.length)).toBe(draft);
    expect(result.text.slice(draft.length)).toBe(
      '\r\n\r\n## Constraints\r\n【这里填：必须保留的行为、兼容条件或资源上限】\r\n\r\n'
      + '## Architecture & Deliverables\r\n【这里填：要交付的文件、界面或接口，以及分期依赖】\r\n',
    );
  });

  test('recognizes English aliases even when the template language is Chinese', () => {
    const draft = '# Sheet import\n\n## Objective\nShow invalid rows.\n\n'
      + '## 2. HARD CONSTRAINTS ###\n\n## Out of scope\nEditing files.\n\n## Acceptance criteria\n1. Show the row.\n';

    const result = appendMissingSections(draft, 'zh');

    expect(result).toEqual({
      text: `${draft}\n## Architecture & Deliverables\n【这里填：要交付的文件、界面或接口，以及分期依赖】\n`,
      appended: ['Architecture & Deliverables'],
      emptyHeadings: ['2. HARD CONSTRAINTS'],
    });
  });

  test('a second append adds nothing and still reports a pre-existing empty heading', () => {
    const first = appendMissingSections('## Goals\nShow invalid rows.\n\n## 约束：\n', 'en');

    expect(first.appended).toEqual(['Non-Goals', 'Architecture & Deliverables', 'Verification & Acceptance Criteria']);
    expect(appendMissingSections(first.text, 'en')).toEqual({
      text: first.text,
      appended: [],
      emptyHeadings: ['约束：'],
    });
  });

  test('counts bold section labels and keeps their inline text and empty labels', () => {
    const draft = '**目标**：显示错误行号。\n\n## **Constraints**\n\n- __Out of scope__: Editing files.\n';
    const first = appendMissingSections(draft, 'zh');

    expect(first.appended).toEqual(['Architecture & Deliverables', 'Verification & Acceptance Criteria']);
    expect(first.emptyHeadings).toEqual(['Constraints']);
    expect(first.text.slice(0, draft.length)).toBe(draft);
    expect(appendMissingSections(first.text, 'zh').text).toBe(first.text);
  });

  test('keeps a complete mixed-language draft as written', () => {
    const draft = '## 目标\n### 需要解决的问题\n显示错误行号。\n\n## Constraints\nKeep original files.\n'
      + '## 非目标\n编辑表格。\n## Architecture and deliverables\nProvide a report.\n'
      + '## 验证与验收标准\n1. 报告包含行号。\n\n  ';

    expect(appendMissingSections(draft, 'en')).toEqual({ text: draft, appended: [], emptyHeadings: [] });
  });

  test('ignores headings inside a fenced template example', () => {
    const draft = '## Goals\nExample input:\n\n````markdown\n## Constraints\n```\n## Non-Goals\n````\n';

    const result = appendMissingSections(draft, 'en');

    expect(result.appended).toEqual(FIVE_HEADINGS.slice(1));
    expect(result.text.slice(0, draft.length)).toBe(draft);
    expect(result.emptyHeadings).toEqual([]);
  });

  test('appends sections outside an unclosed fence and remains idempotent', () => {
    const draft = '## Goals\nShow invalid rows.\n\n~~~~markdown\n## 约束\nExample';

    const first = appendMissingSections(draft, 'en');

    expect(first.text.startsWith(`${draft}\n~~~~\n\n## Constraints\n`)).toBe(true);
    expect(first.appended).toEqual(FIVE_HEADINGS.slice(1));
    expect(appendMissingSections(first.text, 'en')).toEqual({ text: first.text, appended: [], emptyHeadings: [] });
  });
});

describe('buildFormatPrompt', () => {
  test('includes the five sections, no-fabrication rules, workspace hints, and full draft', () => {
    const draft = '  # Sheet import\r\nKeep the original file.\r\n\r\n';
    const prompt = buildFormatPrompt({
      draft,
      locale: 'en',
      hints: [
        { command: 'cd web && npm run test', source: 'web/package.json' },
        { command: 'python -m pytest', source: 'pyproject.toml' },
      ],
    });

    expect(prompt).toContain('exactly these five sections in order');
    expect(prompt).toContain(FIVE_HEADINGS.map((heading) => `## ${heading}`).join('\n'));
    expect(prompt).toContain('Preserve the scope, constraints, and exclusions stated in the draft.');
    expect(prompt).toContain('Leave unknowns as [Fill in: ...] placeholders.');
    expect(prompt).toContain('Never invent requirements or acceptance commands.');
    expect(prompt).toContain('## Candidate verification commands\nUse these commands as reference only.');
    expect(prompt).toContain('- cd web && npm run test (Source: web/package.json)');
    expect(prompt).toContain('- python -m pytest (Source: pyproject.toml)');
    expect(prompt.endsWith(`## Current draft\n\n${draft}`)).toBe(true);
  });

  test.each([
    { reason: 'the API is unavailable', hints: null },
    { reason: 'the workspace has no candidates', hints: [] },
  ])('omits the hints section when $reason', ({ hints }) => {
    const draft = '\n保留原始表格。  ';
    const prompt = buildFormatPrompt({ draft, locale: 'zh', hints });

    expect(prompt).toContain(FIVE_HEADINGS.map((heading) => `## ${heading}`).join('\n'));
    expect(prompt).toContain('保留草稿中已写明的范围、约束和排除项。');
    expect(prompt).toContain('未知内容用【这里填：…】占位。禁止编造需求或验收命令。');
    expect(prompt).not.toContain('## 候选验收命令');
    expect(prompt.endsWith(`## 当前草稿\n\n${draft}`)).toBe(true);
  });
});

describe('shouldShowDraftActions', () => {
  const unsafe = { checking: false, checkFailed: false, draftEmpty: false, safeForOvernight: false };

  test.each([
    { name: 'empty draft before a check', state: { draftEmpty: true, safeForOvernight: undefined }, visible: true },
    { name: 'draft known to be unsafe', state: {}, visible: true },
    { name: 'nonempty draft with no check result', state: { safeForOvernight: undefined }, visible: false },
    { name: 'check in progress', state: { checking: true }, visible: false },
    { name: 'empty draft while checking', state: { draftEmpty: true, checking: true }, visible: false },
    { name: 'check failed', state: { checkFailed: true, safeForOvernight: null }, visible: false },
    { name: 'empty draft after a failed check', state: { draftEmpty: true, checkFailed: true }, visible: false },
    { name: 'draft safe for overnight', state: { safeForOvernight: true }, visible: false },
    { name: 'safe result with an empty-draft flag', state: { draftEmpty: true, safeForOvernight: true }, visible: false },
  ])('$name', ({ state, visible }) => {
    expect(shouldShowDraftActions({ ...unsafe, ...state })).toBe(visible);
  });
});

describe('mergeDraftIntoComposer', () => {
  test('appends the full draft after unsent text and applies it only once', () => {
    const composer = '  Keep these notes.\r\n';
    const draft = '## Goals\r\nShow invalid rows.  ';

    const first = mergeDraftIntoComposer({ composer, draft, carriedDraft: null });

    expect(first).toEqual({ composer: `${composer}\r\n${draft}`, carriedDraft: draft });
    expect(mergeDraftIntoComposer({ ...first, draft })).toEqual(first);

    const edited = { ...first, composer: 'I revised the unsent message.' };
    expect(mergeDraftIntoComposer({ ...edited, draft })).toEqual(edited);
  });

  test('writes the draft to an empty composer and accepts a changed draft on the next carry', () => {
    const first = mergeDraftIntoComposer({ composer: '', draft: 'First draft', carriedDraft: null });

    expect(first).toEqual({ composer: 'First draft', carriedDraft: 'First draft' });
    expect(mergeDraftIntoComposer({ ...first, draft: 'Updated draft' })).toEqual({
      composer: 'First draft\n\nUpdated draft',
      carriedDraft: 'Updated draft',
    });
  });

  test('keeps the composer and carry marker when the incoming draft is blank', () => {
    const state = { composer: 'Keep this.', carriedDraft: 'Previous draft' };

    expect(mergeDraftIntoComposer({ ...state, draft: ' \r\n\t' })).toEqual(state);
  });
});
