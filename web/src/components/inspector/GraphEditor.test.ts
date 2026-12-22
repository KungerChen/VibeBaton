import { act, createElement } from 'react';
import { createRoot } from 'react-dom/client';
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, test, vi } from 'vitest';
import { BatonApiClient } from '../../api/client';
import { demoProviderHealth } from '../../data/demoConfig';
import { I18nProvider } from '../../i18n';
import { MESSAGES } from '../../i18n/messages';
import type { WorkflowNode } from '../../types/graph';
import { RightInspector } from '../RightInspector';
import { useLabState } from '../lab/useLabState';
import { EdgeEditor, NodeEditor } from './GraphEditor';

function createDomHarness(locale: 'en' | 'zh' = 'en') {
  type Listener = (event: { type: string; target: TestNode; button: number }) => void;
  const listeners = new Map<string, Listener>();
  const documentObj = {
    createElement: (tag: string) => new TestNode(tag),
    createElementNS: (_ns: string, tag: string) => new TestNode(tag),
    createTextNode: (text: string) => new TestNode('#text', text),
    addEventListener() {},
  };

  class TestNode {
    readonly nodeType: number;
    readonly ownerDocument = documentObj;
    readonly children: TestNode[] = [];
    readonly style = {};
    readonly attrs = new Map<string, string>();
    parentNode: TestNode | null = null;
    value = '';
    validity = { valid: true };

    constructor(readonly tagName: string, public textContent = '') {
      this.nodeType = tagName === '#text' ? 3 : 1;
    }

    addEventListener(type: string, cb: Listener, capture: boolean) {
      if (!capture) listeners.set(type, cb);
    }
    setAttribute(name: string, val: string) { this.attrs.set(name, val); }
    removeAttribute(name: string) { this.attrs.delete(name); }
    appendChild(child: TestNode) { this.insertBefore(child, null); }
    insertBefore(child: TestNode, sibling: TestNode | null) {
      const idx = sibling ? this.children.indexOf(sibling) : this.children.length;
      this.children.splice(idx, 0, child);
      child.parentNode = this;
    }
    removeChild(child: TestNode) {
      this.children.splice(this.children.indexOf(child), 1);
      child.parentNode = null;
    }
    get text(): string {
      return this.textContent + this.children.map((c) => c.text).join('');
    }
    find(tag: string, predicate?: (n: TestNode) => boolean): TestNode | undefined {
      if (this.tagName === tag && (!predicate || predicate(this))) return this;
      for (const child of this.children) {
        const match = child.find(tag, predicate);
        if (match) return match;
      }
      return undefined;
    }
  }

  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  vi.stubGlobal('window', {
    HTMLIFrameElement: class HTMLIFrameElement {},
    localStorage: { getItem: () => locale },
  });

  const container = new TestNode('DIV');
  return {
    container,
    click(target: TestNode) {
      const listener = listeners.get('click');
      if (!listener) throw new Error('Missing click listener');
      listener({ type: 'click', target, button: 0 });
    },
  };
}

