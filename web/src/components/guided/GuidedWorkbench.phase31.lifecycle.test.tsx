import { act } from 'react';
import { onTestFinished, describe, expect, test, vi } from 'vitest';
import {
  ApiError, BatonApiClient, type GuidedSession, type LineupProfilesResponse, type SceneModeResponse,
} from '../../api/client';
import { checkRfcReadiness } from '../../api/offlineRfc';
import { dispatchWorkspaceChanged } from '../../lib/workspaceEvents';
import { phasePreview } from '../../testSupport/phasePreview';
import { LAUNCH_NOW_SEC } from '../../testSupport/launch';
import { MESSAGES } from '../../i18n/messages';
import { clickNode, collectElements, deferred, flush, propsOf, TestNode, type TestElement } from '../../testSupport/reactDom';
import type { ProviderQuotaEntry } from '../../types/graph';
import {
  button, click, createPhase31Harness, modelList, server, sheet, singlePrimary,
} from './GuidedWorkbench.phase31.testSupport';

describe('Phase 31 workbench (lifecycle, readiness & first-use)', () => {
  const { mount, renderWorkbench, mountApp, open } = createPhase31Harness();

  test.each([false, true])('慢会话、设置和扫描逐轮替换，旧失败不覆盖新结果（连续目录读取 %s）', async repeat => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] });
    onTestFinished(() => { vi.useRealTimers(); });
    const { api, client } = server();
    const late = deferred<never>();
    api.getGuidedSession.mockReturnValueOnce(late.promise);
    api.getLineupProfiles.mockReturnValueOnce(late.promise);
    api.scanCliRegistry.mockReturnValueOnce(late.promise);
    const container = await mount(client, 'zh');
    const retry = (root = container) => root.find('*', el => el.hasAttribute('data-retry-wait'));
    const folder = vi.fn<(signal?: AbortSignal) => Promise<never>>(() => late.promise);
    for (const stage of ['session', 'settings', 'tools', ...(repeat ? ['folder', 'folder'] : [])]) {
      await act(async () => { await vi.advanceTimersByTimeAsync(3999); });
      expect(retry()).toBeUndefined();
      await act(async () => { await vi.advanceTimersByTimeAsync(1); });
      expect(retry()?.getAttribute('data-retry-wait')).toBe(stage);
      if (stage === 'settings') {
        expect(api.scanCliRegistry).not.toHaveBeenCalled();
        expect(container.textContent).not.toContain(MESSAGES.zh.guided.setup.scanning);
      }
      if (stage === 'tools') {
        await clickNode(container.find('*', el => el.className === 'readiness-capsule__pill')!);
        if (repeat) api.getWorkspaceInfo.mockImplementationOnce(folder).mockImplementationOnce(folder);
      }
      const signal = folder.mock.lastCall?.[0];
      if (stage === 'folder') expect(signal?.aborted).toBe(false);
      if (stage === 'session' || stage === 'settings') await clickNode(retry()!);
      else {
        const run = propsOf(retry(sheet(container))!).onClick as (event: object) => void;
        await act(async () => run({ currentTarget: { offsetHeight: 44 } }));
        expect(sheet(container).find('*', el => el.className === 'guided-workbench__retry')?.style.minHeight).toBe('44px');
      }
      if (stage === 'folder') expect(signal?.aborted).toBe(true);
    }
    expect(folder).toHaveBeenCalledTimes(repeat ? 2 : 0);
    expect(api.getWorkspaceInfo).toHaveBeenCalledTimes(repeat ? 5 : 3);
    await act(async () => late.reject(Error('late')));
    expect(api.getGuidedSession).toHaveBeenCalledTimes(2);
    expect(api.scanCliRegistry).toHaveBeenCalledTimes(2);
    expect(container.textContent).not.toContain('late');
    expect(retry()).toBeUndefined();
  });

  test.each(['pending', 'preview', 'adopted', 'confirming', 'failed reset'])('preserves RFC formatting across a mobile resize (%s)', async order => {
    const { api, container, toMobile, toDesktop, control, edit } = await mountApp(modelList);
    let copy = MESSAGES.en.guided.pasteRfc;
    const answer = deferred<void>();
    const check = vi.spyOn(BatonApiClient.prototype, 'checkRfc').mockImplementation(async text => checkRfcReadiness(text));
    const format = vi.spyOn(BatonApiClient.prototype, 'formatRfc').mockImplementation(async ({ model_spec }) => {
      await answer.promise;
      return { rfc_markdown: '# Formatted', responding_model: model_spec, readiness: checkRfcReadiness('# Formatted') };
    });
    const editor = 'rfc-step__markdown';
    async function waitForCheck(action: () => Promise<void>) {
      vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] });
      try {
        await action();
        await act(async () => { await vi.advanceTimersByTimeAsync(400); });
      } finally { vi.useRealTimers(); }
    }
    await waitForCheck(() => edit('# Original', editor));
    await click(container, copy.draftActions.formatWithModel);
    if (order !== 'pending') {
      await click(container, copy.format.start);
      await act(async () => answer.resolve());
    }
    const adopted = order !== 'pending' && order !== 'preview';
    if (adopted) await click(container, copy.format.adopt);
    const openDialogs = () => collectElements(container, el => el.tagName === 'DIALOG' && el.open);
    if (order === 'confirming') {
      await edit('# Manual', editor);
      await click(container, copy.format.restoreOriginal);
      expect(openDialogs()).toHaveLength(1);
    }
    const reset = deferred<GuidedSession>();
    if (order === 'failed reset') {
      vi.spyOn(BatonApiClient.prototype, 'resetGuidedSession').mockReturnValue(reset.promise);
      await click(container, MESSAGES.en.guided.m3.session.reset);
      await click(container, MESSAGES.en.guided.m3.session.confirmReset);
    }
    api.getL0Models.mockClear();
    check.mockClear();
    if (order === 'pending') {
      await act(async () => {
        button(container, copy.format.start).dispatchEvent(new Event('click', { bubbles: true }));
        await toMobile();
      });
      await click(container, '中文');
      copy = MESSAGES.zh.guided.pasteRfc;
      await act(async () => answer.resolve());
    } else await toMobile();
    if (order === 'failed reset') await act(async () => reset.reject(Error('offline')));
    expect(openDialogs()).toHaveLength(0);
    expect(collectElements(container, el => el.className === 'guided-app').map(el => propsOf(el).hidden)).toEqual([true]);
    expect(api.getL0Models).not.toHaveBeenCalled();
    expect(check).not.toHaveBeenCalled();
    await waitForCheck(toDesktop);
    if (order === 'pending') expect(api.getL0Models).toHaveBeenCalledOnce();
    if (adopted) expect(check).toHaveBeenCalledExactlyOnceWith(order === 'confirming' ? '# Manual' : '# Formatted');
    expect(openDialogs()).toHaveLength(0);
    expect(control(editor).value).toBe(order === 'confirming' ? '# Manual' : adopted ? '# Formatted' : '# Original');
    if (order === 'adopted') {
      api.recommendBlueprint.mockClear().mockRejectedValueOnce(new Error('offline'));
      await click(container, copy.reviewDraftLaunch);
      await toMobile();
      await toDesktop();
      expect(api.recommendBlueprint).toHaveBeenCalledOnce();
      await click(container, copy.retry);
      expect(api.recommendBlueprint).toHaveBeenCalledTimes(2);
    }
    if (!adopted) await click(container, copy.format.adopt);
    await click(container, copy.format.restoreOriginal);
    if (order === 'confirming') await click(openDialogs()[0], copy.format.restoreOriginal);
    expect(control(editor).value).toBe('# Original');
    expect(format).toHaveBeenCalledTimes(1);
    expect(format.mock.calls[0][1]?.aborted).toBe(false);
  });

  test('recovering a pasted RFC respects a newer manual clear in the chat box', async () => {
    const { api, container, toMobile, toDesktop, edit } = await mountApp();
    await api.saveGuidedSession({ brainstorm: { guided_input: 'Saved text' } });
    await edit('Unsent text');
    await edit('# Unsent RFC', 'rfc-step__markdown');
    await toMobile();
    await toDesktop();
    await edit('');
    await click(container, MESSAGES.en.guided.m3.session.restoreDraft);
    expect((await api.getGuidedSession()).brainstorm).toMatchObject({ guided_input: '', guided_pasted_rfc: '# Unsent RFC' });
  });

  test('a custom scene PUT completed in mobile view reaches the next desktop launch', async () => {
    const { api, container, toMobile, toDesktop } = await mountApp();
    const copy = MESSAGES.en.guided.m3.launch;
    const put = deferred<SceneModeResponse>();
    api.updateSceneMode.mockReturnValueOnce(put.promise);
    await click(container, copy.action);
    await click(container, copy.upgrades.all);
    expect(api.updateSceneMode).toHaveBeenCalledOnce();
    const table = api.updateSceneMode.mock.calls[0][0].table!;
    expect(table.backend_core.review).toEqual(['codex_sub:gpt-6.3-sol@medium']);
    await toMobile();
    expect(collectElements(container, el => propsOf(el)['data-mobile-workbench'] === 'true')).toHaveLength(1);
    const saved = { ...await api.getSceneMode(), table };
    await act(async () => put.resolve(saved));
    api.queryModelUpgrades.mockResolvedValue({ upgrades: [], refreshing: false });
    await toDesktop();
    await click(container, copy.action);
    await click(container, copy.confirm);
    expect(api.startRun.mock.calls[0][0].scenes?.backend_core.review).toEqual(['codex_sub:gpt-6.3-sol@medium']);
  });

  test('App requests one background refresh after local initialization, independent of opening the card', async () => {
    const { api, container } = await mountApp();
    expect(api.refreshModelCatalogInBackground).toHaveBeenCalledOnce();
    expect(api.queryModelUpgrades).not.toHaveBeenCalled();
    await click(container, MESSAGES.en.guided.m3.launch.action);
    expect(api.refreshModelCatalogInBackground).toHaveBeenCalledTimes(2);
    expect(api.queryModelUpgrades).toHaveBeenCalledOnce();
  });

  test.each(['en', 'zh'] as const)('first use waits for a successful retry (%s)', async locale => {
    const { api, client, profiles } = server({ draft: true });
    profiles.last_used = null;
    const copy = MESSAGES[locale].guided.m3;
    const first = copy.lineup.firstUse;
    const save = deferred<LineupProfilesResponse>();
    api.saveLastUsedLineup.mockReturnValueOnce(save.promise);
    const container = await mount(client, locale);
    singlePrimary(container, first.accept);
    const dialog = sheet(container);
    expect(dialog.open).toBe(true);
    expect(dialog.hasAttribute('hidden')).toBe(false);
    expect(dialog.hasAttribute('inert')).toBe(false);
    expect(collectElements(dialog, el => el.tagName === 'H2')[0].textContent)
      .toBe(MESSAGES[locale].guided.m3.readiness.panelTitle);
    await click(container, first.accept);
    expect((await api.getGuidedSession()).active_stage).toBe('setup');
    await act(async () => save.reject(new Error('write failed')));
    expect(container.textContent).toContain(first.failed);
    await click(container, first.accept);
    expect(api.saveLastUsedLineup).toHaveBeenCalledTimes(2);
    expect(api.saveLastUsedLineup.mock.calls[1][0]).toEqual(api.saveLastUsedLineup.mock.calls[0][0]);
    expect((await api.getGuidedSession()).active_stage).toBe('blueprint');
    expect(sheet(container).open).toBe(false);
    expect(sheet(container).hasAttribute('hidden')).toBe(true);
    expect(sheet(container).hasAttribute('inert')).toBe(true);
    expect(propsOf(button(container, copy.launch.action)).disabled).toBe(false);
    await click(container, copy.launch.action);
    await click(container, copy.launch.confirm);
    expect(api.startRun).toHaveBeenCalledOnce();
  });

  test.each([true, false])('manual setup releases the gate and reflects last_used persistence (%s)', async saved => {
    const { api, client, profiles } = server({ draft: true });
    profiles.last_used = null;
    const save = deferred<LineupProfilesResponse>();
    api.saveLastUsedLineup.mockReturnValueOnce(save.promise);
    const copy = MESSAGES.en.guided.m3;
    const container = await mount(client, 'en');
    await click(container, copy.lineup.firstUse.manual);
    const drawer = collectElements(container, el => propsOf(el).className === 'guided-launch-bar__drawer')[0];
    expect(drawer.open).toBe(true);
    expect(button(container, copy.launch.action).getAttribute('aria-disabled')).toBe('true');
    expect(container.textContent).toContain(copy.lineup.firstUse.blocked);
    const picker = collectElements(drawer, el => el.tagName === 'BUTTON'
      && el.getAttribute('aria-haspopup') === 'listbox' && el.textContent?.includes('gpt-6.2-astra'))[0];
    expect(picker).toBeDefined();
    await act(async () => { picker.dispatchEvent(new Event('click', { bubbles: true })); });
    const auto = collectElements(container.ownerDocument.body as unknown as TestNode, el =>
      el.getAttribute('data-model-picker-row') === 'auto')[0];
    expect(auto).toBeDefined();
    await act(async () => { auto.dispatchEvent(new Event('click', { bubbles: true })); });
    expect(propsOf(button(container, copy.launch.action)).disabled).toBe(false);
    const readiness = collectElements(container, el => propsOf(el).className === 'readiness-capsule__pill')[0];
    await act(async () => { readiness.dispatchEvent(new Event('click', { bubbles: true })); });
    expect(propsOf(readiness)['aria-expanded']).toBe(true);
    expect(sheet(container).open).toBe(true);
    expect(sheet(container).hasAttribute('hidden')).toBe(false);
    // The lineup edit stays local until launch, so the session is also still untouched here.
    expect((await api.getGuidedSession()).workflow.lineup.customized).not.toBe(true);
    await act(async () => { readiness.dispatchEvent(new Event('click', { bubbles: true })); });
    expect(sheet(container).open).toBe(false);
    expect(sheet(container).hasAttribute('hidden')).toBe(true);
    expect(sheet(container).hasAttribute('inert')).toBe(true);
    expect(api.saveLastUsedLineup).not.toHaveBeenCalled();
    await click(container, copy.launch.action);
    await click(container, copy.launch.confirm);
    expect(api.startRun.mock.calls[0][0].lineup?.customized).toBe(true);
    expect(api.saveLastUsedLineup).toHaveBeenCalledOnce();
    expect(api.startRun.mock.invocationCallOrder[0]).toBeLessThan(api.saveLastUsedLineup.mock.invocationCallOrder[0]);
    const manual = api.saveLastUsedLineup.mock.calls[0][0];
    await act(async () => {
      if (saved) {
        profiles.last_used = { profile_id: null, profile_name: null, model_overrides: {}, ...manual, updated_at: 1 };
        save.resolve(profiles);
      } else save.reject(new Error('offline'));
    });
    const pill = collectElements(container, el => propsOf(el).className === 'readiness-capsule__pill')[0];
    await act(async () => { pill.dispatchEvent(new Event('click', { bubbles: true })); });
    expect(propsOf(pill)['aria-expanded']).toBe(true);
    expect(sheet(container).open).toBe(true);
    expect(container.textContent.includes(copy.lineup.firstUse.title)).toBe(!saved);
    expect(api.startRun.mock.calls[0][0].lineup?.model_overrides).toEqual(manual.model_overrides);
    expect(manual.model_overrides).not.toHaveProperty('critical_executor');
    expect((await api.getGuidedSession()).workflow.lineup.model_overrides)
      .toEqual({ ...manual.model_overrides, critical_executor: null });
    expect(api.saveLastUsedLineup).toHaveBeenCalledOnce();
  });

  test('the capsule and the dock keep the same readiness state and pending count through cooldown expiry, refresh, partial readiness and a failed check', async () => {
    const cooldown: ProviderQuotaEntry[] = [{
      provider: 'codex_sub', cooldown_until: LAUNCH_NOW_SEC + 60, consecutive_429s: 1, reset_at: null,
      quota_kind: 'unknown', rate_limit_summary: '',
    }];
    const { api, client } = server({ draft: true, quotas: cooldown });
    const container = await mount(client, 'en', undefined, undefined, { liveNowSec: LAUNCH_NOW_SEC });
    await flush();
    const within = (parent: TestElement, name: string) => collectElements(parent, el => el.className.split(/\s+/).includes(name));
    const both = (state: string, count: number) => {
      const capsule = within(container, 'readiness-capsule')[0];
      const dock = within(container, 'guided-launch-bar')[0];
      expect(capsule.getAttribute('data-state')).toBe(state);
      expect(dock.getAttribute('data-state')).toBe(state);
      expect(capsule.getAttribute('data-pending-count')).toBe(String(count));
      expect(dock.getAttribute('data-pending-count')).toBe(String(count));
      // What both ends actually show, in the user's language.
      const shown = MESSAGES.en.guided.m3.readiness;
      const label = shown[state as 'ready' | 'partial' | 'blocked' | 'cooldown' | 'checking'];
      const pending = shown.pendingCount.replace('{count}', String(count));
      expect(within(capsule, 'readiness-capsule__label').map(el => el.textContent)).toEqual([count ? MESSAGES.en.guided.workbench.issueCount.replace('{count}', String(count)) : label]);
      expect(within(dock, 'action-dock__summary').map(el => el.textContent)).toEqual([count ? `${label} · ${pending}` : label]);
      return capsule;
    };
    const quotaPills = () => within(container, 'readiness-capsule__quota-pill');
    const refresh = () => act(async () => {
      within(container, 'readiness-capsule__refresh')[0].dispatchEvent(new Event('click', { bubbles: true }));
    });

    expect(both('cooldown', 1)).toBeDefined();
    expect(quotaPills()).toHaveLength(1);
    await renderWorkbench(client, 'en', undefined, undefined, { liveNowSec: LAUNCH_NOW_SEC + 60 });
    both('ready', 0);
    expect(quotaPills()).toHaveLength(0);

    const repo = await api.getWorkspaceInfo.mock.results[0].value;
    const changed = deferred<typeof repo>();
    api.getWorkspaceInfo.mockReturnValueOnce(changed.promise);
    await refresh();
    both('checking', 0);
    const other = { ...repo, path: '/other' };
    await act(async () => changed.resolve(other));
    expect(both('blocked', 1).getAttribute('data-failed')).toBe('true');
    expect(api.scanCliRegistry).toHaveBeenCalledOnce();

    const scan = await api.scanCliRegistry.mock.results[0].value;
    api.scanCliRegistry.mockResolvedValueOnce({
      ...scan, lineup: { ...scan.lineup, roles: { critical_executor: 'other' }, providers_ready: ['other'] },
    });
    await refresh();
    expect(api.scanCliRegistry).toHaveBeenLastCalledWith('/repo', true, expect.any(AbortSignal));
    both('partial', 1);
    expect(within(container, 'readiness-capsule__folder')[0].textContent).toBe('repo');

    api.scanCliRegistry.mockRejectedValueOnce(new Error('scan failed'));
    await refresh();
    expect(both('blocked', 1).getAttribute('data-failed')).toBe('true');

    api.scanCliRegistry.mockResolvedValueOnce(structuredClone(scan));
    await refresh();
    both('ready', 0);
    expect(quotaPills()).toHaveLength(0);
    const workspace = { path: other.path, generation: 4 };
    api.getWorkspaceInfo.mockResolvedValue(other);
    api.getGuidedSession.mockResolvedValue({ ...await api.getGuidedSession(), workspace, workspace_path: other.path });
    await act(async () => dispatchWorkspaceChanged(workspace));
    expect(container.find('*', el => el.className === 'readiness-capsule__folder')?.textContent).toBe('other');
  });

  test.each(['en', 'zh'] as const)('a configured user reaches Blueprint automatically (%s)', async (locale) => {
    const { api, client, profiles, fetch } = server();
    const read = deferred<LineupProfilesResponse>();
    api.getLineupProfiles.mockReturnValueOnce(read.promise);
    const container = await mount(client, locale);
    expect(api.getLineupProfiles).toHaveBeenCalled();
    expect((await api.getGuidedSession()).active_stage).toBe('setup');
    await act(async () => read.resolve(profiles));
    const body = collectElements(container, el => propsOf(el).className === 'guided-workbench__body')[0];
    expect(propsOf(body)['data-step']).toBe('brainstorm');
    expect((await api.getGuidedSession()).active_stage).toBe('blueprint');
    expect(api.saveLastUsedLineup).not.toHaveBeenCalled();
    expect(container.textContent).not.toContain(MESSAGES[locale].guided.m3.lineup.firstUse.title);
    expect(fetch.mock.calls.map(([url]) => url)).toEqual([]);
  });

  test('a failed profile read does not prompt or overwrite the last team', async () => {
    const { client, api } = server();
    api.getLineupProfiles.mockRejectedValue(new Error('read failed'));
    const container = await mount(client, 'en');
    expect((await api.getGuidedSession()).active_stage).toBe('blueprint');
    expect(container.textContent).not.toContain(MESSAGES.en.guided.m3.lineup.firstUse.title);
    expect(api.saveLastUsedLineup).not.toHaveBeenCalled();
  });

  test.each(['first use', 'failed lookup'])('restored blueprint waits for profiles (%s)', async outcome => {
    const { client, api, profiles } = server({ draft: true, restored: true });
    const read = deferred<LineupProfilesResponse>();
    api.getLineupProfiles.mockReturnValue(read.promise);
    const container = await mount(client, 'en');
    const copy = MESSAGES.en.guided.m3.launch;
    const action = button(container, copy.action);
    expect(propsOf(action).disabled).toBe(true);
    if (outcome === 'first use') {
      await act(async () => read.resolve({ ...profiles, last_used: null }));
      expect(action.getAttribute('aria-disabled')).toBe('true');
      expect(api.startRun).not.toHaveBeenCalled();
    } else {
      await act(async () => read.reject(new Error('offline')));
      await click(container, copy.action);
      await click(container, copy.confirm);
      expect(api.startRun).toHaveBeenCalledOnce();
    }
  });

  test('a failed preview blocks launch until the project confirms it uses legacy limits', async () => {
    const { client, api, workspace } = server({ draft: true });
    const { guided, unattended } = MESSAGES.en;
    api.previewUnattended.mockRejectedValueOnce(new Error('offline'));
    const container = await mount(client, 'en');
    await click(container, guided.m3.launch.action);
    expect(propsOf(button(container, guided.m3.launch.confirm)).disabled).toBe(true);
    expect(api.startRun).not.toHaveBeenCalled();
    await click(container, `${unattended.limits} · ${guided.relay.retry}`);
    expect(api.previewUnattended.mock.calls[1][0].expected_workspace).toEqual(workspace);
    await click(container, guided.m3.launch.confirm);
    expect(api.startRun).toHaveBeenCalledOnce();
    expect(api.startRun.mock.calls[0][0]).not.toHaveProperty('unattended');
  });

  test.each([false, true])('a changed phase preview requires a fresh confirmation (revision %s)', async replan => {
    const { client, api, workspace } = server({ draft: true, replan });
    let confirmation = 'first';
    const preview = api.previewUnattended.mockImplementation(async () => phasePreview(workspace, true, confirmation));
    const send = replan ? api.requestChanges : api.startRun;
    send.mockRejectedValueOnce(new ApiError(409, 'changed', { code: 'UNATTENDED_PREVIEW_CHANGED' }));
    const container = await mount(client, 'en');
    const copy = MESSAGES.en.guided.m3.launch;
    await click(container, copy.action);
    expect(preview.mock.calls[0][0]).toMatchObject({ expected_workspace: workspace, parent_run_id: replan ? 'parent' : undefined });
    await click(container, copy.confirm);
    const sent = (i: number) => replan ? api.requestChanges.mock.calls[i][4] : api.startRun.mock.calls[i][0].unattended;
    expect(sent(0)).toEqual({ confirmation });
    const workflow = (await api.getGuidedSession()).workflow;
    expect(workflow.guided_pending_launch).toBeNull();
    expect(workflow.launch_request_id).toBeNull();
    expect(container.textContent).toContain(MESSAGES.en.unattended.UNATTENDED_PREVIEW_CHANGED);
    confirmation = 'second';
    await click(container, copy.action);
    expect(container.textContent).toContain(MESSAGES.en.unattended.UNATTENDED_PREVIEW_CHANGED);
    expect(send).toHaveBeenCalledOnce();
    await click(container, copy.confirm);
    expect(sent(1)).toEqual({ confirmation });
    expect(preview).toHaveBeenCalledTimes(2);
    if (!replan) expect(api.startRun.mock.calls[1][0].launch_request_id).not.toBe(api.startRun.mock.calls[0][0].launch_request_id);
  });

  test('replan keeps the inherited team and requests a child without upgrade writes', async () => {
    const { api, container, copy, labels, replay } = await open({ replan: true });
    expect(container.textContent).not.toContain(labels.all);
    expect(api.queryModelUpgrades).not.toHaveBeenCalled();
    await click(container, copy.confirm);
    expect(api.requestChanges.mock.calls[0]?.[0]).toBe('parent');
    expect(api.startRun).not.toHaveBeenCalled();
    expect((await api.getGuidedSession()).workflow.lineup).toMatchObject(replay.lineup);
    expect(api.applyRoleModelUpgrades).not.toHaveBeenCalled();
  });
});
