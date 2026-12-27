/** Red-first contract tests for Phase 4 Milestone 3: Term Lens (AC 8-11). */
import { act, createElement, Fragment } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, assert, describe, expect, test, vi } from 'vitest';
import { loadGlossary, GLOSSARY_INDEX_BY_ID, searchGlossary } from '../../data/glossary';
import { I18nProvider } from '../../i18n';
import { TestDocument, TestElement, TestNode, collectElements, propsOf } from '../../testSupport/reactDom';
import { stripInlineMarkdown } from '../ui/MarkdownView';
import { Term } from './Term';
import { TermHost, TermHostProvider, useTermRegistry } from './TermHost';
import { TermLensRoot } from './TermLensRoot';
import { TermScope } from './TermScope';
import { allocateMarks } from './allocate';
import { FORBIDDEN_TERM_SELECTOR, isInsideForbiddenZone, matchScopeText } from './matcher';
import { placePopover } from './placement';
import { termCardContent } from './termContent';
import {
  getKnownTermIds,
  isTermLensOn,
  markTermKnown,
  resetKnownTerms,
  setTermLensOn,
  toggleTermLens,
} from './termStore';

const entries = await loadGlossary();
const byId = new Map(entries.map(entry => [entry.id, entry]));

type ListenerEntry = {
  listener: EventListenerOrEventListenerObject;
  capture: boolean;
};

type RectBox = {
  left: number;
  top: number;
  right: number;
  bottom: number;
  width: number;
  height: number;
  x: number;
  y: number;
  toJSON(): RectBox;
};

function makeRect(left = 100, top = 100, width = 60, height = 20): RectBox {
  const rect: RectBox = {
    left,
    top,
    right: left + width,
    bottom: top + height,
    width,
    height,
    x: left,
    y: top,
    toJSON() {
      return rect;
    },
  };
  return rect;
}

function toCamelDatasetKey(attr: string): string {
  return attr
    .slice(5)
    .replace(/-([a-z])/g, (_, ch: string) => ch.toUpperCase());
}

function matchesCompoundSelector(el: TestElement, compound: string): boolean {
  const trimmed = compound.trim();
  if (!trimmed) return false;

  const notSelectors: string[] = [];
  const withoutNot = trimmed.replace(/:not\(([^)]+)\)/g, (_, inner: string) => {
    notSelectors.push(inner.trim());
    return '';
  });

  // Split a simple/compound selector like `dialog[open][data-term-host="true"].foo`
  const attrPattern = /\[([^\]=]+)(?:=(?:"([^"]*)"|'([^']*)'|([^\]]*)))?\]/g;
  const attrs: { name: string; value?: string }[] = [];
  const rest = withoutNot.replace(attrPattern, (_, name: string, dq?: string, sq?: string, bare?: string) => {
    attrs.push({ name: name.trim(), value: dq ?? sq ?? bare });
    return '';
  });

  const classes: string[] = [];
  const ids: string[] = [];
  const tagPart = rest
    .replace(/\.([A-Za-z0-9_-]+)/g, (_, cls: string) => {
      classes.push(cls);
      return '';
    })
    .replace(/#([A-Za-z0-9_-]+)/g, (_, id: string) => {
      ids.push(id);
      return '';
    })
    .trim();

  if (tagPart && tagPart !== '*' && el.tagName !== tagPart.toUpperCase()) return false;
  for (const id of ids) {
    if (el.attributes.id !== id) return false;
  }
  const classList = (el.attributes.class ?? '').split(/\s+/).filter(Boolean);
  for (const cls of classes) {
    if (!classList.includes(cls)) return false;
  }
  for (const { name, value } of attrs) {
    if (name === 'open') {
      if (!el.open && !('open' in el.attributes)) return false;
      continue;
    }
    if (name === 'disabled') {
      if (!el.disabled && !('disabled' in el.attributes)) return false;
      continue;
    }
    if (!(name in el.attributes)) return false;
    if (value !== undefined && el.attributes[name] !== value) return false;
  }
  for (const neg of notSelectors) {
    if (matchesCompoundSelector(el, neg)) return false;
  }
  return true;
}

function matchesSelector(el: TestElement, selector: string): boolean {
  return selector.split(',').some((part) => {
    const tokens = part.trim().split(/\s+/).filter(Boolean);
    if (tokens.length === 0) return false;
    if (tokens.length === 1) return matchesCompoundSelector(el, tokens[0]);
    // Support descendant combinator (`a b`) from right to left.
    if (!matchesCompoundSelector(el, tokens[tokens.length - 1])) return false;
    let cur: TestNode | null = el.parentNode;
    let idx = tokens.length - 2;
    while (cur instanceof TestElement && idx >= 0) {
      if (matchesCompoundSelector(cur, tokens[idx])) idx -= 1;
      cur = cur.parentNode;
    }
    return idx < 0;
  });
}

class ListenerRegistry {
  private map = new Map<string, ListenerEntry[]>();

  add(type: string, listener: EventListenerOrEventListenerObject | null, options?: boolean | AddEventListenerOptions) {
    if (!listener) return;
    const capture = typeof options === 'boolean' ? options : Boolean(options?.capture);
    const list = this.map.get(type) ?? [];
    if (!list.some((item) => item.listener === listener && item.capture === capture)) {
      list.push({ listener, capture });
      this.map.set(type, list);
    }
  }

  remove(type: string, listener: EventListenerOrEventListenerObject | null, options?: boolean | EventListenerOptions) {
    if (!listener) return;
    const capture = typeof options === 'boolean' ? options : Boolean(options?.capture);
    const list = this.map.get(type);
    if (!list) return;
    this.map.set(
      type,
      list.filter((item) => !(item.listener === listener && item.capture === capture)),
    );
  }

  invoke(type: string, event: Event, capture: boolean) {
    const list = [...(this.map.get(type) ?? [])];
    for (const entry of list) {
      if (entry.capture !== capture) continue;
      if (typeof entry.listener === 'function') entry.listener(event);
      else entry.listener.handleEvent(event);
    }
  }
}

class LensTestElement extends TestElement {
  private registry = new ListenerRegistry();
  private rectBox: RectBox = makeRect();

  get className(): string {
    return this.attributes.class ?? '';
  }

  set className(value: string) {
    this.attributes.class = value;
  }

  get id(): string {
    return this.attributes.id ?? '';
  }

  set id(value: string) {
    this.attributes.id = value;
  }

