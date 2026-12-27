import { describe, expect, test, vi } from 'vitest';
import { AssistantApiClient, detectSecret } from './api';
import type {
  AssistantConfig, AssistantExportRequest, AssistantModelsResponse, AssistantProfile, AssistantProfileResponse,
  AssistantUsage, CardView, ChatEvent, LogRecord, LogSession, MemoryItem, MemoryOverview, ProbeResponse,
} from './types';

const encoder = new TextEncoder();
const sessionId = 'session-1';
const workspace = { path: '/projects/fixture', generation: 7 };
const cardPayload = {
  card_id: 'card/with space', action: 'set_project_limits', scope: 'project',
  rows: [{ label: 'Max runs', before: 4, after: 0 }], notes: ['Zero removes the limit.'],
  workspace_path: '~/fixture', workspace_generation: workspace.generation, after_repo_read: true, relaxing: true,
  status: 'pending', receipt: null, reason: null, replayed: false, created_at: 1_796_515_200.125,
};
const card = {
  cardId: cardPayload.card_id, action: 'set_project_limits', scope: 'project',
  rows: cardPayload.rows, notes: cardPayload.notes, workspacePath: '~/fixture', workspaceGeneration: 7,
  afterRepoRead: true, relaxing: true, status: 'pending', replayed: false, createdAt: cardPayload.created_at,
} satisfies CardView;
const config = {
  mode: 'api', cli: { provider: '', model: '', effort: null },
  api: { source: 'custom', base_url: 'https://model.example/v1', model: 'fixture-model', effort: null, headers: {} },
  probes: {}, api_key_masked: '****',
  advanced: { context_window_tokens: 128000, compact_ratio: 0.8, tool_call_cap: 50,
    max_message_chars: 100000, session_idle_hours: 24 },
} satisfies AssistantConfig;

function frame(event: ChatEvent, newline = '\n'): string {
  const { type, ...payload } = event;
  return [`event: ${type}`, `data: ${JSON.stringify(payload)}`, '', ''].join(newline);
}

function eventStream(body: BodyInit): Response {
  return new Response(body, { headers: { 'Content-Type': 'text/event-stream; charset=utf-8' } });
}

