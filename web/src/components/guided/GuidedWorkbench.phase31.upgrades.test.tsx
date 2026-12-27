import { act } from 'react';
import { describe, expect, test, vi } from 'vitest';
import { type BatonApiClient, type SceneModeResponse, type UpgradeReply } from '../../api/client';
import { MESSAGES } from '../../i18n/messages';
import { collectElements, deferred, propsOf, type TestElement } from '../../testSupport/reactDom';
import type { LaunchPayload } from './GuidedBrainstormStep';
import { BUILTIN_MODEL_CATALOG } from './GuidedSetupStep';
import {
  button, click, createPhase31Harness, savedLineupServer, server, singlePrimary, upgrades,
} from './GuidedWorkbench.phase31.testSupport';

describe('Phase 31 workbench (upgrades, scenes & catalog)', () => {
  const { mount, renderWorkbench, open, getRoot } = createPhase31Harness();

  test('custom scene upgrades preserve filtered providers and original efforts', async () => {
    const { api, container, labels, replay } = await open();
    const current = structuredClone(await api.getSceneMode());
    const raw = structuredClone(replay.scenes!);
    raw.backend_core.review.unshift('offline:old');
    raw.backend_core.execute.push('codex_sub:other@max');
    current.table.backend_core.execute.push('codex_sub:other@high');
    api.getSceneMode.mockResolvedValue({ ...current, saved_table: raw, adjustments: [
      { scene: 'backend_core', slot: 'review', before: 'offline:old', after: '', reason: 'provider_not_ready' },
      { scene: 'backend_core', slot: 'execute', before: 'codex_sub:other@max', after: 'codex_sub:other@high', reason: 'effort' },
    ] });
    await click(container, labels.all);
    expect(api.updateSceneMode.mock.calls[0][0].table?.backend_core).toEqual({
      review: ['offline:old', 'codex_sub:gpt-6.3-sol@medium'], execute: ['codex_sub:other@max'],
    });
  });

  test('a stale custom slot stops before saving or applying the selection', async () => {
    const { api, container, labels, replay } = await open();
    const current = structuredClone(await api.getSceneMode());
    current.table.backend_core.review[0] = 'codex_sub:manual';
    api.getSceneMode.mockResolvedValue(current);
    await click(container, labels.all);
    expect(container.textContent).toContain(labels.sceneFailed);
    expect(api.updateSceneMode).not.toHaveBeenCalled();
    expect((await api.getGuidedSession()).workflow.lineup).toMatchObject(replay.lineup);
  });

  test('pending replay bypasses first use and sends the frozen payload without a refresh', async () => {
    const { api, container, copy, replay } = await open({ replay: true });
    expect(api.queryModelUpgrades).not.toHaveBeenCalled();
    expect(api.refreshModelCatalogInBackground).not.toHaveBeenCalled();
    expect(container.textContent).not.toContain(copy.upgrades.title);
    await click(container, copy.confirm);
    expect(api.startRun.mock.calls[0][0]).toEqual(replay);
  });

  test.each(['en', 'zh'] as const)('all upgrades reach the confirmed request (%s)', async locale => {
    const { api, container, copy, labels, profiles, workspace } = await open({}, locale);
    const before = structuredClone(profiles.profiles);
    const saved = collectElements(container, el => propsOf(el).className === 'guided-launch-bar__saved')[0];
    const profile = () => propsOf(collectElements(saved, el => el.tagName === 'SELECT')[0]).value;
    expect(profile()).toBe('saved');
    for (const label of [labels.title, labels.unverified, labels.rates, labels.samePrice, labels.noPrice]) {
      expect(container.textContent).toContain(label);
    }
    expect(api.refreshModelCatalogInBackground).toHaveBeenCalledOnce();
    await click(container, labels.all);
    expect(profile()).toBe('');
    expect(api.refreshModelCatalogInBackground).toHaveBeenCalledOnce();
    expect(container.textContent).toContain('gpt-6.3-sol');
    expect(container.textContent).toContain('opus-4.7');
    expect(api.applyRoleModelUpgrades).toHaveBeenCalledWith({
      expected_workspace: workspace, fingerprints: [upgrades().upgrades[0].fingerprint],
    });
    expect(api.applyRoleModelUpgrades.mock.invocationCallOrder[0]).toBeLessThan(api.updateSceneMode.mock.invocationCallOrder[0]);
    expect(api.saveLastUsedLineup).not.toHaveBeenCalled();
    const changed = 'codex_sub:gpt-6.3-sol@medium';
    expect(api.updateSceneMode.mock.calls[0][0]).toMatchObject({ state: 'on', table: { backend_core: { review: [changed] } } });
    singlePrimary(container, copy.confirm);
    await click(container, copy.confirm);
    expect(api.startRun.mock.calls[0][0]).toMatchObject({
      lineup: { customized: false, model_overrides: { bulk_worker: changed, critical_executor: 'codex_sub:gpt-6.3-astra' } },
      panelists: [{ model: 'gpt-6.3-sol@low' }, { model: 'opus-4.7' }],
      scenes: { backend_core: { review: [changed] } },
    });
    expect(api.saveLastUsedLineup.mock.calls[0][0]).toMatchObject({ profile_id: null, profile_name: null });
    expect(profiles.profiles).toEqual(before);
  });

  test('binding suggestions arriving during scene PUT preserve the upgrade and launch lock', async () => {
    const { api, client, replay } = server({ draft: true });
    const proposal = deferred<Awaited<ReturnType<BatonApiClient['proposeBindings']>>>();
    const put = deferred<SceneModeResponse>();
    api.proposeBindings.mockReturnValue(proposal.promise);
    api.updateSceneMode.mockReturnValueOnce(put.promise);
    const updated = vi.fn();
    const container = await mount(client, 'en', replay.scenes, updated);
    const copy = MESSAGES.en.guided.m3.launch;
    await click(container, copy.action);
    await click(container, copy.upgrades.all);
    expect(api.updateSceneMode).toHaveBeenCalledOnce();
    const row = { criterion_index: 0, criterion_text: 'build', gate_commands: ['npm run build'] };
    await act(async () => proposal.resolve({
      criteria: [{ index: 0, text: 'build' }], commands: row.gate_commands,
      bindings: [{ ...row, source: 'model_proposed' }], status: 'proposed', model: null, error: null,
    }));
    expect(propsOf(button(container, copy.confirm)).disabled).toBe(true);
    expect(propsOf(button(container, copy.back)).disabled).toBe(true);
    const roles = collectElements(container, el => propsOf(el).className === 'guided-launch-bar__role');
    expect(roles.length).toBeGreaterThan(0);
    expect(roles.every(role => propsOf(role).disabled)).toBe(true);
    expect(api.queryModelUpgrades).toHaveBeenCalledOnce();
    const mode = { ...await api.getSceneMode(), table: api.updateSceneMode.mock.calls[0][0].table! };
    await act(async () => put.resolve(mode));
    expect(updated).toHaveBeenCalledExactlyOnceWith(mode);
    await click(container, copy.back);
    await click(container, copy.action);
    await click(container, copy.confirm);
    const changed = 'codex_sub:gpt-6.3-sol@medium';
    expect(api.startRun.mock.calls[0][0]).toMatchObject({
      criterion_bindings: [{ ...row, source: 'human_confirmed' }],
      lineup: { model_overrides: { bulk_worker: changed } },
      panelists: [{ model: 'gpt-6.3-sol@low' }, { model: 'opus-4.7' }],
      scenes: { backend_core: { review: [changed] } },
    });
  });

  test.each(['project', 'scene'] as const)('a failed %s write stops before session changes', async fail => {
    const { api, container, copy, labels, replay } = await open({ fail });
    await click(container, labels.all);
    expect(container.textContent).toContain(fail === 'project' ? labels.projectFailed : labels.sceneFailed);
    expect(api.applyRoleModelUpgrades).toHaveBeenCalledOnce();
    expect(api.updateSceneMode).toHaveBeenCalledTimes(fail === 'scene' ? 1 : 0);
    expect((await api.getGuidedSession()).workflow.lineup.model_overrides).toEqual(replay.lineup.model_overrides);
    await click(container, copy.back);
    // After a partial success the next server query no longer lists the project fallback.
    if (fail === 'scene') {
      const remaining = upgrades();
      const sol = remaining.upgrades[0];
      sol.slots = sol.slots.filter(slot => slot.kind !== 'fallback');
      api.queryModelUpgrades.mockResolvedValueOnce(remaining);
      api.updateSceneMode.mockResolvedValueOnce(await api.getSceneMode());
    }
    await click(container, copy.action);
    expect(api.queryModelUpgrades).toHaveBeenCalledTimes(2);
    expect(api.refreshModelCatalogInBackground).toHaveBeenCalledTimes(2);
    if (fail === 'scene') {
      await click(container, labels.all);
      expect(api.applyRoleModelUpgrades).toHaveBeenCalledOnce();
      expect(api.updateSceneMode).toHaveBeenCalledTimes(2);
      expect((await api.getGuidedSession()).workflow.lineup.model_overrides.bulk_worker).toBe(replay.lineup.model_overrides.bulk_worker);
      await click(container, copy.confirm);
      expect((await api.getGuidedSession()).workflow.lineup.model_overrides.bulk_worker).toBe('codex_sub:gpt-6.3-sol@medium');
    }
  });

  test.each([true, false])('dismiss settles after reopening with stale results (success: %s)', async success => {
    const { container, api, copy, labels } = await open();
    const save = deferred<Awaited<ReturnType<BatonApiClient['dismissModelUpgrades']>>>();
    api.dismissModelUpgrades.mockReturnValueOnce(save.promise);
    await click(container, labels.dismiss);
    await click(container, copy.back);
    const stale = upgrades();
    stale.upgrades.push({ ...stale.upgrades[0], fingerprint: 'higher', to_model: 'gpt-6.4-sol', to_label: 'GPT-6.4 Sol' });
    api.queryModelUpgrades.mockResolvedValueOnce(stale);
    await click(container, copy.action);
    expect(container.textContent).toContain('GPT-6.3 Sol');
    await act(async () => { if (success) save.resolve({ ok: true }); else save.reject(new Error('offline')); });
    expect(container.textContent.includes('GPT-6.3 Sol')).toBe(!success);
    expect(container.textContent.includes(labels.dismissFailed)).toBe(!success);
    expect(container.textContent).toContain('GPT-6.4 Sol');
  });

  test('skip is scoped to exact fingerprints across reopen, dismiss is persisted', async () => {
    const { container, api, copy, labels } = await open();
    await click(container, labels.skip);
    expect(api.dismissModelUpgrades).not.toHaveBeenCalled();
    await click(container, copy.back);
    const next = upgrades();
    const higher = { ...next.upgrades[0], fingerprint: 'model-upgrade:codex_sub:gpt-6.2-sol->gpt-6.4-sol',
      to_label: 'GPT-6.4 Sol', to_model: 'gpt-6.4-sol' };
    next.upgrades.push(higher);
    api.queryModelUpgrades.mockResolvedValueOnce(next);
    await click(container, copy.action);
    expect(container.textContent).not.toContain('GPT-6.3 Sol');
    expect(container.textContent).toContain('GPT-6.4 Sol');
    await click(container, labels.dismiss);
    expect(api.dismissModelUpgrades).toHaveBeenCalledWith({ fingerprints: [higher.fingerprint] });
    expect(container.textContent).not.toContain(labels.title);
  });

  test.each([true, false])('expert edits reset consent and profile association (saved seats: %s)', async savedSeats => {
    const { client, api, replay, profiles } = server({ draft: true });
    profiles.profiles.push({ ...replay.lineup, panelists: savedSeats ? replay.panelists : undefined, id: 'saved', name: 'Stable', updated_at: 1 });
    const before = structuredClone(profiles.profiles);
    const container = await mount(client, 'en', replay.scenes);
    const saved = collectElements(container, el => propsOf(el).className === 'guided-launch-bar__saved')[0];
    const profile = () => propsOf(collectElements(saved, el => el.tagName === 'SELECT')[0]).value;
    expect(profile()).toBe('saved');
    const { crossReview, m3: { launch } } = MESSAGES.en.guided;
    const group = collectElements(container, el => propsOf(el).className === 'guided-launch-bar__cross-review')[0];
    const toggle = collectElements(group, el => propsOf(el).role === 'switch')[0];
    await act(async () => { toggle.dispatchEvent(new Event('click', { bubbles: true })); });
    await click(container, crossReview.confirmEnable);
    expect(propsOf(toggle)['aria-checked']).toBe(true);
    await click(container, launch.action);
    await click(container, launch.upgrades.choose);
    const id = upgrades().upgrades[2].fingerprint;
    const input = collectElements(container, el => propsOf(el).value === id)[0];
    const choose = propsOf(input).onChange as (event: { currentTarget: { checked: boolean } }) => void;
    await act(async () => { choose({ currentTarget: { checked: true } }); });
    await click(container, launch.upgrades.apply);
    expect(profile()).toBe('');
    expect(propsOf(toggle)['aria-checked']).toBe(false);
    expect(api.applyRoleModelUpgrades).not.toHaveBeenCalled();
    expect(api.updateSceneMode).not.toHaveBeenCalled();
    await click(container, launch.confirm);
    const payload = api.startRun.mock.calls[0][0];
    expect(api.saveLastUsedLineup.mock.calls[0][0]).toMatchObject({ profile_id: null, profile_name: null });
    expect(profiles.profiles).toEqual(before);
    expect(payload).not.toHaveProperty('cross_review_snapshot');
    expect(payload.panelists).toMatchObject([{ model: 'gpt-6.2-sol@low' }, { model: 'opus-4.7' }]);
    expect(payload.lineup?.model_overrides).toEqual(replay.lineup.model_overrides);
  });

  test('a role upgrade leaves automatic specialist selection to the server', async () => {
    const { api, container, copy, labels } = await open();
    await click(container, labels.choose);
    const id = upgrades().upgrades[1].fingerprint;
    const input = collectElements(container, el => propsOf(el).value === id)[0];
    const choose = propsOf(input).onChange as (event: { currentTarget: { checked: boolean } }) => void;
    await act(async () => { choose({ currentTarget: { checked: true } }); });
    await click(container, labels.apply);
    await click(container, copy.confirm);
    const payload = api.startRun.mock.calls[0][0];
    expect(payload.lineup?.model_overrides.critical_executor).toBe('codex_sub:gpt-6.3-astra');
    expect(payload).not.toHaveProperty('panelists');
  });

  test('automatic scenes change only for this launch', async () => {
    const { api, client, replay, container, copy, labels } = await open({ customized: false });
    await click(container, labels.all);
    expect(api.updateSceneMode).not.toHaveBeenCalled();
    await renderWorkbench(client, 'en', structuredClone(replay.scenes));
    const refreshed = structuredClone(replay.scenes!);
    refreshed.backend_core.execute.push('codex_sub:new');
    await renderWorkbench(client, 'en', refreshed);
    await click(container, copy.confirm);
    expect(api.startRun.mock.calls[0][0].scenes?.backend_core.execute).toEqual(['codex_sub:new']);
    expect(api.startRun.mock.calls[0][0].scenes?.backend_core.review).toEqual(['codex_sub:gpt-6.3-sol@medium']);
  });

  test('editing an upgraded slot clears the launch replacement even if the original model returns', async () => {
    const { api, client, replay, container, copy, labels } = await open({ customized: false });
    await click(container, labels.all);
    const edited = structuredClone(replay.scenes!);
    edited.backend_core.review[0] = 'codex_sub:manual';
    await renderWorkbench(client, 'en', edited);
    await renderWorkbench(client, 'en', structuredClone(replay.scenes));
    await click(container, copy.confirm);
    expect(api.startRun.mock.calls[0][0].scenes).toEqual(replay.scenes);
  });

  test('a normal launch does not wait for the query or background refresh', async () => {
    const { client, api } = server({ draft: true });
    const read = deferred<UpgradeReply>();
    const refresh = deferred<{ ok: true; started: boolean }>();
    api.queryModelUpgrades.mockReturnValueOnce(read.promise);
    api.refreshModelCatalogInBackground.mockReturnValueOnce(refresh.promise);
    const container = await mount(client, 'en');
    const { launch } = MESSAGES.en.guided.m3;
    await click(container, launch.action);
    expect(api.queryModelUpgrades).toHaveBeenCalledOnce();
    expect(api.refreshModelCatalogInBackground).toHaveBeenCalledOnce();
    await click(container, launch.confirm);
    expect(api.startRun).toHaveBeenCalledOnce();
    await act(async () => { refresh.resolve({ ok: true, started: false }); read.resolve(upgrades()); });
    expect(container.textContent).not.toContain(launch.upgrades.title);
  });

  test('the replay fixture and each failure are isolated to one server', async () => {
    const { api, replay, workspace } = server({ replay: true, fail: 'project' });
    expect((await api.getGuidedSession()).workflow.guided_pending_launch).toBe(JSON.stringify(replay));
    const { upgrades } = await api.queryModelUpgrades(replay);
    const selection = { expected_workspace: workspace, fingerprints: [upgrades[0].fingerprint] };
    await expect(api.applyRoleModelUpgrades(selection)).rejects.toThrow('project write failed');

    const next = server({ fail: 'scene' }).api;
    expect((await next.getGuidedSession()).workflow.guided_pending_launch).toBeUndefined();
    expect(await next.applyRoleModelUpgrades(selection)).toEqual({ changed: selection.fingerprints });
    await expect(next.updateSceneMode({ state: 'on', table: replay.scenes })).rejects.toThrow('scene write failed');
  });

  test('custom scene upgrades replace all raw specs that merged into one normalized slot', async () => {
    const { api, container, labels, replay } = await open();
    const current = structuredClone(await api.getSceneMode());
    const raw = structuredClone(replay.scenes!);
    raw.backend_core.review = ['offline:old', 'codex_sub:gpt-6.2-sol@high', 'codex_sub:gpt-6.2-sol@xhigh'];
    raw.backend_core.execute.push('codex_sub:other@max');
    current.table.backend_core.execute.push('codex_sub:other@high');
    api.getSceneMode.mockResolvedValue({ ...current, saved_table: raw, adjustments: [
      { scene: 'backend_core', slot: 'review', before: 'offline:old', after: '', reason: 'provider_not_ready' },
      { scene: 'backend_core', slot: 'review', before: 'codex_sub:gpt-6.2-sol@xhigh', after: 'codex_sub:gpt-6.2-sol@high', reason: 'effort' },
      { scene: 'backend_core', slot: 'execute', before: 'codex_sub:other@max', after: 'codex_sub:other@high', reason: 'effort' },
    ] });
    await click(container, labels.all);
    const saved = api.updateSceneMode.mock.calls[0][0].table;
    expect(saved?.backend_core).toEqual({
      review: ['offline:old', 'codex_sub:gpt-6.3-sol@medium'], execute: ['codex_sub:other@max'],
    });
    expect(saved?.backend_core.review.some(spec => spec.includes('gpt-6.2-sol'))).toBe(false);
  });

  test('custom scene upgrades persist through host sceneTable across blueprint remount while automatic scenes do not', async () => {
    let currentSceneTable: LaunchPayload['scenes'];
    const onSceneModeUpdated = vi.fn<(sceneMode: SceneModeResponse) => void>((next) => {
      currentSceneTable = next.state === 'on' ? next.table : undefined;
    });
    const custom = savedLineupServer({ customized: true });
    currentSceneTable = custom.replay.scenes;
    const returned = {
      state: 'on' as const, customized: true, eligible: true, usable_models: 4, families: 2,
      min_models: 4, min_families: 2, adjustments: [], options: [],
      table: { ...structuredClone(custom.replay.scenes!), backend_core: { review: ['codex_sub:gpt-6.3-sol@medium'], execute: [] } },
      recommended: { table: custom.replay.scenes!, sources: {}, ranking_as_of: null },
    };
    custom.api.updateSceneMode.mockResolvedValueOnce(returned);
    const customContainer = await mount(custom.client, 'en', currentSceneTable, onSceneModeUpdated);
    const copy = MESSAGES.en.guided.m3.launch;
    await click(customContainer, copy.action);
    await click(customContainer, copy.upgrades.all);
    expect(onSceneModeUpdated).toHaveBeenCalledWith(returned);

    // Unmount and remount GuidedWorkbench with host's updated sceneTable (simulating reset / next workflow in same Studio page)
    await act(async () => getRoot()!.render(<div />));
    custom.api.queryModelUpgrades.mockClear().mockResolvedValueOnce({ upgrades: [], refreshing: false });
    await renderWorkbench(custom.client, 'en', currentSceneTable, onSceneModeUpdated);
    await click(customContainer, copy.action);
    expect(custom.api.queryModelUpgrades.mock.calls[0]?.[0].scenes?.backend_core.review).toEqual(['codex_sub:gpt-6.3-sol@medium']);
    await click(customContainer, copy.confirm);
    expect(custom.api.startRun.mock.calls[0]?.[0].scenes?.backend_core.review).toEqual(['codex_sub:gpt-6.3-sol@medium']);

    const auto = savedLineupServer({ customized: false });
    const autoUpdater = vi.fn();
    const autoContainer = await mount(auto.client, 'en', auto.replay.scenes, autoUpdater);
    await click(autoContainer, copy.action);
    await click(autoContainer, copy.upgrades.all);
    expect(auto.api.updateSceneMode).not.toHaveBeenCalled();
    expect(autoUpdater).not.toHaveBeenCalled();
  });

  test('fallback-only upgrade preserves scenes refreshed while project write is pending', async () => {
    const { api, client, replay } = savedLineupServer({ customized: true });
    const fallbackOnly = upgrades();
    fallbackOnly.upgrades = [{ ...fallbackOnly.upgrades[0], slots: fallbackOnly.upgrades[0].slots.filter(slot => slot.kind === 'fallback') }];
    const project = deferred<Awaited<ReturnType<BatonApiClient['applyRoleModelUpgrades']>>>();
    api.queryModelUpgrades.mockResolvedValue(fallbackOnly);
    api.applyRoleModelUpgrades.mockReturnValueOnce(project.promise);
    const container = await mount(client, 'en', structuredClone(replay.scenes));
    const copy = MESSAGES.en.guided.m3.launch;
    await click(container, copy.action);
    await click(container, copy.upgrades.all);
    expect(api.applyRoleModelUpgrades).toHaveBeenCalledOnce();

    const refreshed = structuredClone(replay.scenes!);
    refreshed.backend_core.review = ['codex_sub:gpt-6.3-sol@high'];
    await renderWorkbench(client, 'en', refreshed);
    expect(api.queryModelUpgrades.mock.calls.at(-1)?.[0].scenes).toEqual(refreshed);

    await act(async () => project.resolve({ changed: [fallbackOnly.upgrades[0].fingerprint] }));
    await click(container, copy.confirm);
    expect(api.updateSceneMode).not.toHaveBeenCalled();
    expect(api.startRun).toHaveBeenCalledOnce();
    expect(api.startRun.mock.calls[0][0].scenes).toEqual(refreshed);
  });

  function solCatalog(efforts: string[], fetchedAt: number) {
    const sol = { ...BUILTIN_MODEL_CATALOG.models[0], id: 'gpt-6.3-sol', label: 'GPT-6.3 Sol',
      providers: ['codex_sub'], efforts, provider_efforts: { codex_sub: [...efforts] } };
    return { ...BUILTIN_MODEL_CATALOG, models: [...BUILTIN_MODEL_CATALOG.models, sol],
      cache: { path: '', fetched_at: fetchedAt, age_sec: 0, stale: false, refreshing: false, refresh_interval_hours: 24 } };
  }

  function upgradedPickers(container: TestElement) {
    return collectElements(container, el => el.tagName === 'FIELDSET')
      .filter(row => collectElements(row, el => el.tagName === 'BUTTON' && el.getAttribute('aria-haspopup') === 'listbox'
        && (el.textContent?.includes('GPT-6.3 Sol') || el.textContent?.includes('gpt-6.3-sol'))).length > 0)
      .map(row => collectElements(row, el => el.tagName === 'SELECT')[1]);
  }

  async function verifyUpgradedEfforts(container: TestElement, api: ReturnType<typeof server>['api']) {
    const copy = MESSAGES.en.guided.m3.launch;
    const pickers = upgradedPickers(container);
    expect(pickers).toHaveLength(2);
    for (const picker of pickers) {
      expect(propsOf(picker).disabled).toBeFalsy();
      expect(collectElements(picker, el => el.tagName === 'OPTION').map(el => propsOf(el).value).filter(Boolean))
        .toEqual(['low', 'medium', 'high']);
    }
    const editor = collectElements(container, el => Boolean(propsOf(el).className?.toString().includes('guided-launch-bar__panel-editor')))[0];
    const firstSeat = collectElements(editor, el => el.tagName === 'FIELDSET')[0];
    const effortSelect = collectElements(firstSeat, el => el.tagName === 'SELECT')[1];
    const onEffortChange = propsOf(effortSelect).onChange as (event: { currentTarget: { value: string } }) => void;
    await act(async () => { onEffortChange({ currentTarget: { value: 'medium' } }); });

    await click(container, copy.action);
    await click(container, copy.confirm);
    expect(api.startRun).toHaveBeenCalledOnce();
    expect(api.startRun.mock.calls[0][0].panelists?.[0]).toEqual({
      id: 'ux_copy', perspective: 'UX', provider: 'codex_sub', model: 'gpt-6.3-sol@medium',
    });
  }

  test.each([true, false])('successor effort follows the provider catalog (refresh still running: %s)', async refreshing => {
    const { api, client, replay } = savedLineupServer({ customized: false });
    api.getModelCatalog.mockResolvedValueOnce({
      ...BUILTIN_MODEL_CATALOG,
      cache: { path: '', fetched_at: 1, age_sec: 0, stale: false, refreshing: true, refresh_interval_hours: 24 },
    });
    api.refreshModelCatalogInBackground.mockResolvedValueOnce({ ok: true, started: refreshing });
    if (refreshing) api.queryModelUpgrades.mockResolvedValueOnce({ upgrades: [], refreshing: true });
    const container = await mount(client, 'en', replay.scenes);

    const refreshedCatalog = solCatalog(['low', 'medium', 'high'], 2);
    api.getModelCatalog.mockResolvedValue(refreshedCatalog);
    const late = deferred<typeof refreshedCatalog>();
    if (!refreshing) api.getModelCatalog.mockReturnValueOnce(late.promise);
    api.queryModelUpgrades.mockResolvedValueOnce({ upgrades: [upgrades().upgrades[0]], refreshing: false });

    const copy = MESSAGES.en.guided.m3.launch;
    vi.useFakeTimers();
    try {
      await click(container, copy.action);
      await act(async () => { await vi.advanceTimersByTimeAsync(1100); });
    } finally { vi.useRealTimers(); }
    await click(container, copy.upgrades.all);
    await click(container, copy.back);

    if (!refreshing) {
      const pending = upgradedPickers(container);
      expect(pending).toHaveLength(2);
      for (const picker of pending) expect(propsOf(picker).disabled).toBe(true);
      await act(async () => late.resolve(refreshedCatalog));
    }
    await verifyUpgradedEfforts(container, api);
  });

  test('syncs refreshed catalog when an existing successor narrows efforts before the card opens', async () => {
    const { api, client, replay } = savedLineupServer({ customized: false });
    api.getModelCatalog.mockResolvedValueOnce(solCatalog(['low', 'medium', 'high', 'max'], 1));
    api.refreshModelCatalogInBackground.mockResolvedValueOnce({ ok: true, started: false });
    api.queryModelUpgrades.mockResolvedValue({ upgrades: [upgrades().upgrades[0]], refreshing: false });
    const container = await mount(client, 'en', replay.scenes);

    api.getModelCatalog.mockResolvedValue(solCatalog(['low', 'medium', 'high'], 2));

    const copy = MESSAGES.en.guided.m3.launch;
    await click(container, copy.action);
    await click(container, copy.upgrades.all);
    await click(container, copy.back);

    await verifyUpgradedEfforts(container, api);
  });

  test('turning off scene mode while project upgrade write is pending does not save or re-inject scenes', async () => {
    const { api, client, replay } = savedLineupServer({ customized: true });
    const solUpgrade = upgrades().upgrades[0];
    const project = deferred<Awaited<ReturnType<BatonApiClient['applyRoleModelUpgrades']>>>();
    api.queryModelUpgrades.mockResolvedValue({ upgrades: [solUpgrade], refreshing: false });
    api.applyRoleModelUpgrades.mockReturnValueOnce(project.promise);
    const onSceneModeUpdated = vi.fn();
    const container = await mount(client, 'en', structuredClone(replay.scenes), onSceneModeUpdated);
    const copy = MESSAGES.en.guided.m3.launch;

    await click(container, copy.action);
    await click(container, copy.upgrades.all);
    expect(api.applyRoleModelUpgrades).toHaveBeenCalledOnce();

    const currentMode = await api.getSceneMode();
    api.getSceneMode.mockResolvedValue({ ...currentMode, state: 'off', customized: true });
    await renderWorkbench(client, 'en', undefined, onSceneModeUpdated);

    await act(async () => project.resolve({ changed: [solUpgrade.fingerprint] }));
    expect(api.updateSceneMode).not.toHaveBeenCalled();

    await click(container, copy.confirm);
    expect(api.startRun).toHaveBeenCalledOnce();
    expect(api.startRun.mock.calls[0][0]).not.toHaveProperty('scenes');
  });

  test('all new labels have both translations', () => {
    const { en, zh } = MESSAGES;
    for (const group of [en.guided.m3.lineup.firstUse, en.guided.m3.launch.upgrades]) {
      for (const label of Object.values(group)) expect(label).toMatch(/^[ -~]+$/);
    }
    for (const group of [zh.guided.m3.lineup.firstUse, zh.guided.m3.launch.upgrades]) {
      for (const label of Object.values(group)) expect(label).toMatch(/\p{Script=Han}/u);
    }
  });
});