  get classList() {
    const tokens = () => (this.attributes.class ?? '').split(/\s+/).filter(Boolean);
    return {
      contains: (name: string) => tokens().includes(name),
      add: (...names: string[]) => {
        const next = new Set([...tokens(), ...names]);
        this.attributes.class = [...next].join(' ');
      },
      remove: (...names: string[]) => {
        const removeSet = new Set(names);
        this.attributes.class = tokens().filter((t) => !removeSet.has(t)).join(' ');
      },
    };
  }

  get isConnected(): boolean {
    let cur: TestNode | null = this;
    while (cur) {
      if (cur === this.ownerDocument || cur === this.ownerDocument.body || cur === this.ownerDocument.documentElement) {
        return true;
      }
      cur = cur.parentNode;
    }
    return false;
  }

  override setAttribute(name: string, value: string) {
    super.setAttribute(name, value);
    if (name.startsWith('data-')) this.dataset[toCamelDatasetKey(name)] = String(value);
    if (name === 'open') this.open = true;
    (this.ownerDocument as LensTestDocument).notifyAttributeMutation?.(this, name);
  }

  override removeAttribute(name: string) {
    super.removeAttribute(name);
    if (name.startsWith('data-')) delete this.dataset[toCamelDatasetKey(name)];
    if (name === 'open') this.open = false;
    (this.ownerDocument as LensTestDocument).notifyAttributeMutation?.(this, name);
  }

  getAttribute(name: string): string | null {
    return name in this.attributes ? this.attributes[name] : null;
  }

  hasAttribute(name: string): boolean {
    return name in this.attributes;
  }

  contains(other: TestNode | null): boolean {
    let cur: TestNode | null = other;
    while (cur) {
      if (cur === this) return true;
      cur = cur.parentNode;
    }
    return false;
  }

  getRootNode(): TestNode {
    let cur: TestNode = this;
    while (cur.parentNode) cur = cur.parentNode;
    if (cur === this.ownerDocument.body || cur === this.ownerDocument.documentElement) {
      return this.ownerDocument;
    }
    return cur;
  }

  matches(selector: string): boolean {
    return matchesSelector(this, selector);
  }

  override closest(selector: string): LensTestElement | null {
    let cur: TestNode | null = this;
    while (cur instanceof LensTestElement) {
      if (cur.matches(selector)) return cur;
      cur = cur.parentNode;
    }
    return null;
  }

  querySelectorAll(selector: string): LensTestElement[] {
    return collectElements(this, (el) => el !== this && matchesSelector(el, selector)) as LensTestElement[];
  }

  querySelector(selector: string): LensTestElement | null {
    return this.querySelectorAll(selector)[0] ?? null;
  }

  setRect(rect: RectBox) {
    this.rectBox = rect;
  }

  getBoundingClientRect(): RectBox {
    return this.rectBox;
  }

  override addEventListener(
    type: string,
    listener: EventListenerOrEventListenerObject | null,
    options?: boolean | AddEventListenerOptions,
  ) {
    this.registry.add(type, listener, options);
  }

  override removeEventListener(
    type: string,
    listener: EventListenerOrEventListenerObject | null,
    options?: boolean | EventListenerOptions,
  ) {
    this.registry.remove(type, listener, options);
  }

  invokeListeners(type: string, event: Event, capture: boolean) {
    this.registry.invoke(type, event, capture);
  }

  dispatchEvent(event: Event): boolean {
    return dispatchDomEvent(this, event);
  }
}

class LensTestDocument extends TestDocument {
  private registry = new ListenerRegistry();
  private mutationObservers = new Set<{
    target: TestNode;
    filter?: string[];
    callback: MutationCallback;
  }>();
  override documentElement: LensTestElement = new LensTestElement('html', this);
  override body: LensTestElement = new LensTestElement('body', this);

  registerMutationObserver(entry: { target: TestNode; filter?: string[]; callback: MutationCallback }) {
    this.mutationObservers.add(entry);
  }

  unregisterMutationObserver(entry: { target: TestNode; filter?: string[]; callback: MutationCallback }) {
    this.mutationObservers.delete(entry);
  }

  notifyAttributeMutation(target: LensTestElement, attrName: string) {
    for (const entry of this.mutationObservers) {
      if (entry.filter && !entry.filter.includes(attrName)) continue;
      if (entry.target === target || (entry.target instanceof LensTestElement && entry.target.contains(target))) {
        entry.callback([], {} as MutationObserver);
      }
    }
  }

  constructor() {
    super();
    this.activeElement = this.body;
    this.documentElement.appendChild(this.body);
  }

  override createElement(tag: string) {
    return new LensTestElement(tag, this);
  }

  override addEventListener(
    type: string,
    listener: EventListenerOrEventListenerObject | null,
    options?: boolean | AddEventListenerOptions,
  ) {
    this.registry.add(type, listener, options);
  }

  override removeEventListener(
    type: string,
    listener: EventListenerOrEventListenerObject | null,
    options?: boolean | EventListenerOptions,
  ) {
    this.registry.remove(type, listener, options);
  }

  invokeListeners(type: string, event: Event, capture: boolean) {
    this.registry.invoke(type, event, capture);
  }

  dispatchEvent(event: Event): boolean {
    return dispatchDomEvent(this, event);
  }

  querySelectorAll(selector: string): LensTestElement[] {
    return this.documentElement.querySelectorAll(selector);
  }

  querySelector(selector: string): LensTestElement | null {
    return this.documentElement.querySelector(selector);
  }

  getElementById(id: string): LensTestElement | null {
    return this.querySelector(`[id="${id}"]`);
  }

  contains(other: TestNode | null): boolean {
    return this.documentElement.contains(other);
  }
}

type DomEventTarget = LensTestElement | LensTestDocument;

