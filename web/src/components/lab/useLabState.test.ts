import { act, createElement } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, describe, expect, test, vi } from 'vitest';
import { BatonApiClient, type ApiMode } from '../../api/client';
import { flagship_4tier, presetToItem, starter_2tier } from '../../data/presets';
import { simulateGraph, validateGraph } from '../../engine/localSimulator';
import { buildShareUrl } from '../../engine/shareUrl';
import { createRunStore } from '../../state/runStore';
import { useLabState } from './useLabState';

function createTestContainer() {
  const doc = {
    createElement: (tag: string) => new TestNode(tag),
    createElementNS: (_ns: string, tag: string) => new TestNode(tag),
    createTextNode: (text: string) => new TestNode('#text', text),
    addEventListener() {},
    removeEventListener() {},
  };
  class TestNode {
    readonly nodeType: number;
    readonly ownerDocument = doc;
    readonly children: TestNode[] = [];
    readonly style: Record<string, string> = {};
    readonly attrs = new Map<string, string>();
    parentNode: TestNode | null = null;
    constructor(readonly tagName: string, public textContent = '') {
      this.nodeType = tagName === '#text' ? 3 : 1;
    }
    addEventListener() {}
    removeEventListener() {}
    setAttribute(k: string, v: string) { this.attrs.set(k, v); }
    removeAttribute(k: string) { this.attrs.delete(k); }
    appendChild(c: TestNode) { this.insertBefore(c, null); }
    insertBefore(c: TestNode, s: TestNode | null) {
      const idx = s ? this.children.indexOf(s) : this.children.length;
      this.children.splice(idx, 0, c);
      c.parentNode = this;
    }
    removeChild(c: TestNode) {
      this.children.splice(this.children.indexOf(c), 1);
      c.parentNode = null;
    }
  }
  return new TestNode('DIV');
}

function createSpyLabClient() {
  const client = new BatonApiClient();
  client.mode = 'local';
  vi.spyOn(client, 'listPresets').mockResolvedValue([presetToItem(starter_2tier), presetToItem(flagship_4tier)]);
  vi.spyOn(client, 'getPreset').mockImplementation(async (id) =>
    structuredClone(id === flagship_4tier.id ? flagship_4tier : starter_2tier));
  vi.spyOn(client, 'validate').mockImplementation(async (graph) => validateGraph(graph));
  vi.spyOn(client, 'simulate').mockImplementation(async (graph, scenario) => simulateGraph(graph, scenario));
  vi.spyOn(client, 'getRoles').mockResolvedValue(null);
  vi.spyOn(client, 'doctorRole').mockImplementation(async (req) => ({
    provider: req.provider ?? 'codex_sub', ok: true, detail: 'ok', latency_ms: 1, install_hint: '',
  }));
  return client;
}

