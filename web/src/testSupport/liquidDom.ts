import { vi } from 'vitest';
import type { LiquidAudioAdapter, LiquidStage } from '../liquid-theme/types';

class FakeElement {
  readonly tagName: string;
  readonly attributes = new Map<string, string>();
  readonly dataset: Record<string, string> = {};
  readonly style: Record<string, string> = { cssText: '' };
  readonly children: FakeElement[] = [];
  parentNode: FakeElement | null = null;
  scrollTop = 0;
  scrollLeft = 0;
  inert = false;
  tabIndex = 0;

  constructor(tagName: string) {
    this.tagName = tagName.toLowerCase();
  }

  setAttribute(name: string, value: string): void {
    this.attributes.set(name, String(value));
  }

  getAttribute(name: string): string | null {
    return this.attributes.get(name) ?? null;
  }

  append(...nodes: FakeElement[]): void {
    for (const node of nodes) {
      node.remove();
      node.parentNode = this;
      this.children.push(node);
    }
  }

  before(node: FakeElement): void {
    if (!this.parentNode) return;
    const siblings = this.parentNode.children;
    node.parentNode = this.parentNode;
    siblings.splice(siblings.indexOf(this), 0, node);
  }

  remove(): void {
    if (!this.parentNode) return;
    const idx = this.parentNode.children.indexOf(this);
    if (idx >= 0) this.parentNode.children.splice(idx, 1);
    this.parentNode = null;
  }

  querySelectorAll(selector: string): FakeElement[] {
    if (selector !== '*') return [];
    const result: FakeElement[] = [];
    const walk = (el: FakeElement) => {
      for (const child of el.children) {
        result.push(child);
        walk(child);
      }
    };
    walk(this);
    return result;
  }

  getBoundingClientRect() {
    return { left: 0, top: 0, width: 1280, height: 720, right: 1280, bottom: 720 };
  }

  cloneNode(deep = false): FakeElement {
    const copy = new FakeElement(this.tagName);
    for (const [k, v] of this.attributes) {
      copy.attributes.set(k, v);
    }
    Object.assign(copy.dataset, this.dataset);
    Object.assign(copy.style, this.style);
    if (deep) {
      for (const child of this.children) {
        const clonedChild = child.cloneNode(true);
        clonedChild.parentNode = copy;
        copy.children.push(clonedChild);
      }
    }
    return copy;
  }
}

class FakeHTMLInputElement extends FakeElement {}
class FakeHTMLTextAreaElement extends FakeElement {}
class FakeHTMLSelectElement extends FakeElement {}
class FakeHTMLMediaElement extends FakeElement {}
class FakeSVGClipPathElement extends FakeElement {}
export class FakeHTMLDialogElement extends FakeElement {
  open = false;
  modal = false;

  constructor() {
    super('dialog');
  }

  matches(selector: string): boolean {
    return selector === ':modal' && this.modal;
  }

  cloneNode(deep = false): FakeElement {
    const copy = super.cloneNode(deep);
    const dialog = Object.assign(new FakeHTMLDialogElement(), copy);
    dialog.children.forEach((child) => { child.parentNode = dialog; });
    dialog.open = this.open;
    return dialog;
  }
}

export function makeAudioSpy(): LiquidAudioAdapter & {
  stages: LiquidStage[];
  progressCalls: number;
  completeCount: number;
  interruptCount: number;
  reducedCueCount: number;
} {
  const spy = {
    stages: [] as LiquidStage[],
    progressCalls: 0,
    completeCount: 0,
    interruptCount: 0,
    reducedCueCount: 0,
    unlock: vi.fn(),
    onStage: vi.fn((stage: LiquidStage) => {
      spy.stages.push(stage);
    }),
    onProgress: vi.fn(() => {
      spy.progressCalls += 1;
    }),
    onComplete: vi.fn(() => {
      spy.completeCount += 1;
    }),
    onInterrupt: vi.fn(() => {
      spy.interruptCount += 1;
    }),
    playReducedMotionCue: vi.fn(() => {
      spy.reducedCueCount += 1;
    }),
    setEnabled: vi.fn(),
    setVolume: vi.fn(),
    dispose: vi.fn(),
  };
  return spy;
}

