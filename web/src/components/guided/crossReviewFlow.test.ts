import { act, createElement, useEffect, type ComponentProps } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, assert, expect, test, vi } from 'vitest';
import { BatonApiClient, type CrossReviewSnapshot, type GuidedLaunchRunRequest, type GuidedSession,
  type GuidedSessionPatch, type GuidedSessionSnapshot, type WorkflowRecommendation } from '../../api/client';
import { checkRfcReadiness } from '../../api/offlineRfc';
import { I18nProvider, LOCALE_STORAGE_KEY } from '../../i18n';
import { MESSAGES, type Locale } from '../../i18n/messages';
import { collectElements, propsOf, resolveControlLabelText, TestDocument, type TestElement } from '../../testSupport/reactDom';
import { phasePreview } from '../../testSupport/phasePreview';
import { BUILTIN_MODEL_CATALOG } from './GuidedSetupStep';
import { GuidedWorkbench } from './GuidedWorkbench';

vi.mock('./GuidedSetupStep', async (load) => ({
  ...await load<typeof import('./GuidedSetupStep')>(),
  GuidedSetupStep: ({ onFirstUseRead, onReadiness }: import('./GuidedSetupStep').GuidedSetupStepProps) => {
    useEffect(() => { onFirstUseRead?.('configured'); }, [onFirstUseRead]);
    useEffect(() => {
      const input = {
        workspace: { path: '/repo', is_git_repo: true, branch: 'main', has_commits: true, has_rfc: false },
        drivers: [],
        scan: { drivers: [], http_api_keys_present: [], scanned_at: 0 },
        recommended: { ...LINEUP, ready: true, source: 'cli' as const, notes_en: '', notes_zh: '' },
      };
      onReadiness?.({ input, checking: false, recheck: async () => input });
    }, [onReadiness]);
    return null;
  },
}));

const { crossReview: copy, m3 } = MESSAGES.en.guided;
const RFC = '# Service status\n\n## Goals\n\nShow the latest health check to operators.\n\n'
  + '## Constraints\n\nKeep the existing health API.\n\n## Non-Goals\n\nAdding login.\n\n'
  + '## Architecture & Deliverables\n\nAdd a status page.\n\n## Verification & Acceptance Criteria\n\n'
  + '1. Show the result and timestamp.\n\n```bash\nnpm test\n```\n';
const PROVIDER = 'gemini_http';
const A = 'gemini-4-carbon';
const B = 'gemini-4-neon';
const C = 'gemini-2.5-pro';
const D = 'gemini-4-hydrogen';
const LINEUP = { roles: { brainstorm_and_final_gate: PROVIDER }, model_overrides: {} };
const SYNTHESIZER = { provider: PROVIDER, model: `${B}@medium` };

function plan(models: readonly string[], plannedCalls: number): CrossReviewSnapshot {
  return {
    seats: models.map((model, index) => ({ id: `seat_${index + 1}`, provider: PROVIDER, model, effort: 'high' })),
    synthesizer: SYNTHESIZER,
    planned_calls: plannedCalls,
  };
}

const TWO = plan([A, A, B], 6);
const THREE = plan([A, B, C], 7);
const CHANGED = plan([A, B, D], 7);

function recommended(snapshot: CrossReviewSnapshot): WorkflowRecommendation {
  return {
    mode: 'panel', preset: null, lineup: LINEUP, size: 'large', reason_code: 'large_panel',
    explanation_key: 'workflow.large_panel', fallback: false, size_changed: null, explanation_codes: [],
    substitutions: [], flow: 'full', panel_blocked: null, panel_synthesizer: snapshot.synthesizer,
    panelists: snapshot.seats.map(({ id, provider, model, effort }) => ({
      id, perspective: `expert-${id}`, provider, model: `${model}@${effort}`,
    })),
  };
}

