import { act, createElement, useEffect, useState, type ChangeEvent, type ComponentProps } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, describe, expect, test, vi } from 'vitest';
import type { L0ModelOption, RfcCheckHint, RfcFormatResult } from '../../../api/client';
import { checkRfcReadiness } from '../../../api/offlineRfc';
import { MESSAGES } from '../../../i18n/messages';
import { collectElements, mount, propsOf as reactProps, TestElement, type TestNode, unmountAll } from '../../../testSupport/reactDom';
import type { RfcReadinessResult } from '../../../types/graph';
import {
  appendMissingSections,
  buildFormatPrompt,
  RFC_TEMPLATE,
} from './rfcDraftTools';
import { droppedFileProblem, MAX_DROPPED_RFC_BYTES, RfcStep, type useRfcDraft } from './RfcStep';

const ACTIONS = MESSAGES.en.guided.pasteRfc.draftActions;
const FORMAT = MESSAGES.en.guided.pasteRfc.format;
const PARTIAL_DRAFT = '## Goals\r\nShow invalid rows.  \r\n\r\n## 约束：\r\n\r\n## 非目标\r\n';
const ORIGINAL = [
  '## Goals',
  'Make the project setup steps reproducible for contributors.  ',
  '## Constraints',
  'Keep the existing package manager and verify with npm test.',
  '',
].join('\r\n');
const FORMATTED = ORIGINAL + [
  '',
  '## Verification & Acceptance Criteria',
  '1. The test suite passes for English and 中文 drafts.  ',
  '',
  '```bash',
  'npm test',
  '```',
  '',
].join('\r\n');
const FORMAT_RESULT: RfcFormatResult = {
  rfc_markdown: FORMATTED,
  readiness: checkRfcReadiness(FORMATTED),
  responding_model: 'codex_sub:gpt-6.2-sol@high',
};

function formatOption(model: string, details: Pick<L0ModelOption, 'cost_tier' | 'ready'> = {}): L0ModelOption {
  return { provider: 'codex_sub', model, effort: 'high', spec: `codex_sub:${model}@high`, label: model, ...details };
}

const FORMAT_MODELS: L0ModelOption[] = [
  formatOption('flagship', { cost_tier: 'flagship' }),
  formatOption('unavailable-eco', { cost_tier: 'eco', ready: false }),
  formatOption('first-eco', { cost_tier: 'eco' }),
  formatOption('unavailable-standard', { cost_tier: 'standard', ready: false }),
  formatOption('first-standard', { cost_tier: 'standard' }),
];

function readiness(safeForOvernight: boolean): RfcReadinessResult {
  return {
    score: safeForOvernight ? 95 : 80,
    safe_for_overnight: safeForOvernight,
    missing_sections: safeForOvernight ? [] : ['acceptance'],
    warnings: [],
    detected_commands: safeForOvernight ? ['npm test'] : [],
  };
}

function draft(markdown: string, extra: Partial<ReturnType<typeof useRfcDraft>> = {}): ReturnType<typeof useRfcDraft> {
  return { markdown, checking: false, edit: vi.fn(), readiness: undefined, checkError: false, ...extra };
}

describe('dropping a file onto the RFC box', () => {
  test('takes text files and refuses anything else or anything too large', () => {
    expect(droppedFileProblem({ name: 'plan.md', type: 'text/markdown', size: 1200 })).toBeNull();
    expect(droppedFileProblem({ name: 'plan.MD', type: '', size: 1200 })).toBeNull();
    expect(droppedFileProblem({ name: 'notes.txt', type: 'text/plain', size: MAX_DROPPED_RFC_BYTES })).toBeNull();
    expect(droppedFileProblem({ name: 'shot.png', type: 'image/png', size: 1200 })).toBe('not_text');
    expect(droppedFileProblem({ name: 'spec.docx', type: '', size: 1200 })).toBe('not_text');
    expect(droppedFileProblem({ name: 'huge.md', type: 'text/markdown', size: MAX_DROPPED_RFC_BYTES + 1 })).toBe('too_large');
  });

  const COPY = MESSAGES.en.guided.pasteRfc;
  const image = new File(['png'], 'shot.png', { type: 'image/png' });
  const plan = new File([ORIGINAL], 'plan.md', { type: 'text/markdown' });

  async function mountBox(readOnly = false) {
    const onChange = vi.fn();
    const { container } = await mountStep({ initial: 'Draft', readOnly, onChange });
    const box = findTextarea(container, 'rfc-step__markdown') as TestElement;
    async function drag(type: string, ...files: File[]) {
      const dataTransfer = { files, types: ['Files'], dropEffect: 'copy' };
      const event = Object.assign(new Event(type, { bubbles: true, cancelable: true }), { dataTransfer });
      await act(async () => { box.dispatchEvent(event); });
      return { prevented: event.defaultPrevented, effect: dataTransfer.dropEffect };
    }
    return { box, container, drag, onChange };
  }

  test('marks the box while a file is over it', async () => {
    const { box, drag } = await mountBox();
    expect(await drag('dragover', plan)).toEqual({ prevented: true, effect: 'copy' });
    expect(box.attributes['data-drag']).toBe('true');
    await drag('dragleave', plan);
    expect(box.attributes['data-drag']).toBe('false');
    await drag('dragover', plan);
    await drag('drop', plan);
    expect(box.attributes['data-drag']).toBe('false');
  });

  test('a read-only box neither takes the file nor lets the browser open it', async () => {
    const { box, drag, onChange } = await mountBox(true);
    expect(await drag('dragover', plan)).toEqual({ prevented: true, effect: 'none' });
    expect(box.attributes['data-drag']).toBe('false');
    expect((await drag('drop', plan)).prevented).toBe(true);
    expect(onChange).not.toHaveBeenCalled();
  });

  test('reads the first of several files and says the rest were not read until the next edit', async () => {
    const { box, container, drag, onChange } = await mountBox();
    await drag('drop', plan, image);
    expect(onChange).toHaveBeenCalledExactlyOnceWith(ORIGINAL);
    expect(container.textContent).toContain(COPY.dropSkipped);
    expect(container.textContent).not.toContain(COPY.dropNotText);

    const { onChange: onType } = reactProps(box) as ComponentProps<'textarea'>;
    await act(async () => onType?.({ currentTarget: { value: 'Edited' } } as ChangeEvent<HTMLTextAreaElement>));
    expect(container.textContent).not.toContain(COPY.dropSkipped);

    await drag('drop', image, plan);
    expect(container.textContent).toContain(COPY.dropNotText);
    expect(container.textContent).toContain(COPY.dropSkipped);
    expect(onChange).toHaveBeenLastCalledWith('Edited');

    await drag('drop', plan);
    expect(container.textContent).not.toContain(COPY.dropSkipped);
  });
});

