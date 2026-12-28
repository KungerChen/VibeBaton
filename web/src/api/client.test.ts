import { act, createElement, StrictMode, useEffect, useRef, useState } from 'react';
import { createRoot } from 'react-dom/client';
import { expect, expectTypeOf, test, vi } from 'vitest';
import { useHashRoute, type Route } from '../lib/hashRoute';
import { deferred, TestDocument } from '../testSupport/reactDom';
import { formatProviderDisplay } from '../i18n/presets';
import { presetToItem, specialist_panel, starter_2tier } from '../data/presets';
import goldenCase from '../engine/__fixtures__/goldenCase.json';
import { filterPresets } from '../components/recipePlaza';
import { buildOfficialStage1Case } from '../engine/caseReplay';
import type {
  BudgetConfigResponse,
  CredentialStatus,
  CustomPricingUpdate,
  DoctorRoleResult,
  GraphValidationResult,
  LiveRunSnapshot,
  PresetItem,
  PricingModelEntry,
  PricingStatusResponse,
  PricingSyncResponse,
  RfcReadinessResult,
  RunListItem,
  SimulationResult,
} from '../types/graph';
import {
  ApiError,
  BatonApiClient,
  CrossReviewPlanChangedError,
  DEFAULT_START_RUN_TIMEOUT_MS,
  extractLoginCode,
  isProviderStillNotReadyError,
  type ApiErrorDetails,
  type ApprovalPolicySnapshot,
  type BrainstormTurnResult,
  type BriefingResponse,
  type CliDriver,
  type CliInstallRequest,
  type CliInstallResult,
  type CliLoginResult,
  type CliRegistry,
  type CliRegistryScanResponse,
  type CrossReviewPlanChangedResponse,
  type CrossReviewSnapshot,
  type FinalizeResult,
  type GateReceipt,
  type GuidedSession,
  type WorkflowRecommendation,
  type InboxResponse,
  type InboxItem,
  type InitGitResult,
  type OpenDecision,
  type RelayTimelineResponse,
  type RolesConfigResponse,
  type RolesConfigUpdateResult,
  type ResolveRunRequest,
  type ResolveRunTaskResult,
  type RfcCheckHintsResult,
  type RfcFormatRequest,
  type RfcFormatResult,
  type RunArtifactResponse,
  type RunEvidenceResponse,
  type RunHandoffsResponse,
  type RunSnapshot,
  type RunTaskDetail,
  type UpdateRunApprovalPolicyResult,
  type WorkspaceInfo,
} from './client';
import type { BlockedScope, LiveOutputChunk } from './client';
import {
  RepairPlanChangedError,
  type GuidedLaunchRunRequest,
  type RepairPlanChangedResponse,
  type RepairPreviewRequest,
  type RepairSnapshot,
  type RoleCallPurpose,
} from './client';
import {
  EXPECTED_LEGACY_CALLS,
  EXPECTED_V1_CALLS,
  EXPECTED_V1_COUNTS,
  EXPECTED_V1_EXECUTORS,
  LEGACY_REPAIR_EVENTS,
  V1_REPAIR_EVENTS,
  type ExpectedCallClassification,
  type RepairFixtureEvent,
} from '../engine/repairEvents.fixture';

const health = { status: 'ok', version: 'test' };

function healthyFetch() {
  return vi.fn<typeof fetch>().mockResolvedValueOnce(Response.json(health));
}

async function localClient(...responses: unknown[]) {
  const fetchImpl = healthyFetch();
  for (const body of responses) fetchImpl.mockResolvedValueOnce(body instanceof Response ? body : Response.json(body));
  const client = new BatonApiClient('', fetchImpl);
  await client.init();
  return { client, fetchImpl };
}

function demoClient() {
  const fetchImpl = vi.fn<typeof fetch>();
  return { client: new BatonApiClient('', fetchImpl), fetchImpl };
}

test('notification settings retry failures and bind edits to the original workspace', async () => {
  const demo = new BatonApiClient();
  const settings = await demo.getNotificationSettings();
  const patch = { quiet_hours_enabled: true };
  const saved = await demo.putNotificationSettings(patch, settings.workspace);
  const { client, fetchImpl } = await localClient(new Response(null, { status: 500 }), settings, saved);
  await expect(client.getNotificationSettings()).rejects.toBeInstanceOf(ApiError);
  expect(await client.getNotificationSettings()).toEqual(settings);
  expect(await client.putNotificationSettings(patch, settings.workspace)).toEqual({ ...settings, ...patch });
  expect(fetchImpl).toHaveBeenLastCalledWith('/api/notifications/settings',
    expect.objectContaining(jsonRequest('PUT', { ...patch, expected_workspace: settings.workspace })));
});

test('merge target uses the scoped review candidate and leaves unknown targets empty', async () => {
  const workspace = { path: 'D:\\projects\\repo', generation: 2 };
  const { client, fetchImpl } = await localClient(workspace,
    { run: { base_ref: 'release', result_sha: 'source' }, unattended: { merge_sha: 'candidate' } }, { run: {} });
  expect(await client.getMergeTarget('r')).toEqual({
    project: 'repo', run_id: 'r', base_ref: 'release', merge_sha: 'candidate', workspace,
  });
  expect(fetchImpl.mock.calls[2][0]).toBe('/api/runs/r?expected_workspace=' + encodeURIComponent(JSON.stringify(workspace)));
  expect(await client.withRunWorkspace(workspace).getMergeTarget('old')).toMatchObject({ base_ref: null, merge_sha: null });
});

function jsonRequest(method: 'POST' | 'PUT', body: object): RequestInit {
  return { method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) };
}

test.each([
  ['?desktop=abc', 'abc', ''],
  ['#/x?desktop=abc', 'abc', '#/x'],
  ['?lang=zh&desktop=a%2Bb&tab=1#/x?run=2', 'a+b', '?lang=zh&tab=1#/x?run=2'],
  ['?q=a%20b#/x?tab=1&desktop=abc&run=2', 'abc', '?q=a%20b#/x?tab=1&run=2'],
  ['?desktop=first&desktop=second#/x?desktop=third', 'first', '#/x'],
  ['?desktop=#/x?desktop=abc', 'abc', '#/x'],
  ['?desktop=abc#', 'abc', '#'],
  ['#desktop=abc', 'abc', ''],
  ['?pair=abc#/x', null, '?pair=abc#/x'],
])('extractLoginCode strips only desktop parameters from %s', (suffix, code, cleaned) => {
  const base = 'http://localhost:7860/';
  expect(extractLoginCode(base + suffix, 'desktop')).toEqual({ code, cleanedHref: base + cleaned });
});

const desktopSession = {
  session_id: 'dsk-1', label: 'This computer', kind: 'desktop',
  created_at: 1, last_seen_at: 2, expires_at: 3,
};

test('init erases the desktop code before exchanging it and probing health', async () => {
  const replaceState = vi.fn();
  const base = 'http://localhost:7860';
  vi.stubGlobal('window', {
    location: { href: `${base}/?desktop=abc&lang=zh#/x` }, history: { replaceState },
  });
  vi.stubGlobal('navigator', { userAgent: 'A'.repeat(100) });
  try {
    const fetchImpl = vi.fn<typeof fetch>()
      .mockResolvedValueOnce(Response.json({ authenticated: true, session: desktopSession }))
      .mockResolvedValueOnce(Response.json(health));
    const client = new BatonApiClient(base, fetchImpl);
    expect(client.desktopLoginFailed).toBe(false);
    const initializing = client.init();
    expect(replaceState).toHaveBeenCalledExactlyOnceWith(null, '', `${base}/?lang=zh#/x`);
    expect(replaceState).toHaveBeenCalledBefore(fetchImpl);
    expect(fetchImpl).toHaveBeenCalledTimes(1);
    await expect(initializing).resolves.toBe('local');
    expect(fetchImpl.mock.calls).toEqual([
      [`${base}/api/remote-auth/desktop-login`, { ...jsonRequest('POST', { code: 'abc' }), signal: expect.any(AbortSignal) }],
      [`${base}/api/health`, { method: 'GET', signal: expect.any(AbortSignal) }],
    ]);
    expect(client.desktopLoginFailed).toBe(false);
    expect(client.health).toEqual(health);
  } finally {
    vi.unstubAllGlobals();
  }
});

test.each([false, true])('settings startup exchanges the code before health and preserves the group (StrictMode=%s)', async (strict) => {
  const clean = 'http://localhost/?lang=zh#/settings/workflow?group=lineups';
  const location = new URL(clean + '&desktop=abc');
  const state = { settingsBase: '#/lab' };
  const replaceState = vi.fn((_state: unknown, _title: string, url: string) => {
    location.href = new URL(url, location).href;
  });
  const document = new TestDocument();
  vi.stubGlobal('document', document);
  vi.stubGlobal('window', Object.assign(new EventTarget(), { location, history: { state, replaceState } }));
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  const fetchImpl = vi.fn<typeof fetch>()
    .mockResolvedValueOnce(Response.json({ authenticated: true, session: desktopSession }))
    .mockResolvedValueOnce(Response.json(health));
  const root = createRoot(document.createElement('div') as unknown as HTMLElement);
  try {
    // Load the client with the launch URL in place, then follow AppContent's hook order.
    vi.resetModules();
    const { BatonApiClient } = await import('./client');
    const routes: Route[] = [];
    function Startup() {
      const [client] = useState(() => new BatonApiClient('', fetchImpl));
      const initialization = useRef<ReturnType<typeof client.init> | null>(null);
      routes.push(useHashRoute().route);
      useEffect(() => { initialization.current ??= client.init(); }, [client]);
      return null;
    }
    const app = createElement(Startup);
    await act(async () => root.render(strict ? createElement(StrictMode, null, app) : app));
    expect(fetchImpl.mock.calls.map(([url]) => url)).toEqual(['/api/remote-auth/desktop-login', '/api/health']);
    expect(JSON.parse(String(fetchImpl.mock.calls[0][1]?.body))).toMatchObject({ code: 'abc' });
    expect(replaceState).toHaveBeenCalledExactlyOnceWith(state, '', clean);
    expect(replaceState).toHaveBeenCalledBefore(fetchImpl);
    expect(location.href).toBe(clean);
    expect(routes[0]).toEqual({
      view: 'settings', section: 'workflow', location: 'settings.data.lineups', params: { group: 'lineups' },
    });

    const laterFetch = healthyFetch();
    await new BatonApiClient('', laterFetch).init();
    expect(laterFetch.mock.calls.map(([url]) => url)).toEqual(['/api/health']);
  } finally {
    await act(async () => root.unmount());
    vi.unstubAllGlobals();
  }
});

test('only the Studio origin can consume a pending launch code', async () => {
  const location = new URL('http://localhost:7860/#/settings/data?desktop=abc');
  const replaceState = (_state: unknown, _title: string, href: string) => { location.href = href; };
  vi.stubGlobal('window', { location, history: { replaceState } });
  try {
    vi.resetModules();
    const { BatonApiClient } = await import('./client');
    expect(location.hash).toBe('#/settings/data');
    const other = healthyFetch();
    await new BatonApiClient('http://localhost:7861', other).init();
    expect(other.mock.calls.map(([url]) => url)).toEqual(['http://localhost:7861/api/health']);

    const local = vi.fn<typeof fetch>()
      .mockResolvedValueOnce(Response.json({ code: 'INVALID_DESKTOP_CODE' }, { status: 401 }))
      .mockResolvedValueOnce(Response.json({ status: 'auth_required' }, { status: 401 }));
    const client = new BatonApiClient(location.origin, local);
    await client.init();
    expect(local.mock.calls.map(([url]) => url)).toEqual([
      'http://localhost:7860/api/remote-auth/desktop-login', 'http://localhost:7860/api/health',
    ]);
    expect(client.desktopLoginFailed).toBe(true);
    expect(client.authRequired).toBe(true);
  } finally {
    vi.unstubAllGlobals();
  }
});

test('init still detects required authentication after a rejected desktop code', async () => {
  const replaceState = vi.fn();
  vi.stubGlobal('window', {
    location: { href: 'http://localhost/#/x?desktop=expired' }, history: { replaceState },
  });
  try {
    const fetchImpl = vi.fn<typeof fetch>()
      .mockResolvedValueOnce(Response.json({ code: 'INVALID_DESKTOP_CODE' }, { status: 401 }))
      .mockResolvedValueOnce(Response.json({ status: 'auth_required' }, { status: 401 }));
    const client = new BatonApiClient('', fetchImpl);
    await expect(client.init()).resolves.toBe('local');
    expect(replaceState).toHaveBeenCalledExactlyOnceWith(null, '', 'http://localhost/#/x');
    expect(fetchImpl.mock.calls.map(([url]) => url)).toEqual(['/api/remote-auth/desktop-login', '/api/health']);
    expect(client.desktopLoginFailed).toBe(true);
    expect(client.authRequired).toBe(true);
  } finally {
    vi.unstubAllGlobals();
  }
});

test.each([
  ['rate limited', () => Promise.resolve(Response.json({ code: 'AUTH_RATE_LIMITED' }, { status: 429 }))],
  ['server error', () => Promise.resolve(Response.json({ error: 'boom' }, { status: 500 }))],
  ['network error', () => Promise.reject(new TypeError('Failed to fetch'))],
])('init does not call a desktop code invalid after a %s', async (_name, redeem) => {
  vi.stubGlobal('window', {
    location: { href: 'http://localhost/?desktop=abc' }, history: { replaceState: vi.fn() },
  });
  try {
    const fetchImpl = vi.fn<typeof fetch>()
      .mockImplementationOnce(redeem)
      .mockResolvedValueOnce(Response.json({ status: 'auth_required' }, { status: 401 }));
    const client = new BatonApiClient('', fetchImpl);
    await expect(client.init()).resolves.toBe('local');
    expect(client.desktopLoginFailed).toBe(false);
    expect(client.authRequired).toBe(true);
  } finally {
    vi.unstubAllGlobals();
  }
});

test('init gives up on a hanging desktop redeem after 5 seconds and still probes health', async () => {
  vi.useFakeTimers();
  vi.stubGlobal('window', {
    location: { href: 'http://localhost/?desktop=abc' }, history: { replaceState: vi.fn() },
  });
  try {
    let redeemSignal: AbortSignal | undefined;
    const fetchImpl = vi.fn<typeof fetch>()
      .mockImplementationOnce((_url, init) => {
        redeemSignal = init?.signal ?? undefined;
        return new Promise<Response>(() => {});
      })
      .mockResolvedValueOnce(Response.json(health));
    const client = new BatonApiClient('', fetchImpl);
    const initializing = client.init();
    await vi.advanceTimersByTimeAsync(4999);
    expect(fetchImpl).toHaveBeenCalledTimes(1);
    await vi.advanceTimersByTimeAsync(1);
    await expect(initializing).resolves.toBe('local');
    expect(redeemSignal?.aborted).toBe(true);
    expect(fetchImpl.mock.calls.map(([url]) => url)).toEqual(['/api/remote-auth/desktop-login', '/api/health']);
    expect(client.desktopLoginFailed).toBe(false);
  } finally {
    vi.useRealTimers();
    vi.unstubAllGlobals();
  }
});

test('init opens the workbench when a reused desktop code is rejected but the cookie is still valid', async () => {
  vi.stubGlobal('window', {
    location: { href: 'http://localhost/?desktop=used' }, history: { replaceState: vi.fn() },
  });
  try {
    const fetchImpl = vi.fn<typeof fetch>()
      .mockResolvedValueOnce(Response.json({ code: 'INVALID_DESKTOP_CODE' }, { status: 401 }))
      .mockResolvedValueOnce(Response.json(health));
    const client = new BatonApiClient('', fetchImpl);
    await expect(client.init()).resolves.toBe('local');
    expect(client.authRequired).toBe(false);
    expect(client.health).toEqual(health);
  } finally {
    vi.unstubAllGlobals();
  }
});

test('init leaves a pairing URL alone and only probes health without a desktop code', async () => {
  const replaceState = vi.fn();
  vi.stubGlobal('window', {
    location: { href: 'http://localhost/?pair=abc' }, history: { replaceState },
  });
  try {
    const fetchImpl = healthyFetch();
    const client = new BatonApiClient('', fetchImpl);
    await expect(client.init()).resolves.toBe('local');
    expect(client.desktopLoginFailed).toBe(false);
    expect(replaceState).not.toHaveBeenCalled();
    expect(fetchImpl).toHaveBeenCalledExactlyOnceWith('/api/health', { method: 'GET', signal: expect.any(AbortSignal) });
  } finally {
    vi.unstubAllGlobals();
  }
});

