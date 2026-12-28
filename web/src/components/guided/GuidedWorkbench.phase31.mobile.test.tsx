import { act } from 'react';
import { describe, expect, test, vi } from 'vitest';
import { BatonApiClient, type GuidedSession } from '../../api/client';
import { MESSAGES } from '../../i18n/messages';
import { dispatchWorkspaceChanged, subscribeWorkspaceChanged } from '../../lib/workspaceEvents';
import { collectElements, deferred, propsOf } from '../../testSupport/reactDom';
import {
  button, chooseModel, click, createPhase31Harness, firstL0, modelList, picker, secondL0, server,
} from './GuidedWorkbench.phase31.testSupport';

describe('Phase 31 workbench (mobile & workspace recovery)', () => {
  const { mount, mountApp } = createPhase31Harness();

  test.each(['none', 'create', 'save'])('new project honors a competing switch during %s', async during => {
    const { api, client, profiles, workspace } = server();
    profiles.last_used = null;
    const repo = await api.getWorkspaceInfo();
    api.getWorkspaceInfo.mockImplementation(async () => ({ ...repo, ...workspace }));
    const next = { path: '/new', generation: 4 };
    const pending = deferred<typeof repo & typeof next>();
    const create = vi.fn(() => pending.promise);
    client.createWorkspace = create;
    const saving = deferred<GuidedSession>();
    if (during === 'save') api.saveGuidedSession.mockReturnValueOnce(saving.promise);
    const container = await mount(client, 'zh');
    const changed = vi.fn();
    const unsubscribe = subscribeWorkspaceChanged(changed);
    const input = () => collectElements(container, el => propsOf(el)['aria-label'] === MESSAGES.zh.guided.setup.currentFolder)[0];
    const change = propsOf(input()).onChange as (event: { target: { value: string } }) => void;
    await act(async () => change({ target: { value: ' /new ' } }));
    await click(container, MESSAGES.zh.unattended.create);
    expect(create).toHaveBeenCalledExactlyOnceWith('/new', { path: '/repo', generation: 3 });
    expect(propsOf(button(container, MESSAGES.zh.guided.setup.pickFolder)).disabled).toBe(true);
    const active = during === 'none' ? next : { path: '/repo', generation: 5 };
    const saved = [{ workspace_path: next.path }, next];
    if (during === 'save') {
      Object.assign(workspace, next);
      await act(async () => pending.resolve({ ...repo, ...next }));
      // The target workbench is open and its own path save is still pending.
      expect(propsOf(input()).value).toBe(next.path);
      expect(api.saveGuidedSession.mock.calls).toEqual([saved]);
    }
    Object.assign(workspace, active);
    if (during !== 'none') await act(async () => dispatchWorkspaceChanged(active));
    await act(async () => {
      if (during === 'save') saving.reject(new Error('Superseded save'));
      else pending.resolve({ ...repo, ...next });
    });
    expect(changed.mock.calls).toEqual(during === 'save' ? [[next], [active]] : [[active]]);
    expect(api.getGuidedSession).toHaveBeenCalledTimes(during === 'save' ? 3 : 2);
    expect(propsOf(input()).value).toBe(active.path);
    expect(container.textContent).not.toContain('Superseded save');
    expect(api.saveGuidedSession.mock.calls).toEqual(during === 'create' ? [] : [saved]);
    unsubscribe();
  });

  test.each(['queued', 'failed'])('offers a %s draft for manual recovery after a mobile resize', async (state) => {
    const { api, container, toMobile, toDesktop, control, edit } = await mountApp();
    const restore = MESSAGES.en.guided.m3.session.restoreDraft;
    const value = 'Unsent blueprint details';
    await toMobile(async () => {
      await edit(value);
      if (state === 'failed') {
        api.saveGuidedSession.mockRejectedValueOnce(new Error('offline'));
        await act(async () => { await vi.advanceTimersByTimeAsync(500); });
      }
    });
    expect(collectElements(container, el => el.className === 'guided-app')).toHaveLength(0);
    await toDesktop();
    expect(control().value).toBe('');
    expect((await api.getGuidedSession()).brainstorm.guided_input).toBeUndefined();
    await click(container, restore);
    expect(control().value).toBe(value);
    expect((await api.getGuidedSession()).brainstorm.guided_input).toBe(value);
    expect(container.textContent).not.toContain(restore);
  });

  test.each(['pending', 'queued', 'return first', 'failed'])('a mobile resize honors the session reset result (%s)', async mode => {
    const { api, container, toMobile, toDesktop, control, edit } = await mountApp();
    const copy = MESSAGES.en.guided.m3.session;
    const pending = deferred<void>();
    const reset = vi.spyOn(BatonApiClient.prototype, 'resetGuidedSession').mockImplementation(async () => {
      await pending.promise;
      if (mode === 'failed') throw new Error('offline');
      return api.saveGuidedSession.getMockImplementation()!({ active_stage: 'setup',
        brainstorm: { latest_rfc_draft: '', guided_turn_snapshot: null, guided_input: '' } });
    });
    const type = async () => { await edit('Unsent notes'); };
    if (mode === 'queued') await type();
    else {
      await toMobile(type);
      await toDesktop();
      expect(container.textContent).toContain(copy.restoreDraft);
    }
    await click(container, copy.reset);
    if (mode === 'queued') {
      await act(async () => {
        button(container, copy.confirmReset).dispatchEvent(new Event('click', { bubbles: true }));
        await toMobile();
      });
    } else {
      await click(container, copy.confirmReset);
      await toMobile();
    }
    expect(collectElements(container, el => el.className === 'guided-app').map(el => propsOf(el).hidden)).toEqual([true]);
    expect(control().disabled).toBe(true);
    if (mode === 'return first') await toDesktop();
    await act(async () => pending.resolve());
    if (mode !== 'return first') await toDesktop();
    expect(reset).toHaveBeenCalledExactlyOnceWith({ path: '/repo', generation: 3 });
    expect(container.textContent.includes(copy.restoreDraft)).toBe(mode === 'failed');
    if (mode === 'failed') {
      await click(container, copy.restoreDraft);
      expect(control().value).toBe('Unsent notes');
    }
  });

  test.each(['early return', 'other provider', 'automatic'])('finishes the last model choice during a resize (%s)', async mode => {
    const { api, container, toMobile, toDesktop, deferNextSave } = await mountApp(modelList);
    const first = deferNextSave();
    await chooseModel(container, firstL0.spec);
    const expected = mode === 'automatic' ? null : mode === 'early return' ? firstL0 : secondL0;
    if (mode !== 'early return') await chooseModel(container, expected?.spec ?? null);
    await toMobile();
    if (mode === 'early return') await toDesktop();
    await act(async () => first.resolve());
    if (mode !== 'early return') await toDesktop();
    expect((await api.getGuidedSession()).brainstorm.selected_l0_model).toBe(expected?.spec ?? null);
    if (expected) expect(picker(container).textContent).toContain(expected.label);
    else expect(propsOf(picker(container))['data-empty']).toBe('true');
    expect(container.textContent).not.toContain(MESSAGES.en.guided.m3.session.restoreDraft);
  });

  test.each(['model', 'automatic', 'unavailable', 'both', 'new model', 'new text'])(
    'manual recovery names the unsaved Blueprint fields and restores only those fields (%s)', async mode => {
      const { api, container, toMobile, toDesktop, control, edit } = await mountApp(modelList);
      if (mode === 'automatic') await chooseModel(container, firstL0.spec);
      const original = await api.getGuidedSession();
      const hasText = ['both', 'new model', 'new text'].includes(mode);
      const choice = mode === 'automatic' ? null : secondL0.spec;
      await toMobile(async () => {
        api.saveGuidedSession.mockRejectedValueOnce(new Error('offline'));
        if (hasText) await edit('Unsent notes');
        await chooseModel(container, choice);
      });
      if (mode === 'unavailable') api.getL0Models.mockResolvedValue({ ...modelList, models: [firstL0] });
      await toDesktop();
      expect((await api.getGuidedSession()).brainstorm).toEqual(original.brainstorm);
      if (mode === 'new model') await chooseModel(container, firstL0.spec);
      if (mode === 'new text') await edit('Updated notes');
      const label = mode === 'new model' ? 'Restore blueprint draft'
        : mode === 'both' ? 'Restore blueprint draft and model selection' : 'Restore model selection';
      api.saveGuidedSession.mockClear();
      await click(container, label);
      const { brainstorm } = await api.getGuidedSession();
      expect(brainstorm.selected_l0_model).toBe(mode === 'new model' ? firstL0.spec : choice);
      expect(control().value).toBe(mode === 'new text' ? 'Updated notes' : hasText ? 'Unsent notes' : '');
      if (mode === 'new model') expect(api.saveGuidedSession.mock.calls[0][0].brainstorm).not.toHaveProperty('selected_l0_model');
      if (mode === 'unavailable') expect(picker(container).textContent).toContain(secondL0.spec);
      if (mode === 'automatic') expect(propsOf(picker(container))['data-empty']).toBe('true');
      expect(container.textContent).not.toContain(label);
    });

  test.each(['before chat', 'return first', 'reply first', 'next edit'])('keeps a pending chat across mobile layout changes (%s)', async order => {
    const { api, container, toMobile, toDesktop, control, edit, deferNextSave } = await mountApp();
    const firstSave = order === 'before chat' ? deferNextSave() : undefined;
    const reply = deferred<void>();
    const chat = vi.spyOn(BatonApiClient.prototype, 'brainstormChat').mockImplementation(async request => {
      await reply.promise;
      const { brainstorm } = await api.getGuidedSession();
      const turn = JSON.parse(String(brainstorm.guided_turn_snapshot));
      turn.rfc_markdown = '# Updated blueprint';
      delete turn.recommendation.panelists; // An older reply needs a recommendation refresh when visible.
      await api.saveGuidedSession({ brainstorm: { latest_rfc_draft: turn.rfc_markdown,
        messages: [...request.messages, { role: 'assistant', content: turn.reply }] } });
      return turn;
    });
    await edit('Already sent');
    await act(async () => {
      (control('guided-brainstorm__composer').onSubmit as (event: unknown) => void)({ preventDefault() {} });
    });
    expect(chat).toHaveBeenCalledTimes(order === 'before chat' ? 0 : 1);
    const next = order === 'next edit' ? 'Next question' : '';
    if (next) await edit(next);
    await toMobile();
    expect(collectElements(container, el => propsOf(el)['data-mobile-workbench'] === 'true')).toHaveLength(1);
    const desktop = collectElements(container, el => el.className === 'guided-app')[0];
    expect(propsOf(desktop).hidden).toBe(true);
    expect(collectElements(desktop, el => propsOf(el)['data-primary'] === 'true')).toHaveLength(0);
    api.getL0Models.mockClear();
    api.recommendBlueprint.mockClear();
    if (order === 'reply first') await click(container, '中文');
    await act(async () => firstSave?.resolve());
    expect(chat).toHaveBeenCalledTimes(1);
    if (order === 'return first') {
      await toDesktop();
      expect(control('guided-brainstorm__send').disabled).toBe(true);
    }
    await act(async () => reply.resolve());
    if (order !== 'return first') {
      expect(api.getL0Models).not.toHaveBeenCalled();
      expect(api.recommendBlueprint).not.toHaveBeenCalled();
      expect(collectElements(container, el => el.className === 'guided-app')).toHaveLength(0);
      await toDesktop();
      expect(api.getL0Models).toHaveBeenCalledOnce();
      expect(api.recommendBlueprint).toHaveBeenCalled();
    }
    expect(control().value).toBe(next);
    expect((await api.getGuidedSession()).brainstorm.guided_input).toBe(next);
    expect(chat).toHaveBeenCalledTimes(1);
  });
});