describe('RfcStep', () => {
  test('keeps the readiness score, missing sections and warnings of the old launch wizard', () => {
    const html = renderToStaticMarkup(createElement(RfcStep, {
      rfc: draft('# RFC\n## Goal\nShort', { readiness: {
        score: 45, safe_for_overnight: false, missing_sections: ['constraints', 'acceptance'],
        warnings: ['Goal is shorter than 40 characters.'], detected_commands: [],
      } }),
      onChange: vi.fn(),
    }));
    const wizard = MESSAGES.en.wizard;
    expect(html).toContain(wizard.readinessScore(45));
    expect(html).toContain(`${wizard.warnings.missingSections} · Constraints, Acceptance Criteria`);
    expect(html).toContain(wizard.warnings.shortGoal);
    expect(html).toContain(wizard.warnings.missingVerificationCommand);
    expect(html).toContain(MESSAGES.en.inspector.rfcMarkdownOption);
    expect(html).not.toContain('Generate RFC');
  });

  test('shows the pasted text as plain text and says when it is being checked', () => {
    const html = renderToStaticMarkup(createElement(RfcStep, {
      rfc: draft('<b>not html</b>', { checking: true }), onChange: vi.fn(), readOnly: true,
    }));
    expect(html).toContain('&lt;b&gt;not html&lt;/b&gt;');
    expect(html).toContain('readOnly=""');
    expect(html).toContain('Checking RFC');
  });
});

