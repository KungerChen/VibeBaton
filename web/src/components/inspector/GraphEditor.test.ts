import { act, createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, describe, expect, test, vi } from 'vitest';
import { BatonApiClient } from '../../api/client';
import { demoProviderHealth } from '../../data/demoConfig';
import { I18nProvider } from '../../i18n';
import { MESSAGES } from '../../i18n/messages';
import { mount, unmountAll, type TestElement } from '../../testSupport/reactDom';
import type { WorkflowNode } from '../../types/graph';
import { RightInspector } from '../RightInspector';
import { useLabState } from '../lab/useLabState';
import { EdgeEditor, NodeEditor, probeDoctorRole } from './GraphEditor';

const click = (target: TestElement) => act(async () => { target.dispatchEvent(new Event('click', { bubbles: true })); });

afterEach(() => {
  unmountAll();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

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

    const { container } = await mount(createElement(I18nProvider, {
      children: createElement(NodeEditor, {
        node,
        mode: 'demo',
        client,
        providerListId: 'providers',
        onUpdateNode: () => {},
        onToast: () => {},
        onDoctorResult: () => {},
      }),
    }), { locale });

    const doctorBtn = container.find('button', (el) => el.textContent.includes(MESSAGES[locale].nodeReadiness.doctorButton));
    expect(doctorBtn).toBeDefined();
    expect(container.textContent).not.toContain(MESSAGES[locale].nodeReadiness.demoResultNote);
    await click(doctorBtn!);

    // Demo mode only fakes the probe, so the result must say it is simulated.
    expect(container.textContent).toContain(MESSAGES[locale].nodeReadiness.demoResultNote);
    expect(container.textContent).toContain('DeepSeek Harness');
    expect(container.textContent).not.toMatch(/opencode/i);
    if (locale === 'zh') {
      expect(container.textContent).toMatch(/\p{Script=Han}/u);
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

    const { container, render } = await mount(createElement(I18nProvider, {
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

    const btnBefore = container.find('button', (el) => el.textContent.includes(MESSAGES.en.nodeReadiness.doctorButton));
    expect(btnBefore).toBeDefined();

    // Update model prop (simulating blur commit right before mouseup click).
    await render(createElement(I18nProvider, {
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

    const btnAfter = container.find('button', (el) => el.textContent.includes(MESSAGES.en.nodeReadiness.doctorButton));
    expect(btnAfter).toBe(btnBefore);
    await click(btnAfter!);
    expect(client.doctorRole).toHaveBeenCalledWith(expect.objectContaining({
      model: 'deepseek-v4.1-flash@max',
    }));
    expect(container.textContent).toContain('10 ms latency');
    expect(container.textContent).not.toContain(MESSAGES.en.nodeReadiness.demoResultNote);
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
    const node: WorkflowNode = {
      id: 'gate_1',
      type: 'gate_node',
      label: 'Gate',
      position: { x: 0, y: 0 },
    };
    const { container } = await mount(createElement(I18nProvider, {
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
    }), { locale });
    expect(container.textContent).toContain(MESSAGES[locale].lab.reviewSeparation.title);
    expect(container.textContent).toContain(MESSAGES[locale].lab.reviewSeparation.notEvaluated);
    expect(container.textContent).not.toContain(MESSAGES[locale].lab.reviewSeparation.upstreamWriters);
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
    await mount(createElement(Probe));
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
    await mount(createElement(Probe));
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
  });

  test('ignores stale doctor resolve after node config changes while applying fresh probe', async () => {
    let resolveFirst!: (value: { provider: string; ok: boolean; detail: string; install_hint: string; latency_ms: number }) => void;
    let resolveSecond!: (value: { provider: string; ok: boolean; detail: string; install_hint: string; latency_ms: number }) => void;
    const client = new BatonApiClient();
    const doctorSpy = vi.spyOn(client, 'doctorRole')
      .mockImplementationOnce(() => new Promise((resolve) => { resolveFirst = resolve; }))
      .mockImplementationOnce(() => new Promise((resolve) => { resolveSecond = resolve; }));
    const onDoctorResult = vi.fn();

    const nodeA: WorkflowNode = {
      id: 'worker_1',
      type: 'worker_node',
      label: 'Worker',
      role: 'bulk_worker',
      position: { x: 0, y: 0 },
      config: { provider: 'claude_sub', model: 'sonnet@low' },
    };
    const nodeB: WorkflowNode = {
      ...nodeA,
      config: { provider: 'codex_cli', model: 'gpt-5@high' },
    };

    const { container, render } = await mount(createElement(I18nProvider, {
      children: createElement(NodeEditor, {
        node: nodeA,
        mode: 'local',
        client,
        providerListId: 'providers',
        onUpdateNode: () => {},
        onToast: () => {},
        onDoctorResult,
      }),
    }));

    const doctorBtn = container.find('button', (el) => el.textContent.includes(MESSAGES.en.nodeReadiness.doctorButton));
    expect(doctorBtn).toBeDefined();
    await click(doctorBtn!);
    expect(doctorSpy).toHaveBeenCalledTimes(1);

    await render(createElement(I18nProvider, {
      children: createElement(NodeEditor, {
        node: nodeB,
        mode: 'local',
        client,
        providerListId: 'providers',
        onUpdateNode: () => {},
        onToast: () => {},
        onDoctorResult,
      }),
    }));

    await act(async () => {
      resolveFirst({ provider: 'claude_sub', ok: true, detail: 'Stale config A', install_hint: '', latency_ms: 99 });
      await Promise.resolve();
    });

    expect(onDoctorResult).not.toHaveBeenCalled();
    expect(container.textContent).not.toContain('Stale config A');
    expect(container.textContent).not.toContain('99 ms');

    const freshBtn = container.find('button', (el) => el.textContent.includes(MESSAGES.en.nodeReadiness.doctorButton));
    await click(freshBtn!);
    expect(doctorSpy).toHaveBeenCalledTimes(2);

    await act(async () => {
      resolveSecond({ provider: 'codex_cli', ok: true, detail: 'Fresh config B', install_hint: '', latency_ms: 15 });
      await Promise.resolve();
    });

    expect(onDoctorResult).toHaveBeenCalledTimes(1);
    expect(onDoctorResult).toHaveBeenCalledWith(
      expect.objectContaining({ provider: 'codex_cli', detail: 'Fresh config B' }),
      expect.any(Number),
      undefined,
    );
    expect(container.textContent).toContain('Fresh config B');
    expect(container.textContent).toContain('15 ms');
  });

  test('ignores stale doctor reject and timeout after node config changes', async () => {
    vi.useFakeTimers();
    let rejectFirst!: (reason?: unknown) => void;
    const client = new BatonApiClient();
    vi.spyOn(client, 'doctorRole')
      .mockImplementationOnce(() => new Promise((_resolve, reject) => { rejectFirst = reject; }))
      .mockImplementationOnce(() => new Promise(() => {}));
    const onDoctorResult = vi.fn();

    const nodeA: WorkflowNode = {
      id: 'worker_1',
      type: 'worker_node',
      label: 'Worker',
      role: 'bulk_worker',
      position: { x: 0, y: 0 },
      config: { provider: 'claude_sub', model: 'sonnet@low' },
    };
    const nodeB: WorkflowNode = {
      ...nodeA,
      config: { provider: 'codex_cli', model: 'gpt-5@high' },
    };
    const nodeC: WorkflowNode = {
      ...nodeA,
      config: { provider: 'dsh_opencode', model: 'deepseek-v4.1-flash@max' },
    };

    const { container, render } = await mount(createElement(I18nProvider, {
      children: createElement(NodeEditor, {
        node: nodeA,
        mode: 'local',
        client,
        providerListId: 'providers',
        onUpdateNode: () => {},
        onToast: () => {},
        onDoctorResult,
      }),
    }));

    const doctorBtn = () => container.find('button', (el) => el.textContent.includes(MESSAGES.en.nodeReadiness.doctorButton))!;

    await click(doctorBtn());
    await render(createElement(I18nProvider, {
      children: createElement(NodeEditor, {
        node: nodeB,
        mode: 'local',
        client,
        providerListId: 'providers',
        onUpdateNode: () => {},
        onToast: () => {},
        onDoctorResult,
      }),
    }));

    await act(async () => {
      rejectFirst(new Error('Stale network boom'));
      await Promise.resolve();
    });
    expect(container.textContent).not.toContain('Stale network boom');

    await click(doctorBtn());
    await render(createElement(I18nProvider, {
      children: createElement(NodeEditor, {
        node: nodeC,
        mode: 'local',
        client,
        providerListId: 'providers',
        onUpdateNode: () => {},
        onToast: () => {},
        onDoctorResult,
      }),
    }));

    await act(async () => {
      await vi.advanceTimersByTimeAsync(5000);
    });
    expect(container.textContent).not.toContain(MESSAGES.en.nodeReadiness.doctorTimeout);
    expect(onDoctorResult).not.toHaveBeenCalled();
  });

  test('probeDoctorRole swallows late rejection after timeout while still rejecting early errors', async () => {
    vi.useFakeTimers();
    const unhandled: unknown[] = [];
    const onUnhandled = (reason: unknown) => { unhandled.push(reason); };
    const nodeProcess = (globalThis as {
      process?: {
        on(event: 'unhandledRejection', fn: (reason: unknown) => void): void;
        off(event: 'unhandledRejection', fn: (reason: unknown) => void): void;
      };
    }).process;
    nodeProcess?.on('unhandledRejection', onUnhandled);
    try {
      let rejectLate!: (err: Error) => void;
      const lateClient = {
        doctorRole: () => new Promise<never>((_, reject) => { rejectLate = reject; }),
      };
      const timedOutPromise = probeDoctorRole(lateClient, { provider: 'claude_sub', role: 'worker' });
      await vi.advanceTimersByTimeAsync(5000);
      await expect(timedOutPromise).resolves.toBeNull();

      rejectLate(new Error('late transport failure'));
      await vi.advanceTimersByTimeAsync(0);
      expect(unhandled).toEqual([]);

      const earlyClient = {
        doctorRole: () => Promise.reject(new Error('immediate failure')),
      };
      await expect(probeDoctorRole(earlyClient, { provider: 'claude_sub', role: 'worker' }))
        .rejects.toThrow('immediate failure');
    } finally {
      nodeProcess?.off('unhandledRejection', onUnhandled);
    }
  });

  test('EditableField wraps fields in a div without nested label elements and links label to input via htmlFor/id', () => {
    const markup = renderToStaticMarkup(createElement(EdgeEditor, {
      edge: { id: 'e1', source: 'a', target: 'b' },
      onUpdateEdge: () => {},
    }));
    expect(markup).not.toMatch(/<label\b[^>]*>(?:(?!<\/label>)[\s\S])*?<label\b/i);
    expect(markup).toContain('<div class="right-inspector__field">');
    const matches = [...markup.matchAll(/<div class="right-inspector__field"><label[^>]*for="([^"]+)"[^>]*>[\s\S]*?<\/label><input[^>]*id="([^"]+)"/g)];
    expect(matches.length).toBeGreaterThanOrEqual(2);
    for (const [, htmlFor, inputId] of matches) {
      expect(htmlFor).toBeTruthy();
      expect(inputId).toBe(htmlFor);
    }
  });
});