function initialSession(): GuidedSession {
  return {
    schema_version: 1, active_stage: 'blueprint', workspace_path: '/repo', active_run_id: null,
    brainstorm: {
      messages: [], checklist: [], latest_rfc_draft: '', selected_l0_model: null, has_online_draft: false,
      guided_entry: 'paste', guided_pasted_rfc: RFC,
    },
    workflow: { mode: 'panel', lineup: LINEUP, preset: null, panel_enabled: true, launch_request_id: null },
    open_human_gate: null, open_drawer: null,
  };
}

function mergeSelection(base: Record<string, string>, patch?: Record<string, string | null>): Record<string, string> {
  if (patch && Object.keys(patch).length === 0) return {};
  return Object.fromEntries(Object.entries({ ...base, ...patch }).filter((entry): entry is [string, string] => entry[1] !== null));
}

let root: Root | undefined;
async function unmount() {
  await act(async () => { root?.unmount(); });
  root = undefined;
}

afterEach(async () => {
  await unmount();
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

async function dispatch(target: TestElement, event: Event) {
  await act(async () => { target.dispatchEvent(event); });
}

function click(target: TestElement) {
  return dispatch(target, new Event('click', { bubbles: true, cancelable: true }));
}

function expectDisplayedPlan(dialog: TestElement | undefined, snapshot: CrossReviewSnapshot) {
  assert(dialog);
  expect(dialog.textContent).toContain(copy.plannedCallsChange(4, snapshot.planned_calls));
  const seats = collectElements(dialog, (el) => el.hasAttribute('data-cross-review-seat'));
  expect(seats.map((el) => [el.getAttribute('data-cross-review-seat'), el.getAttribute('title')]))
    .toEqual(snapshot.seats.map(({ id, provider, model, effort }) => [id, `${provider}:${model}@${effort}`]));
  expect(collectElements(dialog, (el) => el.hasAttribute('data-cross-review-synthesizer'))[0]?.getAttribute('title'))
    .toBe(`${snapshot.synthesizer.provider}:${snapshot.synthesizer.model}`);
}

async function change(target: TestElement, selection: { value: string } | { checked: boolean }) {
  const onChange = propsOf(target).onChange as (event: { currentTarget: typeof selection }) => void;
  assert(onChange);
  await act(async () => { onChange({ currentTarget: selection }); });
}

async function mount(snapshot: CrossReviewSnapshot, saved = initialSession(), workspace?: GuidedSessionSnapshot['workspace'],
  locale: Locale = 'en') {
  const { crossReview: dialogCopy, m3: actionCopy } = MESSAGES[locale].guided;
  const doc = new TestDocument();
  vi.stubGlobal('document', doc);
  vi.stubGlobal('window', {
    ...doc.defaultView,
    addEventListener() {}, removeEventListener() {},
    matchMedia: () => ({ matches: true }),
    localStorage: { getItem: (key: string) => key === LOCALE_STORAGE_KEY ? locale : null, setItem: vi.fn() },
  });
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] });

  let session = structuredClone(saved);
  const pendingAtStart: unknown[] = [];
  const start = vi.fn((_request: GuidedLaunchRunRequest) => Response.json({
    run_id: 'run-1', daemon_pid: 42, status: 'STARTED',
  }, { status: 201 }));
  const fetch = (url: RequestInfo | URL, init?: RequestInit) => {
    if (url === '/api/runs/start') {
      pendingAtStart.push(session.workflow.guided_pending_launch);
      return Promise.resolve(start(JSON.parse(String(init?.body))));
    }
    throw new Error(`Unexpected request to ${String(url)}`);
  };
  const client = new BatonApiClient('', fetch);
  client.mode = 'local';
  const query = vi.spyOn(client, 'queryModelUpgrades').mockResolvedValue({ refreshing: false, upgrades: [] });
  vi.spyOn(client, 'refreshModelCatalogInBackground').mockResolvedValue({ ok: true, started: false });
  const startRun = vi.spyOn(client, 'startRun');
  vi.spyOn(client, 'getGuidedSession').mockImplementation(async () => structuredClone({ ...session, workspace }));
  if (workspace) {
    vi.spyOn(client, 'withRunWorkspace').mockReturnValue(client);
    vi.spyOn(client, 'previewUnattended').mockResolvedValue(phasePreview(workspace, false, 'legacy'));
  }
  vi.spyOn(client, 'saveGuidedSession').mockImplementation(async (patch: GuidedSessionPatch) => {
    const { lineup: update, ...workflow } = patch.workflow ?? {};
    session = {
      ...session,
      brainstorm: { ...session.brainstorm, ...patch.brainstorm },
      workflow: {
        ...session.workflow, ...workflow,
        lineup: {
          ...session.workflow.lineup, ...update,
          roles: mergeSelection(session.workflow.lineup.roles, update?.roles),
          model_overrides: mergeSelection(session.workflow.lineup.model_overrides, update?.model_overrides),
        },
      },
    };
    return structuredClone(session);
  });
  vi.spyOn(client, 'getWorkspaceInfo').mockResolvedValue({
    path: '/repo', is_git_repo: true, branch: 'main', has_commits: true, has_rfc: false,
  });
  vi.spyOn(client, 'getModelCatalog').mockResolvedValue({ ...BUILTIN_MODEL_CATALOG, cache: {
    path: '', fetched_at: null, age_sec: null, stale: false, refresh_interval_hours: 24,
  } });
  vi.spyOn(client, 'getLineupProfiles').mockResolvedValue({ profiles: [], last_used: {
    ...LINEUP, profile_id: null, profile_name: null, updated_at: 1,
  } });
  vi.spyOn(client, 'getL0Models').mockResolvedValue({
    models: [A, B, C, D].map((model) => ({ provider: PROVIDER, model, label: model, effort: 'high', spec: `${PROVIDER}:${model}@high` })),
    auto_selected: null,
  });
  vi.spyOn(client, 'getRolesConfig').mockResolvedValue({
    budget_profile: 'balanced', config_path: '', providers: {}, roles: {}, model_catalog: [],
    limits: { max_invocations: 20, max_model_minutes: 0, max_reported_cost_usd: 0 },
  });
  const readiness = checkRfcReadiness(RFC);
  expect(readiness.safe_for_overnight).toBe(true);
  vi.spyOn(client, 'checkRfc').mockResolvedValue(readiness);
  vi.spyOn(client, 'recommendBlueprint').mockResolvedValue({ readiness, recommendation: recommended(snapshot) });
  vi.spyOn(client, 'saveLastUsedLineup').mockResolvedValue({ profiles: [], last_used: null });
  vi.spyOn(client, 'proposeBindings').mockResolvedValue({
    status: 'no_criteria', commands: [], criteria: [], bindings: [], model: null, error: null,
  });

  const container = doc.createElement('div');
  doc.body.appendChild(container);
  root = createRoot(container as unknown as HTMLElement);
  const props: ComponentProps<typeof GuidedWorkbench> = {
    client, apiMode: 'local', locale, liveSnapshot: null, onFollowRun: vi.fn(),
  };
  await act(async () => {
    root!.render(createElement(I18nProvider, null, createElement(GuidedWorkbench, props)));
  });
  const settle = () => act(async () => { await vi.advanceTimersByTimeAsync(500); });
  await settle();

  const find = (predicate: (element: TestElement) => boolean) => collectElements(container, predicate)[0];
  const control = (label: string) => find((el) => el.getAttribute('role') === 'switch'
    && resolveControlLabelText(el, container).includes(label));
  const required = (element: TestElement | undefined, label: string) => { assert(element, label); return element; };
  const trigger = () => required(control(dialogCopy.switchLabel), 'cross-review switch');
  const dialog = () => find((el) => el.tagName === 'DIALOG' && el.open);
  const button = (label: string) => required(find((el) => el.tagName === 'BUTTON' && el.textContent === label), label);
  const confirm = () => click(button(dialogCopy.confirmEnable));
  const launch = async () => {
    await click(button(actionCopy.launch.action));
    expect(dialog()).toBeDefined();
    await click(button(actionCopy.launch.confirm));
  };
  return { query, container, doc, find, trigger, control, dialog, button, confirm, launch, settle, start, startRun, pendingAtStart,
    saved: () => structuredClone(session) };
}

