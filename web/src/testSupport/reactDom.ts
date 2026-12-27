import { act, Children, isValidElement, type ReactElement, type ReactNode } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { vi } from 'vitest';

export class TestNode {
  childNodes: TestNode[] = [];
  parentNode: TestNode | null = null;
  nodeValue: string | null = null;
  private listeners = new Map<string, { listener: EventListenerOrEventListenerObject; capture: boolean }[]>();
  constructor(public nodeType: number, public nodeName: string, private document?: TestDocument) {}
  get ownerDocument(): TestDocument { return this.document ?? (this as unknown as TestDocument); }
  appendChild(node: TestNode) {
    node.parentNode?.removeChild(node);
    this.childNodes.push(node);
    node.parentNode = this;
    return node;
  }
  removeChild(node: TestNode) {
    this.childNodes.splice(this.childNodes.indexOf(node), 1);
    node.parentNode = null;
    return node;
  }
  insertBefore(node: TestNode, before: TestNode) {
    node.parentNode?.removeChild(node);
    this.childNodes.splice(this.childNodes.indexOf(before), 0, node);
    node.parentNode = this;
    return node;
  }
  get firstChild() { return this.childNodes[0] ?? null; }
  get textContent(): string {
    return this.nodeValue ?? this.childNodes.map((child) => child.textContent).join('');
  }
  set textContent(value: string) {
    for (const child of this.childNodes) child.parentNode = null;
    this.childNodes = [];
    this.nodeValue = this.nodeType === 3 ? value : null;
    if (this.nodeType !== 3 && value) {
      this.appendChild(this.ownerDocument.createTextNode(value));
    }
  }
  addEventListener(type: string, listener: EventListenerOrEventListenerObject | null, options?: boolean | AddEventListenerOptions) {
    if (!listener) return;
    const capture = typeof options === 'boolean' ? options : Boolean(options?.capture);
    const entries = this.listeners.get(type) ?? [];
    if (!entries.some((e) => e.listener === listener && e.capture === capture)) {
      entries.push({ listener, capture });
      this.listeners.set(type, entries);
    }
  }
  removeEventListener(type: string, listener: EventListenerOrEventListenerObject | null, options?: boolean | EventListenerOptions) {
    const capture = typeof options === 'boolean' ? options : Boolean(options?.capture);
    const entries = this.listeners.get(type);
    if (entries) this.listeners.set(type, entries.filter((e) => e.listener !== listener || e.capture !== capture));
  }
  dispatchEvent(event: Event): boolean {
    const path: TestNode[] = [];
    for (let n: TestNode | null = this; n; n = n.parentNode) path.push(n);
    Object.defineProperty(event, 'target', { value: this, configurable: true });
    const invoke = (node: TestNode, capture: boolean, phase: number) => {
      Object.defineProperties(event, {
        currentTarget: { value: node, configurable: true },
        eventPhase: { value: phase, configurable: true },
      });
      for (const entry of [...node.listeners.get(event.type) ?? []]) {
        if (entry.capture !== capture) continue;
        if (typeof entry.listener === 'function') entry.listener.call(node, event);
        else entry.listener.handleEvent(event);
      }
    };
    for (let i = path.length - 1; i > 0 && !event.cancelBubble; i--) invoke(path[i], true, 1);
    if (!event.cancelBubble) {
      invoke(this, true, 2);
      invoke(this, false, 2);
    }
    for (let i = 1; event.bubbles && i < path.length && !event.cancelBubble; i++) invoke(path[i], false, 3);
    Object.defineProperties(event, {
      currentTarget: { value: null, configurable: true }, eventPhase: { value: 0, configurable: true },
    });
    return !event.defaultPrevented;
  }
}

function createTestStyle(): Record<string, string> {
  const style: Record<string, string> = {};
  Object.defineProperties(style, {
    setProperty: {
      value(name: string, value: string) {
        if (value === '') delete style[name];
        else style[name] = String(value);
      },
    },
    removeProperty: {
      value(name: string) {
        const prev = style[name] ?? '';
        delete style[name];
        return prev;
      },
    },
  });
  return style;
}

