import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, describe, expect, test, vi } from 'vitest';
import {
  ApiError, emptySceneTable, type BatonApiClient, type ModelCatalogResponse, type ProjectResult, type SceneModeResponse,
  type UpgradeReply, type UpgradeSlot, type WorkflowRecommendation,
} from '../../api/client';
import { I18nProvider } from '../../i18n';
import { MESSAGES } from '../../i18n/messages';
import { collectElements, deferred, propsOf, stubTestDom } from '../../testSupport/reactDom';
import { CrossReviewLaunchContext, initialCrossReviewLaunch } from '../inspector/launchWizard';
import type { LaunchRequest } from './GuidedBrainstormStep';
import { GuidedLaunchBar, launchConfirmation, type GuidedLaunchBarProps, type UpgradedSelection } from './GuidedLaunchBar';
import { BUILTIN_MODEL_CATALOG } from './GuidedSetupStep';

const { readFileSync } = await vi.importActual<{ readFileSync(path: URL, encoding: 'utf8'): string }>('node:fs');

const SLOTS = {
  runRole: {
    kind: 'role', id: 'bulk_worker', from_spec: 'codex_sub:gpt-6.2-sol@max+fast',
    to_spec: 'codex_sub:gpt-6.3-sol@medium', scope: 'run_only', slot_id: 'slot-run-role',
    original_fingerprint: 'fp-run-role',
  }, runPanelist: {
    kind: 'panelist', id: 'ux_copy', from_spec: 'gpt-6.2-sol@low',
    to_spec: 'gpt-6.3-sol@low', scope: 'run_only', slot_id: 'slot-run-panelist',
    original_fingerprint: 'fp-run-panelist',
  }, runScene: {
    kind: 'scene', id: 'backend_core:review:0', from_spec: 'codex_sub:gpt-6.2-sol@high',
    to_spec: 'codex_sub:gpt-6.3-sol@medium', scope: 'run_only', slot_id: 'slot-run-scene',
    original_fingerprint: 'fp-run-scene',
  }, fallback: {
    kind: 'fallback', id: 'bulk_worker:1', from_spec: 'gpt-6.2-sol@high',
    to_spec: 'gpt-6.3-sol@medium', scope: 'project_fallback', slot_id: 'slot-fallback',
    original_fingerprint: 'fp-fallback',
  }, projectRole: {
    kind: 'role', id: 'bulk_worker', from_spec: 'codex_sub:gpt-6.2-sol@max+fast',
    to_spec: 'codex_sub:gpt-6.3-sol@medium', scope: 'project_role', slot_id: 'slot-project-role',
    original_fingerprint: 'fp-project-role',
  }, deviceScene: {
    kind: 'scene', id: 'backend_core:review:0', from_spec: 'codex_sub:gpt-6.2-sol@high',
    to_spec: 'codex_sub:gpt-6.3-sol@medium', scope: 'device_scene', slot_id: 'slot-device-scene',
    original_fingerprint: 'fp-device-scene',
  },
} satisfies Record<string, UpgradeSlot>;

const PERSISTENT_IDS = [SLOTS.fallback.slot_id!, SLOTS.projectRole.slot_id!, SLOTS.deviceScene.slot_id!];

function upgrades(): UpgradeReply {
  const price = { input_per_1m: 1, output_per_1m: 2, cached_input_per_1m: 0.5 };
  return { refreshing: false, upgrades: [
    {
      fingerprint: 'model-upgrade:codex_sub:gpt-6.2-sol->gpt-6.3-sol',
      provider: 'codex_sub', from_model: 'gpt-6.2-sol', to_model: 'gpt-6.3-sol',
      from_label: 'GPT-6.2 Sol', to_label: 'GPT-6.3 Sol', availability: 'provider_list',
      price_from: price, price_to: { ...price, output_per_1m: 3 },
      slots: [SLOTS.runRole, SLOTS.runPanelist, SLOTS.runScene, SLOTS.fallback, SLOTS.projectRole, SLOTS.deviceScene],
    },
    {
      fingerprint: 'model-upgrade:codex_sub:gpt-6.2-astra->gpt-6.3-astra',
      provider: 'codex_sub', from_model: 'gpt-6.2-astra', to_model: 'gpt-6.3-astra',
      from_label: 'GPT-6.2 Astra', to_label: 'GPT-6.3 Astra', availability: 'feed', price_from: price, price_to: null,
      slots: [{
        kind: 'role', id: 'critical_executor', from_spec: 'codex_sub:gpt-6.2-astra',
        to_spec: 'codex_sub:gpt-6.3-astra', scope: 'run_only', slot_id: 'slot-astra-role',
        original_fingerprint: 'fp-astra-role',
      }],
    },
    {
      fingerprint: 'model-upgrade:claude_sub:opus-4.6->opus-4.7',
      provider: 'claude_sub', from_model: 'opus-4.6', to_model: 'opus-4.7',
      from_label: 'Opus 4.6', to_label: 'Opus 4.7', availability: 'provider_list',
      price_from: price, price_to: { ...price }, slots: [{
        kind: 'panelist', id: 'security', from_spec: 'opus-4.6', to_spec: 'opus-4.7',
        scope: 'run_only', slot_id: 'slot-opus-panelist', original_fingerprint: 'fp-opus-panelist',
      }],
    },
  ] };
}