test('one canonical model disables the switch and describes why', async () => {
  const workbench = await mount(plan([A, A, A], 5));
  const trigger = workbench.trigger();
  expect(propsOf(trigger).disabled).toBe(true);
  expect(trigger.getAttribute('aria-checked')).toBe('false');
  const reason = workbench.find((el) => el.getAttribute('id') === trigger.getAttribute('aria-describedby'));
  expect(reason?.textContent).toBe(copy.ineligibleReasons.single_model);
  await click(trigger);
  expect(workbench.dialog()).toBeUndefined();
  expect(workbench.startRun).not.toHaveBeenCalled();
});

test.each([TWO, THREE])('shows 4 -> $planned_calls and starts with the snapshot the user confirmed', async (snapshot) => {
  const workbench = await mount(snapshot);
  await click(workbench.trigger());
  expect(workbench.trigger().getAttribute('aria-checked')).toBe('false');
  expectDisplayedPlan(workbench.dialog(), snapshot);
  expect(workbench.dialog()?.textContent).toContain(MESSAGES.en.guided.limits.value.max_invocations(20));

  await workbench.confirm();
  expect(workbench.trigger().getAttribute('aria-checked')).toBe('true');
  expect(workbench.startRun).not.toHaveBeenCalled();
  await workbench.launch();
  expect(workbench.start).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({
    mode: 'panel', cross_review: true, cross_review_snapshot: snapshot,
  }));
  expect(JSON.parse(String(workbench.pendingAtStart[0]))).toEqual(workbench.start.mock.calls[0][0]);
  expect(workbench.start.mock.calls[0][0]).not.toHaveProperty('panelists');
});