const savedGlobals = {
  window: globalThis.window,
  document: globalThis.document,
  CSS: globalThis.CSS,
  HTMLElement: globalThis.HTMLElement,
  HTMLInputElement: globalThis.HTMLInputElement,
  HTMLTextAreaElement: globalThis.HTMLTextAreaElement,
  HTMLSelectElement: globalThis.HTMLSelectElement,
  HTMLMediaElement: globalThis.HTMLMediaElement,
  SVGClipPathElement: globalThis.SVGClipPathElement,
  HTMLDialogElement: globalThis.HTMLDialogElement,
  requestAnimationFrame: globalThis.requestAnimationFrame,
  cancelAnimationFrame: globalThis.cancelAnimationFrame,
};

export function setupMockDom(opts: { reducedMotion: boolean; svgClipSupported: boolean }) {
  const body = new FakeElement('body');
  const root = new FakeElement('div');
  root.setAttribute('id', 'root');

  const panel = new FakeElement('div');
  panel.setAttribute('id', 'scroll-pane');
  panel.scrollTop = 120;
  panel.setAttribute('clip-path', 'url(#scroll-pane)');

  const label = new FakeElement('label');
  label.setAttribute('for', 'scroll-pane');

  root.append(panel, label);
  body.append(root);

  const windowListeners = new Map<string, Set<() => void>>();
  const docListeners = new Map<string, Set<() => void>>();
  const rafQueue = new Map<number, FrameRequestCallback>();
  let nextRafId = 1;

  const cssProperties = new Map<string, string>();
  const html = {
    clientWidth: 1280,
    clientHeight: 720,
    dataset: {} as Record<string, string>,
    style: {
      setProperty: (name: string, value: string) => cssProperties.set(name, value),
      getPropertyValue: (name: string) => cssProperties.get(name) ?? '',
      removeProperty: (name: string) => cssProperties.delete(name),
    },
  };
  const mockDocument = {
    startViewTransition: undefined as ((update: () => void) => ViewTransition) | undefined,
    visibilityState: 'visible' as DocumentVisibilityState,
    documentElement: html,
    body,
    getElementById: (id: string) => (id === 'root' ? root : null),
    querySelectorAll: (selector: string) => (selector === 'dialog'
      ? body.querySelectorAll('*').filter((el) => el instanceof FakeHTMLDialogElement) : []),
    createElement: (tag: string) => new FakeElement(tag),
    createElementNS: (_ns: string, tag: string) => new FakeElement(tag),
    addEventListener: (type: string, fn: () => void) => {
      const set = docListeners.get(type) ?? new Set();
      set.add(fn);
      docListeners.set(type, set);
    },
    removeEventListener: (type: string, fn: () => void) => {
      docListeners.get(type)?.delete(fn);
    },
  };

  const mockWindow = {
    innerWidth: 1280,
    innerHeight: 720,
    matchMedia: (query: string) => ({
      matches: query.includes('prefers-reduced-motion') ? opts.reducedMotion : false,
    }),
    addEventListener: (type: string, fn: () => void) => {
      const set = windowListeners.get(type) ?? new Set();
      set.add(fn);
      windowListeners.set(type, set);
    },
    removeEventListener: (type: string, fn: () => void) => {
      windowListeners.get(type)?.delete(fn);
    },
  };

  Object.assign(globalThis, {
    window: mockWindow,
    document: mockDocument,
    CSS: { supports: () => opts.svgClipSupported },
    HTMLElement: FakeElement,
    HTMLInputElement: FakeHTMLInputElement,
    HTMLTextAreaElement: FakeHTMLTextAreaElement,
    HTMLSelectElement: FakeHTMLSelectElement,
    HTMLMediaElement: FakeHTMLMediaElement,
    SVGClipPathElement: opts.svgClipSupported ? FakeSVGClipPathElement : undefined,
    HTMLDialogElement: FakeHTMLDialogElement,
    requestAnimationFrame: (cb: FrameRequestCallback) => {
      const id = nextRafId++;
      rafQueue.set(id, cb);
      return id;
    },
    cancelAnimationFrame: (id: number) => {
      rafQueue.delete(id);
    },
  });

  const flushFrame = (nowMs: number) => {
    const batch = Array.from(rafQueue.entries());
    rafQueue.clear();
    for (const [, cb] of batch) {
      cb(nowMs);
    }
  };

  const emitVisibilityHidden = () => {
    mockDocument.visibilityState = 'hidden';
    for (const fn of docListeners.get('visibilitychange') ?? []) fn();
  };

  const openModal = () => {
    const dialog = new FakeHTMLDialogElement();
    dialog.open = true;
    dialog.modal = true;
    root.append(dialog);
    return dialog;
  };

  return { body, root, html, mockDocument, rafQueue, flushFrame, emitVisibilityHidden, openModal };
}

export function restoreMockDom(): void {
  Object.assign(globalThis, savedGlobals);
}