test('desktopLogin returns the issued session before the first health probe', async () => {
  const fetchImpl = vi.fn<typeof fetch>()
    .mockResolvedValueOnce(Response.json({ authenticated: true, session: desktopSession }));
  const client = new BatonApiClient('', fetchImpl);
  const session = await client.desktopLogin('abc');
  expect(session).toEqual(desktopSession);
  expectTypeOf(session.kind).toEqualTypeOf<'desktop' | 'remote' | undefined>();
  type Entry = Awaited<ReturnType<typeof client.getRemoteAccessConfig>>['sessions'][number];
  expectTypeOf<Entry['kind']>().toEqualTypeOf<typeof session.kind>();
  expectTypeOf<Entry['current']>().toEqualTypeOf<boolean | undefined>();
});

test('proposeBindings posts the exact RFC with the supplied cancellation signal', async () => {
  const markdown = '# Checks\n1. Import works.\n';
  const response = {
    criteria: [{ index: 1, text: 'Import works.' }], commands: ['npm test'],
    bindings: [{ criterion_index: 1, criterion_text: 'Import works.', gate_commands: ['npm test'], source: 'model_proposed' }],
    status: 'proposed', model: 'test:model', error: null,
  };
  const fetchImpl = healthyFetch().mockResolvedValueOnce(Response.json(response));
  const client = new BatonApiClient('http://localhost', fetchImpl);
  await client.init();
  const { signal } = new AbortController();

  await expect(client.proposeBindings(markdown, signal)).resolves.toEqual(response);
  expect(fetchImpl).toHaveBeenLastCalledWith('http://localhost/api/guided/propose-bindings',
    { ...jsonRequest('POST', { rfc_markdown: markdown }), signal });
});

test('proposeBindings returns an unavailable proposal offline without fetching', async () => {
  const { client, fetchImpl } = demoClient();
  await expect(client.proposeBindings('# Draft')).resolves.toEqual({
    criteria: [], commands: [], bindings: [], status: 'unavailable', model: null, error: null,
  });
  expect(fetchImpl).not.toHaveBeenCalled();
});

test('confirmCriterionBinding posts to the encoded run and returns the recorded binding', async () => {
  const body = { criterion_index: 2, criterion_text: 'Import works.', gate_commands: ['npm test'] };
  const response = { ok: true, run_id: 'r/2', binding: { ...body, criterion_id: 'AC-2', confirmed: true, source: 'human_confirmed' } };
  const fetchImpl = healthyFetch().mockResolvedValueOnce(Response.json(response))
    .mockResolvedValueOnce(Response.json({ code: 'RUN_SUPERSEDED' }, { status: 409 }));
  const client = new BatonApiClient('http://localhost', fetchImpl);
  await client.init();
  await expect(client.confirmCriterionBinding('r/2', body)).resolves.toEqual(response);
  expect(fetchImpl).toHaveBeenLastCalledWith('http://localhost/api/runs/r%2F2/criterion-bindings/confirm', jsonRequest('POST', body));
  await expect(client.confirmCriterionBinding('r/2', body)).rejects.toMatchObject({ status: 409, code: 'RUN_SUPERSEDED' });
});

// Golden example of probing a server and using its preset catalog.
test('probes the configured local server and loads its presets', async () => {
  const baseUrl = 'http://127.0.0.1:7860';
  const preset: PresetItem = { ...presetToItem(starter_2tier), host_ready: true, missing_providers: [] };
  const fetchImpl = healthyFetch().mockResolvedValueOnce(Response.json({ presets: [preset] }));
  const client = new BatonApiClient(`${baseUrl}/`, fetchImpl);

  expect(client.mode).toBe('demo');
  expect(client.health).toBeNull();
  await expect(client.init()).resolves.toBe('local');
  expect(client.mode).toBe('local');
  expect(client.health).toEqual(health);
  await expect(client.listPresets()).resolves.toEqual([preset]);
  expect(client.streamUrl()).toBe(`${baseUrl}/api/runs/stream`);

  expect(fetchImpl.mock.calls).toEqual([
    [`${baseUrl}/api/health`, { method: 'GET', signal: expect.any(AbortSignal) }],
    [`${baseUrl}/api/presets`, { method: 'GET' }],
  ]);
});

test('M3 session, model and brainstorm routes preserve their typed wire contracts', async () => {
  const session: GuidedSession = {
    schema_version: 1, active_stage: 'blueprint', workspace_path: '/repo',
    brainstorm: { messages: [], checklist: [], latest_rfc_draft: '# draft', selected_l0_model: null, has_online_draft: true },
    workflow: { mode: null, lineup: { roles: {}, model_overrides: {} }, preset: null, panel_enabled: false, launch_request_id: null },
    active_run_id: null, open_human_gate: null, open_drawer: null,
  };
  const recommendation: WorkflowRecommendation = {
    mode: 'overnight', preset: 'solo_coder_3tier', lineup: { roles: {}, model_overrides: {} },
    size: 'medium', reason_code: 'medium_relay', explanation_key: 'workflow.medium_relay', fallback: false,
    size_changed: null, explanation_codes: ['medium_relay'], substitutions: [],
  };
  const models = { models: [{ provider: 'codex_sub', model: 'test', effort: 'high', spec: 'codex_sub:test@high', label: 'Test' }], auto_selected: 'codex_sub:test@high' };
  const turn: BrainstormTurnResult = {
    reply: 'Retry', rfc_markdown: '# draft', blueprint: { title: 'Draft', summary: '', deliverables: [], touched_areas: [], verification_plan: [], readiness_score: 80, ready_to_launch: true },
    provider_used: null, offline: false, guide: { question: '', options: [], checklist: [], size: 'medium' },
    error: 'timeout', retryable: true, responding_model: null, requested_model: 'codex_sub:test@high', recommendation,
  };
  const patch = { workflow: { lineup: { roles: { planner: null } }, launch_request_id: 'launch-1' } };
  const chat = {
    messages: [{ role: 'user' as const, content: 'Revise' }], requested_l0_model: 'codex_sub:test@high',
    latest_rfc_draft: '# edited', revision_context: { prior_rfc: '# draft', requested_changes: 'Add tests', failure_context: 'Check failed' },
    previous_lineup: { roles: { planner: 'codex_sub' }, model_overrides: {}, size: 'medium' as const },
  };
  const workspace = { path: '/repo', generation: 7 };
  const { client, fetchImpl } = await localClient(
    { session }, { session }, { session }, models, turn, { session, workspace }, { session }, { session },
  );
  const { signal } = new AbortController();
  await expect(client.getGuidedSession(signal)).resolves.toEqual(session);
  await expect(client.saveGuidedSession(patch)).resolves.toEqual(session);
  await expect(client.resetGuidedSession()).resolves.toEqual(session);
  await expect(client.getL0Models()).resolves.toEqual(models);
  await expect(client.brainstormChat(chat)).resolves.toEqual(turn);
  const snapshot = await client.getGuidedSession();
  expect(snapshot.workspace).toEqual(workspace);
  await expect(client.saveGuidedSession(patch, snapshot.workspace)).resolves.toEqual(session);
  fetchImpl.mockResolvedValueOnce(Response.json({ session }));
  await expect(client.saveGuidedSession(patch, snapshot.workspace, 4)).resolves.toEqual(session);
  await expect(client.resetGuidedSession(snapshot.workspace)).resolves.toEqual(session);
  fetchImpl.mockResolvedValueOnce(Response.json({ session }));
  await expect(client.resetGuidedSession(snapshot.workspace, snapshot)).resolves.toEqual(session);
  expect(fetchImpl.mock.calls.slice(1)).toEqual([
    ['/api/guided/session', { method: 'GET', signal }],
    ['/api/guided/session', jsonRequest('PUT', { session: patch })],
    ['/api/guided/session/reset', jsonRequest('POST', {})],
    ['/api/guided/l0-models', { method: 'GET' }],
    ['/api/brainstorm/chat', jsonRequest('POST', chat)],
    ['/api/guided/session', { method: 'GET' }],
    ['/api/guided/session', jsonRequest('PUT', { session: patch, expected_workspace: workspace })],
    ['/api/guided/session', jsonRequest('PUT', { session: patch, expected_workspace: workspace, expected_revision: 4 })],
    ['/api/guided/session/reset', jsonRequest('POST', { expected_workspace: workspace })],
    ['/api/guided/session/reset/brainstorm', jsonRequest('POST', { expected_workspace: workspace, active_run_id: null, brainstorm: session.brainstorm })],
  ]);
});

test('M3 keyed launch reuses the request ID and exposes nullable replay daemon PID', async () => {
  const { client, fetchImpl } = await localClient(
    Response.json({ run_id: 'r1', daemon_pid: 42, status: 'STARTED' }, { status: 201 }),
    { run_id: 'r1', daemon_pid: null, status: 'RUNNING', reused: true },
  );
  const payload = { launch_request_id: 'stable-key', mode: 'overnight' as const, lineup: { roles: { planner: 'codex_sub' }, model_overrides: {} }, preset: 'solo_coder_3tier' };
  if (false) {
    // @ts-expect-error A structured lineup cannot be mixed with legacy override fields.
    client.startGuidedRun({ ...payload, model_overrides: { planner: 'codex_sub:test' } });
  }
  await expect(client.startGuidedRun(payload)).resolves.toMatchObject({ run_id: 'r1', daemon_pid: 42 });
  const replay = await client.startGuidedRun(payload);
  expect(replay).toEqual({ run_id: 'r1', daemon_pid: null, status: 'RUNNING', reused: true });
  for (const [, options] of fetchImpl.mock.calls.slice(1)) {
    expect(JSON.parse(String(options?.body))).toEqual(payload);
    expect(options?.signal).toBeInstanceOf(AbortSignal);
  }
});

const crossReviewSnapshot: CrossReviewSnapshot = {
  seats: [
    { id: 'ux_copy', provider: 'claude_sub', model: 'claude-opus-5-5', effort: 'high' },
    { id: 'source_truth', provider: 'codex_sub', model: 'gpt-6.2-sol', effort: 'max' },
    { id: 'delivery', provider: 'openai_http', model: 'gpt-6.2-sol', effort: 'medium' },
  ],
  synthesizer: { provider: 'claude_sub', model: 'sonnet@high' },
  planned_calls: 6,
};

test.each([true, false])('startRun sends subscription_only=%s', async subscription_only => {
  const { client, fetchImpl } = await localClient(Response.json({ run_id: 'run' }, { status: 201 }));
  const payload = { launch_request_id: 'lock', rfc_markdown: '# RFC', subscription_only };
  await client.startRun(payload);
  expect(fetchImpl).toHaveBeenLastCalledWith('/api/runs/start', {
    ...jsonRequest('POST', payload), signal: expect.any(AbortSignal),
  });
});

test('startRun sends the confirmed cross-review snapshot with the panel launch', async () => {
  const started = { run_id: 'panel-run', daemon_pid: 42, status: 'STARTED' };
  const { client, fetchImpl } = await localClient(Response.json(started, { status: 201 }));
  const payload = {
    launch_request_id: 'panel-confirmation',
    rfc_markdown: '# Panel RFC',
    mode: 'panel',
    panelists: [{ id: 'ux_copy', provider: 'claude_sub', model: 'opus@high' },
      { id: 'source_truth', provider: 'codex_sub', model: 'gpt-6.2-sol@max' },
      { id: 'delivery', provider: 'openai_http', model: 'gpt-6.2-sol@medium' }],
    cross_review: true,
    cross_review_snapshot: crossReviewSnapshot,
  } satisfies Parameters<BatonApiClient['startRun']>[0];

  await expect(client.startRun(payload)).resolves.toEqual(started);
  expect(fetchImpl).toHaveBeenLastCalledWith('/api/runs/start', {
    ...jsonRequest('POST', payload), signal: expect.any(AbortSignal),
  });
});

test.each([
  { code: 'snapshot_missing', snapshot: crossReviewSnapshot },
  { code: 'ineligible', snapshot: null },
  {
    code: 'plan_changed',
    snapshot: {
      ...crossReviewSnapshot,
      seats: [...crossReviewSnapshot.seats.slice(0, 2), { id: 'delivery', provider: 'gemini_http', model: 'gemini-4-neon', effort: 'medium' }],
      planned_calls: 7,
    },
  },
] satisfies CrossReviewPlanChangedResponse[])('maps the $code 409 to a typed cross-review error', async (conflict) => {
  const { client, fetchImpl } = await localClient(Response.json(conflict, { status: 409 }));

  const result = client.startGuidedRun({
    launch_request_id: 'panel-confirmation', mode: 'panel', cross_review: true,
    ...(conflict.code === 'snapshot_missing' ? {} : { cross_review_snapshot: crossReviewSnapshot }),
  });
  await expect(result).rejects.toBeInstanceOf(CrossReviewPlanChangedError);
  await expect(result).rejects.toMatchObject({ status: 409, code: conflict.code, snapshot: conflict.snapshot, data: conflict });
  expect(fetchImpl).toHaveBeenCalledTimes(2);
});

test.each([
  { status: 409, body: { code: 'LAUNCH_PREFLIGHT' } },
  { status: 409, body: { code: 'plan_changed', snapshot: { ...crossReviewSnapshot, seats: [{}] } } },
  { status: 400, body: { code: 'plan_changed', snapshot: crossReviewSnapshot } },
])('preserves generic launch error behavior for HTTP $status $body.code outside the cross-review contract', async ({ status, body }) => {
  const { client } = await localClient(Response.json(body, { status }));

  await expect(client.startRun({ launch_request_id: 'panel-confirmation', mode: 'panel' })).rejects.toMatchObject({
    name: 'ApiError', status, code: body.code,
  });
});

test.each(['revert_revision', 'abandon_all', 'undo'] as const)('M3 rollback sends the explicit %s mode', async (mode) => {
  const body = { ok: true, run_id: 'r', mode, status: 'PAUSED', restored_to: 'abc', base_branch: 'main', base_head: 'abc' };
  const { client, fetchImpl } = await localClient(body);
  await expect(client.rollbackRun('r', mode)).resolves.toEqual(body);
  expect(fetchImpl.mock.calls[1]).toEqual(['/api/runs/r/rollback', jsonRequest('POST', { mode, note: '' })]);
});

test('M3 run reads expose lineage and preserve launch preflight recovery details', async () => {
  expectTypeOf<ReturnType<BatonApiClient['listRuns']>>().toEqualTypeOf<Promise<RunListItem[]>>();
  expectTypeOf<ReturnType<BatonApiClient['getRun']>>().toEqualTypeOf<Promise<RunSnapshot>>();
  expectTypeOf<ReturnType<BatonApiClient['getLatestRun']>>().toEqualTypeOf<Promise<RunSnapshot>>();
  const lineage = { parent_run_id: 'parent', base_ref: 'main', start_sha: 'aaa', result_sha: 'bbb', launch_request_id: 'key' };
  const run = { id: 'r', status: 'SUPERSEDED', mode: 'overnight', created_at: 1, updated_at: 2, finished_at: 2, elapsed_sec: 1, passed_tasks: 0, total_tasks: 1, passed_milestones: 0, total_milestones: 1, ...lineage };
  const snapshot = { run, milestones: [], tasks: [], events: [], quotas: [] };
  const fallback = { mode: 'overnight', preset: null, lineup: null, size: 'medium', reason_code: 'no_ready_provider', explanation_key: 'workflow.no_ready_provider', fallback: true, size_changed: null, explanation_codes: ['no_ready_provider'], substitutions: [] };
  const { client, fetchImpl } = await localClient(
    { runs: [run] },
    snapshot,
    snapshot,
    Response.json({ error: 'Not ready', code: 'LAUNCH_PREFLIGHT', codes: ['no_ready_provider'], fallback }, { status: 409 }),
  );
  expect((await client.listLineageRuns())[0]).toMatchObject({ ...lineage, status: 'SUPERSEDED' });
  expect((await client.getLineageRun('r')).run).toMatchObject(lineage);
  expect((await client.getLatestLineageRun()).run).toMatchObject(lineage);
  expect(fetchImpl.mock.calls.slice(1, 4).map(([url]) => url)).toEqual(['/api/runs', '/api/runs/r', '/api/runs/latest']);
  await expect(client.startGuidedRun({ launch_request_id: 'key', mode: 'panel' })).rejects.toMatchObject({
    code: 'LAUNCH_PREFLIGHT', data: { codes: ['no_ready_provider'], fallback },
  });
});