test.each(['Cancel', 'Escape', 'overlay'] as const)('%s keeps the switch off and returns focus', async (route) => {
  const workbench = await mount(TWO);
  const trigger = workbench.trigger();
  trigger.focus();
  await click(trigger);
  expect(trigger.getAttribute('aria-checked')).toBe('false');
  const dialog = workbench.dialog();
  assert(dialog);
  const cancel = workbench.button(copy.cancel);
  cancel.focus();
  if (route === 'Cancel') await click(cancel);
  if (route === 'Escape') await dispatch(dialog, Object.assign(new Event('keydown', { bubbles: true, cancelable: true }), { key: 'Escape' }));
  if (route === 'overlay') await click(dialog);
  expect(workbench.dialog()).toBeUndefined();
  expect(trigger.getAttribute('aria-checked')).toBe('false');
  expect(workbench.doc.activeElement === trigger, 'focus returns to switch').toBe(true);
  expect(workbench.startRun).not.toHaveBeenCalled();
});

test('editing a specialist after confirmation clears consent, including the start payload', async () => {
  const workbench = await mount(THREE);
  await click(workbench.trigger());
  await workbench.confirm();
  const editor = workbench.find((el) => el.className.includes('guided-launch-bar__panel-editor'));
  assert(editor);
  const thirdSeat = collectElements(editor, (el) => el.tagName === 'FIELDSET')[2];
  const picker = collectElements(thirdSeat, (el) =>
    el.tagName === 'BUTTON' && el.getAttribute('aria-haspopup') === 'listbox')[0];
  assert(picker, 'model picker');
  await click(picker);
  const option = collectElements(workbench.doc.body, (el) => el.getAttribute('data-model-picker-option') === D)[0];
  assert(option, 'model option');
  await click(option);
  expect(workbench.trigger().getAttribute('aria-checked')).toBe('false');
  await workbench.launch();
  expect(workbench.startRun).toHaveBeenCalledOnce();
  const [payload] = workbench.start.mock.calls[0];
  expect(payload.panelists?.[2].model).toMatch(D);
  expect(payload).not.toHaveProperty('cross_review');
  expect(payload).not.toHaveProperty('cross_review_snapshot');
});