describe('AssistantApiClient', () => {
  test('streams typed events in order across arbitrary byte boundaries', async () => {
    const events: ChatEvent[] = [
      { type: 'status', session_id: sessionId, phase: 'starting' },
      { type: 'status', session_id: sessionId, phase: 'answering', tier: 'query_on_demand_stream',
        channel: 'api', provider: 'custom', model: 'fixture-model' },
      { type: 'status', session_id: sessionId, phase: 'tool', name: 'get_task_detail' },
      { type: 'tool', session_id: sessionId, name: 'get_task_detail', ok: true },
      { type: 'delta', session_id: sessionId, text: '检查通过' },
      { type: 'done', session_id: sessionId, text: '检查通过', stopped: false, tier: 'query_on_demand_stream',
        references: [{ run_id: 'run-1', task_id: null }], usage: { prompt_tokens: 10, completion_tokens: 4 },
        reported_cost_usd: null, workspace },
    ];
    const multipartDelta = `event: delta\r\ndata: {"session_id":"${sessionId}",\r\ndata: "text":"检查通过"}\r\n\r\n`;
    const script = ': heartbeat\r\n\r\n'
      + events.map((event) => event.type === 'delta' ? multipartDelta : frame(event, '\r\n')).join('');
    const bytes = encoder.encode(script);
    const body = new ReadableStream<Uint8Array>({
      start(controller) {
        for (let i = 0; i < bytes.length; i += 1) controller.enqueue(bytes.subarray(i, i + 1));
        controller.close();
      },
    });
    const fetch = vi.fn<typeof globalThis.fetch>().mockResolvedValue(eventStream(body));
    const client = new AssistantApiClient(fetch);
    const onEvent = vi.fn<(event: ChatEvent) => void>();
    const request = { message: 'What passed?', view: { run_id: 'run-1', task_id: null, locale: 'zh' } } as const;

    await client.startChat(request, onEvent).finished;

    expect(fetch).toHaveBeenCalledExactlyOnceWith('/api/assistant/chat', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', Accept: 'text/event-stream' },
      body: JSON.stringify(request), signal: expect.any(AbortSignal),
    });
    expect(onEvent.mock.calls.map(([event]) => event)).toEqual(events);
  });

  test('decodes the backend attachment events and drops unknown event names', async () => {
    const boundary = {
      code: 'BOUNDARY_FINAL_MERGE', title: 'Merging to main requires final sign-off', reason: 'The final merge gate applies.',
      alternative: 'Review the changes in Sign-off.',
    };
    const done: ChatEvent = {
      type: 'done', session_id: sessionId, text: 'Here are the available actions.', stopped: false,
      tier: 'page_only', references: [], usage: null, reported_cost_usd: null, workspace,
    };
    const payloads = [
      ['card', cardPayload],
      ['boundary', { ...boundary, entry_route: '#/run/run%2Fone%20two/signoff' }],
      ['navigate', { route: '#/settings/providers', label: 'Providers' }],
      ['navigate', { route: 'https://example.invalid/', label: 'External' }],
    ] as const;
    const body = payloads.map(([name, payload]) =>
      `event: ${name}\ndata: ${JSON.stringify({ session_id: sessionId, ...payload })}\n\n`).join('')
      + 'event: unknown\ndata: malformed\n\n' + frame(done);
    const fetch = vi.fn<typeof globalThis.fetch>().mockResolvedValueOnce(eventStream(body));
    const client = new AssistantApiClient(fetch);
    const events: ChatEvent[] = [];

    await client.startChat({ message: 'Show actions' }, (event) => events.push(event)).finished;

    expect(events).toEqual([
      { type: 'card', session_id: sessionId, card },
      { type: 'boundary', session_id: sessionId, boundary: {
        ...boundary, entryRoute: { view: 'run', runId: 'run/one two', stage: 'signoff' },
      } },
      { type: 'navigate', session_id: sessionId, navigate: {
        route: { view: 'settings', section: 'providers' }, label: 'Providers',
      } },
      done,
    ]);
  });

  test('decodes a question group and drops malformed ones without ending the stream', async () => {
    const valid = {
      question_group_id: 'a1b2c3d4e5f6', workspace_path: workspace.path, workspace_generation: workspace.generation,
      questions: [{ id: 'q_1', prompt: 'Which database?', allow_custom: true, options: [
        { id: 'opt_1', label: 'SQLite', description: 'Single file', recommended: true },
        { id: 'opt_2', label: 'Postgres', recommended: false },
      ] }],
    };
    const option = valid.questions[0].options[1];
    const item = valid.questions[0];
    const malformed: unknown[] = [
      { ...valid, question_group_id: '' },
      { ...valid, workspace_generation: '7' },
      { ...valid, workspace_path: 7 },
      { ...valid, questions: [] },
      { ...valid, questions: Array(5).fill(item) },
      { ...valid, questions: [item, item] },
      { ...valid, questions: [{ ...item, allow_custom: 'yes' }] },
      { ...valid, questions: [{ ...item, prompt: '  ' }] },
      { ...valid, questions: [{ ...item, options: [option] }] },
      { ...valid, questions: [{ ...item, options: [option, option] }] },
      { ...valid, questions: [{ ...item, options: [{ ...option, recommended: true }, { ...option, id: 'opt_3', recommended: true }] }] },
      { ...valid, questions: [{ ...item, options: [option, { ...option, id: 'opt_3', label: 3 }] }] },
      { ...valid, questions: [{ ...item, options: [option, { ...option, id: 'opt_3', description: null }] }] },
    ];
    const done: ChatEvent = {
      type: 'done', session_id: sessionId, text: 'Choose first.', stopped: false,
      tier: 'page_only', references: [], usage: null, reported_cost_usd: null, workspace,
    };
    const body = malformed.map((payload) => `event: question\ndata: ${JSON.stringify({ session_id: sessionId, ...payload as object })}\n\n`).join('')
      + 'event: question\ndata: {broken\n\n'
      + `event: question\ndata: ${JSON.stringify(valid)}\n\n`
      + `event: question\ndata: ${JSON.stringify({ session_id: sessionId, ...valid })}\n\n` + frame(done);
    const fetch = vi.fn<typeof globalThis.fetch>().mockResolvedValueOnce(eventStream(body));
    const events: ChatEvent[] = [];

    await new AssistantApiClient(fetch).startChat({ message: 'Plan it' }, (event) => events.push(event)).finished;

    expect(events).toEqual([
      { type: 'question', session_id: sessionId, question: {
        groupId: valid.question_group_id, workspacePath: workspace.path, workspaceGeneration: workspace.generation,
        status: 'pending', questions: [{ id: 'q_1', prompt: 'Which database?', allowCustom: true, options: [
          { id: 'opt_1', label: 'SQLite', description: 'Single file', recommended: true },
          { id: 'opt_2', label: 'Postgres' },
        ] }],
      } },
      done,
    ]);
  });

  test('posts to encoded card routes and reads the workspace details from Studio', async () => {
    const executed = { status: 'executed', receipt: { daily_cost_limit: 0 } };
    const replay = { status: 'failed', reason: 'invalid_limits', replayed: true };
    const refreshed = { ...cardPayload, card_id: 'fresh-card', workspace_generation: 8, created_at: cardPayload.created_at + 1 };
    const details = { ...workspace, is_git_repo: true, branch: null, has_commits: true, has_rfc: true };
    const fetch = vi.fn<typeof globalThis.fetch>()
      .mockResolvedValueOnce(Response.json(executed))
      .mockResolvedValueOnce(Response.json({ ...executed, replayed: true }))
      .mockResolvedValueOnce(Response.json(replay))
      .mockResolvedValueOnce(Response.json(refreshed))
      .mockResolvedValueOnce(Response.json({ status: 'dismissed' }))
      .mockResolvedValueOnce(Response.json(details))
      .mockResolvedValueOnce(Response.json(workspace));
    const client = new AssistantApiClient(fetch);

    await expect(client.confirmCard(card.cardId)).resolves.toEqual({ ok: true, data: executed });
    await expect(client.confirmCard(card.cardId)).resolves.toEqual({ ok: true, data: { ...executed, replayed: true } });
    await expect(client.confirmCard(card.cardId)).resolves.toEqual({ ok: true, data: replay });
    await expect(client.refreshCard(card.cardId)).resolves.toEqual({ ok: true, data: {
      ...card, cardId: 'fresh-card', workspaceGeneration: 8, createdAt: refreshed.created_at,
    } });
    await expect(client.dismissCard(card.cardId)).resolves.toEqual({ ok: true, data: { status: 'dismissed' } });
    await expect(client.fetchWorkspaceInfo()).resolves.toEqual(details);
    await expect(client.fetchWorkspaceInfo('key')).resolves.toEqual(workspace);
    const url = '/api/assistant/cards/card%2Fwith%20space';
    expect(fetch.mock.calls).toEqual([
      [`${url}/confirm`, { method: 'POST' }], [`${url}/confirm`, { method: 'POST' }], [`${url}/confirm`, { method: 'POST' }],
      [`${url}/refresh`, { method: 'POST' }], [`${url}/dismiss`, { method: 'POST' }],
      ['/api/workspace/info', { method: 'GET' }], ['/api/workspace/info?identity=key', { method: 'GET' }],
    ]);
  });

  test.each([
    ['confirmCard', 409, { code: 'CARD_STALE', reason: 'state_changed' }, { code: 'CARD_STALE', reason: 'state_changed' }],
    ['refreshCard', 409, { code: 'CARD_STALE', reason: 'workspace_changed' }, { code: 'CARD_STALE', reason: 'workspace_changed' }],
    ['confirmCard', 409, { code: 'CARD_FAILED', reason: 'invalid_limits' }, { code: 'CARD_FAILED', reason: 'invalid_limits' }],
    ['confirmCard', 409, { code: 'CARD_DISMISSED' }, { code: 'CARD_DISMISSED' }],
    ['confirmCard', 409, { code: 'SESSION_BUSY', error: 'Answer active' }, { code: 'SESSION_BUSY', message: 'Answer active' }],
    ['dismissCard', 404, { error: 'Assistant card not found' }, { code: 'CARD_NOT_FOUND', message: 'Assistant card not found' }],
  ] as const)('%s resolves HTTP %s as a typed card error', async (method, status, body, error) => {
    const fetch = vi.fn<typeof globalThis.fetch>().mockResolvedValueOnce(Response.json(body, { status }));
    const client = new AssistantApiClient(fetch);

    await expect(client[method](card.cardId)).resolves.toEqual({ ok: false, status, ...error });
  });

  test('keeps unexpected HTTP errors and a lost connection distinguishable from card outcomes', async () => {
    const lostConnection = new TypeError('Connection lost');
    const fetch = vi.fn<typeof globalThis.fetch>()
      .mockResolvedValueOnce(Response.json({ error: 'Server restarting' }, { status: 503 }))
      .mockRejectedValueOnce(lostConnection);
    const client = new AssistantApiClient(fetch);

    await expect(client.confirmCard(card.cardId)).rejects.toMatchObject({ status: 503, message: 'Server restarting' });
    await expect(client.confirmCard(card.cardId)).rejects.toBe(lostConnection);
  });

  test('stops an accepted chat and aborts the original fetch', async () => {
    let stream!: ReadableStreamDefaultController<Uint8Array>;
    const cancel = vi.fn();
    const body = new ReadableStream<Uint8Array>({ start: (controller) => { stream = controller; }, cancel });
    const newId = 'session/with space';
    const receipt = { stopped: true, session_id: newId };
    const fetch = vi.fn<typeof globalThis.fetch>()
      .mockResolvedValueOnce(eventStream(body))
      .mockResolvedValueOnce(Response.json(receipt));
    const client = new AssistantApiClient(fetch);
    const onEvent = vi.fn<(event: ChatEvent) => void>();
    const chat = client.startChat({ message: 'Stop this answer' }, onEvent);
    const signal = fetch.mock.calls[0][1]?.signal;
    stream.enqueue(encoder.encode(frame({ type: 'status', session_id: newId, phase: 'starting' })));
    await vi.waitFor(() => { expect(onEvent).toHaveBeenCalledTimes(1); });

    const stop = chat.stop();
    expect(chat.stop()).toBe(stop);
    expect(signal?.aborted).toBe(true);

    await expect(stop).resolves.toEqual(receipt);
    await chat.finished;
    expect(fetch).toHaveBeenCalledTimes(2);
    expect(fetch).toHaveBeenLastCalledWith('/api/assistant/chat/session%2Fwith%20space/stop', { method: 'POST' });
    expect(signal?.aborted).toBe(true);
    expect(cancel).toHaveBeenCalledTimes(1);
    expect(onEvent).toHaveBeenCalledTimes(1);
  });

  test('aborts before headers without sending a stop against an unaccepted session', async () => {
    const fetch = vi.fn<typeof globalThis.fetch>((_url, init) => new Promise((_resolve, reject) => {
      init?.signal?.addEventListener('abort', () => reject(init.signal!.reason), { once: true });
    }));
    const onEvent = vi.fn();
    const chat = new AssistantApiClient(fetch).startChat({ message: 'Stop now', session_id: sessionId }, onEvent);
    const stop = chat.stop();
    expect(fetch.mock.calls[0][1]?.signal?.aborted).toBe(true);
    await expect(stop).resolves.toBeNull();
    await expect(chat.finished).resolves.toBeUndefined();
    expect(fetch).toHaveBeenCalledTimes(1);
    expect(onEvent).not.toHaveBeenCalled();
  });

  test('cancels a pending read before the first frame and ignores late events', async () => {
    let reading!: () => void;
    const waiting = new Promise<void>((resolve) => { reading = resolve; });
    const cancel = vi.fn();
    const body = new ReadableStream<Uint8Array>({ pull: reading, cancel }, { highWaterMark: 0 });
    const fetch = vi.fn<typeof globalThis.fetch>().mockResolvedValue(eventStream(body));
    const onEvent = vi.fn();
    const chat = new AssistantApiClient(fetch).startChat({ message: 'Stop before the first frame' }, onEvent);
    await waiting;
    await expect(chat.stop()).resolves.toBeNull();
    await expect(chat.finished).resolves.toBeUndefined();
    expect(cancel).toHaveBeenCalledTimes(1);
    expect(onEvent).not.toHaveBeenCalled();
    expect(fetch).toHaveBeenCalledTimes(1);
  });

  test('preserves an HTTP error without stopping another turn using the same session', async () => {
    const fetch = vi.fn<typeof globalThis.fetch>().mockResolvedValue(
      Response.json({ error: 'An answer is already active', code: 'SESSION_BUSY' }, { status: 409 }),
    );
    const client = new AssistantApiClient(fetch);
    const onEvent = vi.fn<(event: ChatEvent) => void>();
    const chat = client.startChat({ message: 'Overlap', session_id: sessionId }, onEvent);
    const stop = chat.stop();

    await expect(chat.finished).rejects.toMatchObject({ status: 409, code: 'SESSION_BUSY' });
    await expect(stop).resolves.toBeNull();
    expect(onEvent).not.toHaveBeenCalled();
    expect(fetch).toHaveBeenCalledTimes(1);
  });

  test('distinguishes a terminal error event from a truncated stream', async () => {
    const terminal: ChatEvent = { type: 'error', session_id: sessionId, code: 'OFFLINE', error: 'No model is ready' };
    const fetch = vi.fn<typeof globalThis.fetch>()
      .mockResolvedValueOnce(eventStream(frame(terminal)))
      .mockResolvedValueOnce(eventStream(frame({ type: 'status', session_id: sessionId, phase: 'starting' })));
    const client = new AssistantApiClient(fetch);
    const onEvent = vi.fn<(event: ChatEvent) => void>();

    await client.startChat({ message: 'Ask' }, onEvent).finished;
    expect(onEvent).toHaveBeenCalledExactlyOnceWith(terminal);
    await expect(client.startChat({ message: 'Ask again' }, onEvent).finished).rejects.toMatchObject({ status: 502 });
  });

  test('uses the persisted config, probe and model discovery contracts', async () => {
    const probe = {
      base_url: 'https://model.example/v1', model: 'fixture-model', tier: 'page_only_stream', effort_fallback: false,
      probe: { plain: true, sse_text: true, tools: false, stream_tools: false, timestamp: '2026-12-06T00:00:00Z', reason: '' },
    } satisfies ProbeResponse;
    const configured = { ...config, probes: { [probe.base_url]: { [probe.model]: probe.probe } } };
    const models = {
      source: 'custom',
      providers: [{ name: 'workspace_http', base_url: 'https://workspace.example/v1', models: [] }],
      clis: [{ name: 'codex_sub', tool: 'codex', args: ['exec', '--sandbox', 'read-only'], models: [] }],
      readiness: [{ provider_id: 'codex_sub', kind: 'cli', provider_ready: true, credential_ready: true }],
      models: [],
      allow_manual: true,
    } satisfies AssistantModelsResponse;
    const usage = {
      calls: 3, tokens: 120, reported_cost_usd: 0.25, unreported_calls: 1,
    } satisfies AssistantUsage;
    const fetch = vi.fn<typeof globalThis.fetch>()
      .mockResolvedValueOnce(Response.json(configured))
      .mockResolvedValueOnce(Response.json({ ...configured, api_key_masked: '' }))
      .mockResolvedValueOnce(Response.json(probe))
      .mockResolvedValueOnce(Response.json(models))
      .mockResolvedValueOnce(Response.json(usage));
    const client = new AssistantApiClient(fetch);

    await expect(client.getConfig()).resolves.toEqual({
      ...configured, show_thinking: false, advanced: { ...configured.advanced, memoryInjectChars: 3000 },
    });
    await expect(client.updateConfig({ api_key: '' })).resolves.toMatchObject({ api_key_masked: '' });
    await expect(client.probe({ model: probe.model })).resolves.toEqual(probe);
    await expect(client.getModels()).resolves.toEqual(models);
    await expect(client.getUsage()).resolves.toEqual(usage);

    expect(fetch.mock.calls.map(([url, init]) => [url, init?.method, init?.body])).toEqual([
      ['/api/assistant/config', 'GET', undefined],
      ['/api/assistant/config', 'PUT', '{"api_key":""}'],
      ['/api/assistant/probe', 'POST', '{"api":{"model":"fixture-model"}}'],
      ['/api/assistant/models', 'GET', undefined],
      ['/api/assistant/usage', 'GET', undefined],
    ]);
  });

  test('asks for usage of the last days or between two moments', async () => {
    const fetch = vi.fn<typeof globalThis.fetch>().mockImplementation(async () => Response.json({}));
    const client = new AssistantApiClient(fetch);
    await client.getUsage(30);
    await client.getUsage({ since: '1796716800', until: '1797580800' });
    expect(fetch.mock.calls.map(([url]) => url)).toEqual(['/api/assistant/usage?days=30', '/api/assistant/usage?since=1796716800&until=1797580800']);
  });

  test.each([true, false])('round-trips show_thinking=%s as a top-level boolean', async (show_thinking) => {
    const fetch = vi.fn<typeof globalThis.fetch>().mockImplementation(async () =>
      Response.json({ ...config, show_thinking }));
    const client = new AssistantApiClient(fetch);
    const expected = { ...config, show_thinking, advanced: { ...config.advanced, memoryInjectChars: 3000 } };
    await expect(client.getConfig()).resolves.toEqual(expected);
    await expect(client.updateConfig({ show_thinking })).resolves.toEqual(expected);
    expect(fetch.mock.calls[1]).toEqual(['/api/assistant/config', {
      method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ show_thinking }),
    }]);
  });

  test('translates the memory injection limit in both directions, including zero', async () => {
    const fetch = vi.fn<typeof globalThis.fetch>()
      .mockResolvedValueOnce(Response.json({ ...config, advanced: { ...config.advanced, memory_inject_chars: 8000 } }))
      .mockResolvedValueOnce(Response.json({ ...config, advanced: { ...config.advanced, memory_inject_chars: 0 } }));
    const client = new AssistantApiClient(fetch);

    await expect(client.getConfig()).resolves.toEqual({
      ...config, show_thinking: false, advanced: { ...config.advanced, memoryInjectChars: 8000 },
    });
    await expect(client.updateConfig({ advanced: { memoryInjectChars: 0 } })).resolves.toEqual({
      ...config, show_thinking: false, advanced: { ...config.advanced, memoryInjectChars: 0 },
    });
    expect(fetch).toHaveBeenLastCalledWith('/api/assistant/config', {
      method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: '{"advanced":{"memory_inject_chars":0}}',
    });
  });

  test('queries provider quota and posts workspace-bound compaction using encoded routes', async () => {
    const id = 'session/with space';
    const telemetry = { context_prompt_tokens: 8000, total_input_tokens: 19_000 };
    const compacted = { released_tokens: 1000, before_tokens: 9000, after_tokens: 8000, divider: null, telemetry };
    const quota = { provider: 'OpenCode Go & API', remaining_percent: 22, cooldown_until: 1_796_515_200 };
    const fetch = vi.fn<typeof globalThis.fetch>()
      .mockResolvedValueOnce(Response.json(compacted))
      .mockResolvedValueOnce(Response.json({ telemetry }))
      .mockResolvedValueOnce(Response.json(quota))
      .mockResolvedValueOnce(Response.json(quota));
    const client = new AssistantApiClient(fetch);
    const root = '/api/assistant/chat/session%2Fwith%20space';
    const query = new URLSearchParams({ expected_workspace: JSON.stringify(workspace) });
    await expect(client.compactSession(id, workspace)).resolves.toEqual(compacted);
    await expect(client.fetchSessionTelemetry(id, workspace)).resolves.toEqual({ telemetry });
    await expect(client.fetchQuota(quota.provider)).resolves.toEqual(quota);
    await expect(client.fetchQuota(quota.provider, true)).resolves.toEqual(quota);
    expect(fetch.mock.calls.map(([url, init]) => [url, init?.method, init?.body])).toEqual([
      [`${root}/compact`, 'POST', JSON.stringify({ expected_workspace: workspace })],
      [`${root}/telemetry?${query}`, 'GET', undefined],
      ['/api/assistant/quota?provider=OpenCode+Go+%26+API', 'GET', undefined],
      ['/api/assistant/quota?provider=OpenCode+Go+%26+API&refresh=1', 'GET', undefined],
    ]);
  });
});

