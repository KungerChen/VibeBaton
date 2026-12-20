import { act, createElement as h, Fragment, type ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import * as glossary from '../../data/glossary';
import { useGlossary } from '../../data/useGlossary';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, expect, test, vi } from 'vitest';
import { closeActiveOverlay, openExclusiveOverlay } from '../../lib/overlay';
import { TestDocument, TestElement, collectElements } from '../../testSupport/reactDom';
import { matchScopeText } from './matcher';
import { Term } from './Term';
import { TermHost } from './TermHost';
import { TermLensRoot } from './TermLensRoot';
import { markTermKnown, setTermLensOn } from './termStore';

let root: Root | undefined;
afterEach(() => {
  act(() => { root?.unmount(); });
  root = undefined;
  closeActiveOverlay();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

function mount() {
  const doc = new TestDocument();
  const values = new Map<string, string>();
  vi.stubGlobal('document', doc);
  vi.stubGlobal('window', Object.assign(new EventTarget(), { innerWidth: 375, innerHeight: 667,
    localStorage: { getItem: (k: string) => values.get(k) ?? null, setItem: (k: string, v: string) => values.set(k, v) } }));
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  const container = doc.createElement('div');
  doc.body.appendChild(container);
  root = createRoot(container as unknown as HTMLElement);
  return {
    doc,
    render: (children: ReactNode) => act(async () => { root!.render(children); }),
    marks: () => collectElements(doc.body, (el) => el.className === 'term-mark'),
    cards: () => collectElements(doc.body, (el) => el.getAttribute('data-term-popover') === 'card'),
  };
}

function click(el: TestElement) {
  act(() => { el.dispatchEvent(new Event('click', { bubbles: true, cancelable: true })); });
}

test('a cold card handles a rejected category and reuses the retry result', async () => {
  const ui = mount();
  const load = vi.spyOn(glossary, 'loadGlossaryCategory').mockRejectedValueOnce(new Error('offline'));
  await ui.render(h(Fragment, null, h(Term, { id: 'commit' }, 'Commit'), h(TermLensRoot)));
  expect(load).not.toHaveBeenCalled();
  click(ui.marks()[0]);
  expect(ui.cards()[0].textContent).toMatch(/Loading glossary|正在加载术语/);
  await act(async () => {});
  expect(ui.cards()[0].textContent).toMatch(/Could not load glossary|术语加载失败/);
  expect(load).toHaveBeenCalledWith('git');
  const retry = collectElements(ui.cards()[0], el => el.tagName === 'BUTTON')[0];
  click(retry);
  await act(async () => { await load.mock.results[1].value; });
  const content = ui.cards()[0].textContent;
  expect(content).toMatch(/In plain words|通俗解读/);
  act(() => closeActiveOverlay());
  click(ui.marks()[0]);
  expect(ui.cards()[0].textContent).toBe(content);
  expect(load).toHaveBeenCalledTimes(2);
});

test('preloading makes glossary available on the first static render', async () => {
  function Preview({ enabled = true }: { enabled?: boolean }) {
    const { entries, failed, retry } = useGlossary(enabled);
    return failed ? h('button', { onClick: retry }, 'retry') : entries?.length ?? 'loading';
  }
  const ui = mount();
  const load = vi.spyOn(glossary, 'loadGlossary').mockRejectedValueOnce(new Error('offline'));
  await ui.render(h(Preview, { enabled: false }));
  expect(load).not.toHaveBeenCalled();
  await ui.render(h(Preview));
  expect(ui.doc.body.textContent).toBe('retry');
  click(collectElements(ui.doc.body, el => el.tagName === 'BUTTON')[0]);
  expect(load).toHaveBeenCalledTimes(2);
  await act(async () => { await load.mock.results[1].value; });
  const entries = await glossary.loadGlossary();
  expect(ui.doc.body.textContent).toBe(String(entries.length));
  expect(renderToStaticMarkup(h(Preview))).toBe(String(entries.length));
});

test('fallback and dialog have independent allocations; removing the first occurrence promotes its duplicate', async () => {
  const ui = mount();
  const term = (id: string, name = id) => h(Term, { id, key: name }, name);
  const standalone = ['rfc', 'commit', 'gate', 'branch', 'merge', 'worktree', 'diff', 'plan-dag', 'regression'];
  const view = (first: boolean) => h(Fragment, null, first && term('rfc', 'first'), standalone.map((id) => term(id)),
    h('dialog', { open: true }, h(TermHost, null, term('rfc', 'dialog'))));
  await ui.render(view(true));
  expect(ui.marks().map((el) => el.textContent)).toEqual(['first', ...standalone.slice(1, 8), 'dialog']);
  await ui.render(view(false));
  expect(ui.marks().map((el) => el.textContent)).toEqual([...standalone.slice(0, 8), 'dialog']);
  act(() => markTermKnown('rfc'));
  expect(ui.marks().map((el) => el.textContent)).toEqual(standalone.slice(1));
});

test('a page card yields to another overlay, outside input, known words and the global switch', async () => {
  const ui = mount();
  const controlClick = vi.fn();
  await ui.render(h(Fragment, null, h(Term, { id: 'rfc' }, 'RFC'), h(Term, { id: 'commit' }, 'Commit'),
    h('button', { onClick: controlClick }, 'Outside'), h(TermLensRoot)));
  click(ui.marks()[0]);
  expect(ui.cards()).toHaveLength(1);
  act(() => openExclusiveOverlay('settings', () => {}));
  expect(ui.cards()).toHaveLength(0);
  click(ui.marks()[0]);
  const outside = collectElements(ui.doc.body, (el) => el.textContent === 'Outside' && el.tagName === 'BUTTON')[0];
  act(() => { outside.dispatchEvent(new Event('pointerdown', { bubbles: true })); });
  click(outside);
  expect(controlClick).toHaveBeenCalledOnce();
  expect(ui.cards()).toHaveLength(0);
  click(ui.marks()[0]);
  act(() => markTermKnown('rfc'));
  expect(ui.cards()).toHaveLength(0);
  click(ui.marks()[0]);
  act(() => setTermLensOn(false));
  expect(ui.cards()).toHaveLength(0);
  expect(ui.marks()).toHaveLength(0);
});

test('masking preserves fenced and double-backtick code, CRLFs and repeated overlapping phrases', () => {
  const prose = ['😀', '```ts', 'RFC and Commit', '```', '``some `Merge` here``',
    'file:///repo/branch/merge', 'src/foo+commit', '"./Unit Test/Plan DAG notes"', 'D:\\repo\\RFC.md', 'Merge Conflict then Merge Conflict. RFC.'].join('\r\n');
  const segments = matchScopeText(prose, 'en');
  expect(segments.map((part) => part.text).join('')).toBe(prose);
  expect(segments.filter((part) => part.termId).map((part) => part.text)).toEqual(['Merge Conflict', 'RFC']);
});