test('editing the run lineup resets consent even when the expert seats stay the same', async () => {
  const workbench = await mount(THREE);
  await click(workbench.trigger());
  await workbench.confirm();
  const editor = workbench.find((el) => el.tagName === 'DETAILS' && el.className === 'guided-launch-bar__drawer');
  assert(editor);
  const model = collectElements(editor, (el) => el.tagName === 'SELECT')[1];
  await change(model, { value: B });
  expect(workbench.trigger().getAttribute('aria-checked')).toBe('false');
  expect(workbench.startRun).not.toHaveBeenCalled();
});

test('changing modes hides the switch outside panel mode and clears earlier consent', async () => {
  const workbench = await mount(THREE);
  await click(workbench.trigger());
  await workbench.confirm();
  const panelMode = workbench.control(m3.recommendation.panel);
  assert(panelMode);
  await change(panelMode, { checked: false });
  expect(workbench.control(copy.switchLabel)).toBeUndefined();
  await change(panelMode, { checked: true });
  expect(workbench.trigger().getAttribute('aria-checked')).toBe('false');
  expect(workbench.startRun).not.toHaveBeenCalled();
});

test.each([
  { scenario: 'A/A/B to A/B/C', prior: TWO, updated: THREE },
  { scenario: 'A/B/C to A/B/D', prior: THREE, updated: CHANGED },
])('$scenario requires consent to the server plan before any further start', async ({ prior, updated }) => {
  const workbench = await mount(prior);
  workbench.start.mockReturnValueOnce(Response.json({ code: 'plan_changed', snapshot: updated }, { status: 409 }));
  await click(workbench.trigger());
  await workbench.confirm();
  await workbench.launch();

  const [first] = workbench.start.mock.calls[0];
  expect(first.cross_review_snapshot).toEqual(prior);
  expect(workbench.saved().workflow.guided_pending_launch).toBeNull();
  expect(workbench.trigger().getAttribute('aria-checked')).toBe('false');
  expect(workbench.container.textContent).toContain(copy.planChanged);
  expectDisplayedPlan(workbench.dialog(), updated);
  expect(workbench.startRun).toHaveBeenCalledOnce();

  await click(workbench.button(copy.cancel));
  expect(workbench.dialog()).toBeUndefined();
  const launch = workbench.button(m3.launch.action);
  expect(propsOf(launch).disabled).toBe(true);
  await click(launch);
  await workbench.settle();
  expect(workbench.startRun).toHaveBeenCalledOnce();

  await click(workbench.trigger());
  expectDisplayedPlan(workbench.dialog(), updated);
  await workbench.confirm();
  expect(workbench.startRun).toHaveBeenCalledOnce();
  await workbench.launch();
  expect(workbench.startRun).toHaveBeenCalledTimes(2);
  expect(workbench.start.mock.calls[1][0]).toEqual({ ...first, cross_review_snapshot: updated });
});

