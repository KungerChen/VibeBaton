import { act, createElement } from 'react';
import { createRoot } from 'react-dom/client';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, describe, expect, test, vi } from 'vitest';
import appSource from '../App.tsx?raw';
import { BatonApiClient } from '../api/client';
import { starter_2tier } from '../data/presets';
import { MESSAGES } from '../i18n/messages';
import { LiveRunPanel } from './inspector/LiveRunPanel';
import { RightInspector } from './RightInspector';

const sources = import.meta.glob<string>(['../**/*.ts', '../**/*.tsx', '../**/*.css'], { query: '?raw', import: 'default', eager: true });
const source = (name: string) => Object.entries(sources).find(([path]) => path.endsWith(`/${name}`))?.[1] ?? '';
const label = MESSAGES.en.inspector.startRealRun;

// A minimal host: React needs only these node methods to mount the buttons and dispatch a click.
function mountHost() {
  type Listener = (event: { type: string; target: TestNode; button: number }) => void;
  const listeners = new Map<string, Listener>();
  const document = {
    createElement: (tag: string) => new TestNode(tag),
    createElementNS: (_namespace: string, tag: string) => new TestNode(tag),
    createTextNode: (text: string) => new TestNode('#text', text),
    addEventListener() {},
    removeEventListener() {},
  };
  class TestNode {
    readonly nodeType: number;
    readonly ownerDocument = document;
    readonly children: TestNode[] = [];
    readonly style = {};
    parentNode: TestNode | null = null;
    constructor(readonly tagName: string, public textContent = '') { this.nodeType = tagName === '#text' ? 3 : 1; }
    addEventListener(type: string, callback: Listener, capture: boolean) { if (!capture) listeners.set(type, callback); }
    removeEventListener() {}
    setAttribute() {}
    removeAttribute() {}
    appendChild(child: TestNode) { this.insertBefore(child, null); }
    insertBefore(child: TestNode, sibling: TestNode | null) {
      this.children.splice(sibling ? this.children.indexOf(sibling) : this.children.length, 0, child);
      child.parentNode = this;
    }
    removeChild(child: TestNode) { this.children.splice(this.children.indexOf(child), 1); child.parentNode = null; }
    get text(): string { return this.textContent + this.children.map((child) => child.text).join(''); }
    find(text: string): TestNode | undefined {
      if (this.tagName === 'button' && this.text.trim() === text) return this;
      for (const child of this.children) {
        const match = child.find(text);
        if (match) return match;
      }
      return undefined;
    }
  }
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  vi.stubGlobal('window', { HTMLIFrameElement: class {}, localStorage: { getItem: () => 'en' } });
  const container = new TestNode('div');
  const root = createRoot(container as unknown as HTMLElement);
  return {
    async render(element: ReturnType<typeof createElement>) { await act(async () => root.render(element)); },
    async clickButton(text: string) {
      const button = container.find(text);
      if (!button) throw new Error(`Missing button ${text}: ${container.text}`);
      await act(async () => listeners.get('click')?.({ type: 'click', target: button, button: 0 }));
    },
    unmount: () => act(() => root.unmount()),
  };
}

afterEach(() => vi.unstubAllGlobals());

describe('Phase 3 launch & defaults entries', () => {
  test('App wires onOpenBudget on GuidedWorkbench to open ProjectDefaultsModal without switching to Pro', () => {
    expect(appSource).toContain('ProjectDefaultsModal');
    expect(appSource).toMatch(/<GuidedWorkbench[\s\S]*?onOpenBudget=\{/);
    const handler = /onOpenBudget=\{([^}]*)\}/.exec(appSource)?.[1] ?? '';
    expect(handler).not.toContain('studioMode');
    expect(handler).not.toContain("'pro'");
    expect(appSource).not.toContain("onStudioModeChange('pro')");
  });

  test('App mounts LabHost with onLaunchWithLineup when mode === local and navigates back to blueprint', () => {
    expect(appSource).toContain('<LabHost');
    expect(appSource).toMatch(/<LabHost[\s\S]*?onLaunchWithLineup=\{mode\s*===\s*'local'/);
    expect(appSource).toMatch(/view:\s*'blueprint'/);
  });

  test('the old start dialog is gone from the source tree', () => {
    const remaining = Object.entries(sources)
      .filter(([path, text]) => !path.endsWith('/launchEntries.test.ts') && text.includes('StartRunModal'))
      .map(([path]) => path);
    expect(remaining).toEqual([]);
    expect(source('App.tsx')).toContain('GuidedWorkbench');
  });

  test('LiveRunPanel renders startRealRun only when onOpenStartRun is passed, while RightInspector in Lab omits it', async () => {
    const client = new BatonApiClient();
    const onOpenStartRun = vi.fn();
    const host = mountHost();
    try {
      await host.render(createElement(LiveRunPanel, {
        client,
        onToast: vi.fn(),
        visible: true,
        onSelectRunId: vi.fn(),
        onOpenStartRun,
      }));
      await host.clickButton(label);
      expect(onOpenStartRun).toHaveBeenCalledOnce();
    } finally {
      await host.unmount();
    }

    expect(renderToStaticMarkup(createElement(LiveRunPanel, {
      client: new BatonApiClient(),
      onToast: vi.fn(),
      visible: true,
      onSelectRunId: vi.fn(),
    }))).not.toContain(label);

    expect(renderToStaticMarkup(createElement(RightInspector, {
      mode: 'local',
      client: new BatonApiClient(),
      graph: starter_2tier,
      selectedNodeId: null,
      selectedEdgeId: null,
      onUpdateNode: vi.fn(),
      onUpdateEdge: vi.fn(),
      trace: [],
      stepIndex: 0,
      onJumpToStep: vi.fn(),
      onToast: vi.fn(),
    }))).not.toContain(label);
  });
});
