/** Red-first Studio contract tests for Phase 7 — Milestone 2: Limits in the Studio. */
import { act, createElement, Fragment, type ReactNode } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, assert, describe, expect, test, vi } from 'vitest';
import { BatonApiClient, type GuidedSession, type InboxItem, type RecommendedLineup, type WorkflowRecommendation } from '../../api/client';
import { buildLiveRunGraph } from '../../engine/liveRunGraph';
import { I18nProvider } from '../../i18n';
import { MESSAGES, type Locale } from '../../i18n/messages';
import { formatLiveEventMessage } from '../../i18n/liveEvents';
import { formatUsd } from '../inspector/billingFormat';
import { ProjectDefaults } from '../settings/ProjectDefaults';
import { TestDocument, type TestElement, collectElements, propsOf } from '../../testSupport/reactDom';
import type { LiveRunSnapshot, RolesConfigResponse } from '../../types/graph';
import { BriefingRunBlock } from './BriefingRunBlock';
import { RunOverviewPanel } from './ContextDrawer';
import { DecisionInbox } from './DecisionInbox';
import { GuidedLaunchBar, launchConfirmation, type GuidedLaunchBarProps } from './GuidedLaunchBar';
import launchBarSource from './GuidedLaunchBar.tsx?raw';
import { BUILTIN_MODEL_CATALOG } from './GuidedSetupStep';
import { useGuidedWorkbenchView } from './GuidedWorkbench';

vi.mock('../CanvasWorkspace', () => ({ CanvasWorkspace: () => null }));

type RunLimitKey = 'max_invocations' | 'max_model_minutes' | 'max_reported_cost_usd';

interface RunLimits {
  max_invocations: number;
  max_model_minutes: number;
  max_reported_cost_usd: number;
}

interface RunLimitUsage {
  invocations: number;
  model_duration_sec: number;
  model_minutes: number;
  reported_cost_usd: number;
  unreported_cost_invocations: number;
}

interface RunLimitReached {
  limit: RunLimitKey;
  limit_value: number;
  measured_value: number;
  unit: 'invocations' | 'minutes' | 'usd';
}

interface RunLimitPause extends RunLimitReached {
  event_id: number;
  created_at: number;
  message: string;
  limits: RunLimits | null;
  usage: RunLimitUsage | null;
  baseline_event_id: number | null;
}

interface RunLimitState {
  had_limits_event: boolean;
  limits: RunLimits | null;
  limits_event_id: number;
  baseline_event_id: number;
  usage: RunLimitUsage;
  reached: RunLimitReached | null;
  limit_pause: RunLimitPause | null;
}

interface RunLimitsModule {
  isRunLimitKey(value: unknown): value is RunLimitKey;
  formatLimitAmount(key: RunLimitKey, value: number, locale: Locale): string;
  formatRunLimitsSummary(limits: RunLimits, locale: Locale): string;
  limitUsageRows(
    state: RunLimitState | null | undefined,
    locale: Locale,
  ): { key: RunLimitKey; text: string; unreported?: string }[];
  limitPauseNotice(meta: Partial<RunLimitReached> | null | undefined, locale: Locale): string | null;
  resumeAllowanceLabel(
    pause: RunLimitReached,
    projectLimits: RunLimits | null | undefined,
    locale: Locale,
  ): string;
}

const runLimitsGlob = import.meta.glob('../../i18n/runLimits.ts');

async function loadRunLimits(): Promise<RunLimitsModule> {
  const loader = runLimitsGlob['../../i18n/runLimits.ts'];
  expect(loader, 'web/src/i18n/runLimits.ts must exist').toBeTypeOf('function');
  return (await loader!()) as RunLimitsModule;
}

const ZERO_LIMITS: RunLimits = {
  max_invocations: 0,
  max_model_minutes: 0,
  max_reported_cost_usd: 0,
};

const SAMPLE_LIMITS: RunLimits = {
  max_invocations: 50,
  max_model_minutes: 30,
  max_reported_cost_usd: 5,
};

const SAMPLE_USAGE: RunLimitUsage = {
  invocations: 37,
  model_duration_sec: 252,
  model_minutes: 4.2,
  reported_cost_usd: 1.25,
  unreported_cost_invocations: 2,
};

const LIMIT_PAUSE_CASES: readonly {
  key: RunLimitKey;
  limit_value: number;
  measured_value: number;
  unit: RunLimitReached['unit'];
  rawMessage: string;
}[] = [
  {
    key: 'max_invocations',
    limit_value: 50,
    measured_value: 50,
    unit: 'invocations',
    rawMessage: 'Run limit reached: max_invocations (50/50 invocations)',
  },
  {
    key: 'max_model_minutes',
    limit_value: 10,
    measured_value: 10.25,
    unit: 'minutes',
    rawMessage: 'Run limit reached: max_model_minutes (10.25/10 minutes)',
  },
  {
    key: 'max_reported_cost_usd',
    limit_value: 5,
    measured_value: 5.2,
    unit: 'usd',
    rawMessage: 'Run limit reached: max_reported_cost_usd ($5.20/$5.00 usd)',
  },
];

function makeRolesConfig(limits: RunLimits | undefined): RolesConfigResponse {
  return {
    config_path: '/repo/.baton/baton.toml',
    budget_profile: 'balanced',
    providers: {
      codex_sub: { max_concurrency: 2, command: ['codex'] },
    },
    roles: {
      tactical_planner: { provider: 'codex_sub', model: 'gpt-6.2-sol@high', fallback: [] },
    },
    model_catalog: [
      {
        provider: 'codex_sub',
        model: 'gpt-6.2-sol@high',
        efforts: ['low', 'medium', 'high'],
        cost_tier: 'standard',
        ready: true,
        detail: '',
      },
    ],
    ...(limits !== undefined ? { limits } : {}),
  } as RolesConfigResponse;
}

function makePausedSnapshot(
  runId: string,
  limitPause: RunLimitPause | null,
  limits: RunLimits | null = limitPause?.limits ?? { max_invocations: 50, max_model_minutes: 10, max_reported_cost_usd: 5 },
  usage: RunLimitUsage = limitPause?.usage ?? SAMPLE_USAGE,
): LiveRunSnapshot {
  const limitState: RunLimitState = {
    had_limits_event: limits !== null || limitPause !== null,
    limits,
    limits_event_id: 2,
    baseline_event_id: 0,
    usage,
    reached: limitPause
      ? {
          limit: limitPause.limit,
          limit_value: limitPause.limit_value,
          measured_value: limitPause.measured_value,
          unit: limitPause.unit,
        }
      : null,
    limit_pause: limitPause,
  };
  return {
    run: { id: runId, status: 'PAUSED' },
    milestones: [{ id: 'M1', title: 'Core', status: 'RUNNING' }],
    tasks: [{ id: 'T1', milestone_id: 'M1', title: 'Build feature', status: 'PASSED' }],
    events: [{ id: 1, kind: 'run_created', message: 'Run created', created_at: 100 }],
    quotas: [],
    telemetry: {
      elapsed_sec: 120,
      server_now: 1000,
      stages: [],
      models: [],
      attention: limitPause
        ? {
            category: 'paused',
            severity: 'warning',
            title: 'Run limit reached',
            message: limitPause.message,
            action_hint: 'Resume the run to grant one more allowance, or change the limit in Settings.',
            milestone_id: null,
            task_id: null,
            created_at: limitPause.created_at,
          }
        : null,
      limit_state: limitState,
    } as LiveRunSnapshot['telemetry'],
  };
}