test('upgrades use the reconfirmed server seats and preserve untouched experts when consent resets', async () => {
  const workbench = await mount(THREE, initialSession(), { path: '/repo', generation: 1 });
  workbench.start.mockReturnValueOnce(Response.json({ code: 'plan_changed', snapshot: CHANGED }, { status: 409 }));
  await click(workbench.trigger());
  await workbench.confirm();
  await workbench.launch();
  await workbench.confirm();

  const successor = 'gemini-4.1-carbon';
  workbench.query.mockResolvedValueOnce({ refreshing: false, upgrades: [{
    fingerprint: `model-upgrade:${PROVIDER}:${A}->${successor}`, provider: PROVIDER,
    from_model: A, to_model: successor, from_label: A, to_label: successor,
    availability: 'provider_list', price_from: null, price_to: null,
    slots: [{ kind: 'panelist', id: 'seat_1', from_spec: `${A}@high`, to_spec: `${successor}@high` }],
  }] });
  await click(workbench.button(m3.launch.action));
  expect(workbench.query.mock.calls.at(-1)?.[0].panelists).toEqual(recommended(CHANGED).panelists);
  await click(workbench.button(m3.launch.upgrades.all));
  expect(workbench.trigger().getAttribute('aria-checked')).toBe('false');
  await click(workbench.trigger());
  expectDisplayedPlan(workbench.dialog(), plan([successor, B, D], 7));
  expect(workbench.startRun).toHaveBeenCalledOnce();
});

test('upgrading a plan_changed seat back to the initial recommendation clears consent and updates launch', async () => {
  const workbench = await mount(THREE, initialSession(), { path: '/repo', generation: 1 });
  workbench.start.mockReturnValueOnce(Response.json({ code: 'plan_changed', snapshot: CHANGED }, { status: 409 }));
  await click(workbench.trigger());
  await workbench.confirm();
  await workbench.launch();
  await workbench.confirm();

  workbench.query.mockResolvedValueOnce({ refreshing: false, upgrades: [{
    fingerprint: `model-upgrade:${PROVIDER}:${D}->${C}`, provider: PROVIDER,
    from_model: D, to_model: C, from_label: D, to_label: C,
    availability: 'provider_list', price_from: null, price_to: null,
    slots: [{ kind: 'panelist', id: 'seat_3', from_spec: `${D}@high`, to_spec: `${C}@high` }],
  }] });
  await click(workbench.button(m3.launch.action));
  expect(workbench.query.mock.calls.at(-1)?.[0].panelists).toEqual(recommended(CHANGED).panelists);
  await click(workbench.button(m3.launch.upgrades.all));

  expect(workbench.trigger().getAttribute('aria-checked')).toBe('false');
  await click(workbench.trigger());
  expectDisplayedPlan(workbench.dialog(), THREE);
  await workbench.confirm();
  await click(workbench.button(m3.launch.confirm));

  expect(workbench.startRun).toHaveBeenCalledTimes(2);
  expect(workbench.start.mock.calls[1][0]).toEqual(expect.objectContaining({
    panelists: recommended(THREE).panelists,
    cross_review: true,
    cross_review_snapshot: THREE,
  }));
});

test('role-only upgrade preserves confirmed plan_changed seats when resetting cross-review', async () => {
  const workbench = await mount(THREE, initialSession(), { path: '/repo', generation: 1 });
  workbench.start.mockReturnValueOnce(Response.json({ code: 'plan_changed', snapshot: CHANGED }, { status: 409 }));
  await click(workbench.trigger());
  await workbench.confirm();
  await workbench.launch();
  await workbench.confirm();

  const upgradedRoleSpec = `${PROVIDER}:gemini-4.1-carbon`;
  workbench.query.mockResolvedValueOnce({ refreshing: false, upgrades: [{
    fingerprint: `model-upgrade:${PROVIDER}:${A}->gemini-4.1-carbon`, provider: PROVIDER,
    from_model: A, to_model: 'gemini-4.1-carbon', from_label: A, to_label: 'gemini-4.1-carbon',
    availability: 'provider_list', price_from: null, price_to: null,
    slots: [{ kind: 'role', id: 'brainstorm_and_final_gate', from_spec: `${PROVIDER}:${A}`, to_spec: upgradedRoleSpec }],
  }] });
  await click(workbench.button(m3.launch.action));
  await click(workbench.button(m3.launch.upgrades.all));

  expect(workbench.trigger().getAttribute('aria-checked')).toBe('false');
  expect(workbench.query.mock.calls.at(-1)?.[0].panelists).toEqual(recommended(CHANGED).panelists);
  await click(workbench.trigger());
  expectDisplayedPlan(workbench.dialog(), CHANGED);
  await workbench.confirm();
  await click(workbench.button(m3.launch.confirm));

  expect(workbench.startRun).toHaveBeenCalledTimes(2);
  expect(workbench.start.mock.calls[1][0]).toEqual(expect.objectContaining({
    lineup: expect.objectContaining({
      model_overrides: expect.objectContaining({ brainstorm_and_final_gate: upgradedRoleSpec }),
    }),
    panelists: recommended(CHANGED).panelists,
    cross_review: true,
    cross_review_snapshot: CHANGED,
  }));
});