function dispatchDomEvent(target: DomEventTarget, event: Event): boolean {
  const path: DomEventTarget[] = [target];
  if (target instanceof LensTestElement) {
    let cur: TestNode | null = target.parentNode;
    while (cur) {
      if (cur instanceof LensTestElement) path.push(cur);
      cur = cur.parentNode;
    }
    if (target.isConnected || path[path.length - 1] === target.ownerDocument.body) {
      path.push(target.ownerDocument as LensTestDocument);
    }
  }

  let propagationStopped = false;
  const origStop = event.stopPropagation.bind(event);
  Object.defineProperty(event, 'target', { value: target, configurable: true });
  Object.defineProperty(event, 'composedPath', { value: () => [...path], configurable: true });
  Object.defineProperty(event, 'stopPropagation', {
    value: () => {
      propagationStopped = true;
      origStop();
    },
    configurable: true,
  });
  Object.defineProperty(event, 'propagationStopped', {
    get: () => propagationStopped,
    configurable: true,
  });

  // Capture phase: root -> target
  for (let i = path.length - 1; i >= 0 && !propagationStopped; i -= 1) {
    const node = path[i];
    Object.defineProperty(event, 'currentTarget', { value: node, configurable: true });
    node.invokeListeners(event.type, event, true);
  }

  // Bubble phase: target -> root
  if (!propagationStopped) {
    Object.defineProperty(event, 'currentTarget', { value: target, configurable: true });
    target.invokeListeners(event.type, event, false);
  }
  if (event.bubbles) {
    for (let i = 1; i < path.length && !propagationStopped; i += 1) {
      const node = path[i];
      Object.defineProperty(event, 'currentTarget', { value: node, configurable: true });
      node.invokeListeners(event.type, event, false);
    }
  }

  return !event.defaultPrevented;
}

function makeDomEvent(type: string, extra: Record<string, unknown> = {}): Event & { propagationStopped?: boolean } {
  const event = new Event(type, { bubbles: true, cancelable: true });
  return Object.assign(event, extra);
}