export class TestElement extends TestNode {
  tagName: string;
  namespaceURI = 'http://www.w3.org/1999/xhtml';
  style: Record<string, string> = createTestStyle();
  dataset: Record<string, string> = {};
  attributes: Record<string, string> = {};
  value = '';
  checked = false;
  selected = false;
  disabled = false;
  multiple = false;
  open = false;
  constructor(tag: string, document: TestDocument) {
    super(1, tag.toUpperCase(), document);
    this.tagName = this.nodeName;
  }
  setAttribute(name: string, value: string) { this.attributes[name] = String(value); }
  removeAttribute(name: string) { delete this.attributes[name]; }
  setAttributeNS(_namespace: string, name: string, value: string) { this.setAttribute(name, value); }
  showModal() { this.open = true; }
  close() { this.open = false; }
  get isConnected(): boolean {
    for (let node: TestNode | null = this; node; node = node.parentNode) {
      if (node === this.ownerDocument) return true;
    }
    return false;
  }
  get className() { return this.attributes.class ?? ''; }
  set className(value: string) { this.setAttribute('class', value); }
  getAttribute(name: string): string | null { return this.attributes[name] ?? null; }
  hasAttribute(name: string): boolean { return name in this.attributes; }
  contains(other: TestNode | null): boolean {
    for (let node = other; node; node = node.parentNode) if (node === this) return true;
    return false;
  }
  get tabIndex(): number {
    if ('tabindex' in this.attributes) {
      const parsed = Number.parseInt(this.attributes.tabindex, 10);
      if (!Number.isNaN(parsed)) return parsed;
    }
    if (this.tagName === 'A') return this.hasAttribute('href') ? 0 : -1;
    return ['BUTTON', 'INPUT', 'SELECT', 'TEXTAREA'].includes(this.tagName) ? 0 : -1;
  }
  set tabIndex(value: number) {
    this.setAttribute('tabindex', String(Math.trunc(value)));
  }
  private isDisabled(): boolean {
    const canDisable = ['BUTTON', 'INPUT', 'SELECT', 'TEXTAREA', 'OPTION', 'OPTGROUP', 'FIELDSET'].includes(this.tagName);
    if (!canDisable) return false;
    if (this.disabled || this.hasAttribute('disabled')) return true;
    for (let parent = this.parentNode; parent instanceof TestElement; parent = parent.parentNode) {
      if (parent.tagName === 'FIELDSET' && (parent.disabled || parent.hasAttribute('disabled'))) {
        const firstLegend = parent.childNodes.find((child): child is TestElement =>
          child instanceof TestElement && child.tagName === 'LEGEND',
        );
        if (!firstLegend || !firstLegend.contains(this)) return true;
      }
    }
    return false;
  }
  private matchesCompound(selector: string): boolean {
    const tokens = selector.match(/^[\w-]+|\.[\w-]+|:[\w-]+|\[[\w-]+(?:=(?:"[^"]*"|'[^']*'|[^\]]+))?\]/g);
    if (!tokens || tokens.join('') !== selector) return false;
    return tokens.every((token) => {
      if (token.startsWith('.')) return this.className.split(/\s+/).includes(token.slice(1));
      if (token.startsWith(':')) return token === ':disabled' ? this.isDisabled() : token === ':focus-visible';
      if (!token.startsWith('[')) return token.toUpperCase() === this.tagName;
      const [name, value] = token.slice(1, -1).split('=');
      return name in this.attributes && (value === undefined || this.attributes[name] === value.replace(/^['"]|['"]$/g, ''));
    });
  }
  matches(selector: string): boolean {
    return selector.split(',').some((part) => this.matchesCompound(part.trim()));
  }
  closest(selector: string): TestElement | null {
    const selectors = selector.split(',').map((part) => part.trim());
    let el: TestNode | null = this;
    while (el instanceof TestElement) {
      const current = el;
      if (selectors.some((part) => current.matchesCompound(part))) return current;
      el = el.parentNode;
    }
    return null;
  }
  querySelectorAll(selector: string): TestElement[] {
    const selectors = selector.split(',').map((part) => part.trim());
    return collectElements(this, (el) => el !== this && selectors.some((part) => el.matchesCompound(part)));
  }
  /** This element and its descendants with a tag name, in document order; `'*'` matches any tag. */
  findAll(tag: string, predicate: (el: TestElement) => boolean = () => true): TestElement[] {
    return collectElements(this, (el) => (tag === '*' || el.tagName === tag.toUpperCase()) && predicate(el));
  }
  find(tag: string, predicate?: (el: TestElement) => boolean): TestElement | undefined { return this.findAll(tag, predicate)[0]; }
  compareDocumentPosition(other: TestNode): number {
    if (other === this) return 0;
    const ancestors = (node: TestNode) => {
      const path: TestNode[] = [];
      for (let n: TestNode | null = node; n; n = n.parentNode) path.push(n);
      return path.reverse();
    };
    const left = ancestors(this), right = ancestors(other);
    if (left[0] !== right[0]) return 1;
    let i = 1;
    while (i < left.length && left[i] === right[i]) i++;
    if (i === left.length) return 4;
    if (i === right.length) return 2;
    const siblings = left[i - 1].childNodes;
    return siblings.indexOf(left[i]) < siblings.indexOf(right[i]) ? 4 : 2;
  }
  rect = { top: 100, left: 100, right: 160, bottom: 120, width: 60, height: 20 };
  getBoundingClientRect() { return this.rect; }
  get options(): TestElement[] {
    return this.childNodes.flatMap((child) =>
      child instanceof TestElement ? (child.tagName === 'OPTION' ? [child] : child.options) : [],
    );
  }
  focus() { this.ownerDocument.activeElement = this; }
}

export class TestDocument extends TestNode {
  readonly defaultView = { document: this, HTMLIFrameElement: class extends TestElement {} };
  documentElement = new TestElement('html', this);
  body = new TestElement('body', this);
  activeElement: TestElement | null = this.body;
  constructor() {
    super(9, '#document');
    this.appendChild(this.documentElement);
    this.documentElement.appendChild(this.body);
  }
  createElement(tag: string) { return new TestElement(tag, this); }
  createElementNS(_namespace: string, tag: string) { return this.createElement(tag); }
  createTextNode(value: string) {
    const node = new TestNode(3, '#text', this);
    node.nodeValue = value;
    return node;
  }
}

export function propsOf(node: TestNode): Record<string, unknown> {
  const key = Object.keys(node).find((name) => name.startsWith('__reactProps$'));
  return key ? (node as unknown as Record<string, Record<string, unknown>>)[key] : {};
}

export function collectElements(node: TestNode, predicate: (el: TestElement) => boolean): TestElement[] {
  const found: TestElement[] = [];
  if (node instanceof TestElement && predicate(node)) found.push(node);
  for (const child of node.childNodes) {
    found.push(...collectElements(child, predicate));
  }
  return found;
}

export function findAncestor(node: TestNode, predicate: (el: TestElement) => boolean): TestElement | null {
  let cur = node.parentNode;
  while (cur) {
    if (cur instanceof TestElement && predicate(cur)) return cur;
    cur = cur.parentNode;
  }
  return null;
}

export function resolveControlLabelText(control: TestElement, rootNode: TestElement): string {
  const parts: string[] = [];
  const ariaLabel = control.attributes['aria-label'] ?? (propsOf(control)['aria-label'] as string | undefined);
  if (ariaLabel) parts.push(ariaLabel);

  const labelledBy = control.attributes['aria-labelledby'] ?? (propsOf(control)['aria-labelledby'] as string | undefined);
  if (labelledBy) {
    for (const id of labelledBy.split(/\s+/)) {
      const target = collectElements(rootNode, (el) => el.attributes.id === id)[0];
      if (target) parts.push(target.textContent);
    }
  }

  const wrappingLabel = findAncestor(control, (el) => el.tagName === 'LABEL');
  if (wrappingLabel) parts.push(wrappingLabel.textContent);

  const id = control.attributes.id ?? (propsOf(control).id as string | undefined);
  if (id) {
    for (const label of collectElements(rootNode, (el) => el.tagName === 'LABEL' && (el.attributes.for === id || propsOf(el).htmlFor === id))) {
      parts.push(label.textContent);
    }
  }

  const fieldset = findAncestor(control, (el) => el.tagName === 'FIELDSET');
  if (fieldset) {
    const legend = collectElements(fieldset, (el) => el.tagName === 'LEGEND')[0];
    if (legend) parts.push(legend.textContent);
  }

  return parts.join(' ').trim();
}

export function stubTestDom(
  createRootFn: (container: HTMLElement) => { render(node: unknown): void; unmount(): void },
  options: {
    innerWidth?: number;
    innerHeight?: number;
    locale?: string;
    stubGlobal?: (name: string, value: unknown) => void;
  } = {},
) {
  const doc = new TestDocument();
  const storage = new Map<string, string>();
  const win = Object.assign(new EventTarget(), {
    document: doc,
    HTMLIFrameElement: class {},
    innerWidth: options.innerWidth ?? 1024,
    innerHeight: options.innerHeight ?? 768,
    localStorage: {
      getItem: (key: string) => storage.get(key) ?? options.locale ?? null,
      setItem: (key: string, value: string) => { storage.set(key, value); },
      removeItem: (key: string) => { storage.delete(key); },
    },
  });
  const set = options.stubGlobal ?? ((name: string, value: unknown) => { (globalThis as Record<string, unknown>)[name] = value; });
  set('document', doc);
  set('window', win);
  set('IS_REACT_ACT_ENVIRONMENT', true);
  const container = doc.createElement('div');
  doc.body.appendChild(container);
  const root = createRootFn(container as unknown as HTMLElement);
  return { doc, win, container, root };
}

type TestDom = ReturnType<typeof stubTestDom>;

export interface MountOptions {
  /** Stored locale that I18nProvider picks up; 'en' when omitted. */
  locale?: string;
  innerWidth?: number;
  innerHeight?: number;
  /** Runs once after the globals are stubbed and before the first render. */
  setup?: (dom: Pick<TestDom, 'doc' | 'win'>) => void;
}

const mountedRoots = new Set<Root>();

/**
 * Renders `element` into a fresh test DOM whose globals are stubbed through `vi.stubGlobal`.
 *
 * - Provider: the element renders exactly as given. Components that read `useI18n` need an
 *   explicit `createElement(I18nProvider, null, ...)`, here and in every `render(next)`.
 * - Options: use `setup` to replace parts of the DOM before rendering, for example
 *   `setup: ({ win }) => { Object.assign(win, { localStorage, matchMedia }); }`. Unrelated
 *   globals such as `fetch` can be stubbed with `vi.stubGlobal` before calling `mount`.
 * - Flushing: `mount` and `render` await one async `act`. Await another `act` in the test file
 *   when a component needs more microtasks or timers.
 * - Cleanup: in `afterEach`, call `unmountAll()` first and `vi.unstubAllGlobals()` second,
 *   because effect cleanups still use the stubbed window and document.
 */
export async function mount(element: ReactNode, options: MountOptions = {}) {
  const { setup, ...domOptions } = options;
  const { doc, win, container, root: created } = stubTestDom(createRoot, { ...domOptions, stubGlobal: vi.stubGlobal });
  const root = created as Root;
  mountedRoots.add(root);
  setup?.({ doc, win });
  const render = (next: ReactNode) => act(async () => { root.render(next); });
  const unmount = () => {
    mountedRoots.delete(root);
    act(() => { root.unmount(); });
  };
  await render(element);
  return { doc, win, container, root, render, unmount };
}

/** Synchronously unmounts every root created by `mount`; call it before `vi.unstubAllGlobals()`. */
export function unmountAll() {
  const roots = [...mountedRoots];
  mountedRoots.clear();
  act(() => { for (const root of roots) root.unmount(); });
}

export function deferred<T = void>() {
  let resolve!: (value: T | PromiseLike<T>) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((ok, fail) => { resolve = ok; reject = fail; });
  return { promise, resolve, reject };
}

export function elements(node: ReactNode): ReactElement<Record<string, unknown> & { children?: ReactNode }>[] {
  return Children.toArray(node).flatMap((child) => isValidElement<Record<string, unknown> & { children?: ReactNode }>(child)
    ? [child, ...elements(child.props.children)] : []);
}

export function memoryStorage(initial: Record<string, string> = {}) {
  const data = new Map(Object.entries(initial));
  return {
    data,
    getItem: vi.fn((key: string) => data.get(key) ?? null),
    setItem: vi.fn((key: string, value: string) => { data.set(key, value); }),
    removeItem: vi.fn((key: string) => { data.delete(key); }),
  };
}

export function flush(ms = 0) {
  return act(async () => { await new Promise((done) => setTimeout(done, ms)); });
}

export function findButton(container: TestNode, label: string): TestElement | undefined {
  return collectElements(container, (el) => el.tagName === 'BUTTON' && el.textContent.trim() === label)[0];
}

export function clickNode(node: TestNode) {
  return act(async () => { (propsOf(node).onClick as () => void)(); });
}
