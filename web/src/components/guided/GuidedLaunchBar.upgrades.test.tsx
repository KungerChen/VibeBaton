import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, describe, expect, test, vi } from 'vitest';
import {
  emptySceneTable, type BatonApiClient, type ModelCatalogResponse, type ProjectResult, type SceneModeResponse,
  type UpgradeReply, type WorkflowRecommendation,
} from '../../api/client';
import { I18nProvider } from '../../i18n';
import { MESSAGES } from '../../i18n/messages';
import { collectElements, propsOf, TestDocument } from '../../testSupport/reactDom';
import { CrossReviewLaunchContext, initialCrossReviewLaunch } from '../inspector/launchWizard';
import type { LaunchRequest } from './GuidedBrainstormStep';
import { GuidedLaunchBar, launchConfirmation, type GuidedLaunchBarProps, type UpgradedSelection } from './GuidedLaunchBar';
import { BUILTIN_MODEL_CATALOG } from './GuidedSetupStep';

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason: unknown) => void;
  const promise = new Promise<T>((ok, fail) => { resolve = ok; reject = fail; });
  return { promise, resolve, reject };
}

function upgrades(): UpgradeReply {
  const price = { input_per_1m: 1, output_per_1m: 2, cached_input_per_1m: 0.5 };
  return { refreshing: false, upgrades: [
    {
      fingerprint: 'model-upgrade:codex_sub:gpt-6.2-sol->gpt-6.3-sol',
      provider: 'codex_sub', from_model: 'gpt-6.2-sol', to_model: 'gpt-6.3-sol',
      from_label: 'GPT-6.2 Sol', to_label: 'GPT-6.3 Sol', availability: 'provider_list',
      price_from: price, price_to: { ...price, output_per_1m: 3 },
      slots: [
        { kind: 'fallback', id: 'bulk_worker:1', from_spec: 'gpt-6.2-sol@high', to_spec: 'gpt-6.3-sol@medium' },
        { kind: 'panelist', id: 'ux_copy', from_spec: 'gpt-6.2-sol@low', to_spec: 'gpt-6.3-sol@low' },
        { kind: 'role', id: 'bulk_worker', from_spec: 'codex_sub:gpt-6.2-sol@max+fast', to_spec: 'codex_sub:gpt-6.3-sol@medium' },
        { kind: 'scene', id: 'backend_core:review:0', from_spec: 'codex_sub:gpt-6.2-sol@high', to_spec: 'codex_sub:gpt-6.3-sol@medium' },
      ],
    },
    {
      fingerprint: 'model-upgrade:codex_sub:gpt-6.2-astra->gpt-6.3-astra',
      provider: 'codex_sub', from_model: 'gpt-6.2-astra', to_model: 'gpt-6.3-astra',
      from_label: 'GPT-6.2 Astra', to_label: 'GPT-6.3 Astra', availability: 'feed',
      price_from: price, price_to: null,
      slots: [{ kind: 'role', id: 'critical_executor', from_spec: 'codex_sub:gpt-6.2-astra', to_spec: 'codex_sub:gpt-6.3-astra' }],
    },
    {
      fingerprint: 'model-upgrade:claude_sub:opus-4.6->opus-4.7',
      provider: 'claude_sub', from_model: 'opus-4.6', to_model: 'opus-4.7',
      from_label: 'Opus 4.6', to_label: 'Opus 4.7', availability: 'provider_list',
      price_from: price, price_to: { ...price },
      slots: [{ kind: 'panelist', id: 'security', from_spec: 'opus-4.6', to_spec: 'opus-4.7' }],
    },
  ] };
}

const m3 = MESSAGES.en.guided.m3;
const copy = m3.launch.upgrades;
const [sol, astra, opus] = upgrades().upgrades;
const workspace = { path: '/repo', generation: 3 };
const catalog = (refreshing: boolean): ModelCatalogResponse => ({
  ...BUILTIN_MODEL_CATALOG,
  cache: { path: '', fetched_at: 1, age_sec: 0, stale: false, refreshing, refresh_interval_hours: 24 },
});

