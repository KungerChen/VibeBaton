import { act, createElement } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, describe, expect, test, vi } from 'vitest';
import { ApiError, type BatonApiClient, type NotificationSettingsResponse } from '../../api/client';
import { I18nProvider } from '../../i18n';
import { collectElements, propsOf, stubTestDom } from '../../testSupport/reactDom';
import { assistantStore } from '../assistant/assistantStore';
import { Notifications } from './Notifications';

function sampleSettings(over: Partial<NotificationSettingsResponse> = {}): NotificationSettingsResponse {
  return {
    enabled: true, desktop_toast: true, terminal_bell: false,
    on_waiting_human: true, on_ready_for_final_gate: true, on_failed: true, on_paused: true,
    on_long_cooldown_sec: 300,
    quiet_hours_enabled: false, quiet_hours_start: '22:00', quiet_hours_end: '08:00', quiet_hours_timezone: '',
    webhook_url_masked: '', server_timezone: 'UTC',
    workspace: { path: '/repo', generation: 3 },
    ...over,
  };
}

let mountedRoot: Root | null = null;
afterEach(() => {
  act(() => { mountedRoot?.unmount(); });
  mountedRoot = null;
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

async function mount(client: BatonApiClient, local = true, onSaved?: () => void) {
  const { container, root } = stubTestDom(createRoot, { stubGlobal: vi.stubGlobal });
  mountedRoot = root as unknown as Root;
  await act(async () => {
    mountedRoot!.render(createElement(
      I18nProvider,
      { initialLocale: 'en', children: createElement(Notifications, { client, permission: 'granted', requestPermission: async () => {}, local, onSaved }) },
    ));
  });
  await act(async () => { await Promise.resolve(); });
  return container;
}

describe('Notifications settings quiet hours', () => {
  test('clean state has zero primary buttons; editing shows one Save button and saves with expected_workspace', async () => {
    const putNotificationSettings = vi.fn(async () => sampleSettings({ quiet_hours_enabled: true }));
    const onSaved = vi.fn();
    const client = {
      getNotificationSettings: vi.fn(async () => sampleSettings()),
      putNotificationSettings,
      testNotifications: vi.fn(async () => ({ channels: [] })),
    } as unknown as BatonApiClient;

    const container = await mount(client, true, onSaved);
    expect(collectElements(container, (el) => propsOf(el)['data-primary'] === 'true')).toHaveLength(0);
    const toggle = collectElements(container, (el) => propsOf(el)['data-quiet-hours-enabled'] !== undefined)[0];
    await act(async () => { (propsOf(toggle).onClick as (() => void) | undefined)?.(); });
    if (collectElements(container, (el) => propsOf(el)['data-quiet-hours-save'] !== undefined).length === 0) {
      await act(async () => { toggle.dispatchEvent(new Event('click', { bubbles: true })); });
    }
    const saveBtns = collectElements(container, (el) => propsOf(el)['data-primary'] === 'true');
    expect(saveBtns).toHaveLength(1);
    await act(async () => { saveBtns[0].dispatchEvent(new Event('click', { bubbles: true })); });
    expect(putNotificationSettings).toHaveBeenCalledWith({ quiet_hours_enabled: true }, { path: '/repo', generation: 3 });
    expect(onSaved).toHaveBeenCalledTimes(1);
  });

  test('409 WORKSPACE_CHANGED preserves local edits and refreshes workspace identity', async () => {
    const refreshSpy = vi.spyOn(assistantStore, 'refreshWorkspaceInfo').mockResolvedValue();
    const client = {
      getNotificationSettings: vi.fn(async () => sampleSettings()),
      putNotificationSettings: vi.fn(async () => { throw new ApiError(409, 'Workspace changed', { code: 'WORKSPACE_CHANGED' }); }),
      testNotifications: vi.fn(async () => ({ channels: [] })),
    } as unknown as BatonApiClient;

    const container = await mount(client, true);
    const toggle = collectElements(container, (el) => propsOf(el)['data-quiet-hours-enabled'] !== undefined)[0];
    await act(async () => { toggle.dispatchEvent(new Event('click', { bubbles: true })); });
    const saveBtn = collectElements(container, (el) => propsOf(el)['data-quiet-hours-save'] !== undefined)[0];
    await act(async () => { saveBtn.dispatchEvent(new Event('click', { bubbles: true })); });
    expect(refreshSpy).toHaveBeenCalledTimes(1);
    expect(collectElements(container, (el) => propsOf(el)['data-quiet-hours-note'] === 'err')).toHaveLength(1);
    expect(collectElements(container, (el) => propsOf(el)['data-quiet-hours-save'] !== undefined)).toHaveLength(1);
  });

  test('load error does not display defaults and remote session stays read-only', async () => {
    const errClient = {
      getNotificationSettings: vi.fn(async () => { throw new Error('boom'); }),
      putNotificationSettings: vi.fn(),
      testNotifications: vi.fn(),
    } as unknown as BatonApiClient;
    const errContainer = await mount(errClient, true);
    expect(collectElements(errContainer, (el) => propsOf(el)['data-quiet-hours-enabled'] !== undefined)).toHaveLength(0);
    expect(errContainer.textContent).toContain('Could not load notification settings.');

    act(() => { mountedRoot?.unmount(); });
    const remoteClient = {
      getNotificationSettings: vi.fn(async () => sampleSettings()),
      putNotificationSettings: vi.fn(),
      testNotifications: vi.fn(),
    } as unknown as BatonApiClient;
    const remoteContainer = await mount(remoteClient, false);
    const toggle = collectElements(remoteContainer, (el) => propsOf(el)['data-quiet-hours-enabled'] !== undefined)[0];
    expect(propsOf(toggle).disabled).toBe(true);
  });
});