test('cancelling the launch confirmation keeps cross-review consent and reopening starts the same request', async () => {
  const workbench = await mount(TWO);
  await click(workbench.trigger());
  await workbench.confirm();
  expect(workbench.trigger().getAttribute('aria-checked')).toBe('true');
  await click(workbench.button(m3.launch.action));
  const confirmation = workbench.dialog();
  assert(confirmation);
  expect(confirmation.textContent).toContain(m3.launch.confirmTitle);
  expect(confirmation.textContent).toContain(m3.launch.confirm);
  await click(workbench.button(m3.launch.back));
  expect(workbench.dialog()).toBeUndefined();
  expect(workbench.trigger().getAttribute('aria-checked')).toBe('true');
  expect(propsOf(workbench.button(m3.launch.action)).disabled).toBe(false);
  expect(workbench.startRun).not.toHaveBeenCalled();
  await workbench.launch();
  expect(workbench.startRun).toHaveBeenCalledOnce();
  expect(workbench.start).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({
    mode: 'panel', cross_review: true, cross_review_snapshot: TWO,
  }));
  expect(JSON.parse(String(workbench.pendingAtStart[0]))).toEqual(workbench.start.mock.calls[0][0]);
});

test('server ineligibility disables cross-review and explains the refusal', async () => {
  const workbench = await mount(TWO);
  workbench.start.mockReturnValueOnce(Response.json({ code: 'ineligible', snapshot: null }, { status: 409 }));
  await click(workbench.trigger());
  await workbench.confirm();
  await workbench.launch();
  expect(workbench.trigger().getAttribute('aria-checked')).toBe('false');
  expect(propsOf(workbench.trigger()).disabled).toBe(true);
  expect(workbench.container.textContent).toContain(copy.ineligibleReasons.ineligible);
  expect(workbench.dialog()).toBeUndefined();
  expect(workbench.saved().workflow.guided_pending_launch).toBeNull();
  expect(workbench.startRun).toHaveBeenCalledOnce();
});

test('an uncertain start replays the exact confirmed payload after changing the UI language', async () => {
  const workbench = await mount(TWO);
  workbench.start.mockReturnValueOnce(Response.json({ error: 'Request timed out' }, { status: 408 }));
  await click(workbench.trigger());
  await workbench.confirm();
  await workbench.launch();
  const saved = workbench.saved();
  const [first] = workbench.start.mock.calls[0];
  expect(JSON.parse(String(saved.workflow.guided_pending_launch))).toEqual(first);
  await unmount();

  expect(first.locale).toBe('en');
  const reloaded = await mount(THREE, saved, undefined, 'zh');
  expect(reloaded.doc.documentElement).toMatchObject({ lang: 'zh' });
  expect(reloaded.trigger().getAttribute('aria-checked')).toBe('true');
  expect(propsOf(reloaded.trigger()).disabled).toBe(true);
  await reloaded.launch();
  expect(reloaded.start).toHaveBeenCalledExactlyOnceWith(first);
});
