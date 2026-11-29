import { act, createElement } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, assert, describe, expect, test, vi } from 'vitest';
import { buildLiveRunGraph } from '../../engine/liveRunGraph';
import { MESSAGES } from '../../i18n/messages';
import type { LiveRunSnapshot } from '../../types/graph';
import { RunOverviewPanel } from './ContextDrawer';
import contextDrawerSource from './ContextDrawer.tsx?raw';

class TestNode {
  childNodes: TestNode[] = [];
  parentNode: TestNode | null = null;
  nodeValue: string | null = null;
  constructor(public nodeType: number, public nodeName: string, public ownerDocument: TestDocument) {}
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
    this.childNodes = [];
    this.nodeValue = this.nodeType === 3 ? value : null;
    if (this.nodeType !== 3 && value) {
      this.appendChild(this.ownerDocument.createTextNode(value));
    }
  }
  addEventListener() {}
  removeEventListener() {}
}

class TestElement extends TestNode {
  tagName: string;
  namespaceURI = 'http://www.w3.org/1999/xhtml';
  style: Record<string, string> = {};
  attributes: Record<string, string> = {};
  disabled = false;
  constructor(tag: string, document: TestDocument) {
    super(1, tag.toUpperCase(), document);
    this.tagName = this.nodeName;
  }
  setAttribute(name: string, value: string) { this.attributes[name] = String(value); }
  removeAttribute(name: string) { delete this.attributes[name]; }
  setAttributeNS(_namespace: string, name: string, value: string) { this.setAttribute(name, value); }
}

class TestDocument {
  nodeType = 9;
  documentElement = new TestElement('html', this);
  body = new TestElement('body', this);
  createElement(tag: string) { return new TestElement(tag, this); }
  createElementNS(_namespace: string, tag: string) { return this.createElement(tag); }
  createTextNode(value: string) {
    const node = new TestNode(3, '#text', this);
    node.nodeValue = value;
    return node;
  }
  addEventListener() {}
  removeEventListener() {}
}

function propsOf(node: TestNode): Record<string, unknown> {
  const key = Object.keys(node).find((name) => name.startsWith('__reactProps$'));
  return key ? (node as unknown as Record<string, Record<string, unknown>>)[key] : {};
}

function findNode(node: TestNode, predicate: (node: TestNode) => boolean): TestNode | undefined {
  if (predicate(node)) return node;
  for (const child of node.childNodes) {
    const found = findNode(child, predicate);
    if (found) return found;
  }
  return undefined;
}

const RUN_ID = 'run-20261129-xyz789';

const snapshot: LiveRunSnapshot = {
  run: { id: RUN_ID, status: 'RUNNING' },
  milestones: [{ id: 'M1', title: 'Core', status: 'RUNNING' }],
  tasks: [{ id: 'T1', milestone_id: 'M1', title: 'Implement feature', status: 'RUNNING', tier: 'critical' }],
  events: [{ id: 1, kind: 'run_created', message: 'Created', created_at: 100 }],
  quotas: [],
};

describe('RunOverviewPanel case export action', () => {
  let root: Root | undefined;

  afterEach(() => {
    act(() => root?.unmount());
    root = undefined;
    vi.unstubAllGlobals();
  });

  test('renders export anonymized case button when onExportCase is provided and invokes it with runId', async () => {
    const view = buildLiveRunGraph(snapshot, 'en');
    const onExportCase = vi.fn();
    const label = MESSAGES.en.guided.relay.overview.exportCase;

    const markup = renderToStaticMarkup(createElement(RunOverviewPanel, {
      snapshot,
      view,
      locale: 'en',
      onExportCase,
    }));
    expect(markup).toContain(label);

    const document = new TestDocument();
    vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
    vi.stubGlobal('document', document);
    vi.stubGlobal('window', {
      document,
      HTMLIFrameElement: class HTMLIFrameElement {},
    });

    const container = document.createElement('div');
    root = createRoot(container as unknown as HTMLElement);
    await act(async () => {
      root!.render(createElement(RunOverviewPanel, {
        snapshot,
        view,
        locale: 'en',
        onExportCase,
      }));
    });

    const button = findNode(
      container,
      (node) => node.nodeName === 'BUTTON' && node.textContent.trim() === label,
    );
    assert(button, `Expected button "${label}"`);
    const onClick = propsOf(button).onClick as (() => void) | undefined;
    assert(onClick, 'Expected onClick handler on export case button');

    await act(async () => {
      onClick();
    });
    expect(onExportCase).toHaveBeenCalledExactlyOnceWith(RUN_ID);
  });

  test('does not render export button when onExportCase is omitted', () => {
    const view = buildLiveRunGraph(snapshot, 'en');
    const markup = renderToStaticMarkup(createElement(RunOverviewPanel, {
      snapshot,
      view,
      locale: 'en',
    }));
    expect(markup).not.toContain(MESSAGES.en.guided.relay.overview.exportCase);
  });

  test('ContextDrawer.tsx does not reference messages.transfer.liveRun.shareCase', () => {
    expect(contextDrawerSource).not.toContain('messages.transfer.liveRun.shareCase');
  });
});
