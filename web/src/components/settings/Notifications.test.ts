import { act, createElement } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, describe, expect, test, vi } from 'vitest';
import { ApiError, type BatonApiClient, type NotificationSettingsResponse } from '../../api/client';
import { I18nProvider } from '../../i18n';
import { MESSAGES } from '../../i18n/messages';
import { collectElements, propsOf, stubTestDom, type TestElement } from '../../testSupport/reactDom';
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

async function mount(client: BatonApiClient, local = true, onSaved?: () => void, onToast?: () => void) {
  const { container, root } = stubTestDom(createRoot, { stubGlobal: vi.stubGlobal });
  mountedRoot = root as unknown as Root;
  await act(async () => {
    mountedRoot!.render(createElement(
      I18nProvider,
      { children: createElement(Notifications, { client, permission: 'granted', requestPermission: async () => {}, local, onSaved, onToast }) },
    ));
  });
  await act(async () => { await Promise.resolve(); });
  return container;
}

const pref = (container: TestElement, key: string) =>
  collectElements(container, (el) => propsOf(el)['data-notif-pref'] === key)[0];
const click = (el: TestElement) => act(async () => { el.dispatchEvent(new Event('click', { bubbles: true })); });
const saveButtons = (container: TestElement) =>
  collectElements(container, (el) => propsOf(el)['data-quiet-hours-save'] !== undefined);
const WORKSPACE = { path: '/repo', generation: 3 };

describe('Notifications settings', () => {
  test('each switch saves by itself, with the workspace it was read from', async () => {
    const putNotificationSettings = vi.fn(async (patch: object) => sampleSettings(patch));
    const onSaved = vi.fn();
    const client = {
      getNotificationSettings: vi.fn(async () => sampleSettings()), putNotificationSettings,
    } as unknown as BatonApiClient;
    const onToast = vi.fn();
    const container = await mount(client, true, onSaved, onToast);
    await click(pref(container, 'on_paused'));
    expect(putNotificationSettings).toHaveBeenCalledExactlyOnceWith({ on_paused: false }, WORKSPACE);
    expect(pref(container, 'on_paused').attributes['aria-checked']).toBe('false');
    expect(saveButtons(container)).toHaveLength(0);
    expect(onToast).toHaveBeenCalledWith(MESSAGES.en.settings.quietHoursSaved, 'ok');
    expect(onSaved).toHaveBeenCalledTimes(1);
  });

  test('times and time zone wait for the one Save button, and a switch keeps what is being typed', async () => {
    const putNotificationSettings = vi.fn(async (patch: object) => sampleSettings(patch));
    const client = {
      getNotificationSettings: vi.fn(async () => sampleSettings()), putNotificationSettings,
    } as unknown as BatonApiClient;
    const container = await mount(client, true);
    expect(collectElements(container, (el) => propsOf(el)['data-primary'] === 'true')).toHaveLength(0);
    const zone = () => collectElements(container, (el) => propsOf(el)['data-quiet-hours-timezone'] !== undefined)[0];
    await act(async () => { (propsOf(zone()).onChange as (e: object) => void)({ target: { value: 'UTC' } }); });
    await click(pref(container, 'quiet_hours_enabled'));
    expect(putNotificationSettings).toHaveBeenLastCalledWith({ quiet_hours_enabled: true }, WORKSPACE);
    expect(propsOf(zone()).value).toBe('UTC');
    expect(collectElements(container, (el) => propsOf(el)['data-primary'] === 'true')).toHaveLength(1);
    await click(saveButtons(container)[0]);
    expect(putNotificationSettings).toHaveBeenLastCalledWith({ quiet_hours_timezone: 'UTC' }, WORKSPACE);
    expect(saveButtons(container)).toHaveLength(0);
  });

  test('with the engine switch off, how and what to alert are locked with the reason; quiet hours stay usable', async () => {
    const client = {
      getNotificationSettings: vi.fn(async () => sampleSettings({ enabled: false })),
      putNotificationSettings: vi.fn(async (patch: object) => sampleSettings(patch)),
    } as unknown as BatonApiClient;
    const container = await mount(client, true);
    const copy = MESSAGES.en.settings;
    for (const key of ['desktop_toast', 'terminal_bell', 'on_waiting_human', 'on_ready_for_final_gate', 'on_failed', 'on_paused']) {
      const control = pref(container, key);
      expect(propsOf(control).disabled, key).toBe(true);
      const reason = collectElements(container, (el) => el.attributes.id === control.attributes['aria-describedby'])[0];
      expect([copy.prefsDisabled, copy.prefsMasterOff].some((text) => reason.textContent.includes(text)), key).toBe(true);
    }
    // Quiet hours also hold back browser notifications and sounds.
    expect(propsOf(pref(container, 'quiet_hours_enabled')).disabled).toBe(false);
    await click(pref(container, 'enabled'));
    expect(propsOf(pref(container, 'on_failed')).disabled).toBe(false);
  });

  test('409 WORKSPACE_CHANGED keeps the saved value, local edits and refreshes workspace identity', async () => {
    const refreshSpy = vi.spyOn(assistantStore, 'refreshWorkspaceInfo').mockResolvedValue(undefined as never);
    const client = {
      getNotificationSettings: vi.fn(async () => sampleSettings()),
      putNotificationSettings: vi.fn(async () => { throw new ApiError(409, 'Workspace changed', { code: 'WORKSPACE_CHANGED' }); }),
    } as unknown as BatonApiClient;

    const container = await mount(client, true);
    const start = collectElements(container, (el) => propsOf(el)['data-quiet-hours-start'] !== undefined)[0];
    await act(async () => { (propsOf(start).onChange as (e: object) => void)({ target: { value: '21:00' } }); });
    await click(saveButtons(container)[0]);
    expect(refreshSpy).toHaveBeenCalledTimes(1);
    expect(collectElements(container, (el) => propsOf(el)['data-quiet-hours-note'] === 'err')).toHaveLength(1);
    expect(saveButtons(container)).toHaveLength(1);
    await click(pref(container, 'on_failed'));
    expect(pref(container, 'on_failed').attributes['aria-checked']).toBe('true');
  });

  test('load error does not display defaults and remote session stays read-only', async () => {
    const errClient = {
      getNotificationSettings: vi.fn(async () => { throw new Error('boom'); }),
      putNotificationSettings: vi.fn(),
      testNotifications: vi.fn(),
    } as unknown as BatonApiClient;
    const errContainer = await mount(errClient, true);
    expect(pref(errContainer, 'quiet_hours_enabled')).toBeUndefined();
    expect(errContainer.textContent).toContain('Could not load notification settings.');

    act(() => { mountedRoot?.unmount(); });
    const remoteClient = {
      getNotificationSettings: vi.fn(async () => sampleSettings()),
      putNotificationSettings: vi.fn(),
      testNotifications: vi.fn(),
    } as unknown as BatonApiClient;
    const remoteContainer = await mount(remoteClient, false);
    expect(propsOf(pref(remoteContainer, 'quiet_hours_enabled')).disabled).toBe(true);
    expect(remoteContainer.textContent).toContain(MESSAGES.en.settings.quietHoursLocalOnly);
  });
});