function makeLimitPause(spec: (typeof LIMIT_PAUSE_CASES)[number]): RunLimitPause {
  return {
    event_id: 11,
    created_at: 1_764_461_200,
    message: spec.rawMessage,
    limit: spec.key,
    limit_value: spec.limit_value,
    measured_value: spec.measured_value,
    unit: spec.unit,
    limits: { max_invocations: 50, max_model_minutes: 10, max_reported_cost_usd: 5 },
    usage: SAMPLE_USAGE,
    baseline_event_id: 0,
  };
}

function setupDom(locale: Locale = 'en') {
  const document = new TestDocument();
  const storage = new Map<string, string>([['vibebaton.locale', locale]]);
  const localStorage = {
    getItem: (key: string) => storage.get(key) ?? null,
    setItem: (key: string, value: string) => storage.set(key, value),
    removeItem: (key: string) => storage.delete(key),
  };
  const win = Object.assign(new EventTarget(), {
    document,
    localStorage,
    HTMLIFrameElement: class extends (document.createElement('div').constructor as { new (): object }) {},
    matchMedia: () => ({ matches: false }),
  });
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  vi.stubGlobal('document', document);
  vi.stubGlobal('window', win);
  vi.stubGlobal('localStorage', localStorage);
  const container = document.createElement('div');
  const root = createRoot(container as unknown as HTMLElement);
  return { document, container, root };
}

function keyPaths(node: unknown, prefix = ''): string[] {
  if (typeof node === 'string' || typeof node === 'function') return [prefix];
  if (!node || typeof node !== 'object') return [];
  const paths: string[] = [];
  for (const [key, value] of Object.entries(node)) {
    const next = prefix ? `${prefix}.${key}` : key;
    paths.push(...keyPaths(value, next));
  }
  return paths.sort();
}

function collectEnStrings(node: unknown, out: string[] = []): string[] {
  if (typeof node === 'string') {
    out.push(node);
  } else if (typeof node === 'function') {
    const sampleArgs: unknown[] =
      node.length >= 2 ? ['12', '50'] : node.length === 1 ? ['Model invocations'] : [];
    const numericSample =
      node.length === 1 ? (node as (arg: unknown) => string)(1) : (node as (...args: unknown[]) => string)(...sampleArgs);
    out.push(String(numericSample));
    if (node.length === 1) {
      out.push(String((node as (arg: unknown) => string)(50)));
    }
  } else if (node && typeof node === 'object') {
    for (const value of Object.values(node)) {
      collectEnStrings(value, out);
    }
  }
  return out;
}

function expectedLimitAmount(key: RunLimitKey, value: number, locale: Locale): string {
  if (key === 'max_invocations') return String(value);
  if (key === 'max_model_minutes') return String(Number(value.toFixed(2)));
  return formatUsd(value, locale);
}

describe('1. BatonApiClient.setRunLimits', () => {
  test('local mode sends PUT /api/config/limits with the three limit fields', async () => {
    const responsePayload = { limits: { ...SAMPLE_LIMITS }, config_path: '/repo/.baton/baton.toml' };
    const fetchImpl = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(Response.json({ status: 'ok', version: 'test' }))
      .mockResolvedValueOnce(Response.json(responsePayload));

    const client = new BatonApiClient('', fetchImpl);
    await client.init();

    const api = client as unknown as {
      setRunLimits?: (limits: RunLimits) => Promise<{ limits: RunLimits; config_path: string }>;
    };
    expect(api.setRunLimits).toBeTypeOf('function');

    const result = await api.setRunLimits!(SAMPLE_LIMITS);
    expect(result).toEqual(responsePayload);
    expect(fetchImpl.mock.calls.slice(1)).toEqual([
      [
        '/api/config/limits',
        {
          method: 'PUT',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(SAMPLE_LIMITS),
        },
      ],
    ]);
  });

  test('demo mode round-trips setRunLimits through getRolesConfig without network calls', async () => {
    const fetchImpl = vi.fn<typeof fetch>();
    const client = new BatonApiClient('', fetchImpl);
    const initial = await client.getRolesConfig();
    expect((initial as RolesConfigResponse & { limits?: RunLimits }).limits).toEqual(ZERO_LIMITS);

    const api = client as unknown as {
      setRunLimits?: (limits: RunLimits) => Promise<{ limits: RunLimits; config_path: string }>;
    };
    expect(api.setRunLimits).toBeTypeOf('function');

    const nextLimits: RunLimits = { max_invocations: 25, max_model_minutes: 12.5, max_reported_cost_usd: 3 };
    const saved = await api.setRunLimits!(nextLimits);
    expect(saved).toEqual({ limits: nextLimits, config_path: initial.config_path });

    const reloaded = await client.getRolesConfig();
    expect((reloaded as RolesConfigResponse & { limits?: RunLimits }).limits).toEqual(nextLimits);

    const freshClient = new BatonApiClient('', fetchImpl);
    const freshConfig = await freshClient.getRolesConfig();
    expect((freshConfig as RolesConfigResponse & { limits?: RunLimits }).limits).toEqual(ZERO_LIMITS);
    expect(fetchImpl).not.toHaveBeenCalled();
  });
});

