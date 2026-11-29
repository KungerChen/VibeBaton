import { act, createElement as h, Fragment, type ReactNode } from 'react';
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