let root: Root;
afterEach(async () => {
  await act(async () => root.unmount());
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

function card() {
  const document = new TestDocument();
  vi.stubGlobal('document', document);
  vi.stubGlobal('window', Object.assign(new EventTarget(), document.defaultView, { localStorage: { getItem: () => 'en' } }));
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  const container = document.createElement('div');
  root = createRoot(container as unknown as HTMLElement);
  const scenes = emptySceneTable();
  scenes.backend_core.review.push(sol.slots[3].from_spec, 'untouched');
  const request: LaunchRequest = {
    rfc_markdown: '# Test', mode: 'panel', preset: null, scenes,
    lineup: {
      customized: false, roles: { bulk_worker: sol.provider, critical_executor: astra.provider },
      model_overrides: { bulk_worker: sol.slots[2].from_spec, critical_executor: astra.slots[0].from_spec },
    },
    panelists: [
      { id: 'ux_copy', perspective: 'UX', provider: sol.provider, model: sol.slots[1].from_spec },
      { id: 'security', perspective: 'Security', provider: opus.provider, model: opus.from_model },
    ],
  };
  const api = {
    queryModelUpgrades: vi.fn<BatonApiClient['queryModelUpgrades']>(async () => upgrades()),
    refreshModelCatalogInBackground: vi.fn<BatonApiClient['refreshModelCatalogInBackground']>(async () => ({ ok: true, started: false })),
    getModelCatalog: vi.fn(async () => catalog(false)),
    applyRoleModelUpgrades: vi.fn<BatonApiClient['applyRoleModelUpgrades']>(async body => ({ changed: body.fingerprints })),
    dismissModelUpgrades: vi.fn<BatonApiClient['dismissModelUpgrades']>(async () => ({ ok: true })),
    updateSceneMode: vi.fn<BatonApiClient['updateSceneMode']>(async ({ state, table }) => ({
      state, customized: true, table: table ?? scenes, eligible: true, usable_models: 4, families: 2,
      min_models: 4, min_families: 2, recommended: { table: scenes, sources: {}, ranking_as_of: null }, adjustments: [], options: [],
    })),
  };
  const dispatch = vi.fn();
  const applied = vi.fn<(selection: UpgradedSelection) => void>();
  const confirm = vi.fn();
  const skipped = new Set<string>();
  const onSkip = vi.fn((ids: readonly string[]) => ids.forEach(id => skipped.add(id)));
  const render = (overrides: Partial<GuidedLaunchBarProps> = {}, current = request, customized = true) => act(async () => {
    const recommendation: WorkflowRecommendation = {
      mode: current.mode, preset: null, size: 'large', lineup: current.lineup,
      reason_code: 'large_panel', explanation_key: 'workflow.large_panel', explanation_codes: [],
      fallback: false, size_changed: false, substitutions: [],
    };
    const confirmation = launchConfirmation(current, BUILTIN_MODEL_CATALOG, recommendation,
      { locale: 'en', copy: m3, inherited: false, budget: 'Balanced', missingSections: [] });
    root.render(<I18nProvider><CrossReviewLaunchContext.Provider value={{
      ...initialCrossReviewLaunch, pendingSnapshot: null, dispatch,
    }}>
      <GuidedLaunchBar recommendation={recommendation} mode={current.mode} panelists={current.panelists}
        lineup={{ ...current.lineup, ready: true, source: 'cli', notes_en: '', notes_zh: '' }}
        providers={[sol.provider, opus.provider]} previousSize={null} showSwitch={false} profiles={[]}
        pending={false} disabled={false} catalog={BUILTIN_MODEL_CATALOG} confirmation={confirmation}
        onLineupChange={vi.fn()} onModeChange={vi.fn()} onSwitch={vi.fn()} onDismissSwitch={vi.fn()} onLaunch={vi.fn()}
        upgradeSession={{ skipped, onSkip }} onUpgradesApplied={applied} onConfirm={confirm}
        upgradeContext={{ client: api, workspace, request: current, sceneMode: { state: 'off', customized, table: scenes, adjustments: [] } }}
        {...overrides} />
    </CrossReviewLaunchContext.Provider></I18nProvider>);
  });
  const button = (name: string) => collectElements(container, el => el.tagName === 'BUTTON' && el.textContent === name)[0];
  const click = (name: string) => act(async () => {
    const control = button(name);
    expect(control, name).toBeDefined();
    expect(propsOf(control).disabled).toBeFalsy();
    control.dispatchEvent(new Event('click', { bubbles: true }));
  });
  const choose = (value: string) => act(async () => {
    const input = collectElements(container, el => el.tagName === 'INPUT' && propsOf(el).value === value)[0];
    (propsOf(input).onChange as (event: unknown) => void)({ currentTarget: { checked: true } });
  });
  return { container, api, request, render, button, click, choose, applied, confirm, dispatch, onSkip };
}

describe('model upgrades on the launch card', () => {
  test('shows all price cases, effort and verification, with a single primary action', async () => {
    const { render, container, button, api, request } = card();
    await render();
    expect(api.queryModelUpgrades).toHaveBeenCalledWith({
      lineup: { roles: request.lineup.roles, model_overrides: request.lineup.model_overrides },
      panelists: request.panelists, scenes: request.scenes,
    });
    const [notice] = collectElements(container, el => propsOf(el)['aria-label'] === copy.title);
    expect(notice.textContent).toMatch(/^[\x20-\x7E]+$/);
    expect(notice.textContent).toContain(' | ');
    for (const text of [copy.title, 'GPT-6.2 Sol -> GPT-6.3 Sol', 'max+fast -> medium', copy.unverified,
      copy.samePrice, copy.noPrice, '1 / 2 / 0.5 -> 1 / 3 / 0.5']) expect(container.textContent).toContain(text);
    for (const action of [copy.all, copy.choose, copy.skip, copy.dismiss]) expect(button(action)).toBeDefined();
    expect(collectElements(container, el => propsOf(el)['data-primary'] === 'true')).toEqual([button(m3.launch.confirm)]);
  });

  test.each([{ savedLaunch: {} }, { locked: true }])('no refresh or query for %o', async props => {
    const { render, api, container } = card();
    await render(props);
    expect(api.refreshModelCatalogInBackground).not.toHaveBeenCalled();
    expect(api.queryModelUpgrades).not.toHaveBeenCalled();
    expect(container.textContent).not.toContain(copy.title);
  });

  test('skip survives reopening in this session only', async () => {
    const { render, click, api, onSkip, container } = card();
    await render();
    await click(copy.skip);
    expect(onSkip).toHaveBeenCalledWith([sol.fingerprint, astra.fingerprint, opus.fingerprint]);
    expect(api.dismissModelUpgrades).not.toHaveBeenCalled();
    await render({ confirmation: null });
    await render();
    expect(container.textContent).not.toContain(copy.title);
    await render({ upgradeSession: { skipped: new Set(), onSkip } });
    expect(container.textContent).toContain(copy.title);
  });

  test('dismissal failure is retryable and never changes the lineup', async () => {
    const { render, click, api, container, applied } = card();
    api.dismissModelUpgrades.mockRejectedValueOnce(new Error('disk'));
    await render();
    await click(copy.dismiss);
    expect(container.textContent).toContain(copy.dismissFailed);
    await click(copy.dismiss);
    expect(api.dismissModelUpgrades).toHaveBeenLastCalledWith({ fingerprints: [sol.fingerprint, astra.fingerprint, opus.fingerprint] });
    expect(container.textContent).not.toContain(copy.title);
    expect(applied).not.toHaveBeenCalled();
  });

  test('writes once in order, then the owner recomputes the card and invalidates cross-review', async () => {
    const { render, button, api, applied, dispatch, request, container } = card();
    const project = deferred<ProjectResult>();
    const scene = deferred<SceneModeResponse>();
    api.applyRoleModelUpgrades.mockReturnValueOnce(project.promise);
    const saved = await api.updateSceneMode({ state: 'off' });
    api.updateSceneMode.mockClear().mockReturnValueOnce(scene.promise);
    await render();
    await act(async () => {
      const replace = propsOf(button(copy.all)).onClick as () => void;
      replace();
      replace();
    });
    expect(api.applyRoleModelUpgrades).toHaveBeenCalledTimes(1);
    expect(api.applyRoleModelUpgrades).toHaveBeenCalledWith({ expected_workspace: workspace, fingerprints: [sol.fingerprint] });
    expect(api.updateSceneMode).not.toHaveBeenCalled();
    await act(async () => project.resolve({ changed: [sol.fingerprint] }));
    expect(api.updateSceneMode).toHaveBeenCalledWith({ state: 'off',
      table: expect.objectContaining({ backend_core: { review: [sol.slots[3].to_spec, 'untouched'], execute: [] } }) });
    expect(applied).not.toHaveBeenCalled();
    await act(async () => scene.resolve({ ...saved, table: api.updateSceneMode.mock.calls[0][0].table! }));
    expect(applied).toHaveBeenCalledTimes(1);
    const next = applied.mock.calls[0][0];
    expect(next.lineup).toEqual({ ...request.lineup, model_overrides: {
      bulk_worker: sol.slots[2].to_spec, critical_executor: astra.slots[0].to_spec,
    } });
    expect(next.panelists?.map(p => p.model)).toEqual([sol.slots[1].to_spec, opus.to_model]);
    expect(next.scenes).toEqual(api.updateSceneMode.mock.calls[0][0].table);
    expect(request.scenes!.backend_core.review[0]).toBe(sol.slots[3].from_spec);
    api.queryModelUpgrades.mockResolvedValue({ upgrades: [], refreshing: false });
    await render({}, { ...request, ...next });
    expect(dispatch).toHaveBeenCalledWith({ type: 'lineupChanged' });
    expect(container.textContent).toContain(sol.to_model);
  });

  test('individual role selection leaves other slots alone and needs no file writes', async () => {
    const { render, click, choose, api, applied, request } = card();
    await render();
    await click(copy.choose);
    await choose(astra.fingerprint);
    await click(copy.apply);
    expect(api.applyRoleModelUpgrades).not.toHaveBeenCalled();
    expect(api.updateSceneMode).not.toHaveBeenCalled();
    expect(applied).toHaveBeenCalledExactlyOnceWith({
      lineup: { ...request.lineup, model_overrides: { ...request.lineup.model_overrides, critical_executor: astra.slots[0].to_spec } },
    });
  });

  test('default scenes change only in the session', async () => {
    const { render, click, api, request, applied } = card();
    await render({}, request, false);
    await click(copy.all);
    expect(api.updateSceneMode).not.toHaveBeenCalled();
    expect(applied.mock.calls[0][0].scenes!.backend_core.review[0]).toBe(sol.slots[3].to_spec);
  });

  test.each(['project', 'scene'])('stops at failed %s write and queries current data on reopen', async stage => {
    const { render, click, api, applied, container } = card();
    if (stage === 'project') api.applyRoleModelUpgrades.mockRejectedValueOnce(new Error('disk'));
    else api.updateSceneMode.mockRejectedValueOnce(new Error('disk'));
    await render();
    await click(copy.all);
    expect(container.textContent).toContain(stage === 'project' ? copy.projectFailed : copy.sceneFailed);
    expect(api.applyRoleModelUpgrades).toHaveBeenCalledTimes(1);
    expect(api.updateSceneMode).toHaveBeenCalledTimes(stage === 'project' ? 0 : 1);
    expect(applied).not.toHaveBeenCalled();
    await render({ confirmation: null });
    api.queryModelUpgrades.mockResolvedValueOnce({ upgrades: [astra], refreshing: false });
    await render();
    expect(api.queryModelUpgrades).toHaveBeenCalledTimes(2);
    await click(copy.all);
    expect(api.applyRoleModelUpgrades).toHaveBeenCalledTimes(1);
    expect(applied).toHaveBeenCalledTimes(1);
  });

  test('retries custom scenes on the same card without resubmitting applied project fingerprints', async () => {
    const { render, click, api, applied, container } = card();
    api.updateSceneMode.mockRejectedValueOnce(new Error('disk'));
    await render();
    await click(copy.all);
    expect(container.textContent).toContain(copy.sceneFailed);
    expect(api.applyRoleModelUpgrades).toHaveBeenCalledTimes(1);
    expect(applied).not.toHaveBeenCalled();

    await click(copy.all);
    expect(api.applyRoleModelUpgrades).toHaveBeenCalledTimes(1);
    expect(api.updateSceneMode).toHaveBeenCalledTimes(2);
    expect(container.textContent).not.toContain(copy.sceneFailed);
    expect(applied).toHaveBeenCalledTimes(1);
    const next = applied.mock.calls[0][0];
    expect(next.lineup?.model_overrides?.bulk_worker).toBe(sol.slots[2].to_spec);
    expect(next.panelists?.[0].model).toBe(sol.slots[1].to_spec);
    expect(next.scenes?.backend_core.review[0]).toBe(sol.slots[3].to_spec);
  });

  test('a skipped project write stops before the custom table or session changes', async () => {
    const { render, click, api, applied, container } = card();
    api.applyRoleModelUpgrades.mockResolvedValueOnce({ changed: [], skipped: 'example' });
    await render();
    await click(copy.all);
    expect(container.textContent).toContain(copy.projectSkipped);
    expect(api.updateSceneMode).not.toHaveBeenCalled();
    expect(applied).not.toHaveBeenCalled();
  });

  test('a failed background refresh cannot prevent querying or starting with a pending query', async () => {
    const { api, render, click, confirm, container } = card();
    const read = deferred<UpgradeReply>();
    api.refreshModelCatalogInBackground.mockRejectedValueOnce(new Error('offline'));
    api.queryModelUpgrades.mockReturnValueOnce(read.promise);
    await render();
    expect(api.queryModelUpgrades).toHaveBeenCalledTimes(1);
    await click(m3.launch.confirm);
    expect(confirm).toHaveBeenCalledTimes(1);
    await render({ savedLaunch: {} });
    await act(async () => read.resolve(upgrades()));
    expect(container.textContent).not.toContain(copy.title);
  });

  test('launch stays available through a slow refresh and failed query', async () => {
    const { api, render, click, confirm, container, applied } = card();
    const refresh = deferred<{ ok: true; started: boolean }>();
    api.refreshModelCatalogInBackground.mockReturnValueOnce(refresh.promise);
    api.queryModelUpgrades.mockRejectedValueOnce(new Error('offline'));
    await render();
    expect(container.textContent).toContain(copy.queryFailed);
    await click(m3.launch.confirm);
    expect(confirm).toHaveBeenCalledTimes(1);
    expect(applied).not.toHaveBeenCalled();
    await act(async () => refresh.reject(new Error('offline')));
  });

  test.each([true, false])('polls serially and rechecks only once (initial refreshing %s)', async refreshing => {
    vi.useFakeTimers();
    const { api, render } = card();
    api.refreshModelCatalogInBackground.mockResolvedValueOnce({ ok: true, started: true });
    api.queryModelUpgrades.mockResolvedValueOnce({ upgrades: [], refreshing })
      .mockResolvedValueOnce({ ...upgrades(), refreshing: true });
    const read = deferred<ModelCatalogResponse>();
    api.getModelCatalog.mockReturnValueOnce(read.promise);
    await render();
    await render();
    await act(async () => { await vi.advanceTimersByTimeAsync(5000); });
    expect(api.getModelCatalog).toHaveBeenCalledTimes(1);
    await act(async () => read.resolve(catalog(true)));
    await act(async () => { await vi.advanceTimersByTimeAsync(5000); });
    expect(api.getModelCatalog).toHaveBeenCalledTimes(2);
    expect(api.queryModelUpgrades).toHaveBeenCalledTimes(2);
    expect(api.refreshModelCatalogInBackground).toHaveBeenCalledTimes(1);
  });

  test('only switching upgrade inputs discards late queries, closing stops polling', async () => {
    vi.useFakeTimers();
    const { api, render, request, container } = card();
    const first = deferred<UpgradeReply>();
    api.queryModelUpgrades.mockReturnValueOnce(first.promise).mockResolvedValueOnce({ upgrades: [astra], refreshing: true });
    await render();
    await render({}, { ...request, rfc_markdown: '# Another' });
    expect(api.queryModelUpgrades).toHaveBeenCalledOnce();
    await render({}, { ...request, lineup: { ...request.lineup,
      model_overrides: { ...request.lineup.model_overrides, bulk_worker: sol.slots[2].to_spec },
    } });
    await act(async () => first.resolve(upgrades()));
    expect(container.textContent).toContain(astra.to_label);
    expect(container.textContent).not.toContain(sol.to_label);
    await render({ confirmation: null });
    await act(async () => { await vi.advanceTimersByTimeAsync(5000); });
    expect(api.getModelCatalog).not.toHaveBeenCalled();
    expect(api.queryModelUpgrades).toHaveBeenCalledTimes(2);
  });

  test('late catalog and project responses cannot continue after closing', async () => {
    vi.useFakeTimers();
    const { api, render, click, applied } = card();
    const project = deferred<ProjectResult>();
    const read = deferred<ModelCatalogResponse>();
    api.queryModelUpgrades.mockResolvedValueOnce({ ...upgrades(), refreshing: true });
    api.getModelCatalog.mockReturnValueOnce(read.promise);
    api.applyRoleModelUpgrades.mockReturnValueOnce(project.promise);
    await render();
    await act(async () => { await vi.advanceTimersByTimeAsync(1000); });
    expect(api.getModelCatalog).toHaveBeenCalledTimes(1);
    await click(copy.all);
    await render({ confirmation: null });
    await act(async () => {
      read.resolve(catalog(false));
      project.resolve({ changed: [sol.fingerprint] });
    });
    expect(api.queryModelUpgrades).toHaveBeenCalledTimes(1);
    expect(api.updateSceneMode).not.toHaveBeenCalled();
    expect(applied).not.toHaveBeenCalled();
  });

  test('toggling primary while a scene write is pending keeps launch locked and commits the saved result', async () => {
    const { api, render, button, click, confirm, applied, request } = card();
    const scene = deferred<SceneModeResponse>();
    const saved = await api.updateSceneMode({ state: 'off', table: request.scenes });
    api.updateSceneMode.mockClear().mockReturnValueOnce(scene.promise);
    await render();
    await click(copy.all);
    expect(api.updateSceneMode).toHaveBeenCalledTimes(1);
    expect(propsOf(button(m3.launch.confirm)).disabled).toBe(true);

    // Simulate opening and closing readiness panel (`primary` false -> true) while scene write is still pending.
    await render({ primary: false });
    await render({ primary: true });
    expect(propsOf(button(m3.launch.confirm)).disabled).toBe(true);
    expect(applied).not.toHaveBeenCalled();

    // Even if primary flips false before resolving, the in-flight upgrade completes and unlocks cleanly once returned.
    await render({ primary: false });
    await act(async () => scene.resolve({ ...saved, state: 'on', table: api.updateSceneMode.mock.calls[0][0].table! }));
    expect(applied).toHaveBeenCalledTimes(1);
    const next = applied.mock.calls[0][0];
    expect(next.scenes?.backend_core.review[0]).toBe(sol.slots[3].to_spec);

    await render({ primary: true }, { ...request, ...next });
    expect(propsOf(button(m3.launch.confirm)).disabled).toBeFalsy();
    await click(m3.launch.confirm);
    expect(confirm).toHaveBeenCalledTimes(1);
  });

  test('fallback-only upgrade does not emit or overwrite scenes refreshed during project write', async () => {
    const { api, render, click, applied, request } = card();
    const fallbackOnly = { ...sol, slots: sol.slots.filter(slot => slot.kind === 'fallback') };
    const project = deferred<ProjectResult>();
    api.queryModelUpgrades.mockResolvedValue({ upgrades: [fallbackOnly], refreshing: false });
    api.applyRoleModelUpgrades.mockReturnValueOnce(project.promise);
    await render();
    await click(copy.all);
    expect(api.applyRoleModelUpgrades).toHaveBeenCalledOnce();
    const refreshed = structuredClone(request.scenes!);
    refreshed.backend_core.review[0] = 'codex_sub:gpt-6.3-sol@high';
    await render({}, { ...request, scenes: refreshed });
    await act(async () => project.resolve({ changed: [fallbackOnly.fingerprint] }));
    expect(api.updateSceneMode).not.toHaveBeenCalled();
    expect(applied).not.toHaveBeenCalled();
  });

  test('async replacement merges onto latest request and skips slots changed while waiting', async () => {
    const { api, render, click, applied, request } = card();
    const project = deferred<ProjectResult>();
    api.applyRoleModelUpgrades.mockReturnValueOnce(project.promise);
    await render({}, request, false);
    await click(copy.all);
    const updatedScenes = structuredClone(request.scenes!);
    updatedScenes.frontend_core.execute.push('codex_sub:refreshed');
    const updated = {
      ...request,
      lineup: {
        ...request.lineup,
        model_overrides: { ...request.lineup.model_overrides, critical_executor: 'codex_sub:manual-executor' },
      },
      panelists: [
        request.panelists![0],
        { ...request.panelists![1], model: 'opus-4.7' },
      ],
      scenes: updatedScenes,
    };
    await render({}, updated, false);
    await act(async () => project.resolve({ changed: [sol.fingerprint] }));
    expect(applied).toHaveBeenCalledExactlyOnceWith({
      lineup: {
        ...updated.lineup,
        model_overrides: {
          bulk_worker: sol.slots[2].to_spec,
          critical_executor: 'codex_sub:manual-executor',
        },
      },
      panelists: [
        { ...request.panelists![0], model: sol.slots[1].to_spec },
        { ...request.panelists![1], model: 'opus-4.7' },
      ],
      scenes: {
        ...updatedScenes,
        backend_core: { review: [sol.slots[3].to_spec, 'untouched'], execute: [] },
      },
    });
  });
});