test('M3 lineage operations preserve success variants and structured failures', async () => {
  const run = 'run /1';
  const base = { ok: true, run_id: run, action: 'approve', status: 'COMPLETED', backup_tag: 'backup', base_branch: 'main', base_head: 'abc', merged_commit: 'abc', changed_files: ['app.ts'], gates: [] };
  const gate = { command: 'npm test', passed: false, exit_code: 1, stdout: '', stderr: 'failed', duration_sec: 1 };
  const revision = { ok: true, run_id: run, action: 'revise', status: 'SUPERSEDED', backup_tag: null, base_branch: 'main', base_head: 'abc', revisions_path: 'revisions.md', revision_run_id: 'child', revision_status: 'PENDING', daemon_pid: 7 };
  const rollback = { ok: true, run_id: run, mode: 'revert_revision', status: 'PAUSED', restored_to: 'abc', base_branch: 'main', base_head: 'def' };
  const inherited: ApprovalPolicySnapshot = { gates: ['milestone_amendment', 'final_merge'], preset: 'smart_guard', version: 2 };
  const explicit: ApprovalPolicySnapshot = { gates: ['final_merge'], preset: 'final_gate_only', version: 1 };
  const revisionWithPolicy = { ...revision, approval_policy: explicit };
  const stopped = { ok: true, run_id: run, status: 'SUPERSEDED', failed_tasks: [{ id: 'T1' }], last_errors: { T1: 'failed' }, current_sha: 'abc', run_summary: 'Stopped', approval_policy: inherited };
  const { client, fetchImpl } = await localClient(
    { ...base, reintegrated: false },
    { ...base, reintegrated: true },
    Response.json({ error: 'Conflict', code: 'INTEGRATION_CONFLICT', conflicts: ['app.ts'], base_head: 'def' }, { status: 409 }),
    Response.json({ error: 'Gate failed', code: 'GATE_FAILED', gates: [gate] }, { status: 409 }),
    Response.json({ error: 'Base moved', code: 'BASE_MOVED', base_head: 'new' }, { status: 409 }),
    revision,
    rollback,
    stopped,
    revisionWithPolicy,
  );
  expect((await client.approveAndMerge(run)).kind).toBe('merged');
  expect((await client.approveAndMerge(run)).kind).toBe('reintegrated');
  expect(await client.approveAndMerge(run)).toMatchObject({ kind: 'conflict', conflicts: ['app.ts'], base_head: 'def', error: { code: 'INTEGRATION_CONFLICT' } });
  expect(await client.approveAndMerge(run)).toMatchObject({ kind: 'gate_failed', gates: [gate], error: { code: 'GATE_FAILED' } });
  await expect(client.approveAndMerge(run)).rejects.toMatchObject({ code: 'BASE_MOVED', data: { base_head: 'new' } });
  await expect(client.requestChanges(run, 'Add tests')).resolves.toEqual(revision);
  await expect(client.rollbackRun(run, 'revert_revision', 'undo')).resolves.toEqual(rollback);
  await expect(client.stopAndReplan(run, 12)).resolves.toEqual(stopped);
  await expect(client.requestChanges(run, 'Add tests', undefined, explicit.gates)).resolves.toEqual(revisionWithPolicy);
  expect(fetchImpl.mock.calls.slice(-4)).toEqual([
    ['/api/runs/run%20%2F1/request-changes', jsonRequest('POST', { note: 'Add tests' })],
    ['/api/runs/run%20%2F1/rollback', jsonRequest('POST', { mode: 'revert_revision', note: 'undo' })],
    ['/api/runs/run%20%2F1/stop-and-replan', jsonRequest('POST', { timeout_sec: 12 })],
    ['/api/runs/run%20%2F1/request-changes', jsonRequest('POST', { note: 'Add tests', approval_policy: ['final_merge'] })],
  ]);
});

test('serves presets and graph operations offline after a rejected probe', async () => {
  const fetchImpl = vi.fn<typeof fetch>().mockRejectedValue(new TypeError('Offline'));
  const client = new BatonApiClient('', fetchImpl);
  const consoleError = vi.spyOn(console, 'error').mockImplementation(() => {});

  try {
    await expect(client.init()).resolves.toBe('demo');
    expect(client.health).toBeNull();
    const presets = await client.listPresets();
    expect(presets.map(({ id }) => id)).toEqual([
      'flagship_4tier', 'solo_coder_3tier', 'starter_2tier', 'review_only_audit',
      'claude_only_3tier', 'codex_only_3tier', 'deepseek_bulk_factory', 'specialist_panel',
    ]);
    expect(filterPresets(presets, 'panel').map(({ id }) => id)).toEqual(['specialist_panel']);
    await expect(client.simulate(specialist_panel, 'happy_path')).resolves.toMatchObject({ status: 'completed' });
    for (const { id, graph, ...summary } of presets) {
      expect(summary).toMatchObject({
        category: graph.category,
        cost_tier: graph.cost_tier,
        required_providers: graph.required_providers,
        host_ready: false,
        missing_providers: graph.required_providers,
        valid: true,
      });
      await expect(client.getPreset(id)).resolves.toBe(graph);
    }
    await expect(client.getPreset('starter_2tier')).resolves.toEqual(starter_2tier);
    await expect(client.getPreset('unknown')).rejects.toMatchObject({ name: 'ApiError', status: 404 });
    await expect(client.validate(starter_2tier)).resolves.toMatchObject({ valid: true, errors: [] });
    await expect(client.simulate(starter_2tier, 'gate_retry')).resolves.toMatchObject({
      status: 'completed', visited_nodes: ['plan', 'worker', 'gate', 'worker', 'gate', 'final'],
    });
    await expect(client.updateRole('bulk_worker', { model: 'example' })).rejects.toMatchObject({
      name: 'ApiError', status: 0, message: 'Not available in standalone demo',
    });
    expect(fetchImpl).toHaveBeenCalledExactlyOnceWith('/api/health', {
      method: 'GET', signal: expect.any(AbortSignal),
    });
    expect(consoleError).not.toHaveBeenCalled();
  } finally {
    consoleError.mockRestore();
  }
});

test.each([
  ['a non-200 status', () => Response.json(health, { status: 201 })],
  ['an unhealthy response', () => Response.json({ status: 'unavailable' })],
  ['a null JSON body', () => Response.json(null)],
  ['invalid JSON', () => new Response('<html>Static site</html>')],
])('returns to demo on a later probe with %s', async (_, response) => {
  const client = new BatonApiClient('', healthyFetch().mockResolvedValueOnce(response()));

  await expect(client.init()).resolves.toBe('local');
  await expect(client.init()).resolves.toBe('demo');
  expect(client.mode).toBe('demo');
  expect(client.health).toBeNull();
});

test('aborts an unresponsive health probe at 1500 ms', async () => {
  vi.useFakeTimers();
  try {
    const fetchImpl = vi.fn<typeof fetch>(() => new Promise<Response>(() => {}));
    const client = new BatonApiClient('', fetchImpl);
    const probing = client.init();
    const signal = fetchImpl.mock.calls[0][1]?.signal;

    await vi.advanceTimersByTimeAsync(1499);
    expect(signal?.aborted).toBe(false);
    await vi.advanceTimersByTimeAsync(1);
    expect(signal?.aborted).toBe(true);
    await expect(probing).resolves.toBe('demo');
    expect(client.health).toBeNull();
  } finally {
    vi.useRealTimers();
  }
});

test.each([
  [404, 'nope', () => Response.json({ error: 'nope' }, { status: 404 })],
  [503, 'Service Unavailable', () => new Response('Unavailable', { status: 503, statusText: 'Service Unavailable' })],
])('surfaces HTTP %i as ApiError with the message %s', async (status, message, response) => {
  const client = new BatonApiClient('', healthyFetch().mockResolvedValueOnce(response()));
  await client.init();

  const result = client.getPreset('missing');
  await expect(result).rejects.toBeInstanceOf(ApiError);
  await expect(result).rejects.toMatchObject({ status, message });
  expect(client.mode).toBe('local');
});

test('loads a preset and sends local graph operations as JSON', async () => {
  const graph = starter_2tier;
  const validation: GraphValidationResult = {
    valid: true, errors: [], warnings: [], entry_nodes: ['plan'], has_cycles: true,
  };
  const simulation: SimulationResult = { status: 'halted', visited_nodes: ['plan'], trace: [] };
  const { client, fetchImpl } = await localClient({ graph }, validation, simulation);

  await expect(client.getPreset(graph.id)).resolves.toEqual(graph);
  await expect(client.validate(graph)).resolves.toEqual(validation);
  await expect(client.simulate(graph, 'happy_path')).resolves.toEqual(simulation);
  expect(fetchImpl.mock.calls.slice(1)).toEqual([
    [`/api/presets/${graph.id}`, { method: 'GET' }],
    ['/api/graph/validate', jsonRequest('POST', { graph })],
    ['/api/graph/simulate', jsonRequest('POST', { graph, scenario: 'happy_path' })],
  ]);
});

test('reads and updates roles with CLI-style fallback targets', async () => {
  const role = {
    provider: 'host_native', model: 'initial', fallback: [{ provider: 'codex_sub', model: 'backup' }],
  };
  const config = { config_path: '.baton/baton.toml', providers: {}, roles: { bulk_worker: role } };
  const payload = { model: 'updated' };
  const { client, fetchImpl } = await localClient(config, { role_name: 'bulk_worker', role: { ...role, ...payload } });

  const roleConfig = { ...role, fallback: ['codex_sub:backup'] };
  await expect(client.getRoles()).resolves.toEqual({ ...config, roles: { bulk_worker: roleConfig } });
  await expect(client.updateRole('bulk_worker', payload)).resolves.toEqual({ ...roleConfig, ...payload });
  expect(fetchImpl.mock.calls.slice(1)).toEqual([
    ['/api/config/roles', { method: 'GET' }],
    ['/api/config/roles/bulk_worker', jsonRequest('PUT', payload)],
  ]);
});

test('orders shared names per provider, including unchanged names and cancelled reads', async () => {
  const { client, fetchImpl } = await localClient({ provider_display_names: { aa_fixture: 'A' } });
  await client.getModelCatalog();
  const late = deferred<Response>();
  fetchImpl.mockReturnValueOnce(late.promise);
  const scan = client.scanCliRegistry();
  const other = await localClient({ catalog: { provider_display_names: { aa_fixture: 'A', bb_fixture: ' ' } } });
  await other.client.syncModelCatalog();
  late.resolve(Response.json({ provider_display_names: { aa_fixture: 'old', bb_fixture: 'B' } }));
  await scan;
  const controller = new AbortController();
  fetchImpl.mockResolvedValueOnce(Response.json({ provider_display_names: { bb_fixture: 'cancelled' } }));
  const read = client.getModelCatalog(controller.signal);
  controller.abort();
  await read;
  expect(['aa_fixture', 'bb_fixture'].map(formatProviderDisplay)).toEqual(['A', 'B']);
});

test('reads configured provider names from the light query, and from the full config an older server sends', async () => {
  const light = {
    workspace: { path: '/repo', generation: 2 },
    providers: { claude_sub: {}, dsh_light_fixture: { display_name: 'Light fixture' } },
  };
  const older = {
    config_path: '.baton/baton.toml', roles: {}, budget_profile: 'balanced', model_catalog: [],
    provider_display_names: { dsh_older_fixture: 'Top-level name' },
    providers: { dsh_older_fixture: { command: ['dsh'], max_concurrency: 1, display_name: ' ' } },
  };
  const { client, fetchImpl } = await localClient(light, older);
  await expect(client.getConfiguredProviders()).resolves.toEqual(light);
  expect(formatProviderDisplay('dsh_light_fixture')).toBe('Light fixture');
  expect(Object.keys((await client.getConfiguredProviders())!.providers)).toEqual(['dsh_older_fixture']);
  expect(formatProviderDisplay('dsh_older_fixture')).toBe('Top-level name');
  expect(fetchImpl.mock.calls.slice(1)).toEqual(Array(2).fill(['/api/config/roles?providers=1', { method: 'GET' }]));
  await expect(demoClient().client.getConfiguredProviders()).resolves.toBeNull();
});

test('reads the roles and model catalog and saves the budget profile over HTTP', async () => {
  const budget: BudgetConfigResponse = {
    budget_profile: 'balanced',
    model_catalog: [{
      provider: 'codex_sub', model: 'demo@high', efforts: ['low', 'high', 'max'],
      cost_tier: 'standard', ready: true, detail: 'CLI available',
    }],
  };
  const role = {
    provider: 'codex_sub', model: 'demo@high',
    fallback: [{ provider: 'claude_sub', model: 'backup' }, 'codex_sub:other'],
  };
  const config = {
    ...budget,
    config_path: '.baton/baton.toml',
    providers: { codex_sub: { command: ['codex', 'exec'], max_concurrency: 1 } },
    roles: { bulk_worker: role },
  };
  const updated: BudgetConfigResponse = { ...budget, budget_profile: 'eco' };
  const { client, fetchImpl } = await localClient(config, updated);

  await expect(client.getRolesConfig()).resolves.toEqual({
    ...config,
    roles: { bulk_worker: { ...role, fallback: ['claude_sub:backup', 'codex_sub:other'] } },
  });
  await expect(client.setBudgetProfile('eco')).resolves.toEqual(updated);
  expect(fetchImpl.mock.calls.slice(1)).toEqual([
    ['/api/config/roles', { method: 'GET' }],
    ['/api/config/budget', jsonRequest('PUT', { budget_profile: 'eco' })],
  ]);
});

test('reads and saves the project approval policy through config roles', async () => {
  const initial = {
    policies: { approval_policy: { gates: ['milestone_amendment', 'final_merge'], preset: 'smart_guard' } },
  } satisfies RolesConfigUpdateResult;
  const saved = {
    policies: { approval_policy: { gates: ['task_scope_amendment', 'final_merge'], preset: 'custom' } },
  } satisfies RolesConfigUpdateResult;
  const finalOnly = {
    policies: { approval_policy: { gates: ['final_merge'], preset: 'final_gate_only' } },
  } satisfies RolesConfigUpdateResult;
  const config: RolesConfigResponse = {
    config_path: '.baton/baton.toml', providers: {}, roles: {}, budget_profile: 'balanced', model_catalog: [], ...initial,
  };
  const { client, fetchImpl } = await localClient(config, saved, finalOnly);

  expect((await client.getRolesConfig()).policies).toEqual(initial.policies);
  const gates = { policies: { approval_policy: saved.policies.approval_policy.gates } };
  const preset = { policies: { approval_policy: 'final_gate_only' } } as const;
  await expect(client.updateRolesConfig(gates)).resolves.toEqual(saved);
  await expect(client.updateRolesConfig(preset)).resolves.toEqual(finalOnly);
  expect(fetchImpl.mock.calls.slice(1)).toEqual([
    ['/api/config/roles', { method: 'GET' }],
    ['/api/config/roles', jsonRequest('POST', gates)],
    ['/api/config/roles', jsonRequest('POST', preset)],
  ]);
});

test('keeps the demo approval policy local to the client', async () => {
  const { client, fetchImpl } = demoClient();
  expect((await client.getRolesConfig()).policies?.approval_policy.preset).toBe('smart_guard');
  const saved = await client.updateRolesConfig({ policies: { approval_policy: ['final_merge', 'milestone_signoff'] } });
  expect(saved.policies.approval_policy).toEqual({ gates: ['milestone_signoff', 'final_merge'], preset: 'custom' });
  expect((await client.getRolesConfig()).policies).toEqual(saved.policies);
  expect((await new BatonApiClient('', fetchImpl).getRolesConfig()).policies?.approval_policy.preset).toBe('smart_guard');
  expect(fetchImpl).not.toHaveBeenCalled();
});

test('saves project defaults using the workspace identity from the form snapshot', async () => {
  const workspace = { path: '/project-a', generation: 4 };
  const policy = { policies: { approval_policy: ['final_merge'] } } as const;
  const role = { model: 'updated' };
  const { client, fetchImpl } = await localClient({
    workspace, config_path: '/project-a/baton.toml', providers: {}, roles: {}, budget_profile: 'balanced', model_catalog: [],
  });
  fetchImpl.mockImplementation(async () => Response.json({ code: 'WORKSPACE_CHANGED', error: 'Workspace changed' }, { status: 409 }));
  const config = await client.getRolesConfig();
  const stale = { status: 409, code: 'WORKSPACE_CHANGED' };
  await expect(client.updateRolesConfig(policy, config.workspace)).rejects.toMatchObject(stale);
  await expect(client.setBudgetProfile('eco', config.workspace)).rejects.toMatchObject(stale);
  await expect(client.updateRole('L0', role, config.workspace)).rejects.toMatchObject(stale);
  expect(fetchImpl.mock.calls.slice(2)).toEqual([
    ['/api/config/roles', jsonRequest('POST', { ...policy, expected_workspace: workspace })],
    ['/api/config/budget', jsonRequest('PUT', { budget_profile: 'eco', expected_workspace: workspace })],
    ['/api/config/roles/L0', jsonRequest('PUT', { ...role, expected_workspace: workspace })],
  ]);
});