describe('useLabState isolation, persistence, and recipe hash loading', () => {
  let root: Root | undefined;

  afterEach(() => {
    act(() => root?.unmount());
    root = undefined;
    vi.unstubAllGlobals();
    vi.useRealTimers();
  });

  function stubNodeGlobals() {
    const storage = new Map<string, string>();
    vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
    vi.stubGlobal('window', {
      HTMLIFrameElement: class HTMLIFrameElement {},
      localStorage: {
        getItem: (k: string) => storage.get(k) ?? null,
        setItem: (k: string, v: string) => { storage.set(k, v); },
        removeItem: (k: string) => { storage.delete(k); },
      },
    });
  }

  test('Lab actions leave live runStore untouched and call only read-only LabClient methods', async () => {
    vi.useFakeTimers();
    stubNodeGlobals();

    const client = createSpyLabClient();
    const liveOrWriteMethods = [
      vi.spyOn(client, 'listRuns'),
      vi.spyOn(client, 'getRun'),
      vi.spyOn(client, 'getLatestRun'),
      vi.spyOn(client, 'startRun'),
      vi.spyOn(client, 'controlRun'),
      vi.spyOn(client, 'saveGuidedSession'),
      vi.spyOn(client, 'setBudgetProfile'),
      vi.spyOn(client, 'updateRole'),
    ];
    const runStore = createRunStore({ client, onError: vi.fn() });
    const beforeState = runStore.getState();

    const onToast = vi.fn();
    let lab!: ReturnType<typeof useLabState>;

    function Probe({ active }: { active: boolean }) {
      lab = useLabState({
        client,
        apiMode: 'local',
        active,
        locale: 'en',
        onToast,
      });
      return null;
    }

    const container = createTestContainer();
    root = createRoot(container as unknown as HTMLElement);

    await act(async () => {
      root!.render(createElement(Probe, { active: true }));
    });

    await act(async () => {
      await lab.onSelectPreset('flagship_4tier');
    });
    expect(lab.graph.id).toBe('flagship_4tier');

    const firstNodeId = lab.graph.nodes[0].id;
    await act(async () => {
      lab.onUpdateNode(firstNodeId, { label: 'Custom Lab Node' });
      lab.onAddNode('worker_node');
    });

    await act(async () => {
      await vi.advanceTimersByTimeAsync(500);
    });

    await act(async () => {
      lab.onToggleReplay();
    });

    expect(runStore.getState()).toBe(beforeState);
    expect(lab.replayActive).toBe(true);
    expect(client.getPreset).toHaveBeenCalledWith('flagship_4tier');
    expect(client.validate).toHaveBeenCalled();
    expect(client.simulate).toHaveBeenCalled();
    for (const method of liveOrWriteMethods) {
      expect(method).toHaveBeenCalledTimes(0);
    }
  });

  test('switches the unsupported escalation to the flagship graph and starts replaying the specialist handoff', async () => {
    vi.useFakeTimers();
    stubNodeGlobals();
    const client = createSpyLabClient();
    const onToast = vi.fn();
    let lab!: ReturnType<typeof useLabState>;
    function Probe() {
      lab = useLabState({ client, onToast, apiMode: 'local', active: true, locale: 'en' });
      return null;
    }
    root = createRoot(createTestContainer() as unknown as HTMLElement);
    await act(async () => { root!.render(createElement(Probe)); });
    expect(lab.graph.id).toBe('starter_2tier');
    await act(async () => lab.onScenarioSelect('escalate'));
    expect(lab.scenarioSupport.escalate.supported).toBe(false);
    await act(async () => { await lab.onSwitchPresetScenario('flagship_4tier', 'escalate'); });
    await act(async () => { await vi.advanceTimersByTimeAsync(301); });
    expect(lab.graph.id).toBe('flagship_4tier');
    expect(lab.scenario).toBe('escalate');
    expect(lab.playing).toBe(true);
    expect(lab.stepIndex).toBeGreaterThan(0);
    expect(lab.trace).toEqual(expect.arrayContaining([expect.objectContaining({ edge_id: 'e9' })]));
  });

  test('preserves Lab sketch across active=false -> active=true and loads #recipe= hashes offline', async () => {
    stubNodeGlobals();

    const client = createSpyLabClient();
    const onToast = vi.fn();
    let lab!: ReturnType<typeof useLabState>;

    function Probe({
      active,
      apiMode = 'local',
      sharedRecipeHash,
    }: {
      active: boolean;
      apiMode?: ApiMode | null;
      sharedRecipeHash?: string;
    }) {
      lab = useLabState({
        client,
        apiMode,
        active,
        locale: 'en',
        onToast,
        sharedRecipeHash,
      });
      return null;
    }

    const container = createTestContainer();
    root = createRoot(container as unknown as HTMLElement);

    await act(async () => {
      root!.render(createElement(Probe, { active: true }));
    });

    const targetNodeId = lab.graph.nodes[0].id;
    const editedLabel = 'Preserved Lab Draft Label';
    await act(async () => {
      lab.onUpdateNode(targetNodeId, { label: editedLabel });
    });

    await act(async () => {
      root!.render(createElement(Probe, { active: false }));
    });
    await act(async () => {
      root!.render(createElement(Probe, { active: true }));
    });

    expect(lab.graph.nodes.find((node) => node.id === targetNodeId)?.label).toBe(editedLabel);

    act(() => root!.unmount());

    // Valid #recipe= hash loads in offline/demo mode.
    const validHash = new URL(buildShareUrl(flagship_4tier, 'http://localhost:8765/')).hash;
    const container2 = createTestContainer();
    root = createRoot(container2 as unknown as HTMLElement);
    await act(async () => {
      root!.render(createElement(Probe, {
        active: true,
        apiMode: 'demo',
        sharedRecipeHash: validHash,
      }));
    });
    expect(lab.graph.id).toBe(flagship_4tier.id);

    act(() => root!.unmount());

    // Malformed #recipe= hash triggers an error toast.
    const toastMalformed = vi.fn();
    function ProbeMalformed() {
      lab = useLabState({
        client,
        apiMode: 'demo',
        active: true,
        locale: 'en',
        onToast: toastMalformed,
        sharedRecipeHash: '#recipe=not-valid-base64',
      });
      return null;
    }
    const container3 = createTestContainer();
    root = createRoot(container3 as unknown as HTMLElement);
    await act(async () => {
      root!.render(createElement(ProbeMalformed));
    });
    expect(toastMalformed).toHaveBeenCalledWith(expect.any(String), 'err');
  });

  test('requests review separation evaluation and stores the top-level response state', async () => {
    vi.useFakeTimers();
    stubNodeGlobals();
    const reviewSeparation = {
      policy: 'strict' as const,
      evaluated: true,
      nodes: [{ node_id: 'gate_1', upstream_writers: ['worker_1'], status: 'conflict' as const }],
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
    root = createRoot(createTestContainer() as unknown as HTMLElement);
    await act(async () => { root!.render(createElement(Probe)); });
    await act(async () => { await vi.advanceTimersByTimeAsync(301); });

    expect(lab.reviewSeparation).toEqual(reviewSeparation);
    const validateCall = fetchImpl.mock.calls.find(([url]) => String(url) === '/api/graph/validate');
    expect(validateCall).toBeDefined();
    expect(validateCall![1]?.method).toBe('POST');
    expect(JSON.parse(String(validateCall![1]?.body))).toEqual({
      graph: lab.graph,
      include_review_separation: true,
    });
  });

  test('demo mode reports review separation as not evaluated without server requests', async () => {
    vi.useFakeTimers();
    stubNodeGlobals();
    const fetchImpl = vi.fn<typeof fetch>();
    const client = new BatonApiClient('', fetchImpl);
    const onToast = vi.fn();
    let lab!: ReturnType<typeof useLabState>;
    function Probe() {
      lab = useLabState({ client, apiMode: 'demo', active: true, locale: 'en', onToast });
      return null;
    }
    root = createRoot(createTestContainer() as unknown as HTMLElement);
    await act(async () => { root!.render(createElement(Probe)); });
    await act(async () => { await vi.advanceTimersByTimeAsync(301); });

    expect(lab.reviewSeparation).toEqual({ evaluated: false });
    expect(fetchImpl).not.toHaveBeenCalled();
    expect(onToast).not.toHaveBeenCalled();
  });
});