describe('Term Lens contract (Phase 4 Milestone 3)', () => {
  let doc: LensTestDocument;
  let container: LensTestElement;
  let root: Root | null = null;
  let storageMap: Map<string, string>;
  let storage: Pick<Storage, 'getItem' | 'setItem' | 'removeItem' | 'clear'>;

  function setupDom(options: { emptyStorage?: boolean; locale?: 'en' | 'zh'; width?: number; height?: number } = {}) {
    doc = new LensTestDocument();
    storageMap = new Map<string, string>();
    if (!options.emptyStorage && options.locale) {
      storageMap.set('vibebaton.locale', options.locale);
    }
    storage = {
      getItem: (key: string) => storageMap.get(key) ?? null,
      setItem: (key: string, value: string) => {
        storageMap.set(key, String(value));
      },
      removeItem: (key: string) => {
        storageMap.delete(key);
      },
      clear: () => {
        storageMap.clear();
      },
    };
    const win = Object.assign(new EventTarget(), {
      localStorage: storage,
      document: doc,
      innerWidth: options.width ?? 1440,
      innerHeight: options.height ?? 800,
      requestAnimationFrame: (cb: FrameRequestCallback) => setTimeout(() => cb(performance.now()), 0),
      cancelAnimationFrame: (id: number) => clearTimeout(id),
    });

    class TestMutationObserver {
      private entry: { target: TestNode; filter?: string[]; callback: MutationCallback } | null = null;
      constructor(private callback: MutationCallback) {}
      observe(target: Node, options?: MutationObserverInit) {
        this.disconnect();
        this.entry = {
          target: target as unknown as TestNode,
          filter: options?.attributeFilter,
          callback: this.callback,
        };
        doc.registerMutationObserver(this.entry);
      }
      disconnect() {
        if (this.entry) {
          doc.unregisterMutationObserver(this.entry);
          this.entry = null;
        }
      }
      takeRecords(): MutationRecord[] {
        return [];
      }
    }

    vi.stubGlobal('window', win);
    vi.stubGlobal('localStorage', storage);
    vi.stubGlobal('document', doc);
    vi.stubGlobal('MutationObserver', TestMutationObserver);
    vi.stubGlobal('Node', TestNode);
    vi.stubGlobal('Element', LensTestElement);
    vi.stubGlobal('HTMLElement', LensTestElement);
    vi.stubGlobal('HTMLDialogElement', LensTestElement);
    vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);

    container = doc.createElement('div');
    doc.body.appendChild(container);
    root = createRoot(container as unknown as HTMLElement);
  }

  async function renderTree(node: ReturnType<typeof createElement>) {
    await act(async () => {
      root!.render(createElement(I18nProvider, { children: node }));
    });
  }

  function findMarks(scope: TestElement = container): LensTestElement[] {
    return collectElements(scope, (el) => el.attributes['data-term-id'] !== undefined) as LensTestElement[];
  }

  async function fireEvent(target: DomEventTarget, type: string, extra: Record<string, unknown> = {}) {
    const ev = makeDomEvent(type, extra);
    await act(async () => {
      target.dispatchEvent(ev);
    });
    return ev;
  }

  async function clickInteractiveButton(btn: LensTestElement) {
    const reactOnClick = propsOf(btn).onClick;
    if (typeof reactOnClick === 'function') {
      await act(async () => {
        (reactOnClick as (e: unknown) => void)({
          preventDefault() {},
          stopPropagation() {},
          currentTarget: btn,
          target: btn,
        });
      });
    } else {
      await fireEvent(btn, 'click', { pointerType: 'mouse' });
    }
  }

  afterEach(async () => {
    if (root) {
      await act(async () => {
        root?.unmount();
      });
      root = null;
    }
    if (typeof window !== 'undefined' && window.localStorage) {
      resetKnownTerms();
      setTermLensOn(true);
    }
    vi.useRealTimers();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  // 1. Store & Off state (AC 8)
  test('AC 8: new user starts with Term Lens on, toggling persists, and off removes all marks while glossary search still works', async () => {
    setupDom({ emptyStorage: true });

    expect(isTermLensOn()).toBe(true);
    expect(storage.getItem('vibebaton.termLens')).toBeNull();

    setTermLensOn(false);
    expect(isTermLensOn()).toBe(false);
    expect(storage.getItem('vibebaton.termLens')).toBe('off');

    toggleTermLens();
    expect(isTermLensOn()).toBe(true);
    expect(storage.getItem('vibebaton.termLens')).toBe('on');

    setTermLensOn(false);
    await renderTree(
      createElement(TermHost, {
        children: createElement(
          Fragment,
          null,
          createElement(Term, { id: 'rfc' }, 'RFC'),
          ' — ',
          createElement(TermScope, { text: 'The Plan DAG comes from the RFC.' }),
        ),
      }),
    );

    expect(findMarks()).toHaveLength(0);
    expect(collectElements(container, (el) => (el.attributes.class ?? '').split(/\s+/).includes('term-mark'))).toHaveLength(0);
    expect(container.textContent).toContain('RFC');
    expect(container.textContent).toContain('The Plan DAG comes from the RFC.');

    expect(searchGlossary(entries, 'rfc', 'en').map((e) => e.id)).toContain('rfc');
    expect(searchGlossary(entries, '任务地图', 'zh').map((e) => e.id)).toContain('plan-dag');

    const enCard = termCardContent(byId.get('rfc'), 'en');
    const zhCard = termCardContent(byId.get('rfc'), 'zh');
    expect(enCard).toMatchObject({ id: 'rfc', term: 'RFC' });
    expect(enCard?.plain.length).toBeGreaterThan(0);
    expect(enCard?.pro.length).toBeGreaterThan(0);
    expect(enCard?.related.length).toBeGreaterThan(0);
    expect(zhCard?.oneLiner).toMatch(/\p{Script=Han}/u);
    expect(termCardContent(byId.get('no-such-term'), 'en')).toBeNull();
  });

  // 2. Known words & Reset (AC 9)
  test('AC 9: markTermKnown hides that term everywhere immediately and resetKnownTerms brings it back', async () => {
    setupDom();

    await renderTree(
      createElement(TermHost, {
        children: createElement(
          Fragment,
          null,
          createElement(Term, { id: 'rfc' }, 'RFC'),
          ' ',
          createElement(Term, { id: 'commit' }, 'Commit'),
        ),
      }),
    );

    expect(findMarks().map((el) => el.attributes['data-term-id'])).toEqual(['rfc', 'commit']);

    await act(async () => {
      markTermKnown('rfc');
    });

    expect(getKnownTermIds()).toContain('rfc');
    expect(JSON.parse(storage.getItem('vibebaton.termLens.known') ?? '[]')).toContain('rfc');
    expect(findMarks().map((el) => el.attributes['data-term-id'])).toEqual(['commit']);
    expect(container.textContent).toContain('RFC');

    await act(async () => {
      resetKnownTerms();
    });

    expect(getKnownTermIds()).toEqual([]);
    expect(findMarks().map((el) => el.attributes['data-term-id'])).toEqual(['rfc', 'commit']);
  });

  // 3. Deduplication & Cap of 8 with stage priority (AC 9)
  test('AC 9: allocateMarks deduplicates by earliest order, filters known/off, and caps at 8 prioritizing stageTerms then explicit', () => {
    const candidates = [
      { key: 'k-rfc-1', termId: 'rfc', order: 1, explicit: false },
      { key: 'k-rfc-2', termId: 'rfc', order: 5, explicit: true },
      { key: 'k-known', termId: 'commit', order: 0, explicit: true },
      { key: 'k-auto-0', termId: 'branch', order: 0, explicit: false },
      { key: 'k-auto-1', termId: 'merge', order: 1, explicit: false },
      { key: 'k-auto-2', termId: 'worktree', order: 2, explicit: false },
      { key: 'k-auto-3', termId: 'rebase', order: 3, explicit: false },
      { key: 'k-auto-4', termId: 'diff', order: 4, explicit: false },
      { key: 'k-exp-6', termId: 'plan-dag', order: 6, explicit: true },
      { key: 'k-exp-7', termId: 'milestone', order: 7, explicit: true },
      { key: 'k-exp-8', termId: 'gate', order: 8, explicit: true },
      { key: 'k-exp-9', termId: 'preset', order: 9, explicit: true },
      { key: 'k-stage-1', termId: 'sign-off', order: 10, explicit: false },
      { key: 'k-stage-2', termId: 'rollback', order: 11, explicit: false },
    ];

    expect(
      allocateMarks({
        candidates,
        lensOn: false,
        knownTermIds: [],
        stageTerms: ['sign-off', 'rollback'],
      }).size,
    ).toBe(0);

    const chosen = allocateMarks({
      candidates,
      lensOn: true,
      knownTermIds: ['commit'],
      stageTerms: ['sign-off', 'rollback'],
    });

    expect(chosen.size).toBe(8);
    expect(chosen.has('k-known')).toBe(false);
    // Earliest occurrence of 'rfc' wins over later duplicate.
    expect(chosen.has('k-rfc-1')).toBe(true);
    expect(chosen.has('k-rfc-2')).toBe(false);
    // Stage terms always win even with late order and explicit: false.
    expect(chosen.has('k-stage-1')).toBe(true);
    expect(chosen.has('k-stage-2')).toBe(true);
    // All 4 remaining explicit: true terms win over auto terms.
    expect(chosen.has('k-exp-6')).toBe(true);
    expect(chosen.has('k-exp-7')).toBe(true);
    expect(chosen.has('k-exp-8')).toBe(true);
    expect(chosen.has('k-exp-9')).toBe(true);
    // Remaining 2 slots go to earliest non-stage explicit: false terms (order 0 and 1: branch, rfc-1 or merge).
    expect(chosen.has('k-auto-0')).toBe(true);
    expect(chosen.has('k-auto-2')).toBe(false);
    expect(chosen.has('k-auto-3')).toBe(false);
    expect(chosen.has('k-auto-4')).toBe(false);
  });

  test('AC 9: mounted TermHost with >10 distinct unknown terms caps at 8 unique marks and prioritizes stageTerms', async () => {
    setupDom();

    await renderTree(
      createElement(TermHost, {
        stageTerms: ['sign-off', 'rollback'],
        children: createElement(
          'div',
          null,
          createElement(Term, { id: 'rfc' }, 'RFC'),
          ' ',
          createElement(Term, { id: 'rfc' }, 'RFC again'),
          ' ',
          createElement(Term, { id: 'plan-dag' }, 'Plan DAG'),
          ' ',
          createElement(Term, { id: 'milestone' }, 'Milestone'),
          ' ',
          createElement(Term, { id: 'gate' }, 'Gate'),
          ' ',
          createElement(Term, { id: 'commit' }, 'Commit'),
          ' ',
          createElement(Term, { id: 'branch' }, 'Branch'),
          ' ',
          createElement(Term, { id: 'worktree' }, 'Worktree'),
          ' ',
          createElement(Term, { id: 'preset' }, 'Preset'),
          ' ',
          createElement(Term, { id: 'lineup' }, 'Lineup'),
          ' ',
          createElement(TermScope, { text: 'Check Merge Conflict and Acceptance Criteria.' }),
          ' ',
          createElement(Term, { id: 'sign-off' }, 'Sign-Off'),
          ' ',
          createElement(Term, { id: 'rollback' }, 'Rollback'),
        ),
      }),
    );

    const marks = findMarks();
    const ids = marks.map((el) => el.attributes['data-term-id']);
    expect(marks.length).toBeLessThanOrEqual(8);
    expect(marks.length).toBe(8);
    expect(new Set(ids).size).toBe(ids.length);
    expect(ids).toContain('sign-off');
    expect(ids).toContain('rollback');
  });

  // 4. Controlled matcher & Glossary autoMatch invariants (AC 10)
  test('AC 10: glossary autoMatch flags unambiguous technical terms and never flags ambiguous everyday words', () => {
    for (const id of ['rfc', 'plan-dag', 'milestone', 'commit', 'merge-conflict', 'acceptance-criteria']) {
      const entry = GLOSSARY_INDEX_BY_ID[id]!;
      expect(entry, `missing glossary entry ${id}`).toBeDefined();
      expect(entry.autoMatch, `${id} should have autoMatch: true`).toBe(true);
    }

    for (const id of ['build', 'model', 'log', 'tag', 'push', 'pull', 'switch', 'request', 'api', 'token', '404', '500']) {
      const entry = GLOSSARY_INDEX_BY_ID[id]!;
      expect(entry, `missing glossary entry ${id}`).toBeDefined();
      expect(Boolean(entry.autoMatch), `${id} must NOT have autoMatch: true`).toBe(false);
    }
  });

  test('AC 10: matchScopeText matches flagged Latin plurals, longer overlaps, >=3 char ZH aliases, and masks code/URLs/paths/SHAs', () => {
    // Ignores unflagged glossary entries
    const unflagged = 'Send a REST API request with JSON token 404';
    expect(matchScopeText(unflagged, 'en').filter((s) => s.termId !== null)).toEqual([]);

    // Word boundaries & English plurals
    const plurals = 'Two RFCs and Commits';
    const pluralHits = matchScopeText(plurals, 'en').filter((s) => s.termId !== null);
    expect(pluralHits.map((s) => s.termId)).toEqual(['rfc', 'commit']);
    expect(pluralHits.map((s) => s.text)).toEqual(['RFCs', 'Commits']);

    expect(matchScopeText('recommit rfc.md foo_commit re-commit', 'en').filter((s) => s.termId !== null)).toEqual([]);
    expect(matchScopeText('Update the RFC.', 'en').filter((s) => s.termId !== null)).toEqual([
      { text: 'RFC', termId: 'rfc' },
    ]);

    // Prefers longer matches over shorter overlapping ones
    const overlap = 'The Plan DAG';
    const overlapHits = matchScopeText(overlap, 'en').filter((s) => s.termId !== null);
    expect(overlapHits).toEqual([{ text: 'Plan DAG', termId: 'plan-dag' }]);

    // Reviewed Chinese aliases >= 3 chars; never 1-2 char Chinese words
    const zhHits = matchScopeText('检查验收标准与合并冲突', 'zh').filter((s) => s.termId !== null);
    expect(zhHits.map((s) => s.termId)).toEqual(['acceptance-criteria', 'merge-conflict']);
    expect(matchScopeText('查看任务地图', 'zh').filter((s) => s.termId !== null).map((s) => s.termId)).toEqual([
      'plan-dag',
    ]);
    expect(matchScopeText('提交分支合并回滚重构', 'zh').filter((s) => s.termId !== null)).toEqual([]);

    // Masks inline backtick code, URLs, file paths (/ or \), and 7-40 hex git SHAs
    const masked =
      'See `RFC` at src/rfc/commit.py or docs\\rfc\\plan.md or https://example.com/commit and SHA deadbeef12 and 0123456789abcdef0123456789abcdef01234567';
    const maskedSegments = matchScopeText(masked, 'en');
    expect(maskedSegments.map((s) => s.text).join('')).toBe(masked);
    expect(maskedSegments.filter((s) => s.termId !== null)).toEqual([]);
  });

  // 5. Forbidden DOM zones & No title attribute (AC 10, 11)
  test('AC 10, 11: Term and TermScope stay unmarked inside forbidden zones and marks never carry title', async () => {
    setupDom();

    expect(typeof FORBIDDEN_TERM_SELECTOR).toBe('string');
    expect(FORBIDDEN_TERM_SELECTOR.length).toBeGreaterThan(0);

    // Direct isInsideForbiddenZone verification across all 10 forbidden zones
    const forbiddenChecks: Array<() => LensTestElement> = [
      () => doc.createElement('button'),
      () => doc.createElement('a'),
      () => doc.createElement('input'),
      () => doc.createElement('textarea'),
      () => doc.createElement('select'),
      () => {
        const el = doc.createElement('div');
        el.setAttribute('role', 'tab');
        return el;
      },
      () => doc.createElement('pre'),
      () => doc.createElement('code'),
      () => {
        const el = doc.createElement('div');
        el.setAttribute('class', 'react-flow__node');
        return el;
      },
      () => {
        const el = doc.createElement('div');
        el.setAttribute('data-term-skip', 'true');
        return el;
      },
    ];

    for (const makeZone of forbiddenChecks) {
      const zone = makeZone();
      const child = doc.createElement('span');
      zone.appendChild(child);
      expect(isInsideForbiddenZone(zone as unknown as Element)).toBe(true);
      expect(isInsideForbiddenZone(child as unknown as Element)).toBe(true);
    }

    const safeP = doc.createElement('p');
    const safeSpan = doc.createElement('span');
    safeP.appendChild(safeSpan);
    expect(isInsideForbiddenZone(safeSpan as unknown as Element)).toBe(false);

    // Mounted interactive/code/canvas/skip zones render plain text with zero marks
    await renderTree(
      createElement(TermHost, {
        children: createElement(
          'div',
          null,
          createElement('button', { type: 'button' }, createElement(Term, { id: 'rfc' }, 'RFC')),
          createElement('a', { href: '#rfc' }, createElement(Term, { id: 'rfc' }, 'RFC')),
          createElement('div', { role: 'tab' }, createElement(Term, { id: 'rfc' }, 'RFC')),
          createElement('pre', null, createElement(Term, { id: 'rfc' }, 'RFC')),
          createElement('code', null, createElement(Term, { id: 'rfc' }, 'RFC')),
          createElement('div', { className: 'react-flow__node' }, createElement(TermScope, { text: 'Plan DAG and RFC' })),
          createElement('div', { 'data-term-skip': 'true' }, createElement(Term, { id: 'rfc' }, 'RFC')),
          createElement('p', { className: 'allowed-prose' }, createElement(Term, { id: 'commit', title: 'legacy' } as { id: string }, 'Commit')),
        ),
      }),
    );

    const marks = findMarks();
    expect(marks).toHaveLength(1);
    const mark = marks[0];
    expect(mark.attributes['data-term-id']).toBe('commit');
    expect(mark.attributes.title).toBeUndefined();
    expect(mark.attributes.tabindex).toBe('0');
    expect((mark.attributes.class ?? '').split(/\s+/)).toContain('term-mark');
  });

  // 6. Viewport edge flipping & Dialog host portal (AC 11)
  test('AC 11: placePopover places below-start, flips at bottom and right edges, and clamps inside 375px viewport', () => {
    const normal = placePopover(
      { left: 120, top: 100, right: 180, bottom: 120 },
      { width: 280, height: 180 },
      { width: 1440, height: 800 },
    );
    expect(normal.side).toBe('bottom');
    expect(normal.align).toBe('start');
    expect(normal.top).toBeGreaterThanOrEqual(120);
    expect(normal.left).toBeGreaterThanOrEqual(8);

    const bottomEdge = placePopover(
      { left: 120, top: 758, right: 180, bottom: 780 },
      { width: 280, height: 180 },
      { width: 1440, height: 800 },
    );
    expect(bottomEdge.side).toBe('top');
    expect(bottomEdge.top + 180).toBeLessThanOrEqual(758);
    expect(bottomEdge.top).toBeGreaterThanOrEqual(8);

    const rightEdge = placePopover(
      { left: 1300, top: 100, right: 1360, bottom: 120 },
      { width: 280, height: 180 },
      { width: 1440, height: 800 },
    );
    expect(rightEdge.align).toBe('end');
    expect(rightEdge.left + 280).toBeLessThanOrEqual(1440 - 8);

    const narrow = placePopover(
      { left: 320, top: 100, right: 365, bottom: 120 },
      { width: 320, height: 180 },
      { width: 375, height: 667 },
    );
    expect(narrow.maxWidth).toBeLessThanOrEqual(359);
    expect(narrow.left).toBeGreaterThanOrEqual(8);
    expect(narrow.left + Math.min(320, narrow.maxWidth)).toBeLessThanOrEqual(375 - 8);

    // Top and left edge clamping
    const topLeftClamp = placePopover(
      { left: -12, top: 12, right: 20, bottom: 790 },
      { width: 280, height: 180 },
      { width: 1440, height: 800 },
    );
    expect(topLeftClamp.left).toBeGreaterThanOrEqual(8);
    expect(topLeftClamp.top).toBeGreaterThanOrEqual(8);
  });

  test('AC 9 (B1): hidden panels and closed dialogs do not steal marks or consume the 8-mark cap', async () => {
    setupDom();

    const renderWithHidden = (firstHidden: boolean) =>
      renderTree(
        createElement(TermHost, {
          children: createElement(
            Fragment,
            null,
            createElement(
              'section',
              firstHidden ? { hidden: true } : null,
              createElement(Term, { id: 'rfc' }, 'Hidden RFC'),
              createElement(Term, { id: 'commit' }, 'Hidden Commit'),
              createElement(Term, { id: 'branch' }, 'Hidden Branch'),
            ),
            createElement('dialog', null, createElement(Term, { id: 'merge' }, 'Closed Dialog Merge')),
            createElement(
              'section',
              null,
              createElement(Term, { id: 'rfc' }, 'Visible RFC'),
              createElement(Term, { id: 'merge' }, 'Visible Merge'),
            ),
          ),
        }),
      );

    await renderWithHidden(true);
    expect(findMarks().map((el) => `${el.attributes['data-term-id']}:${el.textContent}`)).toEqual([
      'rfc:Visible RFC',
      'merge:Visible Merge',
    ]);

    await renderWithHidden(false);
    expect(findMarks().map((el) => `${el.attributes['data-term-id']}:${el.textContent}`)).toEqual([
      'rfc:Hidden RFC',
      'commit:Hidden Commit',
      'branch:Hidden Branch',
      'merge:Visible Merge',
    ]);
  });

  test('AC 11: popover portals inside the nearest [data-term-host="true"] dialog rather than document.body', async () => {
    setupDom();

    await renderTree(
      createElement(
        Fragment,
        null,
        createElement(
          'dialog',
          { open: true, 'data-term-host': 'true' },
          createElement(TermHostProvider, {
            children: createElement(Term, { id: 'rfc' }, 'RFC'),
          }),
        ),
        createElement(TermLensRoot),
      ),
    );

    const dialog = doc.querySelector('dialog[data-term-host="true"]');
    assert(dialog, 'dialog host missing');
    const mark = findMarks(dialog)[0];
    assert(mark, 'term mark inside dialog missing');

    await fireEvent(mark, 'click', { pointerType: 'mouse' });

    const rfcCard = termCardContent(byId.get('rfc'), 'en')!;
    const dialogPopover = collectElements(dialog, (el) => el.textContent.includes(rfcCard.plain));
    expect(dialogPopover.length).toBeGreaterThan(0);

    // Must not portal into document.body outside the dialog
    const bodyDirectPopovers = doc.body.childNodes.filter(
      (node) => node instanceof LensTestElement && node !== container && node.textContent.includes(rfcCard.plain),
    );
    expect(bodyDirectPopovers).toHaveLength(0);
  });

  // 7. Pointer, Touch, and Keyboard delegated interactions (AC 11)
  test('AC 11: pointer hover shows tooltip after ~350ms and pointerout cancels it', async () => {
    setupDom();
    vi.useFakeTimers();

    await renderTree(
      createElement(
        Fragment,
        null,
        createElement(TermHost, {
          children: createElement('p', null, createElement(Term, { id: 'rfc' }, 'RFC')),
        }),
        createElement(TermLensRoot),
      ),
    );

    const mark = findMarks()[0];
    assert(mark, 'missing .term-mark');
    const rfcCard = termCardContent(byId.get('rfc'), 'en')!;

    // Cancel before 350ms
    await fireEvent(mark, 'pointerover', { pointerType: 'mouse' });
    await act(async () => {
      vi.advanceTimersByTime(200);
    });
    expect(doc.querySelector('[role="tooltip"]')).toBeNull();

    await fireEvent(mark, 'pointerout', { pointerType: 'mouse' });
    await act(async () => {
      vi.advanceTimersByTime(300);
    });
    expect(doc.querySelector('[role="tooltip"]')).toBeNull();

    // Rest >= 350ms opens 1-line tooltip
    await fireEvent(mark, 'pointerover', { pointerType: 'mouse' });
    await act(async () => {
      vi.advanceTimersByTime(200);
    });
    expect(doc.querySelector('[role="tooltip"]')).toBeNull();

    await act(async () => {
      vi.advanceTimersByTime(200);
    });
    const tooltip = doc.querySelector('[role="tooltip"]');
    assert(tooltip, 'tooltip should open after ~350ms mouse hover');
    expect(tooltip.textContent).toContain(rfcCard.oneLiner);
  });

  test('AC 11: focusin shows tooltip, Enter opens full card, related chip swaps in place, Got it marks known and closes', async () => {
    setupDom();

    await renderTree(
      createElement(
        Fragment,
        null,
        createElement(TermHost, {
          children: createElement('p', null, createElement(Term, { id: 'rfc' }, 'RFC')),
        }),
        createElement(TermLensRoot),
      ),
    );

    const mark = findMarks()[0];
    assert(mark, 'missing .term-mark');
    const rfcCard = termCardContent(byId.get('rfc'), 'en')!;
    const planDagCard = termCardContent(byId.get('plan-dag'), 'en')!;

    await act(async () => {
      mark.focus();
    });
    await fireEvent(mark, 'focusin');

    const tooltip = doc.querySelector('[role="tooltip"]');
    assert(tooltip, 'focusin should immediately show 1-line meaning tooltip');
    expect(tooltip.textContent).toContain(rfcCard.oneLiner);

    await fireEvent(mark, 'keydown', { key: 'Enter' });

    const card = doc.querySelector('[role="dialog"]');
    assert(card, 'Enter should open the full card');
    expect(card.textContent).toContain(stripInlineMarkdown(rfcCard.plain));
    expect(card.textContent).toContain(stripInlineMarkdown(rfcCard.pro));
    expect(collectElements(card, (el) => el.tagName === 'CODE').some((el) => el.textContent === '.baton/00_RFC.md')).toBe(true);
    const gotItBtn = collectElements(card, (el) => el.tagName === 'BUTTON' && /got it/i.test(el.textContent.trim()))[0] as
      | LensTestElement
      | undefined;
    assert(gotItBtn, 'card must include a "Got it" button');

    const relatedPlanDag = collectElements(
      card,
      (el) => el.tagName === 'BUTTON' && el.textContent.trim() === 'Plan DAG',
    )[0] as LensTestElement | undefined;
    assert(relatedPlanDag, 'card must include related term buttons');

    // Clicking a related term swaps card content in place
    await clickInteractiveButton(relatedPlanDag);
    const updatedCard = doc.querySelector('[role="dialog"]');
    assert(updatedCard, 'card should stay open after clicking a related term');
    expect(updatedCard.textContent).toContain(stripInlineMarkdown(planDagCard.plain));
    expect(updatedCard.textContent).toContain(stripInlineMarkdown(planDagCard.pro));

    // Clicking "Got it" marks the active term known and closes the card
    const updatedGotIt = collectElements(
      updatedCard,
      (el) => el.tagName === 'BUTTON' && /got it/i.test(el.textContent.trim()),
    )[0] as LensTestElement | undefined;
    assert(updatedGotIt, 'updated card must include "Got it" button');
    await clickInteractiveButton(updatedGotIt);

    expect(getKnownTermIds()).toContain('plan-dag');
    expect(doc.querySelector('[role="dialog"]')).toBeNull();
  });

  test('AC 11: clicking Got it on the original term keeps focus on fallback after overlay cleanup microtasks', async () => {
    setupDom();

    await renderTree(
      createElement(
        Fragment,
        null,
        createElement('button', { type: 'button', 'data-term-lens-toggle': 'true' }, 'Term Lens'),
        createElement(
          'section',
          null,
          createElement(TermHost, {
            children: createElement('p', null, createElement(Term, { id: 'rfc' }, 'RFC')),
          }),
        ),
        createElement(TermLensRoot),
      ),
    );

    const region = doc.querySelector('section');
    const fallback = doc.querySelector('[data-term-lens-toggle]');
    const mark = findMarks()[0];
    assert(region, 'region missing');
    assert(fallback, 'fallback toggle missing');
    assert(mark, 'term mark missing');

    await fireEvent(mark, 'click', { pointerType: 'mouse' });
    const card = doc.querySelector('[role="dialog"]');
    assert(card, 'card should open');
    const gotIt = card.querySelector('[data-term-got-it="true"]');
    assert(gotIt, 'Got it button missing');

    await clickInteractiveButton(gotIt);
    await Promise.resolve();
    await Promise.resolve();

    expect(getKnownTermIds()).toContain('rfc');
    expect(mark.isConnected).toBe(false);
    expect(doc.querySelector('[role="dialog"]')).toBeNull();
    expect(doc.activeElement).toBe(fallback);
    expect(doc.activeElement).not.toBe(region);

    // Enclosing dialog case: focus lands on first enabled button inside dialog, not the dialog region itself.
    await renderTree(
      createElement(
        Fragment,
        null,
        createElement(
          'dialog',
          { open: true, 'data-term-host': 'true' },
          createElement('button', { type: 'button', disabled: true }, 'Disabled'),
          createElement('button', { type: 'button', className: 'dialog-close' }, 'Close'),
          createElement(TermHostProvider, {
            children: createElement('p', null, createElement(Term, { id: 'commit' }, 'Commit')),
          }),
        ),
        createElement(TermLensRoot),
      ),
    );

    const dialog = doc.querySelector('dialog[data-term-host="true"]');
    const dialogClose = dialog?.querySelector('.dialog-close');
    const dialogMark = dialog ? findMarks(dialog)[0] : undefined;
    assert(dialog, 'dialog missing');
    assert(dialogClose, 'dialog fallback button missing');
    assert(dialogMark, 'dialog term mark missing');

    await fireEvent(dialogMark, 'click', { pointerType: 'mouse' });
    const dialogCard = dialog.querySelector('[role="dialog"]');
    assert(dialogCard, 'dialog card should open');
    const dialogGotIt = dialogCard.querySelector('[data-term-got-it="true"]');
    assert(dialogGotIt, 'dialog Got it button missing');

    await clickInteractiveButton(dialogGotIt);
    await Promise.resolve();
    await Promise.resolve();

    expect(getKnownTermIds()).toContain('commit');
    expect(dialogMark.isConnected).toBe(false);
    expect(dialog.querySelector('[role="dialog"]')).toBeNull();
    expect(doc.activeElement).toBe(dialogClose);
    expect(doc.activeElement).not.toBe(dialog);
  });

  test('AC 11: touch tap opens the full card directly and Escape closes it, restores focus, and keeps enclosing dialog open', async () => {
    setupDom();

    await renderTree(
      createElement(
        Fragment,
        null,
        createElement(
          'dialog',
          { open: true, 'data-term-host': 'true' },
          createElement(TermHostProvider, {
            children: createElement('p', null, createElement(Term, { id: 'rfc' }, 'RFC')),
          }),
        ),
        createElement(TermLensRoot),
      ),
    );

    const dialog = doc.querySelector('dialog[data-term-host="true"]');
    assert(dialog, 'enclosing dialog missing');
    const dialogKeydownSpy = vi.fn();
    dialog.addEventListener('keydown', dialogKeydownSpy);

    const mark = findMarks(dialog)[0];
    assert(mark, 'mark missing');
    const rfcCard = termCardContent(byId.get('rfc'), 'en')!;

    // Touch tap sequence opens full card directly
    await fireEvent(mark, 'pointerdown', { pointerType: 'touch' });
    await fireEvent(mark, 'pointerup', { pointerType: 'touch' });
    await fireEvent(mark, 'click', { pointerType: 'touch' });

    const card = dialog.querySelector('[role="dialog"]');
    assert(card, 'touch tap should open the full card directly inside the dialog host');
    expect(card.textContent).toContain(stripInlineMarkdown(rfcCard.plain));
    expect(card.textContent).toContain(stripInlineMarkdown(rfcCard.pro));
    expect(collectElements(card, (el) => el.tagName === 'CODE').some((el) => el.textContent === '.baton/00_RFC.md')).toBe(true);

    // Move focus onto a control inside the card, then press Escape
    const gotItBtn = collectElements(card, (el) => el.tagName === 'BUTTON' && /got it/i.test(el.textContent.trim()))[0] as
      | LensTestElement
      | undefined;
    assert(gotItBtn, 'card must include a "Got it" button');
    await act(async () => {
      gotItBtn.focus();
    });

    const escEvent = await fireEvent(gotItBtn, 'keydown', { key: 'Escape' });

    expect(escEvent.defaultPrevented).toBe(true);
    expect(escEvent.propagationStopped).toBe(true);
    expect(dialogKeydownSpy).not.toHaveBeenCalled();
    expect(dialog.open).toBe(true);
    expect(dialog.querySelector('[role="dialog"]')).toBeNull();
    expect(doc.activeElement).toBe(mark);
  });

  test('TermHost coalesces simultaneous registrations/unmounts into one refresh and skips unrelated parent re-renders', async () => {
    setupDom();

    let capturedRegistry: ReturnType<typeof useTermRegistry> | null = null;
    function RegistryProbe() {
      capturedRegistry = useTermRegistry();
      return null;
    }

    function Harness({
      stageTerms,
      termIds,
      tick,
    }: {
      stageTerms: readonly string[];
      termIds: readonly string[];
      tick: number;
    }) {
      return createElement(
        TermHost,
        { stageTerms },
        createElement(RegistryProbe),
        createElement('span', { 'data-tick': String(tick) }),
        ...termIds.map((id) => createElement(Term, { key: id, id }, id)),
      );
    }

    await renderTree(createElement(Harness, { stageTerms: ['rfc'], termIds: ['rfc'], tick: 0 }));
    assert(capturedRegistry, 'expected captured TermRegistry');
    const refreshSpy = vi.spyOn(capturedRegistry, 'refresh');

    // Unrelated parent re-render (even with a new inline stageTerms array of identical contents) must not refresh.
    await renderTree(createElement(Harness, { stageTerms: ['rfc'], termIds: ['rfc'], tick: 1 }));
    expect(refreshSpy).not.toHaveBeenCalled();

    // Mounting 5 additional Term anchors in one commit coalesces into a single microtask refresh.
    await renderTree(
      createElement(Harness, {
        stageTerms: ['rfc'],
        termIds: ['rfc', 'commit', 'branch', 'gate', 'milestone', 'worktree'],
        tick: 1,
      }),
    );
    expect(refreshSpy).toHaveBeenCalledTimes(1);
    expect(findMarks().map((el) => el.attributes['data-term-id'])).toEqual([
      'rfc', 'commit', 'branch', 'gate', 'milestone', 'worktree',
    ]);

    // Unmounting 3 Term anchors in one commit coalesces into a single microtask refresh.
    refreshSpy.mockClear();
    await renderTree(
      createElement(Harness, {
        stageTerms: ['rfc'],
        termIds: ['rfc', 'commit', 'branch'],
        tick: 1,
      }),
    );
    expect(refreshSpy).toHaveBeenCalledTimes(1);
    expect(findMarks().map((el) => el.attributes['data-term-id'])).toEqual(['rfc', 'commit', 'branch']);

    // Changing stageTerms triggers one refresh.
    refreshSpy.mockClear();
    await renderTree(
      createElement(Harness, {
        stageTerms: ['branch'],
        termIds: ['rfc', 'commit', 'branch'],
        tick: 1,
      }),
    );
    expect(refreshSpy).toHaveBeenCalledTimes(1);
  });

  // 8. Legacy removal scan (Milestone 3)
  test('Milestone 3: GlossaryTerm.tsx and GlossaryTerm.css are removed and no production file references them or findFirstOccurrences', () => {
    const sources = import.meta.glob<string>('../../**/*.{ts,tsx,css}', {
      query: '?raw',
      import: 'default',
      eager: true,
    });
    const allPaths = Object.keys(sources);
    expect(allPaths.some((path) => path.endsWith('/GlossaryTerm.tsx'))).toBe(false);
    expect(allPaths.some((path) => path.endsWith('/GlossaryTerm.css'))).toBe(false);

    const productionSources = Object.entries(sources).filter(([path]) => !/\.test\.tsx?$/.test(path));
    for (const [path, source] of productionSources) {
      expect(source, `${path} still references findFirstOccurrences`).not.toMatch(/\bfindFirstOccurrences\b/);
      expect(source, `${path} still references GlossaryTerm`).not.toMatch(/\bGlossaryTerm\b/);
    }
  });
});