test('a client bound to a run workspace tags run writes as well as reads', async () => {
  const workspace = { path: '/project-a', generation: 4 };
  const { client, fetchImpl } = await localClient();
  fetchImpl.mockImplementation(async () => Response.json({ run_id: 'run-1', status: 'PAUSED' }));
  const bound = client.withRunWorkspace(workspace);
  await bound.controlRun('run-1', 'pause');
  await client.controlRun('run-1', 'pause');
  const query = new URLSearchParams({ expected_workspace: JSON.stringify(workspace) }).toString();
  const paths = fetchImpl.mock.calls.slice(-2).map(([url]) => String(url));
  expect(paths).toEqual([`/api/runs/run-1/control?${query}`, '/api/runs/run-1/control']);
  await bound.formatRfc({ markdown: 'draft', model_spec: 'model', locale: 'en' });
  await bound.recommendBlueprint('draft');
  await bound.proposeBindings('draft');
  await bound.saveLastUsedLineup({ roles: {} });
  for (const [, request] of fetchImpl.mock.calls.slice(-4)) {
    expect(JSON.parse(String(request?.body)).expected_workspace).toEqual(workspace);
  }

  // An events view travels with the workspace; the clients it came from still read whole runs.
  const recent = bound.withRecentRunEvents();
  for (const reader of [recent, client.withRecentRunEvents(), bound, client]) {
    await reader.getRun('r/1');
    await reader.getLatestRun();
  }
  await recent.getRunOverviewEvents('r/1');
  await client.getRunOverviewEvents('r/1');
  expect(fetchImpl.mock.calls.slice(-10).map(([url]) => url)).toEqual([
    `/api/runs/r%2F1?events=recent&${query}`, `/api/runs/latest?events=recent&${query}`,
    '/api/runs/r%2F1?events=recent', '/api/runs/latest?events=recent',
    `/api/runs/r%2F1?${query}`, `/api/runs/latest?${query}`, '/api/runs/r%2F1', '/api/runs/latest',
    `/api/runs/r%2F1?events=overview&${query}`, '/api/runs/r%2F1?events=overview',
  ]);
});

// Golden example for Studio: load, sync, then save or clear overrides by model ID.
test('loads, syncs, and saves local pricing through the M2 REST API', async () => {
  const builtin: PricingModelEntry = {
    model: 'gpt-4o', input_per_1m: 2.5, output_per_1m: 10, cached_input_per_1m: 1.25, source: 'builtin',
  };
  const initial: PricingStatusResponse = {
    models: [builtin],
    cache: {
      path: '/local/pricing_cache.json',
      fetched_at: null,
      age_sec: null,
      stale: true,
      refresh_interval_hours: 24,
      auto_sync: true,
      source_url: 'https://example.test/prices.json',
    },
    custom_path: '/local/custom_pricing.json',
  };
  const wireCache = { ...initial.cache, fetched_at: 1_700_000_000.125, age_sec: 0, stale: false };
  const catalog: PricingStatusResponse = {
    ...initial,
    models: [{ ...builtin, source: 'official_cache' }],
    cache: { ...wireCache, fetched_at: '2023-11-14T22:13:20.125Z' },
  };
  const synced: PricingSyncResponse = {
    ok: true, fetched: true, skipped_fresh: false, model_count: 1, error: null, catalog,
  };
  const failed: PricingSyncResponse = {
    ok: false, fetched: false, skipped_fresh: false, model_count: 0, error: 'Pricing feed offline', catalog: initial,
  };
  const rates = { input_per_1m: 1.5, output_per_1m: 6, cached_input_per_1m: 0.15 };
  const updates: CustomPricingUpdate = { 'gpt-4o': rates, 'previous-custom-model': null };
  const saved: PricingStatusResponse = { ...catalog, models: [{ ...builtin, ...rates, source: 'custom' }] };
  const { client, fetchImpl } = await localClient(
    initial,
    failed,
    { ...synced, catalog: { ...catalog, cache: wireCache } },
    { ...saved, cache: wireCache },
    { ...saved, cache: wireCache },
  );

  await expect(client.getPricing()).resolves.toEqual(initial);
  await expect(client.syncPricing()).resolves.toEqual(failed);
  await expect(client.syncPricing(true)).resolves.toEqual(synced);
  await expect(client.saveCustomPricing(updates)).resolves.toEqual(saved);
  await expect(client.getPricing()).resolves.toEqual(saved);
  expect(fetchImpl.mock.calls.slice(1)).toEqual([
    ['/api/pricing', { method: 'GET' }],
    ['/api/pricing/sync', jsonRequest('POST', { force: false })],
    ['/api/pricing/sync', jsonRequest('POST', { force: true })],
    ['/api/pricing/custom', jsonRequest('PUT', { updates })],
    ['/api/pricing', { method: 'GET' }],
  ]);
});

test('surfaces a local custom pricing HTTP error as ApiError', async () => {
  const message = 'input_per_1m must be a finite non-negative number';
  const { client } = await localClient(Response.json({ error: message }, { status: 400 }));

  const updates = { 'gpt-4o': { input_per_1m: -1, output_per_1m: 6, cached_input_per_1m: 0.15 } };
  const result = client.saveCustomPricing(updates);
  await expect(result).rejects.toBeInstanceOf(ApiError);
  await expect(result).rejects.toMatchObject({ status: 400, message });
});

test('saves, syncs, and resets demo pricing in client memory without fetching', async () => {
  const { client, fetchImpl } = demoClient();
  const initial = await client.getPricing();
  expect(initial.models.length).toBeGreaterThan(0);
  expect(initial.models.every(({ source }) => source === 'builtin')).toBe(true);
  expect(initial.cache).toMatchObject({ fetched_at: null, age_sec: null, refresh_interval_hours: 24, auto_sync: false });

  const { model } = initial.models[0];
  const rates = { input_per_1m: 1.5, output_per_1m: 6, cached_input_per_1m: 0 };
  const saved = await client.saveCustomPricing({ [model]: rates });
  expect(saved.models.find((entry) => entry.model === model)).toEqual({ model, ...rates, source: 'custom' });
  expect(saved.models).toHaveLength(initial.models.length);

  const extra = { model: 'custom-model', ...rates, source: 'custom' };
  const extended = await client.saveCustomPricing({ [extra.model]: rates });
  expect(extended.models).toHaveLength(saved.models.length + 1);
  expect(extended.models).toEqual(expect.arrayContaining([...saved.models, extra]));
  await expect(client.getPricing()).resolves.toEqual(extended);
  await expect(new BatonApiClient('', fetchImpl).getPricing()).resolves.toEqual(initial);
  await expect(client.syncPricing(true)).resolves.toEqual({
    ok: true, fetched: false, skipped_fresh: true, model_count: extended.models.length, error: null, catalog: extended,
  });

  await expect(client.saveCustomPricing({ [extra.model]: null })).resolves.toEqual(saved);
  await expect(client.saveCustomPricing({ [model]: null })).resolves.toEqual(initial);
  expect(fetchImpl).not.toHaveBeenCalled();
});

test.each([-1, Number.NaN, Number.POSITIVE_INFINITY])('rejects demo rate %s without applying a partial update', async (rate) => {
  const { client, fetchImpl } = demoClient();
  const initial = await client.getPricing();
  const rates = { input_per_1m: 1.5, output_per_1m: 6, cached_input_per_1m: 0.15 };

  await expect(client.saveCustomPricing({
    'gpt-4o': rates,
    invalid: { ...rates, cached_input_per_1m: rate },
  })).rejects.toMatchObject({ name: 'ApiError', status: 400 });
  await expect(client.getPricing()).resolves.toEqual(initial);
  expect(fetchImpl).not.toHaveBeenCalled();
});

test('uses the server Doctor result and its measured latency', async () => {
  const payload = { provider: 'codex_sub', role: 'bulk_worker', model: 'demo@high' };
  const result: DoctorRoleResult = {
    provider: 'codex_sub', ok: false, detail: 'CLI unavailable', latency_ms: 24.5, install_hint: 'Check PATH',
  };
  const { client, fetchImpl } = await localClient(result);

  await expect(client.doctorRole(payload)).resolves.toEqual(result);
  expect(fetchImpl).toHaveBeenLastCalledWith('/api/doctor/role', jsonRequest('POST', payload));
});

test('reads and saves masked credential statuses over HTTP', async () => {
  const initial: CredentialStatus[] = [{
    provider_key: 'OPENAI_API_KEY', configured: false, source: 'none', masked: '',
  }];
  const updates = { OPENAI_API_KEY: 'sample-key-1234' };
  const saved: CredentialStatus[] = [{
    provider_key: 'OPENAI_API_KEY', configured: true, source: 'local_file', masked: 'samp••••1234',
  }];
  const { client, fetchImpl } = await localClient(initial, saved);

  await expect(client.listCredentials()).resolves.toEqual(initial);
  await expect(client.saveCredentials(updates)).resolves.toEqual(saved);
  expect(fetchImpl.mock.calls.slice(1)).toEqual([
    ['/api/credentials', { method: 'GET' }],
    ['/api/credentials', jsonRequest('POST', { updates })],
  ]);
});

test('uses the server to check RFC markdown and to recommend a team for it', async () => {
  const rfcMarkdown = '# RFC\n\n## Goal\n\nShip it.\n';
  const readiness: RfcReadinessResult = {
    score: 100, safe_for_overnight: true, missing_sections: [], warnings: [], detected_commands: ['python -m unittest'],
  };
  const recommendation = { mode: 'overnight', preset: null, lineup: null, size: 'small', reason_code: 'small_eco',
    explanation_key: 'workflow.small_eco', fallback: false, size_changed: null, explanation_codes: ['size_estimated'],
    substitutions: [], flow: 'lean', flow_reason: 'small_rfc_has_verification' } satisfies WorkflowRecommendation;
  const { client, fetchImpl } = await localClient(readiness, { recommendation, readiness });

  await expect(client.checkRfc(rfcMarkdown)).resolves.toEqual(readiness);
  await expect(client.recommendBlueprint(rfcMarkdown)).resolves.toEqual({ recommendation, readiness });
  expect(fetchImpl.mock.calls.slice(1)).toEqual([
    ['/api/rfc/check', jsonRequest('POST', { rfc_markdown: rfcMarkdown })],
    ['/api/guided/recommend', jsonRequest('POST', { rfc_markdown: rfcMarkdown })],
  ]);
});

test('fetches RFC check hints with their sources from the active workspace', async () => {
  const result: RfcCheckHintsResult = {
    commands: [{ command: 'npm run test', source: 'package.json: vitest run' }],
  };
  const { client, fetchImpl } = await localClient(result);

  await expect(client.getRfcCheckHints()).resolves.toEqual(result);
  expect(fetchImpl).toHaveBeenLastCalledWith('/api/rfc/check-hints', { method: 'GET' });
});

test('returns empty RFC check hints in demo mode without fetching', async () => {
  const { client, fetchImpl } = demoClient();

  await expect(client.getRfcCheckHints()).resolves.toEqual({ commands: [] });
  expect(fetchImpl).not.toHaveBeenCalled();
});

test('formatRfc posts the selected spec and exact markdown with the cancellation signal', async () => {
  const req: RfcFormatRequest = {
    markdown: '# 草稿\r\n约束  \r\n', model_spec: 'codex_sub:gpt-6.2-sol@high', locale: 'zh',
  };
  const result: RfcFormatResult = {
    rfc_markdown: '## Goals\r\n原约束  \r\n',
    readiness: { score: 30, safe_for_overnight: false, missing_sections: ['acceptance'], warnings: [], detected_commands: [] },
    responding_model: 'codex_sub:gpt-6.2-sol@high',
  };
  const fetchImpl = healthyFetch().mockResolvedValueOnce(Response.json(result));
  const client = new BatonApiClient('http://localhost', fetchImpl);
  await client.init();
  const { signal } = new AbortController();

  await expect(client.formatRfc(req, signal)).resolves.toEqual(result);
  expect(fetchImpl.mock.calls.slice(1)).toEqual([
    ['http://localhost/api/rfc/format', { ...jsonRequest('POST', req), signal }],
  ]);
});

test('formatRfc surfaces a model rejection from the server without retrying', async () => {
  const req: RfcFormatRequest = { markdown: '# Draft', model_spec: 'codex_sub:gpt-6.2-sol@high', locale: 'en' };
  const { client, fetchImpl } = await localClient(
    Response.json({ code: 'model_not_ready', error: 'Model is unavailable' }, { status: 400 }),
  );

  await expect(client.formatRfc(req)).rejects.toMatchObject({ status: 400, code: 'model_not_ready' });
  expect(fetchImpl.mock.calls.slice(1)).toEqual([['/api/rfc/format', jsonRequest('POST', req)]]);
});

test('formatRfc rejects with a stable offline error without fetching in demo mode', async () => {
  const { client, fetchImpl } = demoClient();

  await expect(client.formatRfc({ markdown: '# Draft', model_spec: 'codex_sub:gpt-6.2-sol@high', locale: 'en' }))
    .rejects.toMatchObject({ name: 'ApiError', status: 0, code: 'offline', message: 'offline' });
  expect(fetchImpl).not.toHaveBeenCalled();
});

test('keeps the demo budget profile and model catalog in the client instance', async () => {
  const { client, fetchImpl } = demoClient();
  const initial = await client.getRolesConfig();

  expect(initial.budget_profile).toBe('balanced');
  expect(initial.roles.brainstorm_and_final_gate.provider).toBe('host_native');
  expect(initial.model_catalog.filter(({ ready }) => ready).map(({ provider }) => provider))
    .toEqual(['host_native']);
  expect(initial.model_catalog).toContainEqual(expect.objectContaining({
    provider: 'codex_sub', ready: false, detail: 'Missing in standalone demo.',
  }));
  await expect(client.setBudgetProfile('eco')).resolves.toEqual({
    budget_profile: 'eco', model_catalog: initial.model_catalog,
  });
  await expect(client.getRolesConfig()).resolves.toEqual({ ...initial, budget_profile: 'eco' });
  await expect(new BatonApiClient('', fetchImpl).getRolesConfig()).resolves.toEqual(initial);
  expect(fetchImpl).not.toHaveBeenCalled();
});

test('simulates a five-second Doctor with deterministic readiness and install hints', async () => {
  const { client, fetchImpl } = demoClient();
  vi.useFakeTimers();
  try {
    const ready = client.doctorRole({ provider: 'host_native', role: 'bulk_worker', model: 'codex_sub:demo' });
    const byRole = client.doctorRole({ role: 'bulk_worker' });
    const legacyDsh = client.doctorRole({ provider: 'dsh_opencode' });
    const byModel = client.doctorRole({ role: 'bulk_worker', model: 'codex_sub:demo' });
    const noSelection = client.doctorRole({});
    const onReady = vi.fn();
    void ready.then(onReady);

    await vi.advanceTimersByTimeAsync(4999);
    expect(onReady).not.toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(1);
    await expect(ready).resolves.toEqual({
      provider: 'host_native', ok: true, detail: 'Ready in standalone demo.', latency_ms: 5000, install_hint: '',
    });
    await expect(byRole).resolves.toMatchObject({
      provider: 'opencode_cli', ok: false, latency_ms: 5000, install_hint: expect.stringContaining('OpenCode Go'),
    });
    await expect(legacyDsh).resolves.toMatchObject({
      provider: 'dsh_opencode', ok: false, latency_ms: 5000, install_hint: expect.stringContaining('DeepSeek Harness'),
    });
    expect((await legacyDsh).install_hint).not.toMatch(/opencode/i);
    await expect(byModel).resolves.toMatchObject({
      provider: 'codex_sub', ok: false, latency_ms: 5000, install_hint: expect.stringContaining('codex login'),
    });
    await expect(noSelection).resolves.toMatchObject({ provider: '', ok: false, latency_ms: 5000 });
    expect(fetchImpl).not.toHaveBeenCalled();
  } finally {
    vi.useRealTimers();
  }
});