describe('Assistant memory, log and profile API', () => {
  const workspace = { path: 'D:\\Project folders\\A&B', generation: 11 };
  const query = new URLSearchParams({ expected_workspace: JSON.stringify(workspace) });
  const jsonHeaders = { 'Content-Type': 'application/json' };
  const item = {
    id: '1'.repeat(32), created_at: '2026-12-07T00:00:00.001001Z', updated_at: '2026-12-07T00:00:00.001001Z',
    content: 'Use English for commit messages.', tags: ['git'], source_session_id: null,
  } satisfies MemoryItem;
  const profile = { name: 'Mira', avatar: 'compass', personality: 'warm_companion' } satisfies AssistantProfile;

  test('binds each memory operation to the workspace and sends the exact edit token', async () => {
    const overview = { items: [item], used_chars: 32, limit_chars: 3000, skipped_count: 0, workspace } satisfies MemoryOverview;
    const input = { content: item.content, tags: item.tags };
    const edit = { content: 'Use English in commits.', expected_updated_at: item.updated_at };
    const updated = { ...item, content: edit.content, updated_at: '2026-12-07T00:00:00.001002Z' };
    const fetch = vi.fn<typeof globalThis.fetch>()
      .mockResolvedValueOnce(Response.json(overview))
      .mockResolvedValueOnce(Response.json({ item }))
      .mockResolvedValueOnce(Response.json({ item: updated }))
      .mockResolvedValueOnce(Response.json({ deleted: 1 }))
      .mockResolvedValueOnce(Response.json({ deleted: 1 }))
      .mockResolvedValueOnce(Response.json({ deleted: 0 }));
    const client = new AssistantApiClient(fetch);
    const root = '/api/assistant/memory';
    const path = `${root}/${item.id}`;

    await expect(client.fetchMemory(workspace)).resolves.toEqual(overview);
    await expect(client.addMemory(input, workspace)).resolves.toEqual({ item });
    await expect(client.patchMemory(item.id, edit, workspace)).resolves.toEqual({ item: updated });
    await expect(client.deleteMemory(item.id, workspace)).resolves.toEqual({ deleted: 1 });
    await expect(client.deleteMemories([item.id], workspace)).resolves.toEqual({ deleted: 1 });
    await expect(client.clearMemory(workspace)).resolves.toEqual({ deleted: 0 });

    expect(fetch.mock.calls).toEqual([
      [`${root}?${query}`, { method: 'GET' }],
      [root, { method: 'POST', headers: jsonHeaders, body: JSON.stringify({ ...input, expected_workspace: workspace }) }],
      [path, { method: 'PATCH', headers: jsonHeaders, body: JSON.stringify({ ...edit, expected_workspace: workspace }) }],
      [`${path}?${query}`, { method: 'DELETE' }],
      [`${root}/delete`, { method: 'POST', headers: jsonHeaders,
        body: JSON.stringify({ ids: [item.id], expected_workspace: workspace }) }],
      [`${root}/clear`, { method: 'POST', headers: jsonHeaders, body: JSON.stringify({ expected_workspace: workspace }) }],
    ]);
  });

  test('returns log arrays and deletion flags using workspace-bound, encoded routes', async () => {
    const session = {
      session_id: '2'.repeat(32), started_at: item.created_at, updated_at: item.updated_at,
      message_count: 1, preview: 'What changed?',
    } satisfies LogSession;
    const record = { id: '3'.repeat(32), at: item.created_at, role: 'user', text: session.preview } satisfies LogRecord;
    const fetch = vi.fn<typeof globalThis.fetch>()
      .mockResolvedValueOnce(Response.json([session]))
      .mockResolvedValueOnce(Response.json([record]))
      .mockResolvedValueOnce(Response.json({ deleted: true }))
      .mockResolvedValueOnce(Response.json({ deleted: false }));
    const client = new AssistantApiClient(fetch);
    const root = '/api/assistant/logs';
    const path = `${root}/${session.session_id}`;

    await expect(client.fetchLogs(workspace)).resolves.toEqual([session]);
    await expect(client.fetchLog(session.session_id, workspace)).resolves.toEqual([record]);
    await expect(client.deleteLog(session.session_id, workspace)).resolves.toEqual({ deleted: true });
    await expect(client.deleteLogRecord('session/with space', 'record?with#symbols', workspace)).resolves.toEqual({ deleted: false });

    expect(fetch.mock.calls).toEqual([
      [`${root}?${query}`, { method: 'GET' }], [`${path}?${query}`, { method: 'GET' }],
      [`${path}?${query}`, { method: 'DELETE' }],
      [`${root}/session%2Fwith%20space/record%3Fwith%23symbols?${query}`, { method: 'DELETE' }],
    ]);
  });

  test('exports selected data and reads and saves the local profile', async () => {
    const input = { scope: 'selected', memory_ids: [item.id], format: 'json', redacted: true } satisfies AssistantExportRequest;
    const file = { filename: 'assistant.json', content: JSON.stringify({ memory: [item] }) };
    const result = { profile, path_available: true, scope: 'local' } satisfies AssistantProfileResponse;
    const fetch = vi.fn<typeof globalThis.fetch>()
      .mockResolvedValueOnce(Response.json(file))
      .mockResolvedValueOnce(Response.json(result))
      .mockResolvedValueOnce(Response.json(result));
    const client = new AssistantApiClient(fetch);

    await expect(client.exportAssistantData(input, workspace)).resolves.toEqual(file);
    await expect(client.fetchProfile('zh')).resolves.toEqual(result);
    await expect(client.putProfile(profile)).resolves.toEqual(result);

    expect(fetch.mock.calls).toEqual([
      ['/api/assistant/export', { method: 'POST', headers: jsonHeaders,
        body: JSON.stringify({ ...input, expected_workspace: workspace }) }],
      ['/api/assistant/profile?lang=zh', { method: 'GET' }],
      ['/api/assistant/profile', { method: 'PUT', headers: jsonHeaders, body: JSON.stringify({ profile }) }],
    ]);
  });

  test('accepts omitted workspace identity and preserves structured error codes', async () => {
    const fetch = vi.fn<typeof globalThis.fetch>()
      .mockResolvedValueOnce(Response.json([], { status: 200 }))
      .mockResolvedValueOnce(Response.json({ code: 'MEMORY_CHANGED', error: 'The item was edited' }, { status: 409 }))
      .mockResolvedValueOnce(Response.json({ code: 'PROFILE_PATH_UNAVAILABLE', error: 'Local profile is read-only' }, { status: 409 }));
    const client = new AssistantApiClient(fetch);

    await expect(client.fetchLogs()).resolves.toEqual([]);
    expect(fetch).toHaveBeenCalledExactlyOnceWith('/api/assistant/logs', { method: 'GET' });
    await expect(client.patchMemory(item.id, { expected_updated_at: item.updated_at, content: 'Changed' }, workspace))
      .rejects.toMatchObject({ code: 'MEMORY_CHANGED', status: 409 });
    await expect(client.putProfile(profile)).rejects.toMatchObject({ code: 'PROFILE_PATH_UNAVAILABLE', status: 409 });
  });
});

