import { act, createElement, useState, type ComponentProps } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, describe, expect, test, vi } from 'vitest';
import type { RfcCheckHint } from '../../../api/client';
import { MESSAGES } from '../../../i18n/messages';
import type { RfcReadinessResult } from '../../../types/graph';
import {
  appendMissingSections,
  buildFormatPrompt,
  RFC_TEMPLATE,
} from './rfcDraftTools';
import { droppedFileProblem, MAX_DROPPED_RFC_BYTES, RfcStep, type useRfcDraft } from './RfcStep';

const ACTIONS = MESSAGES.en.guided.pasteRfc.draftActions;
const PARTIAL_DRAFT = '## Goals\r\nShow invalid rows.  \r\n\r\n## 约束：\r\n\r\n## 非目标\r\n';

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

  test('keeps the format action disabled and explains why until M2', () => {
    const reason = 'Model formatting is wired in M2.';
    const html = renderToStaticMarkup(createElement(RfcStep, {
      rfc: draft(''), onChange: vi.fn(), formatDisabledReason: reason,
    }));

    expect(html).toMatch(new RegExp(`<button[^>]*disabled=""[^>]*>${ACTIONS.formatWithModel}</button>`));
    expect(html).toContain(reason);

    const defaultReason = renderToStaticMarkup(createElement(RfcStep, { rfc: draft(''), onChange: vi.fn() }));
    expect(defaultReason).toContain('Model formatting is currently unavailable.');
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

class TestNode {
  childNodes: TestNode[] = [];
  parentNode: TestNode | null = null;
  nodeValue: string | null = null;
  constructor(public nodeType: number, public nodeName: string, public ownerDocument: TestDocument) {}
  appendChild(node: TestNode) { node.parentNode?.removeChild(node); this.childNodes.push(node); node.parentNode = this; return node; }
  removeChild(node: TestNode) { this.childNodes.splice(this.childNodes.indexOf(node), 1); node.parentNode = null; return node; }
  insertBefore(node: TestNode, before: TestNode) {
    node.parentNode?.removeChild(node); this.childNodes.splice(this.childNodes.indexOf(before), 0, node); node.parentNode = this; return node;
  }
  get firstChild() { return this.childNodes[0] ?? null; }
  get textContent(): string { return this.nodeValue ?? this.childNodes.map((child) => child.textContent).join(''); }
  set textContent(value: string) {
    this.childNodes = [];
    this.nodeValue = this.nodeType === 3 ? value : null;
    if (this.nodeType !== 3 && value) this.appendChild(this.ownerDocument.createTextNode(value));
  }
  addEventListener() {}
  removeEventListener() {}
}

class TestElement extends TestNode {
  tagName: string;
  namespaceURI = 'http://www.w3.org/1999/xhtml';
  style: Record<string, string> = {};
  attributes: Record<string, string> = {};
  value = '';
  checked = false;
  selected = false;
  disabled = false;
  multiple = false;
  constructor(tag: string, document: TestDocument) { super(1, tag.toUpperCase(), document); this.tagName = this.nodeName; }
  setAttribute(name: string, value: string) { this.attributes[name] = String(value); }
  removeAttribute(name: string) { delete this.attributes[name]; }
  setAttributeNS(_namespace: string, name: string, value: string) { this.setAttribute(name, value); }
  focus() { this.ownerDocument.activeElement = this; }
  select() {}
}

class TestDocument {
  nodeType = 9;
  documentElement = new TestElement('html', this);
  body = new TestElement('body', this);
  activeElement: TestElement | null = this.body;
  createElement(tag: string) { return new TestElement(tag, this); }
  createElementNS(_namespace: string, tag: string) { return this.createElement(tag); }
  createTextNode(value: string) { const node = new TestNode(3, '#text', this); node.nodeValue = value; return node; }
  addEventListener() {}
  removeEventListener() {}
}

function reactProps(node: TestNode): Record<string, unknown> {
  const key = Object.keys(node).find((name) => name.startsWith('__reactProps$'));
  return key ? (node as unknown as Record<string, Record<string, unknown>>)[key] : {};
}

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
  onChange?(next: string): void;
};

/** Keeps the RFC draft controlled so two append clicks see the first click's output. */
function Harness({ initial, readiness: checkedReadiness, onChange, ...rest }: HarnessProps) {
  const [markdown, setMarkdown] = useState(initial);
  return createElement(RfcStep, {
    ...rest,
    rfc: draft(markdown, { readiness: checkedReadiness }),
    onChange: (next) => { onChange?.(next); setMarkdown(next); },
  });
}

let root: Root | undefined;

async function mount(props: HarnessProps) {
  const document = new TestDocument();
  vi.stubGlobal('document', document);
  vi.stubGlobal('window', { document, HTMLIFrameElement: class {} });
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  const container = document.createElement('div');
  root = createRoot(container as unknown as HTMLElement);
  await act(async () => { root!.render(createElement(Harness, props)); });
  return container;
}

function findButton(container: TestNode, label: string): TestNode {
  const node = findNode(container, (candidate) => candidate.nodeName === 'BUTTON' && candidate.textContent.trim() === label);
  expect(node, `expected button: ${label}`).toBeDefined();
  return node!;
}

function findTextarea(container: TestNode, className: string): TestNode | undefined {
  return findNode(container, (node, props) => node.nodeName === 'TEXTAREA' && typeof props.className === 'string'
    && props.className.split(' ').includes(className));
}

async function click(node: TestNode) {
  const onClick = reactProps(node).onClick as (() => void) | undefined;
  expect(onClick).toBeTypeOf('function');
  expect(reactProps(node).disabled).not.toBe(true);
  await act(async () => onClick!());
}

afterEach(async () => {
  if (root) await act(async () => { root!.unmount(); });
  root = undefined;
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe('draft actions while editing', () => {
  test.each(['en', 'zh'] as const)('fills the empty draft with the complete %s template', async (locale) => {
    const onChange = vi.fn();
    const container = await mount({ initial: '', locale, onChange });

    await click(findButton(container, MESSAGES[locale].guided.pasteRfc.draftActions.fillTemplate));

    expect(onChange).toHaveBeenCalledExactlyOnceWith(RFC_TEMPLATE[locale]);
    expect(reactProps(findTextarea(container, 'rfc-step__markdown')!).value).toBe(RFC_TEMPLATE[locale]);
  });

  test('append keeps the original verbatim, remains idempotent, and notes empty headings once', async () => {
    const onChange = vi.fn();
    const container = await mount({ initial: PARTIAL_DRAFT, readiness: readiness(false), onChange });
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
    const container = await mount({ initial: PARTIAL_DRAFT, readiness: readiness(false) });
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
    const container = await mount({ initial: PARTIAL_DRAFT, readiness: readiness(false), hints });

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
    const container = await mount({ initial: PARTIAL_DRAFT, readiness: readiness(false), hints: null });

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
    const container = await mount({ initial: PARTIAL_DRAFT, readiness: readiness(false), hints: null });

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
    const container = await mount({ initial: PARTIAL_DRAFT, readiness: readiness(false), onCarryDraft });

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
    const container = await mount({ initial: '', hints: null });
    const copyPrompt = findButton(container, ACTIONS.copyFormattingPrompt);

    await click(copyPrompt);
    await click(copyPrompt);
    await act(async () => rejectFirst(new Error('denied')));

    expect(writeText).toHaveBeenCalledTimes(2);
    expect(Boolean(findTextarea(container, 'rfc-step__fallback-text'))).toBe(false);
  });

  test('no draft action performs a network or model call', async () => {
    const fetch = vi.fn();
    const writeText = vi.fn(async (_text: string) => {});
    vi.stubGlobal('fetch', fetch);
    vi.stubGlobal('navigator', { clipboard: { writeText } });
    const container = await mount({ initial: '', readiness: readiness(false), hints: null, onCarryDraft: vi.fn() });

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