test('masks, merges and clears credentials in demo memory', async () => {
  const { client, fetchImpl } = demoClient();
  const initial = await client.listCredentials();
  expect(initial).toEqual(['GEMINI_API_KEY', 'DEEPSEEK_API_KEY', 'OPENAI_API_KEY', 'OPENCODE_API_KEY', 'ANTHROPIC_API_KEY'].map(
    (provider_key) => ({ provider_key, configured: false, source: 'none', masked: '' }),
  ));

  const secret = 'sample-key-1234';
  const openAi = { provider_key: 'OPENAI_API_KEY', configured: true, source: 'local_file', masked: 'samp••••1234' };
  const openCode = { provider_key: 'OPENCODE_API_KEY', configured: true, source: 'local_file', masked: '••••' };
  await client.saveCredentials({ OPENAI_API_KEY: secret });
  const saved = await client.saveCredentials({ OPENCODE_API_KEY: 'short' });
  expect(saved).toEqual([initial[0], initial[1], openAi, openCode, initial[4]]);
  expect(JSON.stringify(saved)).not.toContain(secret);
  expect(JSON.stringify(saved)).not.toContain('short');
  await expect(client.listCredentials()).resolves.toEqual(saved);
  await expect(client.saveCredentials({ OPENAI_API_KEY: '' })).resolves.toEqual([
    initial[0], initial[1], initial[2], openCode, initial[4],
  ]);
  await expect(new BatonApiClient('', fetchImpl).listCredentials()).resolves.toEqual(initial);
  expect(fetchImpl).not.toHaveBeenCalled();
});

test('scores RFC markdown in demo mode without fetching', async () => {
  const { client, fetchImpl } = demoClient();
  await expect(client.checkRfc('')).resolves.toEqual({
    score: 0, safe_for_overnight: false,
    missing_sections: ['goal', 'constraints', 'acceptance'], warnings: [], detected_commands: [],
  });
  expect(fetchImpl).not.toHaveBeenCalled();
});

test('loads run data and submits run commands to the local server', async () => {
  const runId = 'run-1';
  const snapshot: LiveRunSnapshot = {
    run: { id: runId }, milestones: [], tasks: [], events: [], quotas: [],
  };
  const runsList = [{
    id: runId,
    status: 'READY_FOR_FINAL_GATE',
    mode: 'overnight',
    created_at: 100,
    updated_at: 200,
    finished_at: 200,
    elapsed_sec: 100,
    passed_tasks: 21,
    total_tasks: 21,
    passed_milestones: 4,
    total_milestones: 4,
  }];
  const report = '# Battle report';
  const zhReport = '# 战报';
  const started = { run_id: runId, daemon_pid: 4242, status: 'STARTED' };
  const resumed = { run_id: runId, daemon_pid: 4243, status: 'RUNNING' };
  const rejected = { run_id: runId, decision: 'reject', daemon_pid: null };
  const { client, fetchImpl } = await localClient(
    { runs: runsList },
    snapshot,
    snapshot,
    { run_id: runId, battle_report_markdown: report },
    { run_id: runId, battle_report_markdown: zhReport },
    Response.json(started, { status: 201 }),
    resumed,
    rejected,
  );

  const payload = { rfc_markdown: '# RFC', mode: 'interactive', model_overrides: { bulk_worker: 'example' },
    launch_request_id: 'key-1', approval_policy: ['milestone_signoff', 'final_merge'] } as const;
  await expect(client.listRuns()).resolves.toEqual(runsList);
  await expect(client.getLatestRun()).resolves.toEqual(snapshot);
  await expect(client.getRun(runId)).resolves.toEqual(snapshot);
  await expect(client.getRunReport(runId)).resolves.toBe(report);
  await expect(client.getRunReport(runId, 'zh')).resolves.toBe(zhReport);
  await expect(client.startRun(payload)).resolves.toEqual(started);
  await expect(client.controlRun(runId, 'resume')).resolves.toEqual(resumed);
  await expect(client.resolveRun(runId, 'reject')).resolves.toEqual(rejected);
  expect(fetchImpl.mock.calls.slice(1)).toEqual([
    ['/api/runs', { method: 'GET' }],
    ['/api/runs/latest', { method: 'GET' }],
    [`/api/runs/${runId}`, { method: 'GET' }],
    [`/api/runs/${runId}/report`, { method: 'GET' }],
    [`/api/runs/${runId}/report?lang=zh`, { method: 'GET' }],
    ['/api/runs/start', { ...jsonRequest('POST', payload), signal: expect.any(AbortSignal) }],
    [`/api/runs/${runId}/control`, jsonRequest('POST', { action: 'resume' })],
    [`/api/runs/${runId}/resolve`, jsonRequest('POST', { decision: 'reject' })],
  ]);
});

test('uses the versioned run policy and preserves the server state on a resolve conflict', async () => {
  expectTypeOf<ReturnType<BatonApiClient['updateRunApprovalPolicy']>>()
    .toEqualTypeOf<Promise<UpdateRunApprovalPolicyResult>>();
  const runId = 'r/1';
  const waiting: OpenDecision = {
    decision_id: 'decision-1', decision_kind: 'milestone_amendment', milestone_id: 'M1', task_id: null, candidate_sha: 'abc',
  };
  const policy: ApprovalPolicySnapshot = { gates: ['milestone_amendment', 'final_merge'], preset: 'smart_guard', version: 1 };
  const snapshot: RunSnapshot = {
    run: { id: runId, status: 'WAITING_HUMAN' }, milestones: [], tasks: [], events: [], quotas: [],
    open_decisions: [waiting], approval_policy: policy,
  };
  const next: ApprovalPolicySnapshot = { gates: ['final_merge'], preset: 'final_gate_only', version: 2 };
  const updated: UpdateRunApprovalPolicyResult = {
    ...next, open_decisions: [waiting], newly_exempt_decision_ids: [waiting.decision_id],
  };
  const conflict = {
    code: 'RUN_STATE_CONFLICT', error: 'Approval policy version has changed', run_status: 'WAITING_HUMAN',
    policy_version: next.version, approval_policy: next, open_decisions: [waiting],
  } satisfies ApiErrorDetails;
  const resolved = { run_id: runId, decision: 'approve', daemon_pid: 42 };
  const { client, fetchImpl } = await localClient(
    snapshot,
    updated,
    Response.json(conflict, { status: 409 }),
    resolved,
  );
  const policyUpdate = { gates: next.gates, expected_policy_version: policy.version, idempotency_key: 'policy-change' };
  const approve: ResolveRunRequest = {
    decision: 'approve', decision_id: waiting.decision_id, expected_policy_version: policy.version,
    idempotency_key: 'approve-once', auto_approve_same_kind: true, note: 'Reviewed',
  };
  const apply: ResolveRunRequest = {
    decision: 'approve', decision_id: waiting.decision_id, expected_policy_version: next.version,
    idempotency_key: 'apply-policy', source: 'policy_apply',
  };

  const run = await client.getRun(runId);
  expectTypeOf(run.approval_policy).toEqualTypeOf<ApprovalPolicySnapshot | null | undefined>();
  expectTypeOf(run.open_decisions).toEqualTypeOf<OpenDecision[] | undefined>();
  expect(run).toEqual(snapshot);
  await expect(client.updateRunApprovalPolicy(runId, policyUpdate)).resolves.toEqual(updated);
  await expect(client.resolveRun(runId, approve)).rejects.toMatchObject({
    name: 'ApiError', status: 409, code: 'RUN_STATE_CONFLICT', data: conflict,
  });
  await expect(client.resolveRun(runId, apply)).resolves.toEqual(resolved);
  expect(fetchImpl.mock.calls.slice(1)).toEqual([
    ['/api/runs/r%2F1', { method: 'GET' }],
    ['/api/runs/r%2F1/approval-policy', jsonRequest('POST', policyUpdate)],
    ['/api/runs/r%2F1/resolve', jsonRequest('POST', approve)],
    ['/api/runs/r%2F1/resolve', jsonRequest('POST', apply)],
  ]);
});

test('keeps auth-expired decision detail and recognizes the still-not-ready resolve refusal', async () => {
  const waiting: OpenDecision = {
    decision_id: 'decision-auth', decision_kind: 'general', milestone_id: 'M1', task_id: 'M1-T1', candidate_sha: null,
    reason: 'auth_expired', provider: 'claude_sub', login_cmd: 'claude auth login', api_key_env: null,
  };
  expectTypeOf(waiting.login_cmd).toEqualTypeOf<string | null | undefined>();
  const refusal = {
    error: 'Still not signed in', code: 'PROVIDER_STILL_NOT_READY', provider: 'claude_sub',
    reason: 'not_authenticated', login_cmd: 'claude auth login', api_key_env: null,
  } satisfies ApiErrorDetails;
  const { client } = await localClient(
    { approval_policy: null, open_decisions: [waiting] },
    Response.json(refusal, { status: 409 }),
  );

  await expect(client.getRun('run-auth')).resolves.toMatchObject({ open_decisions: [waiting] });
  const failure = await client.resolveRun('run-auth', {
    decision: 'approve', decision_id: waiting.decision_id, expected_policy_version: 1, idempotency_key: 'auth-retry',
  }).catch((cause: unknown) => cause);
  expect(failure).toMatchObject({ status: 409, code: 'PROVIDER_STILL_NOT_READY', data: refusal });
  expect(isProviderStillNotReadyError(failure)).toBe(true);
  expect(isProviderStillNotReadyError(new ApiError(409, 'changed', { code: 'RUN_STATE_CONFLICT' }))).toBe(false);
});

test('launches a specialist panel run with mode panel', async () => {
  const started = { run_id: 'run-panel', daemon_pid: 4244, status: 'queued' };
  const { client, fetchImpl } = await localClient(Response.json(started, { status: 201 }));

  const payload = { rfc_markdown: '# RFC', mode: 'panel', launch_request_id: 'key-2' } as const;
  await expect(client.startRun(payload)).resolves.toEqual(started);
  expect(fetchImpl.mock.calls[1]).toEqual(
    ['/api/runs/start', { ...jsonRequest('POST', payload), signal: expect.any(AbortSignal) }],
  );
});

test('exports a local run case with encoded options and normalizes the backend models', async () => {
  const fetchImpl = healthyFetch().mockResolvedValueOnce(Response.json(goldenCase));
  const client = new BatonApiClient('', fetchImpl);
  await expect(client.init()).resolves.toBe('local');

  const bundle = await client.exportRunCase('run-#1', {
    title: 'Release & review',
    includeReviews: false,
    anonymize: true,
  });

  expect(fetchImpl).toHaveBeenNthCalledWith(
    2,
    '/api/runs/run-%231/case-export?title=Release+%26+review&include_reviews=0&anonymize=1',
    { method: 'GET' },
  );
  expect(bundle).toEqual({
    ...goldenCase,
    meta: { ...goldenCase.meta, models: ['deepseek-flash', 'plan-default', 'review-default', 'signoff'] },
  });
});

test('uses the backend case export defaults and retains HTTP errors', async () => {
  const { client, fetchImpl } = await localClient(Response.json({ error: 'Run not found' }, { status: 404 }));

  await expect(client.exportRunCase('missing')).rejects.toMatchObject({
    name: 'ApiError', status: 404, message: 'Run not found',
  });
  expect(fetchImpl).toHaveBeenNthCalledWith(
    2, '/api/runs/missing/case-export?include_reviews=1&anonymize=0', { method: 'GET' },
  );
});

test('exports the English Stage 1 sample in demo mode and accepts a custom title', async () => {
  const { client, fetchImpl } = demoClient();
  const sample = buildOfficialStage1Case('en');

  await expect(client.exportRunCase('demo-run')).resolves.toEqual(sample);
  await expect(client.exportRunCase('demo-run', { title: 'Shared demo' })).resolves.toEqual({
    ...sample, title: 'Shared demo',
  });
  expect(fetchImpl).not.toHaveBeenCalled();
});

test('rejects a malformed successful case export response', async () => {
  const { client } = await localClient({ ...goldenCase, trace: [] });

  await expect(client.exportRunCase('run-1')).rejects.toMatchObject({
    name: 'ApiError', status: 502, message: expect.stringContaining('trace'),
  });
});

test('returns empty live data and rejects backend-only run operations in demo mode', async () => {
  const { client, fetchImpl } = demoClient();

  await expect(client.getRoles()).resolves.toBeNull();
  await expect(client.listRuns()).resolves.toEqual([]);
  await expect(client.getLatestRun()).resolves.toEqual({
    run: null, milestones: [], tasks: [], events: [], quotas: [], telemetry: null,
  });
  const backendOnly = [
    client.getRun('run-1'),
    client.getRunReport('run-1'),
    client.startRun({ rfc_path: 'RFC.md', launch_request_id: 'key' }),
    client.controlRun('run-1', 'pause'),
    client.resolveRun('run-1', 'approve', 'Reviewed'),
  ];
  await Promise.all(backendOnly.map((result) => expect(result).rejects.toMatchObject({
    name: 'ApiError', status: 0, message: 'Not available in standalone demo',
  })));
  expect(fetchImpl).not.toHaveBeenCalled();
});

test.each([15000, undefined])('aborts a hanging startRun at the configured or default deadline (%s)', async timeout => {
  expect(DEFAULT_START_RUN_TIMEOUT_MS).toBe(60_000);
  vi.useFakeTimers();
  try {
    const fetchImpl = vi.fn<typeof fetch>()
      .mockResolvedValueOnce(Response.json(health))
      .mockImplementationOnce((_url, init) => new Promise<Response>((_resolve, reject) => {
        init?.signal?.addEventListener('abort', () => {
          reject(new DOMException('The operation was aborted.', 'AbortError'));
        });
      }));
    const client = new BatonApiClient('', fetchImpl);
    await client.init();

    let settled = false;
    const starting = client.startRun({ rfc_markdown: '# RFC', launch_request_id: 'key' }, timeout);
    const rejection = expect(starting).rejects.toMatchObject({ name: 'ApiError', status: 408 });
    starting.catch(() => { settled = true; });
    await vi.advanceTimersByTimeAsync((timeout ?? DEFAULT_START_RUN_TIMEOUT_MS) - 1);
    expect(settled).toBe(false);
    await vi.advanceTimersByTimeAsync(1);
    await rejection;
    expect(fetchImpl).toHaveBeenCalledTimes(2);
  } finally {
    vi.useRealTimers();
  }
});

test('reads not_ready entries from a launch refusal and warnings from a successful launch', async () => {
  const notReady = [{
    role: 'tactical_planner', provider: 'claude_sub', reason: 'not_authenticated' as const,
    login_cmd: 'claude auth login', api_key_env: null,
  }];
  const { client } = await localClient(
    Response.json({
      error: 'Launch selection rejected', code: 'LAUNCH_PREFLIGHT', codes: ['role_provider_not_ready'], not_ready: notReady,
    }, { status: 409 }),
    {
      run_id: 'run-1', daemon_pid: 42, status: 'STARTED',
      warnings: [{ code: 'role_fallback_only', role: 'tactical_planner', provider: 'claude_sub',
        fallback: 'codex_sub', reason: 'not_authenticated', login_cmd: 'claude auth login', api_key_env: null }],
    },
  );

  await expect(client.startRun({ rfc_markdown: '# RFC', launch_request_id: 'blocked' }))
    .rejects.toMatchObject({ status: 409, data: { codes: ['role_provider_not_ready'], not_ready: notReady } });
  await expect(client.startRun({ rfc_markdown: '# RFC', launch_request_id: 'fallback' })).resolves.toMatchObject({
    run_id: 'run-1',
    warnings: [expect.objectContaining({ code: 'role_fallback_only', fallback: 'codex_sub' })],
  });
});

test('requestChanges waits past 60 seconds and returns the revision warnings', async () => {
  vi.useFakeTimers();
  try {
    const revision = { run_id: 'parent', revision_run_id: 'child', status: 'SUPERSEDED', warnings: [{
      code: 'role_fallback_only', role: 'tactical_planner', provider: 'claude_sub', fallback: 'codex_sub',
      reason: 'not_authenticated', login_cmd: 'claude auth login', api_key_env: null,
    }] };
    const fetchImpl = healthyFetch().mockImplementationOnce(() => new Promise<Response>((resolve) => {
      setTimeout(() => resolve(Response.json(revision)), 75_000);
    }));
    const client = new BatonApiClient('', fetchImpl);
    await client.init();

    const request = client.requestChanges('parent', 'Revise the blueprint');
    const response = expect(request).resolves.toEqual(revision);
    expect(fetchImpl).toHaveBeenLastCalledWith('/api/runs/parent/request-changes', jsonRequest('POST', { note: 'Revise the blueprint' }));
    await vi.advanceTimersByTimeAsync(75_000);
    await response;
  } finally {
    vi.useRealTimers();
  }
});