const m3 = MESSAGES.en.guided.m3;
const launchCopy = m3.launch;
const copy = launchCopy.upgrades;
const [sol, astra, opus] = upgrades().upgrades;
const workspace = { path: '/repo', generation: 3 };
const catalog = (refreshing: boolean): ModelCatalogResponse => ({
  ...BUILTIN_MODEL_CATALOG,
  cache: { path: '', fetched_at: 1, age_sec: 0, stale: false, refreshing, refresh_interval_hours: 24 },
});

let root: Root;
afterEach(async () => { await act(async () => root.unmount()); vi.useRealTimers(); vi.unstubAllGlobals(); });

function card() {
  const { container, root: mounted } = stubTestDom(createRoot, { locale: 'en', stubGlobal: vi.stubGlobal });
  root = mounted as unknown as Root;
  const scenes = emptySceneTable();
  scenes.backend_core.review.push(SLOTS.deviceScene.from_spec, 'untouched');
  const request: LaunchRequest = {
    rfc_markdown: '# Test', mode: 'panel', preset: null, scenes, lineup: {
      customized: false, roles: { bulk_worker: sol.provider, critical_executor: astra.provider },
      model_overrides: { bulk_worker: SLOTS.runRole.from_spec, critical_executor: astra.slots[0].from_spec },
    }, panelists: [
      { id: 'ux_copy', perspective: 'UX', provider: sol.provider, model: SLOTS.runPanelist.from_spec },
      { id: 'security', perspective: 'Security', provider: opus.provider, model: opus.from_model },
    ],
  };
  const api = {
    queryModelUpgrades: vi.fn<BatonApiClient['queryModelUpgrades']>(async () => upgrades()),
    refreshModelCatalogInBackground: vi.fn<BatonApiClient['refreshModelCatalogInBackground']>(async () => ({ ok: true, started: false })),
    getModelCatalog: vi.fn(async () => catalog(false)),
    applyRoleModelUpgrades: vi.fn<BatonApiClient['applyRoleModelUpgrades']>(async body => {
      if ('fingerprints' in body) return { changed: body.fingerprints };
      return { changed: [], results: body.selected_slot_ids.map(slot_id => ({ slot_id, status: 'applied' as const })) };
    }), dismissModelUpgrades: vi.fn<BatonApiClient['dismissModelUpgrades']>(async () => ({ ok: true })),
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
  const render = (overrides: Partial<GuidedLaunchBarProps> = {}, current = request, customized = true,
    workspaceOption: { workspace?: typeof workspace | null } = {}) => act(async () => {
    const recommendation: WorkflowRecommendation = {
      mode: current.mode, preset: null, size: 'large', lineup: current.lineup,
      reason_code: 'large_panel', explanation_key: 'workflow.large_panel', explanation_codes: [], fallback: false,
      size_changed: false, substitutions: [],
    };
    const confirmation = launchConfirmation(current, BUILTIN_MODEL_CATALOG, recommendation,
      { locale: 'en', copy: m3, inherited: false, budget: 'Balanced', missingSections: [] });
    const currentWorkspace = 'workspace' in workspaceOption ? workspaceOption.workspace : workspace;
    root.render(<I18nProvider><CrossReviewLaunchContext.Provider value={{
      ...initialCrossReviewLaunch, pendingSnapshot: null, dispatch,
    }}>
      <GuidedLaunchBar recommendation={recommendation} mode={current.mode} panelists={current.panelists}
        lineup={{ ...current.lineup, ready: true, source: 'cli', notes_en: '', notes_zh: '' }}
        providers={[sol.provider, opus.provider]} previousSize={null} showSwitch={false} profiles={[]}
        pending={false} disabled={false} catalog={BUILTIN_MODEL_CATALOG} confirmation={confirmation}
        onLineupChange={vi.fn()} onModeChange={vi.fn()} onSwitch={vi.fn()} onDismissSwitch={vi.fn()} onLaunch={vi.fn()}
        upgradeSession={{ skipped, onSkip }} onUpgradesApplied={applied} onConfirm={confirm}
        upgradeContext={{ client: api, workspace: currentWorkspace as typeof workspace, request: current,
          sceneMode: { state: 'off', customized, table: scenes, adjustments: [] } }}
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
  const checkbox = (value: string) => collectElements(container, el =>
    el.tagName === 'INPUT' && propsOf(el).value === value)[0];
  const choose = (value: string) => act(async () => {
    const input = checkbox(value);
    expect(input, `checkbox ${value}`).toBeDefined();
    (propsOf(input).onChange as (event: unknown) => void)({ currentTarget: { checked: true } });
  });
  const slot = (id: string) => collectElements(container, el => el.getAttribute('data-upgrade-slot') === id)[0];
  return { container, api, request, render, button, click, checkbox, choose, slot, applied, confirm, dispatch, onSkip };
}

describe('model upgrades on the launch card', () => {
  test('shows all price cases, effort, verification, scope and slot values with a single primary action', async () => {
    const { render, container, button, api, request } = card();
    await render();
    expect(api.queryModelUpgrades).toHaveBeenCalledWith({
      lineup: { roles: request.lineup.roles, model_overrides: request.lineup.model_overrides },
      panelists: request.panelists, scenes: request.scenes, expected_workspace: workspace,
    });
    const [notice] = collectElements(container, el => propsOf(el)['aria-label'] === copy.title);
    const [dialog] = collectElements(container, el => el.tagName === 'DIALOG' && el.open);
    expect(dialog.contains(notice)).toBe(true);
    expect(notice.textContent).toMatch(/^[\x20-\x7E]+$/);
    expect(notice.textContent).toContain(' | ');
    for (const text of [copy.title, 'GPT-6.2 Sol -> GPT-6.3 Sol', 'max+fast -> medium', copy.unverified,
      copy.samePrice, copy.noPrice, '1 / 2 / 0.5 -> 1 / 3 / 0.5',
      SLOTS.runRole.from_spec, SLOTS.runRole.to_spec, SLOTS.fallback.from_spec, SLOTS.projectRole.from_spec,
      SLOTS.deviceScene.from_spec]) expect(container.textContent).toContain(text);
    for (const [scope, label] of [
      ['run_only', copy.scopeRunOnly], ['project_role', copy.scopeProjectRole],
      ['project_fallback', copy.scopeProjectFallback], ['device_scene', copy.scopeDeviceScene],
    ] as const) {
      expect(collectElements(container, el => el.getAttribute('data-upgrade-scope') === scope).length).toBeGreaterThan(0);
      expect(container.textContent).toContain(label);
    }
    for (const action of [copy.all, copy.choose, copy.apply, copy.skip, copy.dismiss]) expect(button(action)).toBeDefined();
    expect(collectElements(container, el => propsOf(el)['data-primary'] === 'true')).toEqual([button(launchCopy.confirm)]);
  });

  const workspaceCases: Array<[string, { workspace?: typeof workspace | null }]> = [
    ['missing', { workspace: undefined }],
    ['invalid', { workspace: { path: '', generation: 0 } }],
  ];

  test.each(workspaceCases)('omits expected_workspace when the workspace identity is %s', async (_kind, workspaceOption) => {
    const { render, api, request } = card();
    await render({}, request, true, workspaceOption);
    expect(api.queryModelUpgrades).toHaveBeenCalledOnce();
    expect(api.queryModelUpgrades.mock.calls[0][0]).toEqual({
      lineup: { roles: request.lineup.roles, model_overrides: request.lineup.model_overrides },
      panelists: request.panelists, scenes: request.scenes,
    });
    expect(api.queryModelUpgrades.mock.calls[0][0]).not.toHaveProperty('expected_workspace');
  });

  test('switching workspace re-queries with the new identity and discards the late old preview', async () => {
    const { render, api, request, container } = card();
    const nextWorkspace = { path: '/other-repo', generation: 4 };
    const first = deferred<UpgradeReply>();
    const second = deferred<UpgradeReply>();
    api.queryModelUpgrades.mockReturnValueOnce(first.promise).mockReturnValueOnce(second.promise);
    await render({}, request, true, { workspace });
    expect(api.queryModelUpgrades).toHaveBeenCalledWith({
      lineup: { roles: request.lineup.roles, model_overrides: request.lineup.model_overrides },
      panelists: request.panelists, scenes: request.scenes, expected_workspace: workspace,
    });
    await render({}, request, true, { workspace: nextWorkspace });
    expect(api.queryModelUpgrades).toHaveBeenCalledTimes(2);
    expect(api.queryModelUpgrades).toHaveBeenLastCalledWith({
      lineup: { roles: request.lineup.roles, model_overrides: request.lineup.model_overrides },
      panelists: request.panelists, scenes: request.scenes, expected_workspace: nextWorkspace,
    });
    await act(async () => second.resolve({ upgrades: [astra], refreshing: false }));
    expect(container.textContent).toContain(astra.to_label);
    expect(container.textContent).not.toContain(sol.to_label);
    await act(async () => first.resolve(upgrades()));
    expect(container.textContent).toContain(astra.to_label);
    expect(container.textContent).not.toContain(sol.to_label);
  });

  test('styles every rendered upgrade selector and covers long content, actions and errors', async () => {
    const { render, container } = card();
    await render();
    const [notice] = collectElements(container, el => propsOf(el)['aria-label'] === copy.title);
    expect(notice).toBeDefined();
    const renderedClasses = new Set<string>();
    for (const element of collectElements(notice, () => true)) {
      for (const token of element.className.split(/\s+/)) {
        if (token.startsWith('guided-launch-bar__upgrade')) renderedClasses.add(token);
      }
    }
    expect([...renderedClasses].sort()).toEqual([
      'guided-launch-bar__upgrade',
      'guided-launch-bar__upgrade-row',
      'guided-launch-bar__upgrade-scope',
      'guided-launch-bar__upgrade-slots',
      'guided-launch-bar__upgrade-target',
    ]);
    const css = readFileSync(new URL('./GuidedLaunchBar.css', import.meta.url), 'utf8');
    for (const token of [...renderedClasses, 'guided-launch-bar__upgrade-status']) {
      expect(css, token).toContain(`.${token}`);
    }
    expect(css).toContain('.guided-launch-bar__upgrade-message {');
    expect(css).toMatch(/\.guided-launch-bar__upgrade-row\s*\{[^}]*overflow-wrap:\s*anywhere/);
    expect(css).toMatch(/\.guided-launch-bar__upgrade-slots code\s*\{[^}]*overflow-wrap:\s*anywhere/);
    expect(css).toMatch(/\.guided-launch-bar__upgrade-target\s*\{[^}]*overflow-wrap:\s*anywhere/);
    expect(css).toMatch(/\.guided-launch-bar__upgrade-status\[data-upgrade-status='failed'\]\s*\{[^}]*--status-failed/);
    expect(css).toMatch(/\.guided-launch-bar__upgrade\s+\.guided-launch-bar__confirm-actions\s*\{/);
    expect(css).toMatch(/\.guided-launch-bar__upgrade-message\[role='alert'\],\s*\.guided-launch-bar__upgrade-error\s*\{/);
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

  test('persistent slots start unchecked and cancelling or applying preview-only changes writes nothing', async () => {
    const { render, click, api, applied, container, choose, checkbox } = card();
    await render();
    for (const id of PERSISTENT_IDS) {
      expect(checkbox(id), id).toBeDefined();
      expect(propsOf(checkbox(id)).checked).toBe(false);
    }
    const [notice] = collectElements(container, el => propsOf(el)['aria-label'] === copy.title);
    expect(collectElements(notice, el => el.tagName === 'INPUT' && propsOf(el).type === 'checkbox'))
      .toHaveLength(PERSISTENT_IDS.length);
    await click(launchCopy.back);
    expect(api.applyRoleModelUpgrades).not.toHaveBeenCalled();
    expect(api.updateSceneMode).not.toHaveBeenCalled();
    expect(applied).not.toHaveBeenCalled();
    await choose(SLOTS.projectRole.slot_id!);
    expect(propsOf(checkbox(SLOTS.projectRole.slot_id!)).checked).toBe(true);
    await render({ confirmation: null });
    expect(api.applyRoleModelUpgrades).not.toHaveBeenCalled();
    expect(api.updateSceneMode).not.toHaveBeenCalled();
    expect(applied).not.toHaveBeenCalled();
  });

  test('run-only slots apply in memory without any persistent write', async () => {
    const { render, click, api, applied, request } = card();
    await render({}, request);
    api.queryModelUpgrades.mockResolvedValue({ upgrades: [astra], refreshing: false });
    await render({ confirmation: null });
    await render();
    await click(copy.all);
    expect(api.applyRoleModelUpgrades).not.toHaveBeenCalled();
    expect(api.updateSceneMode).not.toHaveBeenCalled();
    expect(applied).toHaveBeenCalledExactlyOnceWith({
      lineup: { ...request.lineup, model_overrides: { ...request.lineup.model_overrides, critical_executor: astra.slots[0].to_spec } },
    });
  });

  test('explicit opt-in persists selected slots with expected_workspace and selected_slot_ids', async () => {
    const { render, button, click, choose, api, applied, dispatch, request, container, slot } = card();
    const project = deferred<ProjectResult>();
    api.applyRoleModelUpgrades.mockReturnValueOnce(project.promise);
    await render();
    expect(slot(SLOTS.deviceScene.slot_id!)?.textContent).toContain(SLOTS.deviceScene.id);
    for (const id of PERSISTENT_IDS) await choose(id);
    await act(async () => { const replace = propsOf(button(copy.apply)).onClick as () => void; replace(); replace(); });
    expect(api.applyRoleModelUpgrades).toHaveBeenCalledTimes(1);
    expect(api.applyRoleModelUpgrades).toHaveBeenCalledWith({
      expected_workspace: workspace, selected_slot_ids: PERSISTENT_IDS,
    });
    expect(api.updateSceneMode).not.toHaveBeenCalled();
    await act(async () => project.resolve({
      changed: [sol.fingerprint], results: PERSISTENT_IDS.map(slot_id => ({ slot_id, status: 'applied' as const })),
    }));
    expect(api.updateSceneMode).not.toHaveBeenCalled();
    expect(applied).toHaveBeenCalledTimes(1);
    const next = applied.mock.calls[0][0];
    expect(next.lineup).toEqual({ ...request.lineup, model_overrides: {
      bulk_worker: SLOTS.runRole.to_spec, critical_executor: astra.slots[0].to_spec,
    } });
    expect(next.panelists?.map(p => p.model)).toEqual([SLOTS.runPanelist.to_spec, opus.to_model]);
    expect(next.scenes?.backend_core.review[0]).toBe(SLOTS.deviceScene.to_spec);
    expect(request.scenes!.backend_core.review[0]).toBe(SLOTS.runScene.from_spec);
    api.queryModelUpgrades.mockResolvedValue({ upgrades: [], refreshing: false });
    await render({}, { ...request, ...next });
    expect(dispatch).toHaveBeenCalledWith({ type: 'lineupChanged' });
    expect(container.textContent).toContain(sol.to_model);
  });

  test('checking only project_role does not overwrite the run_only lineup override', async () => {
    const { render, click, choose, api, applied, slot } = card();
    await render();
    expect(slot(SLOTS.projectRole.slot_id!)?.textContent).toContain(SLOTS.projectRole.id);
    await choose(SLOTS.projectRole.slot_id!);
    await click(copy.apply);
    expect(api.applyRoleModelUpgrades).toHaveBeenCalledWith({
      expected_workspace: workspace, selected_slot_ids: [SLOTS.projectRole.slot_id],
    });
    expect(api.updateSceneMode).not.toHaveBeenCalled();
    const next = applied.mock.calls[0][0];
    expect(next.lineup?.model_overrides?.bulk_worker).toBe(SLOTS.runRole.to_spec);
  });

  test('persistent-only upgrade with nothing checked disables apply instead of hiding', async () => {
    const { render, button, api, container } = card();
    const persistentOnly = { ...sol, slots: [SLOTS.projectRole] };
    api.queryModelUpgrades.mockResolvedValue({ upgrades: [persistentOnly], refreshing: false });
    await render();
    expect(propsOf(button(copy.apply)).disabled).toBe(true);
    expect(propsOf(button(copy.all)).disabled).toBe(true);
    expect(container.textContent).toContain(sol.to_label);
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
    expect(api.applyRoleModelUpgrades).not.toHaveBeenCalled();
    expect(api.updateSceneMode).not.toHaveBeenCalled();
    expect(applied.mock.calls[0][0].scenes!.backend_core.review[0]).toBe(SLOTS.runScene.to_spec);
  });

  test('partial failure shows applied and failed per slot and retries only remaining slots', async () => {
    const { render, click, choose, api, applied, container, slot } = card();
    const first = deferred<ProjectResult>();
    api.applyRoleModelUpgrades.mockReturnValueOnce(first.promise);
    await render();
    for (const id of PERSISTENT_IDS) await choose(id);
    await click(copy.apply);
    await act(async () => first.resolve({
      changed: [sol.fingerprint], results: [
        { slot_id: SLOTS.fallback.slot_id!, status: 'applied' },
        { slot_id: SLOTS.projectRole.slot_id!, status: 'failed', error: 'disk full' },
      ],
    }));
    expect(container.textContent).toContain(copy.projectFailed);
    expect(slot(SLOTS.fallback.slot_id!)?.getAttribute('data-upgrade-status')).toBe('applied');
    expect(slot(SLOTS.projectRole.slot_id!)?.getAttribute('data-upgrade-status')).toBe('failed');
    expect(slot(SLOTS.projectRole.slot_id!)?.textContent).toContain('disk full');
    expect(collectElements(slot(SLOTS.projectRole.slot_id!)!, el => el.className === 'guided-launch-bar__upgrade-status')[0]?.textContent)
      .toContain(copy.statusFailed);
    expect(collectElements(slot(SLOTS.projectRole.slot_id!)!, el => el.className === 'guided-launch-bar__upgrade-error')[0]?.textContent)
      .toBe('disk full');
    expect(api.updateSceneMode).not.toHaveBeenCalled();
    expect(applied).not.toHaveBeenCalled();
    await click(copy.apply);
    expect(api.applyRoleModelUpgrades).toHaveBeenCalledTimes(2);
    expect(api.applyRoleModelUpgrades).toHaveBeenLastCalledWith({
      expected_workspace: workspace, selected_slot_ids: [SLOTS.projectRole.slot_id],
    });
    expect(api.updateSceneMode).not.toHaveBeenCalled();
    expect(applied).toHaveBeenCalledOnce();
    expect(container.textContent).not.toContain(copy.projectFailed);
    expect(applied.mock.calls[0][0].lineup?.model_overrides?.bulk_worker).toBe(SLOTS.runRole.to_spec);
    expect(applied.mock.calls[0][0].scenes?.backend_core.review[0]).toBe(SLOTS.deviceScene.to_spec);
  });

  test('pending status renders and retry sends only slots not yet applied', async () => {
    const { render, click, choose, api, applied, container, slot } = card();
    await render();
    for (const id of PERSISTENT_IDS) await choose(id);
    api.applyRoleModelUpgrades.mockResolvedValueOnce({
      changed: [sol.fingerprint], results: [
        { slot_id: SLOTS.fallback.slot_id!, status: 'applied' },
        { slot_id: SLOTS.projectRole.slot_id!, status: 'pending' },
      ],
    });
    await click(copy.apply);
    expect(slot(SLOTS.projectRole.slot_id!)?.getAttribute('data-upgrade-status')).toBe('pending');
    expect(container.textContent).toContain(copy.statusPending);
    expect(api.updateSceneMode).not.toHaveBeenCalled();
    expect(applied).not.toHaveBeenCalled();
    await click(copy.apply);
    expect(api.applyRoleModelUpgrades).toHaveBeenLastCalledWith({
      expected_workspace: workspace, selected_slot_ids: [SLOTS.projectRole.slot_id],
    });
    expect(api.updateSceneMode).not.toHaveBeenCalled();
    expect(applied).toHaveBeenCalledOnce();
  });

  test('stops at a failed scene write, shows applied and failed statuses, then retries cleanly', async () => {
    const { render, click, choose, api, applied, container, slot } = card();
    api.applyRoleModelUpgrades.mockResolvedValueOnce({
      changed: [sol.fingerprint], results: [
        { slot_id: SLOTS.fallback.slot_id!, status: 'applied' },
        { slot_id: SLOTS.projectRole.slot_id!, status: 'applied' },
        { slot_id: SLOTS.deviceScene.slot_id!, status: 'failed', error: 'disk' },
      ],
    });
    await render();
    for (const id of PERSISTENT_IDS) await choose(id);
    await click(copy.apply);
    expect(container.textContent).toContain(copy.sceneFailed);
    expect(slot(SLOTS.projectRole.slot_id!)?.getAttribute('data-upgrade-status')).toBe('applied');
    expect(slot(SLOTS.deviceScene.slot_id!)?.getAttribute('data-upgrade-status')).toBe('failed');
    expect(api.applyRoleModelUpgrades).toHaveBeenCalledTimes(1);
    expect(api.updateSceneMode).not.toHaveBeenCalled();
    expect(applied).not.toHaveBeenCalled();
    await click(copy.apply);
    expect(api.applyRoleModelUpgrades).toHaveBeenCalledTimes(2);
    expect(api.applyRoleModelUpgrades).toHaveBeenLastCalledWith({
      expected_workspace: workspace, selected_slot_ids: [SLOTS.deviceScene.slot_id],
    });
    expect(api.updateSceneMode).not.toHaveBeenCalled();
    expect(container.textContent).not.toContain(copy.sceneFailed);
    expect(applied).toHaveBeenCalledOnce();
    const next = applied.mock.calls[0][0];
    expect(next.lineup?.model_overrides?.bulk_worker).toBe(SLOTS.runRole.to_spec);
    expect(next.panelists?.[0].model).toBe(SLOTS.runPanelist.to_spec);
    expect(next.scenes?.backend_core.review[0]).toBe(SLOTS.deviceScene.to_spec);
  });

  test('HTTP 409 conflict surfaces a refresh message without overwriting or applying', async () => {
    const { render, click, choose, api, applied, container, request, button } = card();
    api.applyRoleModelUpgrades.mockRejectedValueOnce(new ApiError(409, 'Upgrade preview changed', { changed: [] }));
    await render();
    await choose(SLOTS.projectRole.slot_id!);
    await click(copy.apply);
    expect(container.textContent).toContain(copy.conflict);
    expect(container.textContent).toContain(copy.refresh);
    expect(api.updateSceneMode).not.toHaveBeenCalled();
    expect(applied).not.toHaveBeenCalled();
    expect(request.scenes!.backend_core.review[0]).toBe(SLOTS.runScene.from_spec);
    expect(button(copy.refresh)).toBeDefined();
    api.queryModelUpgrades.mockResolvedValueOnce({ upgrades: [astra], refreshing: false });
    await click(copy.refresh);
    expect(api.queryModelUpgrades).toHaveBeenCalledTimes(2);
    expect(api.queryModelUpgrades).toHaveBeenLastCalledWith({
      lineup: { roles: request.lineup.roles, model_overrides: request.lineup.model_overrides },
      panelists: request.panelists, scenes: request.scenes, expected_workspace: workspace,
    });
    expect(container.textContent).toContain(astra.to_label);
    expect(container.textContent).not.toContain(copy.conflict);
  });

  test('HTTP 409 from the scene save also reports conflict without applying locally', async () => {
    const { render, click, choose, api, applied, container } = card();
    api.applyRoleModelUpgrades.mockRejectedValueOnce(new ApiError(409, 'Workspace changed', { code: 'WORKSPACE_CHANGED' }));
    await render();
    await choose(SLOTS.deviceScene.slot_id!);
    await click(copy.apply);
    expect(container.textContent).toContain(copy.conflict);
    expect(api.updateSceneMode).not.toHaveBeenCalled();
    expect(applied).not.toHaveBeenCalled();
  });

  test.each(['project', 'scene'])('a rejected %s write marks requested slots failed with a retryable message', async stage => {
    const { render, click, choose, api, applied, container, slot } = card();
    api.applyRoleModelUpgrades.mockRejectedValueOnce(new Error('disk'));
    await render();
    await choose(stage === 'project' ? SLOTS.projectRole.slot_id! : SLOTS.deviceScene.slot_id!);
    await click(copy.apply);
    expect(container.textContent).toContain(stage === 'project' ? copy.projectFailed : copy.sceneFailed);
    expect(slot(stage === 'project' ? SLOTS.projectRole.slot_id! : SLOTS.deviceScene.slot_id!)?.getAttribute('data-upgrade-status'))
      .toBe('failed');
    expect(api.applyRoleModelUpgrades).toHaveBeenCalledTimes(1);
    expect(api.updateSceneMode).not.toHaveBeenCalled();
    expect(applied).not.toHaveBeenCalled();
    await render({ confirmation: null });
    api.queryModelUpgrades.mockResolvedValueOnce({ upgrades: [astra], refreshing: false });
    await render();
    expect(api.queryModelUpgrades).toHaveBeenCalledTimes(2);
  });

  test('a skipped project write stops before the custom table or session changes', async () => {
    const { render, click, choose, api, applied, container } = card();
    api.applyRoleModelUpgrades.mockResolvedValueOnce({ changed: [], skipped: 'example' });
    await render();
    await choose(SLOTS.projectRole.slot_id!);
    await click(copy.apply);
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
    await click(launchCopy.confirm);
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
    expect(collectElements(container, el => propsOf(el)['aria-label'] === copy.title
      && collectElements(el, child => propsOf(child).role === 'status'
        && child.className === 'guided-launch-bar__upgrade-message' && child.textContent === copy.queryFailed).length === 1))
      .toHaveLength(1);
    await click(launchCopy.confirm);
    expect(confirm).toHaveBeenCalledTimes(1);
    expect(applied).not.toHaveBeenCalled();
    await act(async () => refresh.reject(new Error('offline')));
  });

  test.each([true, false])('polls serially and rechecks only once (initial refreshing %s)', async refreshing => {
    vi.useFakeTimers();
    const { api, render, request } = card();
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
    for (const [query] of api.queryModelUpgrades.mock.calls) {
      expect(query).toEqual({
        lineup: { roles: request.lineup.roles, model_overrides: request.lineup.model_overrides },
        panelists: request.panelists, scenes: request.scenes, expected_workspace: workspace,
      });
    }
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
      model_overrides: { ...request.lineup.model_overrides, bulk_worker: sol.slots[0].to_spec },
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
    const { api, render, click, choose, applied } = card();
    const project = deferred<ProjectResult>();
    const read = deferred<ModelCatalogResponse>();
    api.queryModelUpgrades.mockResolvedValueOnce({ ...upgrades(), refreshing: true });
    api.getModelCatalog.mockReturnValueOnce(read.promise);
    api.applyRoleModelUpgrades.mockReturnValueOnce(project.promise);
    await render();
    await act(async () => { await vi.advanceTimersByTimeAsync(1000); });
    expect(api.getModelCatalog).toHaveBeenCalledTimes(1);
    await choose(SLOTS.projectRole.slot_id!);
    await click(copy.apply);
    await render({ confirmation: null });
    await act(async () => { read.resolve(catalog(false)); project.resolve({ changed: [sol.fingerprint] }); });
    expect(api.queryModelUpgrades).toHaveBeenCalledTimes(1);
    expect(api.updateSceneMode).not.toHaveBeenCalled();
    expect(applied).not.toHaveBeenCalled();
  });

  test('toggling primary while a scene write is pending keeps launch locked and commits the saved result', async () => {
    const { api, render, button, click, choose, confirm, applied, request } = card();
    const pendingApply = deferred<ProjectResult>();
    api.applyRoleModelUpgrades.mockReturnValueOnce(pendingApply.promise);
    await render();
    await choose(SLOTS.deviceScene.slot_id!);
    await act(async () => {
      (propsOf(button(copy.apply)).onClick as () => void)();
      await new Promise(resolve => setTimeout(resolve, 0));
    });
    expect(api.applyRoleModelUpgrades).toHaveBeenCalledTimes(1);
    expect(api.updateSceneMode).not.toHaveBeenCalled();
    expect(propsOf(button(launchCopy.confirm)).disabled).toBe(true);

    // Simulate opening and closing readiness panel (`primary` false -> true) while scene write is still pending.
    await render({ primary: false });
    await render({ primary: true });
    expect(propsOf(button(launchCopy.confirm)).disabled).toBe(true);
    expect(applied).not.toHaveBeenCalled();

    // Even if primary flips false before resolving, the in-flight upgrade completes and unlocks cleanly once returned.
    await render({ primary: false });
    await act(async () => pendingApply.resolve({
      changed: [sol.fingerprint], results: [{ slot_id: SLOTS.deviceScene.slot_id!, status: 'applied' }],
    }));
    expect(applied).toHaveBeenCalledTimes(1);
    const next = applied.mock.calls[0][0];
    expect(next.scenes?.backend_core.review[0]).toBe(SLOTS.deviceScene.to_spec);

    await render({ primary: true }, { ...request, ...next });
    expect(propsOf(button(launchCopy.confirm)).disabled).toBeFalsy();
    await click(launchCopy.confirm);
    expect(confirm).toHaveBeenCalledTimes(1);
  });

  test('fallback-only upgrade does not emit or overwrite scenes refreshed during project write', async () => {
    const { api, render, click, choose, applied, request } = card();
    const fallbackOnly = { ...sol, slots: [SLOTS.fallback] };
    const project = deferred<ProjectResult>();
    api.queryModelUpgrades.mockResolvedValue({ upgrades: [fallbackOnly], refreshing: false });
    api.applyRoleModelUpgrades.mockReturnValueOnce(project.promise);
    await render();
    await choose(SLOTS.fallback.slot_id!);
    await click(copy.apply);
    expect(api.applyRoleModelUpgrades).toHaveBeenCalledOnce();
    const refreshed = structuredClone(request.scenes!);
    refreshed.backend_core.review[0] = 'codex_sub:gpt-6.3-sol@high';
    await render({}, { ...request, scenes: refreshed });
    await act(async () => project.resolve({
      changed: [fallbackOnly.fingerprint], results: [{ slot_id: SLOTS.fallback.slot_id!, status: 'applied' }],
    }));
    expect(api.updateSceneMode).not.toHaveBeenCalled();
    expect(applied).not.toHaveBeenCalled();
  });

  test('async replacement merges onto latest request and skips slots changed while waiting', async () => {
    const { api, render, click, choose, applied, request } = card();
    const project = deferred<ProjectResult>();
    api.applyRoleModelUpgrades.mockReturnValueOnce(project.promise);
    await render({}, request, false);
    await choose(SLOTS.projectRole.slot_id!);
    await click(copy.apply);
    const updatedScenes = structuredClone(request.scenes!);
    updatedScenes.frontend_core.execute.push('codex_sub:refreshed');
    const updated = {
      ...request, lineup: {
        ...request.lineup,
        model_overrides: { ...request.lineup.model_overrides, critical_executor: 'codex_sub:manual-executor' },
      }, panelists: [request.panelists![0], { ...request.panelists![1], model: 'opus-4.7' }], scenes: updatedScenes,
    };
    await render({}, updated, false);
    await act(async () => project.resolve({
      changed: [sol.fingerprint], results: [{ slot_id: SLOTS.projectRole.slot_id!, status: 'applied' }],
    }));
    expect(applied).toHaveBeenCalledExactlyOnceWith({
      lineup: {
        ...updated.lineup, model_overrides: {
          bulk_worker: SLOTS.projectRole.to_spec, critical_executor: 'codex_sub:manual-executor',
        },
      }, panelists: [
        { ...request.panelists![0], model: SLOTS.runPanelist.to_spec },
        { ...request.panelists![1], model: 'opus-4.7' },
      ], scenes: { ...updatedScenes, backend_core: { review: [SLOTS.runScene.to_spec, 'untouched'], execute: [] } },
    });
  });

  test('older settled runReplace cannot clear applying state of a newer in-flight runReplace', async () => {
    const { api, render, button, click, choose, applied } = card();
    const first = deferred<ProjectResult>();
    const second = deferred<ProjectResult>();
    api.applyRoleModelUpgrades.mockReturnValueOnce(first.promise).mockReturnValueOnce(second.promise);
    await render();
    await choose(SLOTS.projectRole.slot_id!);
    await click(copy.apply);
    expect(api.applyRoleModelUpgrades).toHaveBeenCalledTimes(1);

    // Close and reopen confirmation while the first replacement is still in flight, then start a second one.
    await render({ confirmation: null });
    await render();
    await choose(SLOTS.projectRole.slot_id!);
    await click(copy.apply);
    expect(api.applyRoleModelUpgrades).toHaveBeenCalledTimes(2);
    expect(propsOf(button(launchCopy.confirm)).disabled).toBe(true);

    // Settling the stale first request must not unlock the newer in-flight replacement.
    await act(async () => first.resolve({
      changed: [sol.fingerprint], results: [{ slot_id: SLOTS.projectRole.slot_id!, status: 'applied' }],
    }));
    expect(applied).not.toHaveBeenCalled();
    expect(propsOf(button(launchCopy.confirm)).disabled).toBe(true);
    await act(async () => { (propsOf(button(copy.apply)).onClick as () => void)(); });
    expect(api.applyRoleModelUpgrades).toHaveBeenCalledTimes(2);

    // Resolving the newer request applies and unlocks cleanly.
    await act(async () => second.resolve({
      changed: [sol.fingerprint], results: [{ slot_id: SLOTS.projectRole.slot_id!, status: 'applied' }],
    }));
    expect(applied).toHaveBeenCalledTimes(1);
    expect(propsOf(button(launchCopy.confirm)).disabled).toBeFalsy();
  });

  test('switching workspace invalidates an in-flight replacement and unlocks the new workspace', async () => {
    const { api, render, button, click, choose, applied, request } = card();
    const nextWorkspace = { path: '/other-repo', generation: 4 };
    const first = deferred<ProjectResult>();
    const second = deferred<ProjectResult>();
    api.applyRoleModelUpgrades.mockReturnValueOnce(first.promise).mockReturnValueOnce(second.promise);
    await render({}, request, true, { workspace });
    await choose(SLOTS.projectRole.slot_id!);
    await click(copy.apply);
    expect(propsOf(button(launchCopy.confirm)).disabled).toBe(true);

    await render({}, request, true, { workspace: nextWorkspace });
    expect(propsOf(button(launchCopy.confirm)).disabled).toBeFalsy();
    await choose(SLOTS.projectRole.slot_id!);
    await click(copy.apply);
    expect(api.applyRoleModelUpgrades).toHaveBeenCalledTimes(2);
    expect(api.applyRoleModelUpgrades).toHaveBeenLastCalledWith({
      expected_workspace: nextWorkspace, selected_slot_ids: [SLOTS.projectRole.slot_id!],
    });

    await act(async () => first.resolve({
      changed: [sol.fingerprint], results: [{ slot_id: SLOTS.projectRole.slot_id!, status: 'applied' }],
    }));
    expect(applied).not.toHaveBeenCalled();
    expect(propsOf(button(launchCopy.confirm)).disabled).toBe(true);

    await act(async () => second.resolve({
      changed: [sol.fingerprint], results: [{ slot_id: SLOTS.projectRole.slot_id!, status: 'applied' }],
    }));
    expect(applied).toHaveBeenCalledTimes(1);
    expect(propsOf(button(launchCopy.confirm)).disabled).toBeFalsy();
  });

  test('stale legacy updateSceneMode response after workspace switch does not invoke onSceneModeUpdated', async () => {
    const { api, render, click, applied, request } = card();
    const nextWorkspace = { path: '/other-repo', generation: 4 };
    const legacySceneSlot: UpgradeSlot = {
      kind: 'scene', id: 'backend_core:review:0', from_spec: SLOTS.deviceScene.from_spec, to_spec: SLOTS.deviceScene.to_spec,
    };
    const legacyUpgrade = { ...sol, slots: [legacySceneSlot] };
    const onSceneModeUpdated = vi.fn();
    const sceneSave = deferred<SceneModeResponse>();
    api.queryModelUpgrades.mockResolvedValue({ upgrades: [legacyUpgrade], refreshing: false });
    api.updateSceneMode.mockReturnValueOnce(sceneSave.promise);
    await render({
      onSceneModeUpdated,
      upgradeContext: {
        client: api, workspace, request,
        sceneMode: { state: 'on', customized: true, table: request.scenes!, adjustments: [] },
      },
    });
    await click(copy.all);
    expect(api.updateSceneMode).toHaveBeenCalledTimes(1);

    await render({
      onSceneModeUpdated,
      upgradeContext: {
        client: api, workspace: nextWorkspace, request,
        sceneMode: { state: 'on', customized: true, table: request.scenes!, adjustments: [] },
      },
    });
    await act(async () => sceneSave.resolve({
      state: 'on', customized: true, table: request.scenes!, eligible: true, usable_models: 4, families: 2,
      min_models: 4, min_families: 2, recommended: { table: request.scenes!, sources: {}, ranking_as_of: null },
      adjustments: [], options: [],
    }));
    expect(onSceneModeUpdated).not.toHaveBeenCalled();
    expect(applied).not.toHaveBeenCalled();
  });
});