describe('2. Pure formatters (runLimits.ts) & messages.ts parity', () => {
  test('MESSAGES.en.guided.limits and MESSAGES.zh.guided.limits share identical keys and pure ASCII EN copy', () => {
    const enGuided = MESSAGES.en.guided as Record<string, unknown>;
    const zhGuided = MESSAGES.zh.guided as Record<string, unknown>;
    expect(enGuided.limits).toBeDefined();
    expect(zhGuided.limits).toBeDefined();

    expect(keyPaths(enGuided.limits)).toEqual(keyPaths(zhGuided.limits));
    const enTexts = collectEnStrings(enGuided.limits);
    expect(enTexts.length).toBeGreaterThan(10);
    for (const text of enTexts) {
      expect(text, `Non-ASCII EN string: ${text}`).toMatch(/^[\x00-\x7f]+$/);
    }
  });

  test('formatRunLimitsSummary handles all-zeros and non-zero limits in en and zh', async () => {
    const mod = await loadRunLimits();
    expect(mod.formatRunLimitsSummary(ZERO_LIMITS, 'en')).toBe('No limits');
    expect(mod.formatRunLimitsSummary(ZERO_LIMITS, 'zh')).toBe('不设上限');

    const enSummary = mod.formatRunLimitsSummary(SAMPLE_LIMITS, 'en');
    expect(enSummary).toContain('50 invocations');
    expect(enSummary).toContain('30 model min');
    expect(enSummary).toContain(`${formatUsd(5, 'en')} reported cost`);
    expect(enSummary).toMatch(/^[\x00-\x7f]+$/);

    const zhSummary = mod.formatRunLimitsSummary(SAMPLE_LIMITS, 'zh');
    expect(zhSummary).toContain('50 次调用');
    expect(zhSummary).toContain('30 分钟模型工作时间');
    expect(zhSummary).toContain(`${formatUsd(5, 'zh')} 已上报费用`);

    expect(
      mod.formatRunLimitsSummary({ max_invocations: 1, max_model_minutes: 0, max_reported_cost_usd: 0 }, 'en'),
    ).toBe('1 invocation');
  });

  test('limitUsageRows returns empty when limits are absent/null, filters >0 limits, and always includes unreported count on cost', async () => {
    const mod = await loadRunLimits();
    expect(mod.limitUsageRows(null, 'en')).toEqual([]);
    expect(mod.limitUsageRows(undefined, 'zh')).toEqual([]);
    expect(
      mod.limitUsageRows(
        {
          had_limits_event: false,
          limits: null,
          limits_event_id: 0,
          baseline_event_id: 0,
          usage: SAMPLE_USAGE,
          reached: null,
          limit_pause: null,
        },
        'en',
      ),
    ).toEqual([]);

    const rowsTwoUnreported = mod.limitUsageRows(
      {
        had_limits_event: true,
        limits: { max_invocations: 50, max_model_minutes: 0, max_reported_cost_usd: 5 },
        limits_event_id: 1,
        baseline_event_id: 0,
        usage: SAMPLE_USAGE,
        reached: null,
        limit_pause: null,
      },
      'en',
    );
    expect(rowsTwoUnreported.map((row) => row.key)).toEqual(['max_invocations', 'max_reported_cost_usd']);
    expect(rowsTwoUnreported[0].text).toContain('37');
    expect(rowsTwoUnreported[0].text).toContain('50');
    expect(rowsTwoUnreported[1].unreported).toContain('2 invocations without reported cost');

    const rowsZeroUnreportedEn = mod.limitUsageRows(
      {
        had_limits_event: true,
        limits: { max_invocations: 0, max_model_minutes: 0, max_reported_cost_usd: 5 },
        limits_event_id: 1,
        baseline_event_id: 0,
        usage: { ...SAMPLE_USAGE, unreported_cost_invocations: 0 },
        reached: null,
        limit_pause: null,
      },
      'en',
    );
    expect(rowsZeroUnreportedEn).toHaveLength(1);
    expect(rowsZeroUnreportedEn[0].unreported).toContain('0 invocations without reported cost');

    const rowsZeroUnreportedZh = mod.limitUsageRows(
      {
        had_limits_event: true,
        limits: { max_invocations: 0, max_model_minutes: 0, max_reported_cost_usd: 5 },
        limits_event_id: 1,
        baseline_event_id: 0,
        usage: { ...SAMPLE_USAGE, unreported_cost_invocations: 0 },
        reached: null,
        limit_pause: null,
      },
      'zh',
    );
    expect(rowsZeroUnreportedZh).toHaveLength(1);
    expect(rowsZeroUnreportedZh[0].unreported).toContain('0 次调用未上报费用');
  });

  test('resumeAllowanceLabel reflects projectLimits (>0, updated, 0/removed, and null/undefined fallback)', async () => {
    const mod = await loadRunLimits();
    const invPause: RunLimitReached = {
      limit: 'max_invocations',
      limit_value: 50,
      measured_value: 50,
      unit: 'invocations',
    };

    expect(mod.resumeAllowanceLabel(invPause, { ...ZERO_LIMITS, max_invocations: 50 }, 'en')).toBe(
      'Resume and allow 50 more invocations',
    );
    expect(mod.resumeAllowanceLabel(invPause, { ...ZERO_LIMITS, max_invocations: 80 }, 'en')).toBe(
      'Resume and allow 80 more invocations',
    );
    expect(mod.resumeAllowanceLabel(invPause, { ...ZERO_LIMITS, max_invocations: 80 }, 'zh')).toBe(
      '继续运行并再允许 80 次调用',
    );
    expect(mod.resumeAllowanceLabel(invPause, ZERO_LIMITS, 'en')).toBe('Resume (limit removed)');
    expect(mod.resumeAllowanceLabel(invPause, ZERO_LIMITS, 'zh')).toBe('继续运行（该上限已移除）');
    expect(mod.resumeAllowanceLabel(invPause, null, 'en')).toBe('Resume and allow 50 more invocations');
    expect(mod.resumeAllowanceLabel(invPause, undefined, 'zh')).toBe('继续运行并再允许 50 次调用');

    const minPause: RunLimitReached = {
      limit: 'max_model_minutes',
      limit_value: 10,
      measured_value: 10.2,
      unit: 'minutes',
    };
    expect(mod.resumeAllowanceLabel(minPause, { ...ZERO_LIMITS, max_model_minutes: 15 }, 'en')).toBe(
      'Resume and allow 15 more model minutes',
    );
    expect(mod.resumeAllowanceLabel(minPause, { ...ZERO_LIMITS, max_model_minutes: 0 }, 'en')).toBe(
      'Resume (limit removed)',
    );

    const costPause: RunLimitReached = {
      limit: 'max_reported_cost_usd',
      limit_value: 5,
      measured_value: 5.1,
      unit: 'usd',
    };
    expect(mod.resumeAllowanceLabel(costPause, { ...ZERO_LIMITS, max_reported_cost_usd: 12 }, 'en')).toBe(
      `Resume and allow ${formatUsd(12, 'en')} more reported cost`,
    );
    expect(mod.resumeAllowanceLabel(costPause, { ...ZERO_LIMITS, max_reported_cost_usd: 0 }, 'zh')).toBe(
      '继续运行（该上限已移除）',
    );
  });
});