test('calls every Guided Studio endpoint with typed payloads', async () => {
  const runId = 'run #7';
  const encodedRun = 'run%20%237';
  const driver: CliDriver = {
    id: 'claude', name: 'Claude Code', tier: 'official', binary: 'claude',
    summary_en: 'Coding CLI.', summary_zh: 'Coding CLI zh.', prereq: ['node'],
    install_cmd: ['npm', 'install', '-g', '@anthropic-ai/claude-code'], login_cmd: ['claude', 'auth', 'login'],
    official_url: 'https://example.test', command_template: ['claude', '-p'], version_cmd: ['claude', '--version'],
    provider_ids: ['claude_sub'], env_keys: ['ANTHROPIC_API_KEY'], auth_check_cmd: null,
  };
  const registry: CliRegistry = { schema_version: 1, drivers: [driver], tags: [] };
  const scan: CliRegistryScanResponse = {
    scan: {
      drivers: [{
        id: 'claude', status: 'ready', binary_path: '/usr/bin/claude', version: '2.0.0',
        prereq_missing: [], reason_en: 'Ready.', reason_zh: 'Ready zh.',
      }],
      http_api_keys_present: [],
      scanned_at: 1_790_000_000,
    },
    lineup: { ready: true, roles: { planner: 'claude_sub' }, source: 'cli', notes_en: 'OK', notes_zh: 'OK zh' },
  };
  const installed: CliInstallResult = {
    id: 'codex', ok: true, command: ['npm', 'install', '-g', '@openai/codex'], returncode: 0, output: '',
  };
  const login: CliLoginResult = {
    id: 'codex', launched: true, command: ['codex', 'login'], message_en: 'Opened.', message_zh: 'Opened zh.',
  };
  const workspace: WorkspaceInfo = { path: '/repo', is_git_repo: false, branch: null, has_commits: false, has_rfc: false };
  const initialized: InitGitResult = { ...workspace, is_git_repo: true, branch: 'main', has_commits: true, created: true };
  const turn: BrainstormTurnResult = {
    reply: 'Understood.',
    rfc_markdown: '# Todo app\n',
    blueprint: {
      title: 'Todo app', summary: 'A small todo app.', deliverables: ['app.py'], touched_areas: ['app.py'],
      verification_plan: ['pytest'], readiness_score: 85, ready_to_launch: true,
    },
    provider_used: null,
    offline: true,
    guide: { question: '', options: [], checklist: [] },
    error: null,
  };
  const detail: RunTaskDetail = {
    run_id: runId, task_id: 'M1/T1', milestone_id: 'M1', title: 'Add API', tier: 'routine', status: 'PASSED',
    summary: 'Passed.', attempts: 1, test_status: 'passed', provider: 'claude_sub', model: 'sonnet',
    elapsed_sec: 12.5, cost_usd: 0.04, changed_files: ['app.py'], review_verdict: 'PASS',
  };
  const resolved: ResolveRunTaskResult = { ok: true, run_id: runId, task_id: 'M1-T2', status: 'RUNNING' };
  const finalized: FinalizeResult = {
    ok: true, run_id: runId, action: 'approve', status: 'COMPLETED', backup_tag: 'baton-backup/run',
    base_branch: 'main', base_head: 'abc123', merged_commit: 'abc123', changed_files: ['app.py'],
  };
  const revised: FinalizeResult = {
    ok: true, run_id: runId, action: 'revise', status: 'PAUSED', backup_tag: null,
    base_branch: 'main', base_head: 'abc123', revisions_path: '/repo/.baton/runs/x/revisions.md',
  };
  const responses = [
    registry, scan, scan, scan, installed, login, workspace, workspace, initialized, turn, detail, resolved,
    finalized, revised,
  ];
  const { client, fetchImpl } = await localClient(...responses);

  const messages = [{ role: 'user', content: 'Build a todo app' }] as const;
  const { signal } = new AbortController();
  await expect(client.getCliRegistry(signal)).resolves.toEqual(registry);
  await expect(client.scanCliRegistry()).resolves.toEqual(scan);
  await expect(client.scanCliRegistry('/other', undefined, signal)).resolves.toEqual(scan);
  const source = { ...workspace, generation: 4 };
  await expect(client.scanCliRegistry('/other', true, signal, source)).resolves.toEqual(scan);
  await expect(client.installCli({ cliId: 'codex', confirmed: true })).resolves.toEqual(installed);
  await expect(client.loginCli('codex')).resolves.toEqual(login);
  await expect(client.getWorkspaceInfo()).resolves.toEqual(workspace);
  await expect(client.selectWorkspace('/repo')).resolves.toEqual(workspace);
  await expect(client.initGitWorkspace()).resolves.toEqual(initialized);
  await expect(client.brainstormChat({ messages: [...messages], scenario: 'web_app' })).resolves.toEqual(turn);
  await expect(client.getRunTaskDetail(runId, 'M1/T1')).resolves.toEqual(detail);
  await expect(client.resolveRunTask(runId, { taskId: 'M1-T2', choice: 'approve' })).resolves.toEqual(resolved);
  await expect(client.finalizeRun(runId, { action: 'approve' })).resolves.toEqual(finalized);
  await expect(client.finalizeRun(runId, { action: 'revise', note: 'Add tests' })).resolves.toEqual(revised);

  expect(fetchImpl.mock.calls.slice(1)).toEqual([
    ['/api/cli-registry', { method: 'GET', signal }],
    ['/api/cli-registry/scan', jsonRequest('POST', {})],
    ['/api/cli-registry/scan', { ...jsonRequest('POST', { repo_path: '/other' }), signal }],
    ['/api/cli-registry/scan', { ...jsonRequest('POST', {
      repo_path: '/other', force: true, expected_workspace: { path: '/repo', generation: 4 },
    }), signal }],
    ['/api/cli-registry/install', jsonRequest('POST', { id: 'codex', confirmed: true })],
    ['/api/cli-registry/login', jsonRequest('POST', { id: 'codex' })],
    ['/api/workspace/info', { method: 'GET' }],
    ['/api/workspace/select', jsonRequest('POST', { path: '/repo' })],
    ['/api/workspace/init-git', jsonRequest('POST', {})],
    ['/api/brainstorm/chat', jsonRequest('POST', { messages, scenario: 'web_app' })],
    [`/api/runs/${encodedRun}/tasks/M1%2FT1`, { method: 'GET' }],
    [`/api/runs/${encodedRun}/resolve`, jsonRequest('POST', { task_id: 'M1-T2', choice: 'approve', note: '' })],
    [`/api/runs/${encodedRun}/finalize`, jsonRequest('POST', { action: 'approve', note: '' })],
    [`/api/runs/${encodedRun}/finalize`, jsonRequest('POST', { action: 'revise', note: 'Add tests' })],
  ]);
});

test('reads the handoffs, an artifact and the evidence of a run with encoded path segments', async () => {
  const runId = 'run #7';
  const encodedRun = 'run%20%237';
  const artifactKey = 'M1/T1:worker #2?x';
  const receipt: GateReceipt = {
    event_id: 12, scope: 'task', target_id: 'T1', command: 'npm test', exit_code: 0, passed: true,
    duration_sec: 1.5, output_tail: 'ok', created_at: 100,
  };
  const handoffs: RunHandoffsResponse = {
    run_id: runId,
    handoffs: [{
      id: 'planner>task:T1', from: { kind: 'planner', id: null }, to: { kind: 'task', id: 'T1' },
      recorded: true, event_ids: [10, 11], at: 99,
      invocations: [{
        event_id: 10, artifact_key: artifactKey, role: 'bulk_worker', model: 'flash', side: 'to',
        created_at: 98, status: null, duration_sec: null,
      }],
      changed_files: null, receipts: [receipt], review: null,
      takeover: { status: null, holder: null }, blocked_reason: null,
    }],
  };
  const artifact: RunArtifactResponse = {
    run_id: runId, artifact_key: artifactKey, prompt: { text: 'Do it', truncated: false, bytes: 5 }, output: null,
  };
  const evidence: RunEvidenceResponse = {
    run_id: runId, rfc_available: true,
    criteria: [{ index: 1, text: 'Run `npm test`.', state: 'receipt', result: 'passed', receipts: [receipt], files: [] }],
    run_level_receipts: [],
    summary: { criteria: 1, passed: 1, failed: 0, files_only: 0, not_linked: 0, receipts: 1 },
  };
  const { client, fetchImpl } = await localClient(handoffs, artifact, evidence);

  await expect(client.getRunHandoffs(runId)).resolves.toEqual(handoffs);
  await expect(client.getRunArtifact(runId, artifactKey)).resolves.toEqual(artifact);
  await expect(client.getRunEvidence(runId)).resolves.toEqual(evidence);
  expect(fetchImpl.mock.calls.slice(1)).toEqual([
    [`/api/runs/${encodedRun}/handoffs`, { method: 'GET' }],
    [`/api/runs/${encodedRun}/artifacts/M1%2FT1%3Aworker%20%232%3Fx`, { method: 'GET' }],
    [`/api/runs/${encodedRun}/evidence`, { method: 'GET' }],
  ]);
});

test('keeps a gate environment error on its receipt and in the evidence summary', async () => {
  const runId = 'run-environment';
  const receipt: GateReceipt = {
    event_id: 14, scope: 'task', target_id: 'T1', command: 'npm test', exit_code: 127, passed: false,
    duration_sec: 0.1, output_tail: '', created_at: 200, environment_error: 'FileNotFoundError: missing shell',
  };
  const evidence: RunEvidenceResponse = {
    run_id: runId, rfc_available: true, run_level_receipts: [],
    criteria: [{ index: 1, text: 'The check runs.', state: 'receipt', result: 'environment_error', receipts: [receipt], files: [] }],
    summary: { criteria: 1, passed: 0, failed: 0, files_only: 0, not_linked: 0, receipts: 1, environment_error: 1 },
  };
  const { client, fetchImpl } = await localClient(evidence);

  await expect(client.getRunEvidence(runId)).resolves.toEqual(evidence);
  expect(fetchImpl.mock.calls.slice(1)).toEqual([[`/api/runs/${runId}/evidence`, { method: 'GET' }]]);
});

test('the run evidence reads surface a missing artifact and stay unavailable in demo mode', async () => {
  const { client } = await localClient(Response.json({ error: 'Unknown artifact' }, { status: 404 }));
  await expect(client.getRunArtifact('run-1', 'missing')).rejects.toMatchObject({
    name: 'ApiError', status: 404, message: 'Unknown artifact',
  });

  const { client: demo, fetchImpl: demoFetch } = demoClient();
  const calls = [demo.getRunHandoffs('run-1'), demo.getRunArtifact('run-1', 'key'), demo.getRunEvidence('run-1')];
  await Promise.all(calls.map((call) => expect(call).rejects.toMatchObject({
    name: 'ApiError', status: 0, message: 'Not available in standalone demo',
  })));
  expect(demoFetch).not.toHaveBeenCalled();
});

test('reads the inbox and relay timeline from their local GET endpoints', async () => {
  const runId = 'run #7/child';
  const inbox: InboxResponse = { window: 20, items: [{
    id: `${runId}|waiting_human|M1|T1`, run_id: runId, kind: 'waiting_human', severity: 'warning',
    title: 'Human decision required', message: 'Review the blocked task.', created_at: 101,
    target: { stage: 'build', milestone_id: 'M1', task_id: 'T1' },
  }] };
  const timeline: RelayTimelineResponse = {
    run_id: runId, calls: 1, range: { start: 100, end: 100 },
    lanes: [{ model: 'gpt-6.2-sol@max', bars: [{
      event_id: 10, artifact_key: 'k1', model: 'gpt-6.2-sol@max', role: 'critical_executor',
      milestone_id: 'M1', task_id: 'T1', start: 100, end: null, duration_sec: null, open: true, status: null,
    }] }],
  };
  const { client, fetchImpl } = await localClient(inbox, timeline);

  await expect(client.getInbox()).resolves.toEqual(inbox);
  await expect(client.getRelayTimeline(runId)).resolves.toEqual(timeline);
  expect(fetchImpl.mock.calls.slice(1)).toEqual([
    ['/api/inbox', { method: 'GET' }],
    ['/api/runs/run%20%237%2Fchild/relay-timeline', { method: 'GET' }],
  ]);
});

test('reads auth details for every inbox scope from the inbox response', async () => {
  const waiting = (runId: string, taskId: string | null, milestoneId: string | null): InboxItem => ({
    id: `${runId}|waiting_human|${milestoneId ?? ''}|${taskId ?? ''}`, run_id: runId, kind: 'waiting_human',
    severity: 'warning', title: 'Human decision required', message: 'Sign in again.', created_at: 101,
    target: { stage: 'build', milestone_id: milestoneId, task_id: taskId },
  });
  const detail = { reason: 'auth_expired', provider: 'claude_sub', login_cmd: 'claude auth login', api_key_env: null };
  const inbox: InboxResponse = { window: 20, items: [
    { ...waiting('run-task', 'T1', 'M1'), ...detail },
    { ...waiting('run-milestone', null, 'M2'), ...detail },
    { ...waiting('run-level', null, null), ...detail },
    waiting('run-ordinary', 'T9', 'M2'),
  ] };
  const { client, fetchImpl } = await localClient(inbox);

  await expect(client.getInbox()).resolves.toEqual(inbox);
  expect(fetchImpl.mock.calls.slice(1)).toEqual([['/api/inbox', { method: 'GET' }]]);
});

test('reads auth details for waiting items from the briefing response', async () => {
  const runId = 'run-auth';
  const item: InboxItem = {
    id: `${runId}|waiting_human|M1|T1`, run_id: runId, kind: 'waiting_human', severity: 'warning',
    title: 'Human decision required', message: 'Claude Code login has expired.', created_at: 101,
    target: { stage: 'build', milestone_id: 'M1', task_id: 'T1' },
    reason: 'auth_expired', provider: 'claude_sub', login_cmd: 'claude auth login', api_key_env: null,
  };
  const briefing: BriefingResponse = {
    window: 20, cursor: { event_id: 1, at: 100 }, has_attention: true,
    runs: [{
      run_id: runId, status: 'WAITING_HUMAN', since: { event_id: 1, at: 100 }, event_count: 1,
      first_event_id: 2, last_event_id: 2, first_event_at: 101, last_event_at: 101,
      counts: {
        run_completed: 0, run_failed: 0, run_paused: 0, run_resumed: 0, milestones_passed: 0,
        milestones_rejected: 0, tasks_passed: 0, tasks_failed: 0, tasks_escalated: 0, gate_passed: 0,
        gate_failed: 0, decisions_resolved: 0, other: 0,
      },
      notable_total: 0, notable: [], waiting: [item], has_failure: false, has_waiting: true,
      target: { stage: 'build' },
    }],
  };
  const { client, fetchImpl } = await localClient(briefing);

  await expect(client.getBriefing()).resolves.toEqual(briefing);
  expect(fetchImpl.mock.calls.slice(1)).toEqual([['/api/briefing', { method: 'GET' }]]);
});

test('returns empty inbox and relay timeline responses without fetching in demo mode', async () => {
  const { client: demo, fetchImpl } = demoClient();
  await expect(demo.getInbox()).resolves.toEqual({ window: 20, items: [] });
  await expect(demo.getRelayTimeline('run-1')).resolves.toEqual({ run_id: 'run-1', calls: 0, range: null, lanes: [] });
  expect(fetchImpl).not.toHaveBeenCalled();
});

test('getRunRfc reads the encoded run snapshot and returns null without fetching in demo mode', async () => {
  const runId = 'run with/#';
  const snapshot = { run_id: runId, rfc: { text: '# RFC', truncated: false, bytes: 5 } };
  const { client, fetchImpl } = await localClient(snapshot);

  await expect(client.getRunRfc(runId)).resolves.toEqual(snapshot);
  expect(fetchImpl).toHaveBeenLastCalledWith('/api/runs/run%20with%2F%23/rfc', { method: 'GET' });

  const { client: demo, fetchImpl: demoFetch } = demoClient();
  await expect(demo.getRunRfc(runId)).resolves.toEqual({ run_id: runId, rfc: null });
  expect(demoFetch).not.toHaveBeenCalled();
});

test('installCli sends only the chosen cliId with confirmed: true, even if extra fields are passed', async () => {
  const { client, fetchImpl } = await localClient({ id: 'gemini', ok: true, command: ['npm'], returncode: 0, output: '' });

  const extra = { cliId: 'gemini', confirmed: true, install_cmd: ['curl', 'https://example.test'] };
  await client.installCli(extra as CliInstallRequest);
  const body: unknown = JSON.parse(String(fetchImpl.mock.calls[1][1]?.body));
  expect(body).toStrictEqual({ id: 'gemini', confirmed: true });
});

test('installCli sends only the prerequisite id with confirmed: true for a prerequisite install', async () => {
  const { client, fetchImpl } = await localClient({ id: 'node', ok: true, command: ['winget'], returncode: 0, output: '' });

  const extra = { prereq: 'node', confirmed: true, install_cmd: ['curl', 'https://example.test'] };
  await client.installCli(extra as CliInstallRequest);
  expect(fetchImpl.mock.calls[1][0]).toBe('/api/cli-registry/install');
  const body: unknown = JSON.parse(String(fetchImpl.mock.calls[1][1]?.body));
  expect(body).toStrictEqual({ prereq: 'node', confirmed: true });
});