describe('draft action bar', () => {
  test.each([
    { name: 'shows for an empty draft before a check', rfc: draft(''), visible: true },
    { name: 'shows for a draft that is unsafe for overnight', rfc: draft(PARTIAL_DRAFT, { readiness: readiness(false) }), visible: true },
    { name: 'hides while the draft is being checked', rfc: draft(PARTIAL_DRAFT, { checking: true }), visible: false },
    { name: 'hides after a failed check', rfc: draft(PARTIAL_DRAFT, { checkError: true }), visible: false },
    { name: 'hides when the draft is safe for overnight', rfc: draft(PARTIAL_DRAFT, { readiness: readiness(true) }), visible: false },
    { name: 'hides for a nonempty draft with no check result', rfc: draft(PARTIAL_DRAFT), visible: false },
  ])('$name', ({ rfc, visible }) => {
    const html = renderToStaticMarkup(createElement(RfcStep, { rfc, onChange: vi.fn() }));

    expect(html.includes(ACTIONS.formatWithModel)).toBe(visible);
    expect(html.includes(ACTIONS.viewTemplate)).toBe(visible);
    expect(html.includes(ACTIONS.copyFormattingPrompt)).toBe(visible);
    expect(html.includes(ACTIONS.carryDraftIntoChat)).toBe(visible);
    expect(html.includes(ACTIONS.fillTemplate)).toBe(visible && !rfc.markdown.trim());
    expect(html.includes(ACTIONS.appendMissingSections)).toBe(visible && !!rfc.markdown.trim());
    expect(html).not.toContain('data-primary');
  });

  test('starts with the model selector collapsed behind a text action', () => {
    const html = renderToStaticMarkup(createElement(RfcStep, { rfc: draft(''), onChange: vi.fn() }));

    expect(html).toMatch(new RegExp(`<button[^>]*aria-expanded="false"[^>]*>${ACTIONS.formatWithModel}</button>`));
    expect(html).not.toMatch(new RegExp(`<button[^>]*disabled=""[^>]*>${ACTIONS.formatWithModel}</button>`));
    expect(html).not.toContain(FORMAT.start);
  });

  test.each([
    { rfc: draft(''), label: ACTIONS.fillTemplate },
    { rfc: draft(PARTIAL_DRAFT, { readiness: readiness(false) }), label: ACTIONS.appendMissingSections },
  ])('keeps $label disabled in a read-only draft', ({ rfc, label }) => {
    const html = renderToStaticMarkup(createElement(RfcStep, { rfc, onChange: vi.fn(), readOnly: true }));

    expect(html).toMatch(new RegExp(`<button[^>]*disabled=""[^>]*>${label}</button>`));
    expect(html).toContain(ACTIONS.viewTemplate);
  });

  test('keeps carry disabled until the caller supplies a handler', () => {
    const html = renderToStaticMarkup(createElement(RfcStep, { rfc: draft(''), onChange: vi.fn() }));

    expect(html).toMatch(new RegExp(`<button[^>]*disabled=""[^>]*>${ACTIONS.carryDraftIntoChat}</button>`));
  });

  test('renders the action bar in the requested locale', () => {
    const labels = MESSAGES.zh.guided.pasteRfc.draftActions;
    const html = renderToStaticMarkup(createElement(RfcStep, {
      rfc: draft(''), onChange: vi.fn(), locale: 'zh',
    }));

    expect(html).toContain(labels.formatWithModel);
    expect(html).toContain(labels.fillTemplate);
    expect(html).toContain(labels.viewTemplate);
    expect(html).toContain(labels.copyFormattingPrompt);
    expect(html).toContain(labels.carryDraftIntoChat);
  });
});

function findNode(root: TestNode, predicate: (node: TestNode, props: Record<string, unknown>) => boolean): TestNode | undefined {
  if (predicate(root, reactProps(root))) return root;
  for (const child of root.childNodes) {
    const found = findNode(child, predicate);
    if (found) return found;
  }
  return undefined;
}

type HarnessProps = Omit<ComponentProps<typeof RfcStep>, 'rfc' | 'onChange'> & {
  initial: string;
  readiness?: RfcReadinessResult;
  deriveReadiness?(markdown: string): RfcReadinessResult;
  onChange?(next: string): void;
};

/** Keeps the RFC draft controlled so two append clicks see the first click's output. */
function Harness({ initial, readiness: checkedReadiness, deriveReadiness, onChange, ...rest }: HarnessProps) {
  const [markdown, setMarkdown] = useState(initial);
  // Lets a test hand the same mounted step a different workspace draft.
  useEffect(() => { setMarkdown(initial); }, [initial]);
  return createElement(RfcStep, {
    ...rest,
    rfc: draft(markdown, { readiness: deriveReadiness ? deriveReadiness(markdown) : checkedReadiness }),
    onChange: (next) => { onChange?.(next); setMarkdown(next); },
  });
}

async function mountStep(props: HarnessProps) {
  const { container, render } = await mount(createElement(Harness, props));
  return {
    container,
    rerender: (next: HarnessProps) => render(createElement(Harness, next)),
  };
}

function queryButton(container: TestNode, label: string): TestNode | undefined {
  return findNode(container, (candidate) => candidate.nodeName === 'BUTTON' && candidate.textContent.trim() === label);
}

function findButton(container: TestNode, label: string): TestNode {
  const node = queryButton(container, label);
  expect(node, `expected button: ${label}`).toBeDefined();
  return node!;
}

function findTextarea(container: TestNode, className: string): TestNode | undefined {
  return findNode(container, (node, props) => node.nodeName === 'TEXTAREA' && typeof props.className === 'string'
    && props.className.split(' ').includes(className));
}

function findSelect(container: TestNode): TestElement {
  const [node] = collectElements(container, (candidate) => candidate.tagName === 'SELECT');
  expect(node, 'expected the format model dropdown').toBeDefined();
  return node!;
}

function findPreview(container: TestNode): TestElement | undefined {
  return collectElements(container, (node) => node.tagName === 'PRE' && node.className === 'rfc-step__preview-text')[0];
}

async function click(node: TestNode) {
  const onClick = reactProps(node).onClick as (() => void) | undefined;
  expect(onClick).toBeTypeOf('function');
  expect(reactProps(node).disabled).not.toBe(true);
  await act(async () => onClick!());
}

async function dropMarkdown(container: TestNode, text: () => Promise<string>) {
  const editor = reactProps(findTextarea(container, 'rfc-step__markdown')!);
  const file = { name: 'plan.md', type: 'text/plain', size: 100, text };
  await act(async () => {
    (editor.onDrop as (event: unknown) => void)({ dataTransfer: { files: [file] }, preventDefault() {} });
  });
}