describe('3. Settings Centre (ProjectDefaults.tsx)', () => {
  let root: Root | undefined;

  afterEach(async () => {
    await act(async () => root?.unmount());
    root = undefined;
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  async function mountProjectDefaults(
    locale: Locale,
    config: RolesConfigResponse = makeRolesConfig(ZERO_LIMITS),
  ) {
    const dom = setupDom(locale);
    root = dom.root;

    const getRolesConfig = vi.fn(async () => structuredClone(config));
    const updateRunLimits = vi.fn(async (changes: Partial<RunLimits>) => ({
      limits: { ...ZERO_LIMITS, ...config.limits, ...changes }, config_path: config.config_path,
    }));
    const client = {
      getRolesConfig,
      updateRole: vi.fn(),
      setBudgetProfile: vi.fn(),
      getModelCatalog: vi.fn(async () => ({ models: [] })),
      updateRunLimits,
    } as unknown as Parameters<typeof ProjectDefaults>[0]['client'];

    const onToast = vi.fn();
    const onSaved = vi.fn();

    await act(async () => {
      root!.render(
        createElement(I18nProvider, {
          children: createElement(ProjectDefaults, { locale, client, onToast, onSaved }),
        }),
      );
    });

    return { ...dom, client, updateRunLimits, onToast, onSaved };
  }

  test.each(['en', 'zh'] as const)('renders [data-run-limits] with project scope badge in %s', async (locale) => {
    const { container } = await mountProjectDefaults(locale);
    const group = collectElements(container, (el) => 'data-run-limits' in el.attributes)[0];
    assert(group, 'Missing [data-run-limits] in ProjectDefaults');

    const expectedHeading = locale === 'en' ? 'Run limits' : '运行上限';
    const expectedScope = locale === 'en' ? 'Project default' : '项目默认';
    // The limits open in place from a row whose summary carries the heading; the scope badge belongs to its group.
    const row = group.parentNode as typeof group;
    expect(row.tagName).toBe('DETAILS');
    expect(row.textContent).toContain(expectedHeading);
    let card = row as typeof group | undefined;
    while (card && !(card.tagName === 'SECTION' && (card.attributes.class ?? '').includes('settings-group'))) card = card.parentNode as typeof group;
    assert(card, 'Missing the settings group around [data-run-limits]');
    expect(card.textContent).toContain(expectedScope);

    const scopeBadge = collectElements(card, (el) => el.attributes['data-scope'] === 'project')[0];
    assert(scopeBadge, 'Missing [data-scope="project"] badge on the group around [data-run-limits]');
    expect(scopeBadge.textContent).toContain(expectedScope);
    expect(collectElements(container, (el) => el.attributes['data-primary'] === 'true')).toHaveLength(0);
  });

  test('does not render [data-run-limits] when config.limits is absent', async () => {
    const { container } = await mountProjectDefaults('en', makeRolesConfig(undefined));
    expect(collectElements(container, (el) => 'data-run-limits' in el.attributes)).toHaveLength(0);
  });

  test('submits valid limits (and empty inputs as 0), triggers onSaved and ok toast', async () => {
    const { container, updateRunLimits, onSaved, onToast } = await mountProjectDefaults('en');
    const form = collectElements(container, (el) => el.tagName === 'FORM' && 'data-run-limits' in el.attributes)[0];
    assert(form, 'Missing <form data-run-limits>');

    const inputByName = (name: RunLimitKey): TestElement => {
      const input = collectElements(
        form,
        (el) => el.tagName === 'INPUT' && (el.attributes.name === name || propsOf(el).name === name),
      )[0];
      assert(input, `Missing input for ${name}`);
      return input;
    };

    const setInput = async (name: RunLimitKey, value: string) => {
      const input = inputByName(name);
      await act(async () => {
        (propsOf(input).onChange as (e: { currentTarget: { value: string }; target: { value: string } }) => void)({
          currentTarget: { value },
          target: { value },
        });
      });
    };

    await setInput('max_invocations', '50');
    await setInput('max_model_minutes', '15');
    await setInput('max_reported_cost_usd', '2.5');
    await act(async () => {
      await (propsOf(form).onSubmit as (e: { preventDefault(): void }) => Promise<void> | void)({ preventDefault() {} });
    });

    expect(updateRunLimits).toHaveBeenCalledWith({
      max_invocations: 50,
      max_model_minutes: 15,
      max_reported_cost_usd: 2.5,
    });
    expect(onSaved).toHaveBeenCalledOnce();
    expect(onToast).toHaveBeenCalledWith(expect.any(String), 'ok');

    // Empty inputs submit as 0
    await setInput('max_invocations', '');
    await setInput('max_model_minutes', '');
    await setInput('max_reported_cost_usd', '');
    await act(async () => {
      await (propsOf(form).onSubmit as (e: { preventDefault(): void }) => Promise<void> | void)({ preventDefault() {} });
    });
    expect(updateRunLimits).toHaveBeenLastCalledWith(ZERO_LIMITS);
  });

  test('rejects invalid limit inputs with role="alert" naming the field and does not call client.updateRunLimits', async () => {
    for (const [field, badValue, expectedLabel] of [
      ['max_invocations', '1.5', 'Model invocations'],
      ['max_invocations', '-1', 'Model invocations'],
      ['max_reported_cost_usd', 'abc', 'Reported cost limit (USD)'],
    ] as const) {
      const { container, updateRunLimits } = await mountProjectDefaults('en');
      const form = collectElements(container, (el) => el.tagName === 'FORM' && 'data-run-limits' in el.attributes)[0];
      assert(form, 'Missing <form data-run-limits>');
      const input = collectElements(
        form,
        (el) => el.tagName === 'INPUT' && (el.attributes.name === field || propsOf(el).name === field),
      )[0];
      assert(input, `Missing input for ${field}`);

      await act(async () => {
        (propsOf(input).onChange as (e: { currentTarget: { value: string }; target: { value: string } }) => void)({
          currentTarget: { value: badValue },
          target: { value: badValue },
        });
      });
      await act(async () => {
        await (propsOf(form).onSubmit as (e: { preventDefault(): void }) => Promise<void> | void)({
          preventDefault() {},
        });
      });

      expect(updateRunLimits).not.toHaveBeenCalled();
      const alertNode = collectElements(form, (el) => el.attributes.role === 'alert')[0];
      assert(alertNode, `Missing role="alert" for invalid ${field}=${badValue}`);
      expect(alertNode.textContent).toContain(expectedLabel);

      await act(async () => root?.unmount());
      root = undefined;
      vi.unstubAllGlobals();
    }
  });
});

describe('4. Launch Card (GuidedLaunchBar.tsx)', () => {
  let root: Root | undefined;

  afterEach(async () => {
    await act(async () => root?.unmount());
    root = undefined;
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  function launchBarProps(overrides: Record<string, unknown> = {}): GuidedLaunchBarProps & Record<string, unknown> {
    const lineup: RecommendedLineup = {
      ready: true,
      roles: { planner: 'codex_sub' },
      model_overrides: { planner: 'codex_sub:gpt-6.2-sol@high' },
      source: 'cli',
      notes_en: '',
      notes_zh: '',
    };
    const recommendation: WorkflowRecommendation = {
      mode: 'overnight',
      preset: null,
      size: 'medium',
      lineup: { roles: lineup.roles, model_overrides: lineup.model_overrides!, size: 'medium' },
      reason_code: 'medium_relay',
      explanation_key: 'workflow.medium_relay',
      explanation_codes: ['medium_relay'],
      fallback: false,
      size_changed: false,
      substitutions: [],
    };
    return {
      recommendation,
      lineup,
      mode: 'overnight',
      previousSize: 'medium',
      showSwitch: false,
      providers: ['codex_sub'],
      catalog: BUILTIN_MODEL_CATALOG,
      profiles: [],
      pending: false,
      disabled: false,
      onLineupChange: vi.fn(),
      onModeChange: vi.fn(),
      onSwitch: vi.fn(),
      onDismissSwitch: vi.fn(),
      onLaunch: vi.fn(),
      budget: 'Balanced',
      onOpenBudget: vi.fn(),
      ...overrides,
    };
  }

  test('renders [data-run-limits] on main card and confirmation <dl> with scope, [data-open-limits], and zero inputs/selects', async () => {
    const mod = await loadRunLimits();
    for (const locale of ['en', 'zh'] as const) {
      const dom = setupDom(locale);
      root = dom.root;
      const onOpenBudget = vi.fn();
      const onLaunch = vi.fn();
      const onConfirm = vi.fn();
      const onCancelConfirm = vi.fn();
      const summary = mod.formatRunLimitsSummary(SAMPLE_LIMITS, locale);
      const expectedScope = locale === 'en' ? 'Project default' : '项目默认';

      await act(async () => {
        root!.render(
          createElement(I18nProvider, {
            children: createElement(
              GuidedLaunchBar,
              launchBarProps({ runLimits: summary, onOpenBudget, onLaunch }) as GuidedLaunchBarProps,
            ),
          }),
        );
      });

      expect(collectElements(dom.container, (el) => el.hasAttribute('data-confirm-open'))).toHaveLength(0);
      const mainPrimary = collectElements(dom.container, (el) => el.getAttribute('data-primary') === 'true');
      expect(mainPrimary).toHaveLength(1);
      expect(mainPrimary[0].className.split(/\s+/)).toContain('action-dock__primary');
      await act(async () => {
        (propsOf(mainPrimary[0]).onClick as () => void)();
      });
      expect(onLaunch).toHaveBeenCalledOnce();
      expect(collectElements(dom.container, (el) => el.hasAttribute('data-confirm-open'))).toHaveLength(0);

      const mainLimits = collectElements(dom.container, (el) => 'data-run-limits' in el.attributes)[0];
      assert(mainLimits, `Missing [data-run-limits] on main launch card (${locale})`);
      expect(mainLimits.textContent).toContain(summary);
      expect(mainLimits.textContent).toContain(expectedScope);
      expect(
        collectElements(mainLimits, (el) => el.tagName === 'INPUT' || el.tagName === 'SELECT'),
      ).toHaveLength(0);

      const mainOpenBtn = collectElements(mainLimits, (el) => 'data-open-limits' in el.attributes)[0];
      assert(mainOpenBtn, `Missing [data-open-limits] on main launch card (${locale})`);
      // Budget and limits open the same project settings: only the limits row keeps the link.
      expect(collectElements(dom.container, (el) => 'data-open-budget' in el.attributes)).toHaveLength(0);
      await act(async () => {
        (propsOf(mainOpenBtn).onClick as () => void)();
      });
      expect(onOpenBudget).toHaveBeenCalledTimes(1);

      const confirmation = launchConfirmation(
        {
          mode: 'overnight',
          lineup: { roles: { planner: 'codex_sub' }, model_overrides: {}, size: 'medium' },
          rfc_markdown: '# Demo\n',
        },
        BUILTIN_MODEL_CATALOG,
        { size: 'medium', flow: 'full' },
        {
          locale,
          copy: MESSAGES[locale].guided.m3,
          inherited: false,
          budget: 'Balanced',
          missingSections: [],
          limits: summary,
        } as Parameters<typeof launchConfirmation>[3] & { limits?: string },
      );

      await act(async () => {
        root!.render(
          createElement(I18nProvider, {
            children: createElement(
              GuidedLaunchBar,
              launchBarProps({ runLimits: summary, confirmation, onOpenBudget, onConfirm, onCancelConfirm }) as GuidedLaunchBarProps,
            ),
          }),
        );
      });

      const confirmDialog = collectElements(dom.container, (el) => el.tagName === 'DIALOG' && el.open)[0];
      assert(confirmDialog, `Missing open confirmation dialog (${locale})`);
      const confirmSection = collectElements(
        dom.container,
        (el) => el.attributes['data-confirm-open'] === 'true',
      )[0];
      assert(confirmSection, `Missing confirmation section (${locale})`);
      expect(confirmDialog.contains(confirmSection)).toBe(true);
      const confirmPrimary = collectElements(dom.container, (el) => el.getAttribute('data-primary') === 'true');
      expect(confirmPrimary).toHaveLength(1);
      expect(confirmPrimary[0].className.split(/\s+/)).toContain('guided-launch-bar__confirm-start');
      const dl = collectElements(confirmSection, (el) => el.tagName === 'DL')[0];
      assert(dl, `Missing confirmation <dl> (${locale})`);
      const confirmLimitsNodes = collectElements(dl, (el) => 'data-run-limits' in el.attributes);
      expect(confirmLimitsNodes.length).toBeGreaterThan(0);
      expect(dl.textContent).toContain(summary);
      expect(dl.textContent).toContain(expectedScope);
      for (const node of confirmLimitsNodes) {
        expect(
          collectElements(node, (el) => el.tagName === 'INPUT' || el.tagName === 'SELECT'),
        ).toHaveLength(0);
      }

      const confirmOpenBtn = collectElements(dl, (el) => 'data-open-limits' in el.attributes)[0];
      assert(confirmOpenBtn, `Missing [data-open-limits] in confirmation <dl> (${locale})`);
      expect(collectElements(dl, (el) => 'data-open-budget' in el.attributes)).toHaveLength(0);
      await act(async () => {
        (propsOf(confirmOpenBtn).onClick as () => void)();
      });
      expect(onOpenBudget).toHaveBeenCalledTimes(2);

      const confirmStart = collectElements(confirmSection, (el) =>
        el.tagName === 'BUTTON' && el.className.split(/\s+/).includes('guided-launch-bar__confirm-start'))[0];
      assert(confirmStart, `Missing confirmation start button (${locale})`);
      await act(async () => {
        (propsOf(confirmStart).onClick as () => void)();
      });
      expect(onConfirm).toHaveBeenCalledOnce();
      const backButton = collectElements(confirmSection, (el) =>
        el.tagName === 'BUTTON' && el.textContent === MESSAGES[locale].guided.m3.launch.back)[0];
      assert(backButton, `Missing confirmation back button (${locale})`);
      await act(async () => {
        (propsOf(backButton).onClick as () => void)();
      });
      expect(onCancelConfirm).toHaveBeenCalledOnce();

      await act(async () => root?.unmount());
      root = undefined;
      vi.unstubAllGlobals();
    }

    expect(launchBarSource).not.toContain('setRunLimits');
  });
});

describe('5. Build stage usage against limits (RunOverviewPanel)', () => {
  test.each(['en', 'zh'] as const)(
    'renders [data-field="limit-usage"] for active limits and omits when limits is null or limit_state is absent (%s)',
    async (locale) => {
      await loadRunLimits();
      const limits: RunLimits = { max_invocations: 50, max_model_minutes: 10, max_reported_cost_usd: 5 };
      const snap = makePausedSnapshot('run-usage', null, limits, SAMPLE_USAGE);
      snap.run = { id: 'run-usage', status: 'RUNNING' };

      const html = renderToStaticMarkup(
        createElement(RunOverviewPanel, {
          snapshot: snap,
          view: buildLiveRunGraph(snap, locale),
          locale,
        }),
      );
      expect(html).toContain('data-field="limit-usage"');
      expect(html).toContain('37');
      expect(html).toContain('50');
      expect(html).toContain('4.2');
      expect(html).toContain('10');
      expect(html).toContain(formatUsd(1.25, locale));
      expect(html).toContain(formatUsd(5, locale));
      expect(html).toContain(
        locale === 'en' ? '2 invocations without reported cost' : '2 次调用未上报费用',
      );

      // Zero unreported invocations still renders the unreported note when cost limit > 0
      const zeroUnreportedSnap = makePausedSnapshot(
        'run-usage-0',
        null,
        { max_invocations: 0, max_model_minutes: 0, max_reported_cost_usd: 5 },
        { ...SAMPLE_USAGE, unreported_cost_invocations: 0 },
      );
      zeroUnreportedSnap.run = { id: 'run-usage-0', status: 'RUNNING' };
      const zeroUnreportedHtml = renderToStaticMarkup(
        createElement(RunOverviewPanel, {
          snapshot: zeroUnreportedSnap,
          view: buildLiveRunGraph(zeroUnreportedSnap, locale),
          locale,
        }),
      );
      expect(zeroUnreportedHtml).toContain('data-field="limit-usage"');
      expect(zeroUnreportedHtml).not.toContain('data-limit="max_invocations"');
      expect(zeroUnreportedHtml).not.toContain('data-limit="max_model_minutes"');
      expect(zeroUnreportedHtml).toContain(
        locale === 'en' ? '0 invocations without reported cost' : '0 次调用未上报费用',
      );

      // limits: null -> no [data-field="limit-usage"] and no limit copy
      const nullLimitsSnap = makePausedSnapshot('run-no-limits', null, null, SAMPLE_USAGE);
      nullLimitsSnap.run = { id: 'run-no-limits', status: 'RUNNING' };
      const nullLimitsHtml = renderToStaticMarkup(
        createElement(RunOverviewPanel, {
          snapshot: nullLimitsSnap,
          view: buildLiveRunGraph(nullLimitsSnap, locale),
          locale,
        }),
      );
      expect(nullLimitsHtml).not.toContain('data-field="limit-usage"');
      expect(nullLimitsHtml).not.toContain('invocations without reported cost');
      expect(nullLimitsHtml).not.toContain('未上报费用');

      // limit_state absent -> no [data-field="limit-usage"] and no limit copy
      const absentSnap: LiveRunSnapshot = {
        run: { id: 'run-absent', status: 'RUNNING' },
        milestones: [],
        tasks: [],
        events: [],
        quotas: [],
        telemetry: { elapsed_sec: 10, stages: [], models: [] },
      };
      const absentHtml = renderToStaticMarkup(
        createElement(RunOverviewPanel, {
          snapshot: absentSnap,
          view: buildLiveRunGraph(absentSnap, locale),
          locale,
        }),
      );
      expect(absentHtml).not.toContain('data-field="limit-usage"');
      expect(absentHtml).not.toContain('invocations without reported cost');
      expect(absentHtml).not.toContain('未上报费用');
    },
  );
});

describe('6. Limit pause vs human pause across Workbench, Overview, Inbox, and Briefing', () => {
  let root: Root | undefined;

  afterEach(async () => {
    await act(async () => root?.unmount());
    root = undefined;
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  function buildSession(stage: 'build' | 'signoff' = 'build'): GuidedSession {
    const lineup: RecommendedLineup = {
      ready: true,
      roles: { brainstorm_and_final_gate: 'codex_sub' },
      model_overrides: {},
      source: 'cli',
      notes_en: '',
      notes_zh: '',
    };
    return {
      schema_version: 1,
      active_stage: stage,
      workspace_path: '/repo',
      brainstorm: {
        messages: [],
        checklist: [],
        latest_rfc_draft: '# RFC',
        selected_l0_model: null,
        has_online_draft: true,
      },
      workflow: {
        mode: 'overnight',
        lineup: { roles: lineup.roles, model_overrides: {} },
        preset: null,
        panel_enabled: false,
        launch_request_id: null,
        guided_selected_lineup: lineup,
      },
      active_run_id: 'r1',
      open_human_gate: null,
      open_drawer: null,
    };
  }

  async function mountWorkbenchView(options: {
    locale: Locale;
    snapshot: LiveRunSnapshot;
    projectLimits?: RunLimits;
    defaultsVersion?: number;
    stage?: 'build' | 'signoff';
    pendingGetRoles?: boolean;
  }) {
    vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
    vi.stubGlobal('window', { HTMLIFrameElement: class HTMLIFrameElement {} });
    const container = { nodeType: 1, tagName: 'DIV', ownerDocument: null, addEventListener() {} };
    root = createRoot(container as unknown as HTMLElement);

    let view: ReactNode = null;
    const stored = buildSession(options.stage ?? 'build');
    const getRolesConfig = options.pendingGetRoles
      ? vi.fn(() => new Promise<RolesConfigResponse>(() => {}))
      : vi.fn(async () => makeRolesConfig(options.projectLimits ?? ZERO_LIMITS));

    const api = {
      getGuidedSession: vi.fn(async () => structuredClone(stored)),
      saveGuidedSession: vi.fn(async () => structuredClone(stored)),
      resetGuidedSession: vi.fn(),
      getWorkspaceInfo: vi.fn(async () => ({ path: '/repo' })),
      getRun: vi.fn(async () => options.snapshot),
      getLatestRun: vi.fn(async () => options.snapshot),
      getRelayTimeline: vi.fn(async (id: string) => ({ run_id: id, calls: 0, lanes: [], range: null })),
      getRolesConfig,
      brainstormChat: vi.fn(async () => ({})),
      brainstormConfirm: vi.fn(),
      startRun: vi.fn(),
      resolveRunTask: vi.fn(),
    } as unknown as BatonApiClient;

    let currentProps = {
      locale: options.locale,
      client: api,
      liveSnapshot: options.snapshot,
      defaultsVersion: options.defaultsVersion ?? 0,
      onFollowRun: vi.fn(),
      onChangeRun: vi.fn(async () => true),
      controlsBusy: false,
    };

    function Probe() {
      view = useGuidedWorkbenchView(currentProps);
      return null;
    }

    await act(async () => {
      root!.render(createElement(Probe));
    });

    const renderHtml = () => renderToStaticMarkup(createElement(I18nProvider, null, view));

    return {
      api,
      getRolesConfig,
      renderHtml,
      async update(patch: Partial<typeof currentProps>) {
        currentProps = { ...currentProps, ...patch };
        await act(async () => {
          root!.render(createElement(Probe));
        });
      },
    };
  }

  test.each(LIMIT_PAUSE_CASES.flatMap((c) => (['en', 'zh'] as const).map((locale) => ({ spec: c, locale }))))(
    'limit pause renders waiting badge, localized notice, and zero failed/error markers for $spec.key in $locale',
    async ({ spec, locale }) => {
      const mod = await loadRunLimits();
      const limitPause = makeLimitPause(spec);
      const snap = makePausedSnapshot('r1', limitPause);
      const badgeLabel = locale === 'en' ? 'Limit reached' : '触及上限';
      const expectedNotice = mod.limitPauseNotice(limitPause, locale);
      assert(expectedNotice, `Expected limitPauseNotice for ${spec.key}`);
      const limitStr = expectedLimitAmount(spec.key, spec.limit_value, locale);
      const measuredStr = expectedLimitAmount(spec.key, spec.measured_value, locale);
      expect(expectedNotice).toContain(limitStr);
      expect(expectedNotice).toContain(measuredStr);

      // 1. GuidedWorkbench paused banner
      const wb = await mountWorkbenchView({
        locale,
        snapshot: snap,
        projectLimits: limitPause.limits!,
      });
      const wbHtml = wb.renderHtml();
      const pausedBannerMatch =
        /<div class="guided-workbench__paused"[^>]*>([\s\S]*?)<div class="guided-workbench__paused-actions">/.exec(
          wbHtml,
        );
      assert(pausedBannerMatch, 'Missing .guided-workbench__paused banner in GuidedWorkbench');
      const bannerHtml = pausedBannerMatch[1];
      expect(bannerHtml).toContain(`data-limit-pause="${spec.key}"`);
      expect(bannerHtml).toContain(badgeLabel);
      expect(bannerHtml).toContain('--status-waiting');
      expect(bannerHtml).toContain(expectedNotice);
      expect(bannerHtml).not.toMatch(/--status-failed|variant="failed"|data-severity="error"/);
      if (locale === 'zh') {
        expect(bannerHtml).not.toContain('Run limit reached:');
      }

      // 2. RunOverviewPanel standalone
      const overviewHtml = renderToStaticMarkup(
        createElement(RunOverviewPanel, {
          snapshot: snap,
          view: buildLiveRunGraph(snap, locale),
          locale,
          controls: { busy: false, synced: true, changeRun: vi.fn() },
          projectLimits: limitPause.limits!,
        } as Parameters<typeof RunOverviewPanel>[0] & { projectLimits?: RunLimits | null }),
      );
      expect(overviewHtml).toMatch(/data-limit-pause|data-field="limit-pause"/);
      expect(overviewHtml).toContain(badgeLabel);
      expect(overviewHtml).toContain('--status-waiting');
      expect(overviewHtml).toContain(expectedNotice);
      expect(overviewHtml).not.toContain('--status-failed');
      expect(overviewHtml).not.toContain('data-severity="error"');
      if (locale === 'zh') {
        expect(overviewHtml).not.toContain('Run limit reached:');
      }

      // 3. DecisionInbox
      const dom = setupDom(locale);
      const inboxRoot = dom.root;
      const inboxItem = {
        id: `r1|paused|${spec.key}`,
        run_id: 'r1',
        kind: 'paused',
        severity: 'warning',
        title: 'Run limit reached',
        message: spec.rawMessage,
        target: { stage: 'build', milestone_id: null, task_id: null },
        created_at: 1_764_461_200,
        limit: {
          limit: spec.key,
          limit_value: spec.limit_value,
          measured_value: spec.measured_value,
          unit: spec.unit,
          usage: SAMPLE_USAGE,
          event_id: 11,
        },
      } as InboxItem;

      await act(async () => {
        inboxRoot.render(
          createElement(DecisionInbox, {
            locale,
            items: [inboxItem],
            onOpen: vi.fn(),
          }),
        );
      });
      const trigger = collectElements(dom.container, (el) => el.tagName === 'BUTTON')[0];
      assert(trigger, 'Missing DecisionInbox trigger button');
      await act(async () => {
        (propsOf(trigger).onClick as () => void)();
      });
      const inboxBtn = collectElements(document.body as unknown as TestElement, (el) => el.attributes['data-inbox-run'] === 'r1')[0];
      assert(inboxBtn, 'Missing DecisionInbox item for r1');
      const limitKindNode = collectElements(inboxBtn, (el) => el.attributes['data-limit'] === spec.key)[0];
      assert(limitKindNode, `Missing [data-limit="${spec.key}"] in DecisionInbox`);
      expect(limitKindNode.attributes['data-kind']).toBe('paused');
      expect(limitKindNode.attributes['data-severity']).toBe('warning');
      expect(limitKindNode.textContent).toBe(badgeLabel);
      expect(inboxBtn.textContent).toContain(expectedNotice);
      expect(inboxBtn.textContent).not.toContain('failed');
      if (locale === 'zh') {
        expect(inboxBtn.textContent).not.toContain('Run limit reached:');
      }
      await act(async () => inboxRoot.unmount());
    },
  );

  test('Resume button label in GuidedWorkbench and RunOverviewPanel updates with projectLimits (50 -> 80 -> 0 -> null fallback)', async () => {
    await loadRunLimits();
    const spec = LIMIT_PAUSE_CASES[0];
    const limitPause = makeLimitPause(spec);
    const snap = makePausedSnapshot('r1', limitPause);

    // EN: 50 -> 80 -> 0
    const wbEn = await mountWorkbenchView({
      locale: 'en',
      snapshot: snap,
      projectLimits: { ...ZERO_LIMITS, max_invocations: 50 },
      defaultsVersion: 1,
    });
    expect(wbEn.getRolesConfig).toHaveBeenCalledTimes(1);
    expect(wbEn.renderHtml()).toContain('Resume and allow 50 more invocations');

    wbEn.getRolesConfig.mockResolvedValueOnce(makeRolesConfig({ ...ZERO_LIMITS, max_invocations: 80 }));
    await wbEn.update({ defaultsVersion: 2 });
    expect(wbEn.getRolesConfig).toHaveBeenCalledTimes(2);
    expect(wbEn.renderHtml()).toContain('Resume and allow 80 more invocations');

    wbEn.getRolesConfig.mockResolvedValueOnce(makeRolesConfig(ZERO_LIMITS));
    await wbEn.update({ defaultsVersion: 3 });
    expect(wbEn.getRolesConfig).toHaveBeenCalledTimes(3);
    expect(wbEn.renderHtml()).toContain('Resume (limit removed)');

    await act(async () => root?.unmount());
    root = undefined;
    vi.unstubAllGlobals();

    // ZH: 50 -> 80 -> 0
    const wbZh = await mountWorkbenchView({
      locale: 'zh',
      snapshot: snap,
      projectLimits: { ...ZERO_LIMITS, max_invocations: 50 },
      defaultsVersion: 1,
    });
    expect(wbZh.renderHtml()).toContain('继续运行并再允许 50 次调用');

    wbZh.getRolesConfig.mockResolvedValueOnce(makeRolesConfig({ ...ZERO_LIMITS, max_invocations: 80 }));
    await wbZh.update({ defaultsVersion: 2 });
    expect(wbZh.renderHtml()).toContain('继续运行并再允许 80 次调用');

    wbZh.getRolesConfig.mockResolvedValueOnce(makeRolesConfig(ZERO_LIMITS));
    await wbZh.update({ defaultsVersion: 3 });
    expect(wbZh.renderHtml()).toContain('继续运行（该上限已移除）');

    await act(async () => root?.unmount());
    root = undefined;
    vi.unstubAllGlobals();

    // Pending getRolesConfig falls back to pause.limit_value
    const wbPending = await mountWorkbenchView({
      locale: 'en',
      snapshot: snap,
      pendingGetRoles: true,
    });
    expect(wbPending.renderHtml()).toContain('Resume and allow 50 more invocations');

    await act(async () => root?.unmount());
    root = undefined;
    vi.unstubAllGlobals();

    // Sign-Off stage paused banner also shows limit pause notice and allowance label
    const wbSignoff = await mountWorkbenchView({
      locale: 'en',
      snapshot: snap,
      projectLimits: { ...ZERO_LIMITS, max_invocations: 80 },
      stage: 'signoff',
    });
    const signoffHtml = wbSignoff.renderHtml();
    expect(signoffHtml).toContain('data-step="signoff"');
    expect(signoffHtml).toContain('data-limit-pause="max_invocations"');
    expect(signoffHtml).toContain('Resume and allow 80 more invocations');

    // RunOverviewPanel standalone reflects projectLimits = 80, 0, and null
    for (const [limits, expected] of [
      [{ ...ZERO_LIMITS, max_invocations: 80 }, 'Resume and allow 80 more invocations'],
      [ZERO_LIMITS, 'Resume (limit removed)'],
      [null, 'Resume and allow 50 more invocations'],
    ] as const) {
      const html = renderToStaticMarkup(
        createElement(RunOverviewPanel, {
          snapshot: snap,
          view: buildLiveRunGraph(snap, 'en'),
          locale: 'en',
          controls: { busy: false, synced: true, changeRun: vi.fn() },
          projectLimits: limits,
        } as Parameters<typeof RunOverviewPanel>[0] & { projectLimits?: RunLimits | null }),
      );
      expect(html).toContain(expected);
    }
  });

  test('human pause (limit_pause: null) preserves existing paused banner and Resume run label even with project limits loaded', async () => {
    for (const locale of ['en', 'zh'] as const) {
      const snap = makePausedSnapshot('r1', null, null);
      const wb = await mountWorkbenchView({
        locale,
        snapshot: snap,
        projectLimits: SAMPLE_LIMITS,
      });
      // The live canvas reads the roles config once for its parallel-workers badge; the limits must not reach the label.
      expect(wb.getRolesConfig.mock.calls.length).toBeLessThanOrEqual(1);

      const html = wb.renderHtml();
      expect(html).toContain(MESSAGES[locale].guided.workbench.pausedBanner);
      expect(html).toContain(MESSAGES[locale].guided.workbench.resumeRun);
      const actions = /<div class="guided-workbench__paused-actions">([\s\S]*?)<\/div>/.exec(html);
      assert(actions, 'Missing paused banner actions');
      expect(actions[1]).toContain(MESSAGES[locale].guided.m3.failed.replan.replace('&', '&amp;'));
      expect(html).not.toContain('data-limit-pause');
      expect(html).not.toContain(locale === 'en' ? 'Limit reached' : '触及上限');

      const overviewHtml = renderToStaticMarkup(
        createElement(RunOverviewPanel, {
          snapshot: snap,
          view: buildLiveRunGraph(snap, locale),
          locale,
          controls: { busy: false, synced: true, changeRun: vi.fn() },
        }),
      );
      expect(overviewHtml).toContain(MESSAGES[locale].guided.relay.overview.resumeRun('r1'));
      expect(overviewHtml).not.toContain('data-field="limit-pause"');

      await act(async () => root?.unmount());
      root = undefined;
      vi.unstubAllGlobals();
    }
  });

  test('BriefingRunBlock renders limit_reached notable and limit waiting item with waiting badge and localized summary', async () => {
    const mod = await loadRunLimits();
    for (const locale of ['en', 'zh'] as const) {
      const reachedMeta: RunLimitReached = {
        limit: 'max_invocations',
        limit_value: 50,
        measured_value: 50,
        unit: 'invocations',
      };
      const expectedNotice = mod.limitPauseNotice(reachedMeta, locale);
      assert(expectedNotice);

      const html = renderToStaticMarkup(
        createElement(BriefingRunBlock, {
          cursorEventId: 1,
          locale,
          onOpenRun: vi.fn(),
          onOpenItem: vi.fn(),
          onMarkRead: vi.fn(),
          run: {
            run_id: 'run-limit-1',
            status: 'PAUSED',
            since: { event_id: 1, at: 1_764_460_800 },
            event_count: 2,
            first_event_id: 2,
            last_event_id: 3,
            first_event_at: 1_764_461_000,
            last_event_at: 1_764_461_200,
            counts: {
              run_completed: 0,
              run_failed: 0,
              run_paused: 1,
              run_resumed: 0,
              milestones_passed: 0,
              milestones_rejected: 0,
              tasks_passed: 1,
              tasks_failed: 0,
              tasks_escalated: 0,
              gate_passed: 0,
              gate_failed: 0,
              decisions_resolved: 0,
              other: 0,
            },
            notable_total: 1,
            notable: [
              {
                event_id: 3,
                type: 'limit_reached',
                kind: 'limit_reached',
                created_at: 1_764_461_200,
                milestone_id: null,
                task_id: null,
                message: 'Run limit reached: max_invocations (50/50 invocations)',
                exit_code: null,
                limit: reachedMeta,
              } as BriefingRunBlockNotable,
            ],
            waiting: [
              {
                id: 'run-limit-1|paused|max_invocations',
                run_id: 'run-limit-1',
                kind: 'paused',
                severity: 'warning',
                title: 'Run limit reached',
                message: 'Run limit reached: max_invocations (50/50 invocations)',
                target: { stage: 'build', milestone_id: null, task_id: null },
                created_at: 1_764_461_200,
                limit: { ...reachedMeta, usage: SAMPLE_USAGE, event_id: 3 },
              } as InboxItem,
            ],
            has_failure: false,
            has_waiting: true,
            target: { stage: 'build' },
          },
        }),
      );

      expect(html).toContain(locale === 'en' ? 'Limit Reached' : '触及上限');
      expect(html).toContain(locale === 'en' ? 'Limit reached' : '触及上限');
      expect(html).toContain('--status-waiting');
      expect(html).toContain(expectedNotice);
      expect(html).not.toContain('--status-failed');
      if (locale === 'zh') {
        expect(html).not.toContain('Run limit reached:');
      }
    }
  });

  test('formatLiveEventMessage localizes limit attention and limits_in_force events in both locales', () => {
    const zhAttn = formatLiveEventMessage('human_attention_required', 'Run limit reached', 'zh', {
      category: 'paused',
      title: 'Run limit reached',
      limit: 'max_invocations',
      limit_value: 3,
      measured_value: 3,
    });
    expect(zhAttn.summary).toContain('暂停');
    expect(zhAttn.summary).not.toContain('Run limit reached');

    const zhInForce = formatLiveEventMessage('limits_in_force', 'Run limits in force', 'zh', {
      max_invocations: 3,
      max_model_minutes: 0,
      max_reported_cost_usd: 0,
    });
    expect(zhInForce.summary).toContain('运行上限');
    expect(zhInForce.summary).toContain('3');
  });
});

type BriefingRunBlockNotable = Parameters<typeof BriefingRunBlock>[0]['run']['notable'][number] & {
  limit?: RunLimitReached;
};