test('Guided endpoints surface backend errors and stay unavailable in demo mode', async () => {
  const { client } = await localClient(
    Response.json({ error: 'Unknown CLI driver' }, { status: 404 }),
    Response.json({ error: 'Run is RUNNING, not READY_FOR_FINAL_GATE' }, { status: 409 }),
  );
  await expect(client.loginCli('nope')).rejects.toMatchObject({
    name: 'ApiError', status: 404, message: 'Unknown CLI driver',
  });
  await expect(client.finalizeRun('run-1', { action: 'approve' })).rejects.toMatchObject({ status: 409 });

  const { client: demo, fetchImpl: demoFetch } = demoClient();
  const calls = [
    demo.getCliRegistry(),
    demo.scanCliRegistry(),
    demo.installCli({ cliId: 'claude', confirmed: true }),
    demo.loginCli('claude'),
    demo.getWorkspaceInfo(),
    demo.selectWorkspace('/repo'),
    demo.initGitWorkspace(),
    demo.brainstormChat({ messages: [{ role: 'user', content: 'Hi' }] }),
    demo.recommendBlueprint('# RFC'),
    demo.getRunTaskDetail('run-1', 'T1'),
    demo.resolveRunTask('run-1', { taskId: 'T1', choice: 'reject', note: 'No' }),
    demo.finalizeRun('run-1', { action: 'rollback' }),
  ];
  await Promise.all(calls.map((call) => expect(call).rejects.toMatchObject({
    name: 'ApiError', status: 0, message: 'Not available in standalone demo',
  })));
  expect(demoFetch).not.toHaveBeenCalled();
});

test('requestJson converts 2xx non-JSON responses into ApiError instead of raw SyntaxError', async () => {
  const fetchImpl = healthyFetch()
    .mockResolvedValueOnce(new Response('<html>Gateway Page</html>', { status: 200, headers: { 'Content-Type': 'text/html' } }));
  const client = new BatonApiClient('http://localhost', fetchImpl);
  await client.init();

  await expect(client.getWorkspaceInfo()).rejects.toMatchObject({
    name: 'ApiError',
    status: 502,
    message: expect.stringContaining('/api/workspace/info'),
  });
});

test('晨报已读兼容旧请求，离开上报仅在有工作区身份时发送', async () => {
  const workspace = { path: '/project', generation: 2 };
  const seen = { cursor: { event_id: 1, at: 1 }, run_id: null };
  const { client, fetchImpl } = await localClient(seen, seen, seen, seen, seen);
  const url = '/api/briefing/seen';
  await client.markBriefingSeen();
  await client.markBriefingSeen('run-1');
  await client.markBriefingSeen(undefined, workspace);
  await client.markBriefingSeen('run-1', workspace);
  client.recordBriefingLeave();
  expect(fetchImpl).toHaveBeenCalledTimes(5);
  client.recordBriefingLeave(workspace);
  expect(fetchImpl.mock.calls.slice(1)).toEqual([
    [url, jsonRequest('POST', {})],
    [url, jsonRequest('POST', { run_id: 'run-1' })],
    [url, jsonRequest('POST', { expected_workspace: workspace })],
    [url, jsonRequest('POST', { run_id: 'run-1', expected_workspace: workspace })],
    [url, { ...jsonRequest('POST', { expected_workspace: workspace }), keepalive: true }],
  ]);
});

test('finalizeRun forwards stash_dirty only when true and restoreWorkspaceStash posts stash_sha', async () => {
  const okFinalize: FinalizeResult = {
    ok: true, run_id: 'run-1', action: 'approve', status: 'COMPLETED', backup_tag: null,
    base_branch: 'main', base_head: 'abc123', merged_commit: 'abc123', changed_files: [],
  };
  const { client, fetchImpl } = await localClient(
    okFinalize,
    okFinalize,
    { ok: true, restored: true, stash_sha: '1234567890abcdef' },
  );

  await client.finalizeRun('run-1', { action: 'approve', stash_dirty: true });
  await client.finalizeRun('run-1', { action: 'approve' });
  await expect(client.restoreWorkspaceStash('1234567890abcdef')).resolves.toEqual({
    ok: true, restored: true, stash_sha: '1234567890abcdef',
  });

  expect(fetchImpl.mock.calls.slice(1)).toEqual([
    ['/api/runs/run-1/finalize', jsonRequest('POST', { action: 'approve', note: '', stash_dirty: true })],
    ['/api/runs/run-1/finalize', jsonRequest('POST', { action: 'approve', note: '' })],
    ['/api/workspace/stash/restore', jsonRequest('POST', { stash_sha: '1234567890abcdef' })],
  ]);
});

test('getSceneMode and updateSceneMode call /api/scene-mode in local mode and return inert response in demo mode', async () => {
  const empty = {
    backend_core: { review: [], execute: [] },
    backend_bulk: { review: [], execute: [] },
    frontend_core: { review: [], execute: [] },
    frontend_bulk: { review: [], execute: [] },
    copy_core: { review: [], execute: [] },
    copy_bulk: { review: [], execute: [] },
  };
  const sample = {
    state: 'unset' as const,
    customized: false,
    eligible: true,
    usable_models: 5,
    families: 2,
    min_models: 4,
    min_families: 2,
    recommended: { table: empty, sources: {}, ranking_as_of: null },
    table: empty,
    adjustments: [],
    options: [],
  };
  const { client, fetchImpl } = await localClient(sample, { ...sample, state: 'on' });

  await expect(client.getSceneMode()).resolves.toEqual(sample);
  await expect(client.updateSceneMode({ state: 'on', table: null })).resolves.toMatchObject({ state: 'on' });
  expect(fetchImpl.mock.calls.slice(1)).toEqual([
    ['/api/scene-mode', { method: 'GET' }],
    ['/api/scene-mode', jsonRequest('PUT', { state: 'on', table: null })],
  ]);

  const demoFetch = vi.fn<typeof fetch>().mockRejectedValue(new Error('offline'));
  const demo = new BatonApiClient('', demoFetch);
  await demo.init();
  demoFetch.mockClear();
  await expect(demo.getSceneMode()).resolves.toEqual({
    state: 'off',
    customized: false,
    eligible: false,
    usable_models: 0,
    families: 0,
    min_models: 4,
    min_families: 2,
    recommended: { table: empty, sources: {}, ranking_as_of: null },
    table: empty,
    adjustments: [],
    options: [],
  });
  await expect(demo.updateSceneMode({ state: 'on' })).resolves.toMatchObject({ state: 'off', eligible: false });
  expect(demoFetch).not.toHaveBeenCalled();
});

test('node models are read and replaced one node at a time on the run, tagged with its workspace', async () => {
  const workspace = { path: '/project-a', generation: 4 };
  const response = {
    run_id: 'run 1/x', editable: true,
    tasks: [{ id: 'M1-T1', title: 'Write', milestone_id: 'M1', status: 'PENDING', editable: true,
      execute_model: 'claude_sub:claude-opus-5-5@high', review_model: null }],
    milestones: [{ id: 'M1', title: 'Core', status: 'RUNNING', editable: true, review_model: null, fix_model: null }],
    options: { execute: [], review: [] },
  };
  const { client, fetchImpl } = await localClient();
  fetchImpl.mockImplementation(async () => Response.json(response));
  const task = { node_kind: 'task', target_id: 'M1-T1', execute_model: 'claude_sub:claude-opus-5-5@high', review_model: null } as const;
  const milestone = { node_kind: 'milestone', target_id: 'M1', review_model: null, fix_model: null } as const;

  await expect(client.getNodeModels('run 1/x')).resolves.toEqual(response);
  await expect(client.putNodeModel('run 1/x', task)).resolves.toEqual(response);
  await client.withRunWorkspace(workspace).putNodeModel('run 1/x', milestone);
  const query = new URLSearchParams({ expected_workspace: JSON.stringify(workspace) }).toString();
  expect(fetchImpl.mock.calls.slice(1)).toEqual([
    ['/api/runs/run%201%2Fx/node-models', { method: 'GET' }],
    ['/api/runs/run%201%2Fx/node-models', jsonRequest('PUT', task)],
    [`/api/runs/run%201%2Fx/node-models?${query}`, { ...jsonRequest('PUT', milestone), cache: 'no-store' }],
  ]);
});

test('node model preview sends the workspace path and generation as its request body', async () => {
  const workspace = { path: '/project-a', generation: 4 };
  const preview = { policy: 'strict' as const, active: true, conflicts: [], alternatives: {}, disabled_reasons: {} };
  const changes = { 'M1-T1': { review_model: 'codex_sub:gpt-6.2-sol@high' } };
  const { client, fetchImpl } = await localClient(preview);
  await expect(client.previewNodeModels('run 1/x', changes, workspace)).resolves.toEqual(preview);
  expect(fetchImpl.mock.calls[1]).toEqual([
    '/api/runs/run%201%2Fx/node-models/preview',
    jsonRequest('POST', { changes, expected_workspace: workspace }),
  ]);
});

test('the standalone demo reads no node models and refuses to change them, without a request', async () => {
  const { client: demo, fetchImpl } = demoClient();
  await expect(demo.getNodeModels('run-1')).resolves.toEqual({
    run_id: 'run-1', editable: false, tasks: [], milestones: [], options: { execute: [], review: [] },
  });
  await expect(demo.putNodeModel('run-1', { node_kind: 'task', target_id: 'T1', execute_model: null, review_model: null }))
    .rejects.toBeInstanceOf(ApiError);
  expect(fetchImpl).not.toHaveBeenCalled();
});

test('the start request carries pause_after_plan as given', async () => {
  const { client, fetchImpl } = await localClient({ run_id: 'run-9' });
  const payload = {
    launch_request_id: 'key-1', rfc_markdown: '# RFC', mode: 'overnight' as const, preset: null,
    lineup: { roles: { planner: 'codex_sub' }, model_overrides: {} }, pause_after_plan: true,
  };
  await expect(client.startRun(payload)).resolves.toEqual({ run_id: 'run-9' });
  const [path, init] = fetchImpl.mock.calls[1];
  expect(path).toBe('/api/runs/start');
  expect(JSON.parse(String(init?.body))).toEqual(payload);
});

test('getRunLiveOutput asks by target or by call, with the offset and raw only when wanted', async () => {
  const runId = 'run #7/child';
  const chunk: LiveOutputChunk = {
    call: { id: 412, artifact_key: 'M1-T1_exec_1', role: 'critical_executor', model: 'gpt-6.2-sol@high',
      task_id: 'M1-T1', milestone_id: 'M1', started_at: 1797050000 },
    running: true, available: true, offset: 18233, text: '> npm test\n', eof: true, reset: false, capped: false,
  };
  const { client, fetchImpl } = await localClient();
  fetchImpl.mockImplementation(async () => Response.json(chunk));

  await expect(client.getRunLiveOutput(runId, { target: 'M1-T1', offset: 0 })).resolves.toEqual(chunk);
  await client.getRunLiveOutput(runId, { target: 'M1 T1', offset: 18233, raw: false });
  await client.getRunLiveOutput(runId, { call: 412, offset: 7, raw: true });
  const base = '/api/runs/run%20%237%2Fchild/live-output';
  expect(fetchImpl.mock.calls.slice(1)).toEqual([
    [`${base}?target=M1-T1&offset=0`, { method: 'GET' }],
    [`${base}?target=M1+T1&offset=18233`, { method: 'GET' }],
    [`${base}?call=412&offset=7&raw=1`, { method: 'GET' }],
  ]);
});

test('getRunLiveOutput answers that no call has started without fetching in demo mode', async () => {
  const { client: demo, fetchImpl } = demoClient();
  await expect(demo.getRunLiveOutput('run-1', { target: 'T1', offset: 40, raw: true })).resolves.toEqual({
    call: null, running: false, available: false, offset: 0, text: '', eof: true, reset: false, capped: false,
  });
  expect(fetchImpl).not.toHaveBeenCalled();
});

test('the run snapshot and inbox items may carry blocked counts, and older servers may omit them', () => {
  const blocked: BlockedScope = { in_milestone: 3, later_milestones: 2, later_tasks: 7 };
  expectTypeOf<RunSnapshot['decision_blocking']>().toEqualTypeOf<Record<string, BlockedScope> | undefined>();
  expectTypeOf<InboxItem['blocked']>().toEqualTypeOf<BlockedScope | undefined>();
  const snapshot: RunSnapshot = { run: null, milestones: [], tasks: [], events: [], quotas: [], decision_blocking: { d1: blocked } };
  expect(snapshot.decision_blocking?.d1).toEqual(blocked);
});

test('archiveRun and unarchiveRun post to the run archive endpoints', async () => {
  const archived = {
    ok: true as const,
    run_id: 'run #7/child',
    status: 'PAUSED',
    archived_at: 1797050123,
    archive_reason: 'Handled externally',
  };
  const unarchived = {
    ok: true as const,
    run_id: 'run #7/child',
    status: 'PAUSED',
    archived_at: null,
    archive_reason: null,
  };
  const { client, fetchImpl } = await localClient(archived, unarchived);

  await expect(client.archiveRun('run #7/child', 'Handled externally')).resolves.toEqual(archived);
  await expect(client.unarchiveRun('run #7/child')).resolves.toEqual(unarchived);
  expect(fetchImpl.mock.calls.slice(1)).toEqual([
    [
      '/api/runs/run%20%237%2Fchild/archive',
      expect.objectContaining({ method: 'POST', body: JSON.stringify({ reason: 'Handled externally' }) }),
    ],
    [
      '/api/runs/run%20%237%2Fchild/unarchive',
      expect.objectContaining({ method: 'POST', body: JSON.stringify({}) }),
    ],
  ]);
});

test('updateStudioSettings and restartStudio call the host studio endpoints', async () => {
  const updated = { cli_scan_cache_minutes: 10, show_console_on_launch: true };
  const restarted = { ok: true, restarting: true, port: 7860 };
  const { client, fetchImpl } = await localClient(updated, Response.json(restarted, { status: 202 }));

  await expect(client.updateStudioSettings({ show_console_on_launch: true })).resolves.toEqual(updated);
  await expect(client.restartStudio()).resolves.toEqual(restarted);
  expect(fetchImpl.mock.calls.slice(1)).toEqual([
    [
      '/api/studio-settings',
      expect.objectContaining({ method: 'PUT', body: JSON.stringify({ show_console_on_launch: true }) }),
    ],
    [
      '/api/studio/restart',
      expect.objectContaining({ method: 'POST', body: JSON.stringify({}) }),
    ],
  ]);
});

// Phase 32 M7: read-only repair preview, launch confirmation and the golden repair events.

const repairTarget = (role: string, effort: RepairSnapshot['plans'][string]['slots'][number]['highest_effort']) => ({
  role, provider: 'claude_sub', model: 'claude-haiku-5-5', effort, speed: '',
});

const repairSnapshot: RepairSnapshot = {
  version: 1,
  workspace: { path: 'D:/repo', generation: 3 },
  allow_repair_effort_step_up: true,
  lineup_digest: 'a'.repeat(64),
  scenes_digest: 'b'.repeat(64),
  plans: {
    'task:bulk_worker': {
      authorization: {
        workspace: 'D:/repo',
        seats: [{
          target: repairTarget('bulk_worker', 'high'), source: 'lineup', purpose: 'execute', fallback: false,
          allocated: false, allocation_source: 'primary', shadowed_pin: false,
        }],
        allow_repair_effort_step_up: true,
        escalate_role: 'critical_executor',
        lineup_digest: 'a'.repeat(64),
        scenes_digest: 'b'.repeat(64),
        exclusions: [],
      },
      slots: [{
        start: repairTarget('bulk_worker', 'high'),
        upgrades: [
          { target: repairTarget('bulk_worker', 'xhigh'), role_takeover: false, capability_upgrade: true, availability_fallback: false },
          { target: repairTarget('bulk_worker', 'max'), role_takeover: false, capability_upgrade: true, availability_fallback: false },
        ],
        takeovers: [],
        fallbacks: [],
        highest_effort: 'max',
        restriction: '',
        unavailable_reason: '',
        verified_capability: true,
      }],
      version: 1,
      generated_at: '',
    },
  },
};

const lineup = {
  roles: { bulk_worker: 'claude_sub', critical_executor: 'codex_sub' },
  model_overrides: { bulk_worker: 'claude_sub:claude-haiku-5-5@high', critical_executor: 'codex_sub:gpt-6.2-sol@high' },
};