afterEach(() => {
  unmountAll();
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe('draft actions while editing', () => {
  test.each(['edit', 'file', 'workspace', 'read only'])('ignores a pending file after a newer %s action', async (action) => {
    const props = { initial: ORIGINAL, workspaceId: 'a', onChange: vi.fn() };
    const { container, rerender } = await mountStep(props);
    const editor = () => reactProps(findTextarea(container, 'rfc-step__markdown')!);
    let finish!: (text: string) => void;
    await dropMarkdown(container, () => new Promise((resolve) => { finish = resolve; }));
    if (action === 'edit') await act(async () => {
      (editor().onChange as (event: unknown) => void)({ currentTarget: { value: FORMATTED } });
    });
    if (action === 'file') await dropMarkdown(container, async () => FORMATTED);
    if (action === 'workspace') await rerender({ ...props, workspaceId: 'b' });
    if (action === 'read only') await rerender({ ...props, readOnly: true });
    props.onChange.mockClear();
    await act(async () => finish('Old file'));
    expect(props.onChange).not.toHaveBeenCalled();
    expect(editor().value).toBe(action === 'file' || action === 'edit' ? FORMATTED : ORIGINAL);
  });

  test.each(['en', 'zh'] as const)('fills the empty draft with the complete %s template', async (locale) => {
    const onChange = vi.fn();
    const { container } = await mountStep({ initial: '', locale, onChange });

    await click(findButton(container, MESSAGES[locale].guided.pasteRfc.draftActions.fillTemplate));

    expect(onChange).toHaveBeenCalledExactlyOnceWith(RFC_TEMPLATE[locale]);
    expect(reactProps(findTextarea(container, 'rfc-step__markdown')!).value).toBe(RFC_TEMPLATE[locale]);
  });

  test('append keeps the original verbatim, remains idempotent, and notes empty headings once', async () => {
    const onChange = vi.fn();
    const { container } = await mountStep({ initial: PARTIAL_DRAFT, readiness: readiness(false), onChange });
    const expected = appendMissingSections(PARTIAL_DRAFT, 'en');

    await click(findButton(container, ACTIONS.appendMissingSections));

    expect(onChange).toHaveBeenCalledExactlyOnceWith(expected.text);
    expect(onChange.mock.calls[0][0].slice(0, PARTIAL_DRAFT.length)).toBe(PARTIAL_DRAFT);
    expect(reactProps(findTextarea(container, 'rfc-step__markdown')!).value).toBe(expected.text);
    const notice = 'Existing sections are still empty (约束：, 非目标).';
    expect(container.textContent).toContain(notice);

    await click(findButton(container, ACTIONS.appendMissingSections));

    expect(onChange).toHaveBeenCalledTimes(1);
    expect(reactProps(findTextarea(container, 'rfc-step__markdown')!).value).toBe(expected.text);
    expect(container.textContent.split(notice)).toHaveLength(2);
  });

  test('view template toggles the inline read-only block and copies it', async () => {
    const writeText = vi.fn(async (_text: string) => {});
    vi.stubGlobal('navigator', { clipboard: { writeText } });
    const { container } = await mountStep({ initial: PARTIAL_DRAFT, readiness: readiness(false) });
    const viewTemplate = findButton(container, ACTIONS.viewTemplate);

    expect(reactProps(viewTemplate)['aria-expanded']).toBe(false);
    await click(viewTemplate);

    expect(reactProps(findButton(container, ACTIONS.viewTemplate))['aria-expanded']).toBe(true);
    expect(container.textContent).toContain(RFC_TEMPLATE.en);

    await click(findButton(container, ACTIONS.copyTemplate));

    expect(writeText).toHaveBeenCalledExactlyOnceWith(RFC_TEMPLATE.en);

    await click(findButton(container, ACTIONS.viewTemplate));

    expect(reactProps(findButton(container, ACTIONS.viewTemplate))['aria-expanded']).toBe(false);
    expect(container.textContent).not.toContain(RFC_TEMPLATE.en);
  });

  test('copies the formatting prompt with workspace hints and the full draft', async () => {
    const hints: RfcCheckHint[] = [
      { command: 'cd web && npm run test', source: 'web/package.json' },
      { command: 'python -m pytest', source: 'pyproject.toml' },
    ];
    const writeText = vi.fn(async (_text: string) => {});
    vi.stubGlobal('navigator', { clipboard: { writeText } });
    const { container } = await mountStep({ initial: PARTIAL_DRAFT, readiness: readiness(false), hints });

    await click(findButton(container, ACTIONS.copyFormattingPrompt));

    const prompt = writeText.mock.calls[0][0];
    expect(prompt).toBe(buildFormatPrompt({ draft: PARTIAL_DRAFT, locale: 'en', hints }));
    expect(prompt).toContain('## Candidate verification commands');
    expect(prompt).toContain('- cd web && npm run test (Source: web/package.json)');
    expect(prompt.endsWith(`## Current draft\n\n${PARTIAL_DRAFT}`)).toBe(true);
    expect(findTextarea(container, 'rfc-step__fallback-text')).toBeUndefined();
  });

  test('copies the formatting prompt without a hints section when hints are null', async () => {
    const writeText = vi.fn(async (_text: string) => {});
    vi.stubGlobal('navigator', { clipboard: { writeText } });
    const { container } = await mountStep({ initial: PARTIAL_DRAFT, readiness: readiness(false), hints: null });

    await click(findButton(container, ACTIONS.copyFormattingPrompt));

    const prompt = writeText.mock.calls[0][0];
    expect(prompt).toBe(buildFormatPrompt({ draft: PARTIAL_DRAFT, locale: 'en', hints: null }));
    expect(prompt).not.toContain('## Candidate verification commands');
  });

  test.each([
    { name: 'the clipboard is missing', clipboard: undefined },
    { name: 'the clipboard write is rejected', clipboard: { writeText: async () => { throw new Error('denied'); } } },
  ])('$name and reveals a selectable read-only textarea', async ({ clipboard }) => {
    vi.stubGlobal('navigator', clipboard ? { clipboard } : {});
    const { container } = await mountStep({ initial: PARTIAL_DRAFT, readiness: readiness(false), hints: null });

    await click(findButton(container, ACTIONS.copyFormattingPrompt));

    const fallback = findTextarea(container, 'rfc-step__fallback-text');
    expect(fallback).toBeDefined();
    expect(reactProps(fallback!).readOnly).toBe(true);
    expect(reactProps(fallback!).value).toBe(
      buildFormatPrompt({ draft: PARTIAL_DRAFT, locale: 'en', hints: null }),
    );
    const select = vi.fn();
    const onFocus = reactProps(fallback!).onFocus as (event: { currentTarget: { select: () => void } }) => void;
    onFocus({ currentTarget: { select } });
    expect(select).toHaveBeenCalledOnce();
    expect(container.textContent).toContain(ACTIONS.clipboardUnavailable);
  });

  test('carry draft into chat hands the current draft to the caller', async () => {
    const onCarryDraft = vi.fn();
    const { container } = await mountStep({ initial: PARTIAL_DRAFT, readiness: readiness(false), onCarryDraft });

    await click(findButton(container, ACTIONS.appendMissingSections));
    await click(findButton(container, ACTIONS.carryDraftIntoChat));

    expect(onCarryDraft).toHaveBeenCalledExactlyOnceWith(appendMissingSections(PARTIAL_DRAFT, 'en').text);
  });

  test('a late clipboard failure leaves the result of a newer copy in place', async () => {
    let rejectFirst!: (reason: Error) => void;
    const first = new Promise<void>((_resolve, reject) => { rejectFirst = reject; });
    const writeText = vi.fn<(text: string) => Promise<void>>()
      .mockReturnValueOnce(first)
      .mockResolvedValueOnce(undefined);
    vi.stubGlobal('navigator', { clipboard: { writeText } });
    const { container } = await mountStep({ initial: '', hints: null });
    const copyPrompt = findButton(container, ACTIONS.copyFormattingPrompt);

    await click(copyPrompt);
    await click(copyPrompt);
    await act(async () => rejectFirst(new Error('denied')));

    expect(writeText).toHaveBeenCalledTimes(2);
    expect(Boolean(findTextarea(container, 'rfc-step__fallback-text'))).toBe(false);
  });

  test.each(['draft', 'workspace', 'language', 'hints', 'same hints'])('a rejected copy follows its original prompt (%s)', async mode => {
    const deny: (() => void)[] = [];
    const writeText = vi.fn(() => new Promise<void>((_, reject) => { deny.push(() => reject(new Error('denied'))); }));
    vi.stubGlobal('navigator', { clipboard: { writeText } });
    const hints = [{ command: 'npm test', source: 'package.json' }];
    const initial = { initial: PARTIAL_DRAFT, readiness: readiness(false), workspaceId: 'one', hints };
    const { container, rerender } = await mountStep(initial);
    const copy = () => click(findButton(container, ACTIONS.copyFormattingPrompt));
    const fallback = () => findTextarea(container, 'rfc-step__fallback-text');
    const next: HarnessProps = { ...initial, hints: structuredClone(hints) };
    if (mode === 'draft') next.initial = 'A new RFC';
    if (mode === 'workspace') next.workspaceId = 'two';
    if (mode === 'language') next.locale = 'zh';
    if (mode === 'hints') next.hints = null;
    await copy();
    await act(async () => deny[0]());
    expect(fallback()).toBeDefined();
    await rerender(next);
    expect(Boolean(fallback())).toBe(mode === 'same hints');
    await rerender(initial);
    await copy();
    await rerender(next);
    await act(async () => deny[1]());
    expect(Boolean(fallback())).toBe(mode === 'same hints');
    expect(writeText).toHaveBeenCalledTimes(2);
  });

  test('no draft action performs a network or model call', async () => {
    const fetch = vi.fn();
    const writeText = vi.fn(async (_text: string) => {});
    vi.stubGlobal('fetch', fetch);
    vi.stubGlobal('navigator', { clipboard: { writeText } });
    const { container } = await mountStep({ initial: '', readiness: readiness(false), hints: null, onCarryDraft: vi.fn() });

    await click(findButton(container, ACTIONS.fillTemplate));
    await click(findButton(container, ACTIONS.appendMissingSections));
    await click(findButton(container, ACTIONS.viewTemplate));
    await click(findButton(container, ACTIONS.copyTemplate));
    await click(findButton(container, ACTIONS.copyFormattingPrompt));
    await click(findButton(container, ACTIONS.carryDraftIntoChat));

    expect(fetch).not.toHaveBeenCalled();
    expect(writeText).toHaveBeenCalledTimes(2);
  });
});

describe('model formatting', () => {
  async function changeField(node: TestNode, value: string) {
    const onChange = reactProps(node).onChange as (event: { currentTarget: { value: string } }) => void;
    await act(async () => onChange({ currentTarget: { value } }));
  }

  function editor(container: TestNode) {
    return findTextarea(container, 'rfc-step__markdown')!;
  }

  async function startFormat(container: TestNode) {
    await click(findButton(container, ACTIONS.formatWithModel));
    await click(findButton(container, FORMAT.start));
  }

  function pendingFormat() {
    let resolve!: (result: RfcFormatResult) => void;
    const promise = new Promise<RfcFormatResult>((finish) => { resolve = finish; });
    return { promise, resolve };
  }

  test.each([
    { profile: 'eco', expected: 'first-eco' },
    { profile: 'balanced', expected: 'first-standard' },
    { profile: 'max_quality', expected: 'first-standard' },
  ] as const)('$profile picks the first ready dropdown option in its preferred tier', async ({ profile, expected }) => {
    const formatRfc = vi.fn();
    const { container } = await mountStep({
      initial: ORIGINAL, readiness: readiness(false), models: FORMAT_MODELS, budgetProfile: profile, formatRfc,
    });

    await click(findButton(container, ACTIONS.formatWithModel));

    const select = findSelect(container);
    expect(reactProps(select).value).toBe(formatOption(expected).spec);
    expect(select.options.map((option) => ({
      spec: reactProps(option).value, label: option.textContent, disabled: reactProps(option).disabled,
    }))).toEqual(FORMAT_MODELS.map((option) => ({
      spec: option.spec, label: option.label, disabled: option.ready === false,
    })));
    const start = findButton(container, FORMAT.start);
    expect(reactProps(start)).toMatchObject({ disabled: false, className: 'rfc-step__action' });
    expect(reactProps(start)['data-primary']).toBeUndefined();
    expect(formatRfc).not.toHaveBeenCalled();
  });

  test.each([
    { name: 'empty model list', models: [] },
    { name: 'unavailable model', models: [formatOption('offline', { cost_tier: 'eco', ready: false })] },
  ])('disables Start formatting with the reason for an $name', async ({ models }) => {
    const formatRfc = vi.fn();
    const { container } = await mountStep({
      initial: ORIGINAL, readiness: readiness(false), models, formatRfc,
    });

    await click(findButton(container, ACTIONS.formatWithModel));

    const start = findButton(container, FORMAT.start);
    expect(reactProps(start).disabled).toBe(true);
    const reasonId = reactProps(start)['aria-describedby'];
    expect(reasonId).toBeTypeOf('string');
    const [reason] = collectElements(container, (element) => element.getAttribute('id') === reasonId);
    expect(reason?.textContent).toBe(FORMAT.noReadyModel);
    expect(formatRfc).not.toHaveBeenCalled();
  });

  test.each(['removed', 'not ready', 'new effort', 'reappears', 'replacement', 'workspace', 'automatic'])(
    'keeps an explicit formatting channel through a catalog refresh (%s)', async mode => {
      const formatRfc = vi.fn().mockResolvedValue(FORMAT_RESULT);
      const other = formatOption('astra');
      const chosen = { ...other, provider: 'openai_http', spec: 'openai_http:astra@high', label: 'Astra API' };
      const props = { initial: ORIGINAL, readiness: readiness(false), workspaceId: 'a', models: [other, chosen], formatRfc };
      const { container, rerender } = await mountStep(props);
      const start = () => findButton(container, FORMAT.start);
      await click(findButton(container, ACTIONS.formatWithModel));
      if (mode !== 'automatic') await changeField(findSelect(container), chosen.spec);
      const models = mode === 'not ready' ? [other, { ...chosen, ready: false }]
        : mode === 'new effort' ? [other, { ...chosen, spec: 'openai_http:astra@medium', effort: 'medium' }]
        : mode === 'automatic' ? [chosen] : [other];
      await rerender({ ...props, models });
      if (mode !== 'automatic') {
        const select = findSelect(container);
        expect(reactProps(select)).toMatchObject({ value: chosen.spec, disabled: false });
        expect(select.options.some(option => reactProps(option).value === chosen.spec && reactProps(option).disabled)).toBe(true);
        expect(reactProps(start()).disabled).toBe(true);
        expect(container.textContent).toContain(MESSAGES.en.guided.m3.lineup.unavailable);
        await act(async () => { (reactProps(start()).onClick as () => void)(); });
        expect(formatRfc).not.toHaveBeenCalled();
      }
      if (mode === 'reappears') await rerender(props);
      else if (mode === 'replacement') await changeField(findSelect(container), other.spec);
      else if (mode === 'workspace') {
        await rerender({ ...props, workspaceId: 'b' });
        await click(findButton(container, ACTIONS.formatWithModel));
      } else if (mode !== 'automatic') return;
      await click(start());
      expect(formatRfc).toHaveBeenCalledOnce();
      expect(formatRfc.mock.calls[0][0].model_spec).toBe(['automatic', 'reappears'].includes(mode) ? chosen.spec : other.spec);
    });

  test('uses the selected model and shows static elapsed seconds through an in-flight edit', async () => {
    vi.useFakeTimers({ toFake: ['performance', 'setInterval', 'clearInterval'] });
    const pending = pendingFormat();
    const formatRfc = vi.fn(() => pending.promise);
    const { container } = await mountStep({
      initial: ORIGINAL, deriveReadiness: checkRfcReadiness, models: FORMAT_MODELS, formatRfc,
    });

    await click(findButton(container, ACTIONS.formatWithModel));
    const spec = formatOption('flagship').spec;
    await changeField(findSelect(container), spec);
    await click(findButton(container, FORMAT.start));
    expect(formatRfc).toHaveBeenCalledExactlyOnceWith({
      markdown: ORIGINAL, model_spec: spec, locale: 'en',
    }, expect.any(AbortSignal));
    expect(reactProps(findButton(container, FORMAT.start)).disabled).toBe(true);
    expect(findPreview(container)).toBeUndefined();

    const elapsed = () => collectElements(container, (node) => node.className.includes('rfc-step__format-elapsed'))[0];
    expect(elapsed()?.className).toBe('rfc-step__format-elapsed tabular-nums');
    expect(elapsed()?.textContent).toBe(FORMAT.elapsedSeconds(0));

    const manual = `${FORMATTED}\r\nEdited while formatting.  \r\n`;
    await changeField(editor(container), manual);
    expect(queryButton(container, ACTIONS.formatWithModel)).toBeUndefined();

    await act(async () => { vi.advanceTimersByTime(2100); });
    expect(elapsed()?.textContent).toBe(FORMAT.elapsedSeconds(2));

    await act(async () => pending.resolve(FORMAT_RESULT));
    expect(elapsed()).toBeUndefined();
    expect(collectElements(container, (node) => node.tagName === 'H2').length).toBeGreaterThan(0);
    await click(findButton(container, MESSAGES.en.guided.dock.viewRaw));
    expect(findPreview(container)?.textContent).toBe(FORMATTED);
    expect(reactProps(editor(container)).value).toBe(manual);
  });

  test('previews before adoption and keeps exact download and restore after the action bar hides', async () => {
    const onChange = vi.fn();
    const { container } = await mountStep({
      initial: ORIGINAL,
      deriveReadiness: checkRfcReadiness,
      models: FORMAT_MODELS,
      formatRfc: async () => FORMAT_RESULT,
      onChange,
    });

    await startFormat(container);
    expect(collectElements(container, (node) => node.tagName === 'H2').length).toBeGreaterThan(0);
    await click(findButton(container, MESSAGES.en.guided.dock.viewRaw));

    const preview = findPreview(container)!;
    const [actionBar] = collectElements(container, (node) => node.className === 'rfc-step__draft-tools');
    const previewPanel = preview.parentNode!;
    const column = actionBar.parentNode!;
    expect(preview.textContent).toBe(FORMATTED);
    expect(previewPanel.parentNode).toBe(column);
    expect(column.childNodes.indexOf(previewPanel)).toBeGreaterThan(column.childNodes.indexOf(actionBar));
    expect(reactProps(editor(container)).value).toBe(ORIGINAL);
    expect(onChange).not.toHaveBeenCalled();
    expect(reactProps(findButton(container, FORMAT.restoreOriginal)).disabled).toBe(true);

    await click(findButton(container, FORMAT.adopt));

    expect(reactProps(editor(container)).value).toBe(FORMATTED);
    expect(onChange).toHaveBeenCalledExactlyOnceWith(FORMATTED);
    expect(queryButton(container, ACTIONS.formatWithModel)).toBeUndefined();
    expect(queryButton(container, ACTIONS.viewTemplate)).toBeUndefined();

    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] });
    const createObjectURL = vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:rfc-preview');
    const revokeObjectURL = vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {});
    const document = container.ownerDocument;
    const link = Object.assign(document.createElement('a'), {
      href: '', download: '', click: vi.fn(), remove: () => document.body.removeChild(link),
    });
    const createElement = document.createElement.bind(document);
    vi.spyOn(document, 'createElement').mockImplementation((tag) => tag === 'a' ? link : createElement(tag));

    await click(findButton(container, FORMAT.downloadMd));

    expect(createObjectURL).toHaveBeenCalledOnce();
    const blob = createObjectURL.mock.calls[0][0];
    if (!(blob instanceof Blob)) throw new Error('Expected the download URL to wrap a Blob');
    expect(blob.type).toBe('text/markdown;charset=utf-8');
    expect(new Uint8Array(await blob.arrayBuffer())).toEqual(new TextEncoder().encode(preview.textContent));
    expect(link.download).toBe('formatted-rfc.md');
    expect(link.href).toBe('blob:rfc-preview');
    expect(link.click).toHaveBeenCalledOnce();
    vi.runOnlyPendingTimers();
    expect(revokeObjectURL).toHaveBeenCalledExactlyOnceWith(link.href);

    await click(findButton(container, FORMAT.restoreOriginal));

    expect(reactProps(editor(container)).value).toBe(ORIGINAL);
    expect(onChange).toHaveBeenLastCalledWith(ORIGINAL);
    expect(container.textContent).not.toContain(FORMAT.confirmRestoreTitle);
    expect(findPreview(container)?.textContent).toBe(FORMATTED);
  });

  test.each(['no file', 'during confirmation', 'after cancel'])('asks before replacing manual edits and preserves them on cancel (%s)', async (when) => {
    const onChange = vi.fn();
    const { container } = await mountStep({
      initial: ORIGINAL, deriveReadiness: checkRfcReadiness, models: FORMAT_MODELS,
      formatRfc: async () => FORMAT_RESULT, onChange,
    });
    await startFormat(container);
    await click(findButton(container, FORMAT.adopt));

    const manual = `${FORMATTED}\r\nManual note.  \r\n`;
    await changeField(editor(container), manual);
    let finish!: (text: string) => void;
    if (when !== 'no file') await dropMarkdown(container, () => new Promise((resolve) => { finish = resolve; }));

    await click(findButton(container, FORMAT.restoreOriginal));

    const dialog = () => collectElements(container, (node) => node.tagName === 'DIALOG')[0];
    expect(dialog()?.open).toBe(true);
    expect(dialog()?.textContent).toContain(FORMAT.confirmRestoreTitle);
    expect(dialog()?.textContent).toContain(FORMAT.confirmRestoreBody);
    expect(reactProps(editor(container)).value).toBe(manual);
    onChange.mockClear();
    if (when === 'during confirmation') await act(async () => finish('Old file'));
    await click(findButton(dialog(), MESSAGES.en.inspector.cancel));
    if (when === 'after cancel') await act(async () => finish('Old file'));

    expect(reactProps(editor(container)).value).toBe(manual);
    expect(onChange).not.toHaveBeenCalled();
    expect(dialog()).toBeUndefined();
    if (when !== 'no file') {
      await dropMarkdown(container, async () => 'Fresh file');
      expect(reactProps(editor(container)).value).toBe('Fresh file');
      onChange.mockClear();
    }

    await click(findButton(container, FORMAT.restoreOriginal));
    await click(findButton(dialog(), FORMAT.restoreOriginal));

    expect(reactProps(editor(container)).value).toBe(ORIGINAL);
    expect(onChange).toHaveBeenCalledExactlyOnceWith(ORIGINAL);
    expect(dialog()).toBeUndefined();
  });

  test('ignores a late response while another workspace is formatting', async () => {
    const first = pendingFormat();
    const second = pendingFormat();
    const formatRfc = vi.fn<NonNullable<HarnessProps['formatRfc']>>()
      .mockReturnValueOnce(first.promise)
      .mockReturnValueOnce(second.promise);
    const nextDraft = '# A different workspace\n';
    const props = {
      initial: ORIGINAL,
      readiness: readiness(false),
      models: FORMAT_MODELS,
      formatRfc,
      workspaceId: 'workspace-a',
    };
    const { container, rerender } = await mountStep(props);

    await startFormat(container);
    const firstSignal = formatRfc.mock.calls[0][1];

    await rerender({ ...props, initial: nextDraft, workspaceId: 'workspace-b' });
    expect(firstSignal?.aborted).toBe(true);
    await startFormat(container);
    expect(formatRfc).toHaveBeenLastCalledWith({
      markdown: nextDraft, model_spec: formatOption('first-standard').spec, locale: 'en',
    }, expect.any(AbortSignal));

    await act(async () => first.resolve(FORMAT_RESULT));

    expect(findPreview(container)).toBeUndefined();
    expect(reactProps(editor(container)).value).toBe(nextDraft);
    expect(reactProps(findButton(container, FORMAT.start)).disabled).toBe(true);

    const nextPreview = `${nextDraft}\nWorkspace B preview.\n`;
    await act(async () => second.resolve({ ...FORMAT_RESULT, rfc_markdown: nextPreview }));
    await click(findButton(container, MESSAGES.en.guided.dock.viewRaw));
    expect(findPreview(container)?.textContent).toBe(nextPreview);
    expect(reactProps(editor(container)).value).toBe(nextDraft);
  });
});