describe('detectSecret', () => {
  test.each([
    'sk-project_0123456789',
    'ghp_0123456789abcdef',
    'ghu_0123456789abcdefghij',
    'github_pat_0123456789abcdefghij',
    'AIza0123456789abcdefghij',
    'xoxb-0123456789',
    'xapp-0123456789',
    'Authorization: bEaReR\u0085abc123-_.~+/',
    'https://open.FEİSHU.cn/open-apis/bot/v2/hook/fixture',
    'https://open.larksuite.com/open-apis/bot/v2/hook/fixture',
    'https://hooks.slack.com/services/fixture/only',
    'https://canary.discordapp.com/api/webhooks/fixture',
    'https://example.invalid/?ACCESS_TOKEN=fixture',
    'https://example.invalid/?key=[redacted]',
  ])('recognizes backend secret patterns in %s', (text) => {
    expect(detectSecret(text)).toBe(true);
  });

  test.each([
    'What happened to the build?',
    'Use the sk- prefix in the docs.',
    'SK-project_0123456789',
    'πBearer abc123456789',
    'https://example.invalid/?key=[REDACTED]&page=1',
    'https://hooks.slack.com/services/[REDACTED]#section',
    'https://not-hooks.slack.com/services/example',
  ])('ignores ordinary or already-redacted text in %s', (text) => {
    expect(detectSecret(text)).toBe(false);
  });
});

test('a confirmation refused for a remote session is a card outcome, not a lost response', async () => {
  const body = { error: 'This action is restricted to the local desktop Studio.', code: 'LOCAL_DESKTOP_ONLY' };
  const fetch = vi.fn<typeof globalThis.fetch>().mockResolvedValueOnce(Response.json(body, { status: 403 }));
  const client = new AssistantApiClient(fetch);

  await expect(client.confirmCard('0123456789abcdef0123456789abcdef')).resolves.toEqual({
    ok: false, status: 403, code: 'LOCAL_DESKTOP_ONLY',
  });
});