test('previewRepair posts the lineup, scenes and switch to the workspace-bound read-only route', async () => {
  const workspace = { path: 'D:/repo', generation: 3 };
  const fetchImpl = healthyFetch().mockResolvedValueOnce(Response.json({ repair_snapshot: repairSnapshot }));
  const client = new BatonApiClient('', fetchImpl, workspace);
  await client.init();
  const body = {
    lineup,
    scenes: {
      backend_core: { review: [], execute: [] },
      backend_bulk: { review: [], execute: ['claude_sub:claude-haiku-5-5@high'] },
      frontend_core: { review: [], execute: [] },
      frontend_bulk: { review: [], execute: [] },
      copy_core: { review: [], execute: [] },
      copy_bulk: { review: [], execute: [] },
    },
    allow_repair_effort_step_up: true,
  } satisfies RepairPreviewRequest;

  await expect(client.previewRepair(body)).resolves.toEqual({ repair_snapshot: repairSnapshot });
  const query = new URLSearchParams({ expected_workspace: JSON.stringify(workspace) });
  expect(fetchImpl.mock.calls[1]).toEqual([
    `/api/runs/repair-preview?${query}`, { ...jsonRequest('POST', body), cache: 'no-store' },
  ]);
});

test('previewRepair surfaces explicit refusals as ApiError and never fakes a preview in demo mode', async () => {
  const { client } = await localClient(
    Response.json({ error: 'allow_repair_effort_step_up must be a boolean' }, { status: 400 }),
    Response.json({ code: 'WORKSPACE_CHANGED', error: 'The workspace changed' }, { status: 409 }),
  );
  await expect(client.previewRepair({ lineup })).rejects.toMatchObject({ name: 'ApiError', status: 400 });
  await expect(client.previewRepair({ lineup })).rejects.toMatchObject({ status: 409, code: 'WORKSPACE_CHANGED' });

  const demo = new BatonApiClient('', vi.fn<typeof fetch>());
  await expect(demo.previewRepair({ lineup })).rejects.toMatchObject({ status: 0 });
});

test('a guided launch carries the confirmed snapshot unchanged with its switch', async () => {
  const started = { run_id: 'r1', daemon_pid: 7, status: 'STARTED' };
  const { client, fetchImpl } = await localClient(Response.json(started, { status: 201 }));
  const payload = {
    launch_request_id: 'launch-1', rfc_markdown: '# RFC', lineup,
    allow_repair_effort_step_up: true, repair_snapshot: repairSnapshot,
  } satisfies GuidedLaunchRunRequest & { launch_request_id: string };
  await expect(client.startGuidedRun(payload)).resolves.toEqual(started);
  expect(fetchImpl).toHaveBeenLastCalledWith('/api/runs/start', {
    ...jsonRequest('POST', payload), signal: expect.any(AbortSignal),
  });
  // A launch without a lineup has no confirmation entry and cannot claim a repair authorization.
  expectTypeOf<{ launch_request_id: string; role_providers: Record<string, string>; repair_snapshot: RepairSnapshot }>()
    .not.toMatchTypeOf<GuidedLaunchRunRequest>();
  expectTypeOf<{ launch_request_id: string; model_overrides: Record<string, string>; allow_repair_effort_step_up: true }>()
    .not.toMatchTypeOf<GuidedLaunchRunRequest>();
});

test('maps REPAIR_PLAN_CHANGED to a typed error that carries the new preview', async () => {
  const changed = { ...repairSnapshot, plans: {} };
  const conflict = { code: 'REPAIR_PLAN_CHANGED', error: 'Confirm the repair plan again', repair_snapshot: changed } satisfies RepairPlanChangedResponse;
  const { client } = await localClient(Response.json(conflict, { status: 409 }));

  const result = client.startGuidedRun({ launch_request_id: 'launch-1', lineup, repair_snapshot: repairSnapshot });
  await expect(result).rejects.toBeInstanceOf(RepairPlanChangedError);
  await expect(result).rejects.toMatchObject({ status: 409, code: 'REPAIR_PLAN_CHANGED', snapshot: changed, data: conflict });
});

test.each([
  { status: 409, body: { code: 'REPAIR_PLAN_CHANGED' } },
  { status: 409, body: { code: 'REPAIR_PLAN_CHANGED', repair_snapshot: { version: '1', plans: {}, allow_repair_effort_step_up: false } } },
  { status: 400, body: { code: 'REPAIR_PLAN_CHANGED', repair_snapshot: repairSnapshot } },
  { status: 409, body: { code: 'WORKSPACE_CHANGED', repair_snapshot: repairSnapshot } },
])('keeps a generic ApiError for HTTP $status $body.code outside the repair contract', async ({ status, body }) => {
  const { client } = await localClient(Response.json(body, { status }));
  const result = client.startGuidedRun({ launch_request_id: 'launch-1', lineup });
  await expect(result).rejects.toMatchObject({ name: 'ApiError', status, code: body.code });
  await expect(result).rejects.not.toBeInstanceOf(RepairPlanChangedError);
});

test('an exact path approval echoes the digest of the request the user reviewed', async () => {
  const resolved = { run_id: 'r1', decision: 'approve', daemon_pid: 9 };
  const { client, fetchImpl } = await localClient(resolved);
  const decision = {
    decision_id: 'd1', decision_kind: 'task_scope_amendment', milestone_id: 'M1', task_id: 'T1', candidate_sha: 'c'.repeat(40),
    purpose: 'repair_paths', cycle: 0, candidate_id: 'cand-1', repair_paths_digest: 'd'.repeat(64),
    repair_paths: {
      baseline: {
        candidate: {
          node: { run_id: 'r1', node_kind: 'task', target_id: 'T1' }, cycle: 0, candidate_id: 'cand-1',
          base_sha: 'b'.repeat(40), candidate_sha: 'c'.repeat(40), tree_sha: 'e'.repeat(40), repair_contract: 1,
        },
        round: 1,
      },
      missing: [
        { issue_id: 'B001', path: 'ui/[id].tsx', operation: 'rename', reason: 'Move the page' },
        { issue_id: 'B001', path: 'ui/[slug].tsx', operation: 'rename', reason: 'Move the page' },
      ],
    },
  } satisfies OpenDecision;
  const body = {
    decision: 'approve', decision_id: decision.decision_id, expected_policy_version: 2, idempotency_key: 'k-1',
    repair_paths_digest: decision.repair_paths_digest,
  } satisfies ResolveRunRequest;
  await expect(client.resolveRun('r1', body)).resolves.toEqual(resolved);
  expect(fetchImpl.mock.calls[1]).toEqual(['/api/runs/r1/resolve', jsonRequest('POST', body)]);
});

const CALL_PURPOSES: readonly RoleCallPurpose[] = [
  'task_execute', 'task_repair', 'task_review', 'task_scope_review', 'milestone_repair', 'milestone_review', 'merge_conflict',
];

function payload(event: RepairFixtureEvent): Record<string, unknown> {
  return JSON.parse(event.payload_json) as Record<string, unknown>;
}

function calls(events: readonly RepairFixtureEvent[], expected: readonly ExpectedCallClassification[]) {
  const byId = new Map(events.map((event) => [event.id, event]));
  return expected.map((item) => ({ item, invoked: byId.get(item.invokedId), completed: byId.get(item.completedId) }));
}

test.each([
  { name: 'v1', events: V1_REPAIR_EVENTS, expected: EXPECTED_V1_CALLS },
  { name: 'legacy', events: LEGACY_REPAIR_EVENTS, expected: EXPECTED_LEGACY_CALLS },
])('golden $name events: every model call has exactly one expected classification', ({ events, expected }) => {
  const invoked = events.filter((event) => event.kind === 'role_invoked').map((event) => event.id);
  const completed = events.filter((event) => event.kind === 'role_completed').map((event) => event.id);
  expect(expected.map((item) => item.invokedId)).toEqual(invoked);
  expect(expected.map((item) => item.completedId)).toEqual(completed);
  for (const { item, invoked: start, completed: end } of calls(events, expected)) {
    const data = payload(end!);
    expect(start!.task_id ?? start!.milestone_id).toBe(item.node.id);
    expect(item.node.kind).toBe(start!.task_id ? 'task' : 'milestone');
    expect({ role: data.role, provider: data.provider, model: data.model }).toEqual(item.actual);
    expect(start!.actor).toBe(`${item.actual.role}:${item.actual.model}`);
  }
  expect(new Set(events.map((event) => event.id)).size).toBe(events.length);
  expect(events.map((event) => event.id)).toEqual([...events.map((event) => event.id)].sort((a, b) => a - b));
});

test('golden v1 events: purpose, call ID and attempt come from the payload, never from the role', () => {
  for (const { item, invoked, completed } of calls(V1_REPAIR_EVENTS, EXPECTED_V1_CALLS)) {
    const start = payload(invoked!);
    const end = payload(completed!);
    expect(CALL_PURPOSES).toContain(item.purpose);
    expect([start.call_id, start.purpose, start.artifact_key]).toEqual([item.callId, item.purpose, end.artifact_key]);
    expect([end.call_id, end.purpose]).toEqual([item.callId, item.purpose]);
    expect(item.seat).toBe(item.purpose!.endsWith('review') ? 'reviewer' : 'executor');
    expect(item.purpose!.startsWith(item.node.kind)).toBe(true);
    const attempt = typeof start.correction === 'number' ? start.correction + 1 : start.attempt ?? 1;
    expect(item.attempt).toBe(attempt);
  }
  expect(new Set(EXPECTED_V1_CALLS.map((item) => item.callId)).size).toBe(EXPECTED_V1_CALLS.length);
});

test('golden v1 events: delegated review, same-model calls, correction, fallback and stop', () => {
  const kinds = new Set(V1_REPAIR_EVENTS.map((event) => event.kind));
  for (const kind of ['review_invalid', 'review_issues_updated', 'repair_routing', 'repair_stopped']) expect(kinds).toContain(kind);

  // A milestone_reviewer call on task T1 stays on T1's review seat and does not become its executor.
  const delegated = EXPECTED_V1_CALLS.filter((item) => item.actual.role === 'milestone_reviewer' && item.node.kind === 'task');
  expect(delegated).toEqual([expect.objectContaining({ node: { kind: 'task', id: 'T1' }, seat: 'reviewer', purpose: 'task_review' })]);
  const lastExecutor = (id: string) => EXPECTED_V1_CALLS.filter((item) => item.node.id === id && item.seat === 'executor').at(-1)!.actual;
  for (const [id, target] of Object.entries(EXPECTED_V1_EXECUTORS)) {
    expect({ provider: lastExecutor(id).provider, model: lastExecutor(id).model }).toEqual(target);
  }

  // Executor and reviewer on the same base model are two independent calls with different purposes.
  const [exec, review] = EXPECTED_V1_CALLS.filter((item) => item.node.id === 'T1').slice(0, 2);
  expect(exec.actual.model.split('@')[0]).toBe(review.actual.model.split('@')[0]);
  expect([exec.purpose, review.purpose]).toEqual(['task_execute', 'task_review']);
  expect(exec.callId).not.toBe(review.callId);

  // The correction re-reviews the same review ID without a repair round.
  const invalid = V1_REPAIR_EVENTS.find((event) => event.kind === 'review_invalid')!;
  const corrected = V1_REPAIR_EVENTS.find((event) => event.id === 43)!;
  expect(payload(invalid)).toMatchObject({ action: 'correct', review_id: 'rv-t1-2' });
  expect(payload(corrected)).toMatchObject({ review_id: 'rv-t1-2', correction: 1, purpose: 'task_review' });
  const rounds = (id: string) => new Set(V1_REPAIR_EVENTS.filter((event) => event.task_id === id && event.kind === 'role_invoked'
    && payload(event).purpose === 'task_repair').map((event) => payload(event).round)).size;
  expect({ T1: rounds('T1'), T2: rounds('T2') }).toEqual({ T1: EXPECTED_V1_COUNTS.T1.repairRounds, T2: EXPECTED_V1_COUNTS.T2.repairRounds });

  // A fallback channel is an availability fallback, never a capability step-up; the effort change is.
  const results = V1_REPAIR_EVENTS.filter((event) => event.kind === 'repair_routing' && payload(event).phase === 'result');
  expect(results.map((event) => [event.task_id, payload(event).availability_fallback, payload(event).capability_upgrade]))
    .toEqual([['T1', true, false], ['T2', false, true]]);

  const stopped = V1_REPAIR_EVENTS.find((event) => event.kind === 'repair_stopped')!;
  expect(payload(stopped)).toMatchObject({ reason: 'budget_exhausted', unresolved: EXPECTED_V1_COUNTS.T2.unresolved });
  for (const id of ['T1', 'T2'] as const) {
    const own = EXPECTED_V1_CALLS.filter((item) => item.node.id === id);
    expect(own.length).toBe(EXPECTED_V1_COUNTS[id].modelCalls);
    expect(own.filter((item) => item.seat === 'reviewer').length).toBe(EXPECTED_V1_COUNTS[id].reviewCalls);
  }
});

test('golden legacy events keep the role-based reading and carry no purpose', () => {
  for (const event of LEGACY_REPAIR_EVENTS) {
    expect(payload(event)).not.toHaveProperty('purpose');
    expect(payload(event)).not.toHaveProperty('call_id');
  }
  for (const item of EXPECTED_LEGACY_CALLS) {
    expect(item.seat).toBe(['micro_orchestrator', 'milestone_reviewer'].includes(item.actual.role) ? 'reviewer' : 'executor');
  }
});

test('getInboxBriefing and getBriefingRun hit the expected endpoints', async () => {
  const { client, fetchImpl } = await localClient(
    { workspace: { path: '/repo', generation: 1 }, workspace_key: 'wk', inbox: { window: 20, items: [] }, briefing: { window: 20, cursor: null, has_attention: false, runs: [] } },
    { run_id: 'run-1', scope_deferrals: [] },
  );
  const merged = await client.getInboxBriefing();
  expect(merged.workspace_key).toBe('wk');
  const run = await client.getBriefingRun<{ run_id: string }>('run-1');
  expect(run.run_id).toBe('run-1');
  expect(fetchImpl.mock.calls.slice(1).map((c) => c[0])).toEqual(['/api/inbox-briefing', '/api/briefing?run_id=run-1']);
});

test('getBriefingRun binds expected_workspace when runWorkspace is set while getBriefing stays unbound', async () => {
  const workspace = { path: '/repo-a', generation: 1 };
  const { client, fetchImpl } = await localClient(
    { run_id: 'run-1', scope_deferrals: [] },
    { window: 20, cursor: null, has_attention: false, runs: [] },
  );
  const scoped = client.withRunWorkspace(workspace);
  await scoped.getBriefingRun<{ run_id: string }>('run-1');
  await scoped.getBriefing();
  const query = new URLSearchParams({ expected_workspace: JSON.stringify(workspace) });
  expect(fetchImpl.mock.calls.slice(1).map((c) => c[0])).toEqual([
    `/api/briefing?run_id=run-1&${query}`,
    '/api/briefing',
  ]);
});

test('subscribeAuthLost notifies on 401 AUTH_REQUIRED and 403 PLAINTEXT_LAN_DISABLED across workspace clones', async () => {
  const { client } = await localClient(
    Response.json({ code: 'AUTH_REQUIRED', error: 'Authentication required' }, { status: 401 }),
    Response.json({ code: 'PLAINTEXT_LAN_DISABLED', error: 'Plaintext disabled' }, { status: 403 }),
    Response.json({ code: 'OTHER_ERROR', error: 'Other' }, { status: 403 }),
    Response.json({ code: 'AUTH_REQUIRED', error: 'Session check' }, { status: 401 }),
    Response.json({ code: 'AUTH_REQUIRED', error: 'After unsubscribe' }, { status: 401 }),
  );
  const onAuthLost = vi.fn();
  const unsubscribe = client.subscribeAuthLost(onAuthLost);
  const scoped = client.withRunWorkspace({ path: '/repo-a', generation: 1 });

  await expect(scoped.listRuns()).rejects.toMatchObject({ status: 401, code: 'AUTH_REQUIRED' });
  expect(onAuthLost).toHaveBeenCalledTimes(1);

  await expect(client.getInboxBriefing()).rejects.toMatchObject({ status: 403, code: 'PLAINTEXT_LAN_DISABLED' });
  expect(onAuthLost).toHaveBeenCalledTimes(2);

  await expect(client.getInboxBriefing()).rejects.toMatchObject({ status: 403, code: 'OTHER_ERROR' });
  expect(onAuthLost).toHaveBeenCalledTimes(2);

  await expect(client.getRemoteSession()).rejects.toMatchObject({ status: 401, code: 'AUTH_REQUIRED' });
  expect(onAuthLost).toHaveBeenCalledTimes(2);

  unsubscribe();
  await expect(scoped.listRuns()).rejects.toMatchObject({ status: 401, code: 'AUTH_REQUIRED' });
  expect(onAuthLost).toHaveBeenCalledTimes(2);
});