describe('GraphEditor DSH hints and DoctorControl stability', () => {
  test.each(['en', 'zh'] as const)('demoProviderHealth DSH hint in %s contains DeepSeek Harness and zero opencode', (locale) => {
    const health = demoProviderHealth('dsh_opencode', locale);
    expect(health.install_hint).toContain('DeepSeek Harness');
    expect(health.install_hint).not.toMatch(/opencode/i);
    if (locale === 'zh') {
      expect(health.install_hint).toMatch(/\p{Script=Han}/u);
    }
  });

  test.each(['en', 'zh'] as const)('NodeEditor renders localized DSH hint without leaking OPENCODE_API_KEY in %s', async (locale) => {
    const client = new BatonApiClient();
    vi.spyOn(client, 'doctorRole').mockResolvedValueOnce({
      provider: 'dsh_opencode',
      ok: false,
      detail: 'Missing in standalone demo.',
      install_hint: 'Install the DeepSeek Harness CLI and set OPENCODE_API_KEY.',
      latency_ms: 12,
    });

    const node: WorkflowNode = {
      id: 'worker_1',
      type: 'worker_node',
      label: 'Worker',
      role: 'bulk_worker',
      position: { x: 0, y: 0 },
      config: { provider: 'dsh_opencode', model: 'deepseek-v4.1-flash@max' },
    };

    const { container, click } = createDomHarness(locale);
    const root = createRoot(container as unknown as HTMLElement);
    try {
      await act(async () => {
        root.render(createElement(I18nProvider, {
          children: createElement(NodeEditor, {
            node,
            mode: 'demo',
            client,
            providerListId: 'providers',
            onUpdateNode: () => {},
            onToast: () => {},
            onDoctorResult: () => {},
          }),
        }));
      });

      const doctorBtn = container.find('button', (el) => el.text.includes(MESSAGES[locale].nodeReadiness.doctorButton));
      expect(doctorBtn).toBeDefined();
      expect(container.text).not.toContain(MESSAGES[locale].nodeReadiness.demoResultNote);
      await act(async () => click(doctorBtn!));

      // Demo mode only fakes the probe, so the result must say it is simulated.
      expect(container.text).toContain(MESSAGES[locale].nodeReadiness.demoResultNote);
      expect(container.text).toContain('DeepSeek Harness');
      expect(container.text).not.toMatch(/opencode/i);
      if (locale === 'zh') {
        expect(container.text).toMatch(/\p{Script=Han}/u);
      }
    } finally {
      try {
        act(() => root.unmount());
      } finally {
        vi.unstubAllGlobals();
      }
    }
  });

  test('does not remount the connection-test button DOM element when model or provider changes', async () => {
    const client = new BatonApiClient();
    vi.spyOn(client, 'doctorRole').mockResolvedValue({
      provider: 'dsh_opencode',
      ok: true,
      detail: 'Ready',
      install_hint: '',
      latency_ms: 10,
    });

    const baseNode: WorkflowNode = {
      id: 'worker_1',
      type: 'worker_node',
      label: 'Worker',
      role: 'bulk_worker',
      position: { x: 0, y: 0 },
      config: { provider: 'dsh_opencode', model: 'deepseek-v4.1-flash@low' },
    };

    const { container, click } = createDomHarness('en');
    const root = createRoot(container as unknown as HTMLElement);
    try {
      await act(async () => {
        root.render(createElement(I18nProvider, {
          children: createElement(NodeEditor, {
            node: baseNode,
            mode: 'local',
            client,
            providerListId: 'providers',
            onUpdateNode: () => {},
            onToast: () => {},
            onDoctorResult: () => {},
          }),
        }));
      });

      const btnBefore = container.find('button', (el) => el.text.includes(MESSAGES.en.nodeReadiness.doctorButton));
      expect(btnBefore).toBeDefined();

      // Update model prop (simulating blur commit right before mouseup click).
      await act(async () => {
        root.render(createElement(I18nProvider, {
          children: createElement(NodeEditor, {
            node: { ...baseNode, config: { provider: 'dsh_opencode', model: 'deepseek-v4.1-flash@max' } },
            mode: 'local',
            client,
            providerListId: 'providers',
            onUpdateNode: () => {},
            onToast: () => {},
            onDoctorResult: () => {},
          }),
        }));
      });

      const btnAfter = container.find('button', (el) => el.text.includes(MESSAGES.en.nodeReadiness.doctorButton));
      expect(btnAfter).toBe(btnBefore);
      await act(async () => click(btnAfter!));
      expect(client.doctorRole).toHaveBeenCalledWith(expect.objectContaining({
        model: 'deepseek-v4.1-flash@max',
      }));
      expect(container.text).toContain('10 ms latency');
      expect(container.text).not.toContain(MESSAGES.en.nodeReadiness.demoResultNote);
    } finally {
      try {
        act(() => root.unmount());
      } finally {
        vi.unstubAllGlobals();
      }
    }
  });

  test('renders canvas-immediate helper note in static markup', () => {
    const node: WorkflowNode = {
      id: 'worker_1',
      type: 'worker_node',
      label: 'Worker',
      role: 'bulk_worker',
      position: { x: 0, y: 0 },
      config: { provider: 'dsh_opencode', model: 'deepseek-v4.1-flash@max' },
    };
    const markup = renderToStaticMarkup(createElement(NodeEditor, {
      node,
      mode: 'local',
      client: new BatonApiClient(),
      providerListId: 'providers',
      onUpdateNode: () => {},
      onToast: () => {},
      onDoctorResult: () => {},
    }));
    expect(markup).toContain(MESSAGES.en.inspector.canvasImmediateNote.replaceAll("'", '&#x27;').replaceAll('>', '&gt;'));
    expect(markup).not.toContain(MESSAGES.en.inspector.saveHotReload);
    expect(markup).not.toContain('<form');
  });

  test('edge editor shows example values as placeholders for both handles', () => {
    const markup = renderToStaticMarkup(createElement(EdgeEditor, {
      edge: { id: 'e1', source: 'a', target: 'b' },
      onUpdateEdge: () => {},
    }));
    const { fields } = MESSAGES.en.inspector;
    expect(markup).toContain(fields.sourceHandle);
    expect(markup).toContain(`placeholder="${fields.sourceHandlePlaceholder}"`);
    expect(markup).toContain(`placeholder="${fields.targetHandlePlaceholder}"`);
  });

  test.each([
    ['gate_node', undefined],
    ['merge_node', undefined],
    ['router_node', undefined],
    ['reviewer_node', 'milestone_reviewer'],
  ] as const)('renders upstream writers and separation badge for %s review nodes', (type, role) => {
    const node: WorkflowNode = {
      id: 'review_1',
      type,
      label: 'Review',
      ...(role ? { role } : {}),
      position: { x: 0, y: 0 },
      config: { provider: 'claude_sub', model: 'opus@high' },
    };
    const markup = renderToStaticMarkup(createElement(NodeEditor, {
      node,
      mode: 'local',
      client: new BatonApiClient(),
      providerListId: 'providers',
      onUpdateNode: () => {},
      onToast: () => {},
      onDoctorResult: () => {},
      reviewSeparation: {
        policy: 'strict',
        evaluated: true,
        nodes: [{ node_id: 'review_1', upstream_writers: ['worker_a', 'worker_b'], status: 'conflict' }],
      },
    }));
    const copy = MESSAGES.en.lab.reviewSeparation;
    expect(markup).toContain(copy.title);
    expect(markup).toContain(copy.upstreamWriters);
    expect(markup).toContain('worker_a');
    expect(markup).toContain('worker_b');
    expect(markup).toContain(copy.conflict);
  });

  test.each(['en', 'zh'] as const)('shows notEvaluated for review nodes when separation is not evaluated in %s', async (locale) => {
    const { container } = createDomHarness(locale);
    const root = createRoot(container as unknown as HTMLElement);
    try {
      const node: WorkflowNode = {
        id: 'gate_1',
        type: 'gate_node',
        label: 'Gate',
        position: { x: 0, y: 0 },
      };
      await act(async () => {
        root.render(createElement(I18nProvider, {
          children: createElement(NodeEditor, {
            node,
            mode: 'demo',
            client: new BatonApiClient(),
            providerListId: 'providers',
            onUpdateNode: () => {},
            onToast: () => {},
            onDoctorResult: () => {},
            reviewSeparation: { evaluated: false },
          }),
        }));
      });
      expect(container.text).toContain(MESSAGES[locale].lab.reviewSeparation.title);
      expect(container.text).toContain(MESSAGES[locale].lab.reviewSeparation.notEvaluated);
      expect(container.text).not.toContain(MESSAGES[locale].lab.reviewSeparation.upstreamWriters);
    } finally {
      try {
        act(() => root.unmount());
      } finally {
        vi.unstubAllGlobals();
      }
    }
  });

  test('does not show the review separation panel for non-review nodes', () => {
    const node: WorkflowNode = {
      id: 'worker_1',
      type: 'worker_node',
      label: 'Worker',
      position: { x: 0, y: 0 },
    };
    const markup = renderToStaticMarkup(createElement(NodeEditor, {
      node,
      mode: 'local',
      client: new BatonApiClient(),
      providerListId: 'providers',
      onUpdateNode: () => {},
      onToast: () => {},
      onDoctorResult: () => {},
      reviewSeparation: { evaluated: false },
    }));
    expect(markup).not.toContain(MESSAGES.en.lab.reviewSeparation.title);
  });

  test('shows evaluated upstream writers and conflict badge from useLabState graph through RightInspector', async () => {
    vi.useFakeTimers();
    const reviewSeparation = {
      policy: 'strict' as const,
      evaluated: true,
      nodes: [{ node_id: 'gate', upstream_writers: ['worker_a', 'worker_b'], status: 'conflict' as const }],
    };
    const fetchImpl = vi.fn<typeof fetch>(async (input) => {
      const url = String(input);
      if (url === '/api/health') return Response.json({ status: 'ok', version: 'test' });
      if (url === '/api/presets') return Response.json({ presets: [] });
      if (url === '/api/graph/validate') {
        return Response.json({
          valid: true, errors: [], warnings: [], entry_nodes: ['plan'], has_cycles: false,
          review_separation: reviewSeparation,
        });
      }
      if (url === '/api/graph/simulate') {
        return Response.json({ status: 'completed', visited_nodes: [], trace: [] });
      }
      return Response.json({});
    });
    const client = new BatonApiClient('', fetchImpl);
    await client.init();
    const onToast = vi.fn();
    let lab!: ReturnType<typeof useLabState>;
    function Probe() {
      lab = useLabState({ client, apiMode: 'local', active: true, locale: 'en', onToast });
      return null;
    }
    const { container } = createDomHarness('en');
    const root = createRoot(container as unknown as HTMLElement);
    try {
      await act(async () => { root.render(createElement(Probe)); });
      await act(async () => { await vi.advanceTimersByTimeAsync(301); });

      expect(lab.reviewSeparation).toEqual(reviewSeparation);
      expect(lab.graph.nodes.find(({ id }) => id === 'gate')).toBeDefined();
      const markup = renderToStaticMarkup(createElement(RightInspector, {
        mode: 'local',
        client,
        graph: lab.graph,
        selectedNodeId: 'gate',
        selectedEdgeId: null,
        onUpdateNode: () => {},
        onUpdateEdge: () => {},
        trace: [],
        stepIndex: 0,
        onJumpToStep: () => {},
        onToast: () => {},
      }));
      expect(markup).toContain(MESSAGES.en.lab.reviewSeparation.upstreamWriters);
      expect(markup).toContain('worker_a');
      expect(markup).toContain('worker_b');
      expect(markup).toContain(MESSAGES.en.lab.reviewSeparation.conflict);
    } finally {
      try {
        act(() => root.unmount());
      } finally {
        vi.useRealTimers();
        vi.unstubAllGlobals();
      }
    }
  });

  test('shows not evaluated review separation from demo useLabState graph without server requests', async () => {
    vi.useFakeTimers();
    const fetchImpl = vi.fn<typeof fetch>();
    const client = new BatonApiClient('', fetchImpl);
    const onToast = vi.fn();
    let lab!: ReturnType<typeof useLabState>;
    function Probe() {
      lab = useLabState({ client, apiMode: 'demo', active: true, locale: 'en', onToast });
      return null;
    }
    const { container } = createDomHarness('en');
    const root = createRoot(container as unknown as HTMLElement);
    try {
      await act(async () => { root.render(createElement(Probe)); });
      await act(async () => { await vi.advanceTimersByTimeAsync(301); });

      expect(lab.reviewSeparation).toEqual({ evaluated: false });
      expect(fetchImpl).not.toHaveBeenCalled();
      const markup = renderToStaticMarkup(createElement(RightInspector, {
        mode: 'demo',
        client,
        graph: lab.graph,
        selectedNodeId: 'gate',
        selectedEdgeId: null,
        onUpdateNode: () => {},
        onUpdateEdge: () => {},
        trace: [],
        stepIndex: 0,
        onJumpToStep: () => {},
        onToast: () => {},
      }));
      expect(markup).toContain(MESSAGES.en.lab.reviewSeparation.notEvaluated);
      expect(markup).not.toContain(MESSAGES.en.lab.reviewSeparation.upstreamWriters);
    } finally {
      try {
        act(() => root.unmount());
      } finally {
        vi.useRealTimers();
        vi.unstubAllGlobals();
      }
    }
  });
});
