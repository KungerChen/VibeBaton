import { act, createElement, Fragment, useState } from 'react';
import { afterEach, describe, expect, test, vi } from 'vitest';
import { ApiError, type BatonApiClient, type NotificationSettingsResponse } from '../../api/client';
import { I18nProvider } from '../../i18n';
import { MESSAGES } from '../../i18n/messages';
import { collectElements, mount, propsOf, unmountAll, type TestElement } from '../../testSupport/reactDom';
import { assistantStore } from '../assistant/assistantStore';
import { ToastHost, useToasts } from '../ui/Toast';
import { SETTINGS_COPY } from './copy';
import { Notifications } from './Notifications';
import { SettingsDraftsProvider, type SettingsForm } from './settingsDrafts';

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

afterEach(() => {
  unmountAll();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

async function mountNotifications(client: BatonApiClient, local = true, onSaved?: () => void, onToast?: () => void) {
  forms = new Map();
  const { container } = await mount(createElement(I18nProvider, null, createElement(SettingsDraftsProvider, { value: { forms, changed: () => {} } },
    createElement(Notifications, { client, permission: 'granted', requestPermission: async () => {}, local, onSaved, onToast }))));
  await act(async () => { await Promise.resolve(); });
  return container;
}

const pref = (container: TestElement, key: string) =>
  collectElements(container, (el) => propsOf(el)['data-notif-pref'] === key)[0];
const click = (el: TestElement) => act(async () => { el.dispatchEvent(new Event('click', { bubbles: true })); });
const WORKSPACE = { path: '/repo', generation: 3 };
/** Every step of a save goes to the one toast it opened with. */
const SAME_TOAST = { id: expect.stringContaining('on_paused'), detail: SETTINGS_COPY.en.notify.paused };

/** The settings window's save bar: what it would save right now. */
let forms = new Map<string, SettingsForm>();
const saveForm = () => act(async () => { await [...forms.values()][0].save(); });

describe('Notifications settings', () => {
  test('each switch saves by itself, with the workspace it was read from', async () => {
    const putNotificationSettings = vi.fn(async (patch: object) => sampleSettings(patch));
    const onSaved = vi.fn();
    const client = {
      getNotificationSettings: vi.fn(async () => sampleSettings()), putNotificationSettings,
    } as unknown as BatonApiClient;
    const onToast = vi.fn();
    const container = await mountNotifications(client, true, onSaved, onToast);
    await click(pref(container, 'on_paused'));
    expect(putNotificationSettings).toHaveBeenCalledExactlyOnceWith({ on_paused: false }, WORKSPACE);
    expect(pref(container, 'on_paused').attributes['aria-checked']).toBe('false');
    expect(forms.size).toBe(0);
    expect(onToast).toHaveBeenLastCalledWith(MESSAGES.en.settings.quietHoursSaved, 'ok', SAME_TOAST);
    expect(onSaved).toHaveBeenCalledTimes(1);
  });

  test('opened before the server has answered, it reads the settings again, and saves to the right workspace', async () => {
    const putNotificationSettings = vi.fn(async (patch: object) => sampleSettings(patch));
    // Until then the client has only sample values.
    const getNotificationSettings = vi.fn(async () => sampleSettings()).mockResolvedValueOnce({ ...sampleSettings(), workspace: { path: '/demo', generation: 1 } });
    const client = { getNotificationSettings, putNotificationSettings } as unknown as BatonApiClient;
    let answered!: (local: boolean) => void;
    function Page() {
      const [local, setLocal] = useState(false);
      answered = setLocal;
      return createElement(Notifications, { client, permission: 'granted', requestPermission: async () => {}, local });
    }
    const { container } = await mount(createElement(I18nProvider, null,
      createElement(SettingsDraftsProvider, { value: { forms: new Map(), changed: () => {} } }, createElement(Page))));
    await act(async () => answered(true));
    await click(pref(container, 'on_paused'));
    expect(putNotificationSettings).toHaveBeenCalledExactlyOnceWith({ on_paused: false }, WORKSPACE);
  });

  test('times and time zone wait for the one Save button, and a switch keeps what is being typed', async () => {
    const putNotificationSettings = vi.fn(async (patch: object) => sampleSettings({ quiet_hours_enabled: true, ...patch }));
    const client = {
      getNotificationSettings: vi.fn(async () => sampleSettings({ quiet_hours_enabled: true })), putNotificationSettings,
    } as unknown as BatonApiClient;
    const container = await mountNotifications(client, true);
    expect(forms.size).toBe(0);
    const zone = () => collectElements(container, (el) => propsOf(el)['data-quiet-hours-timezone'] !== undefined)[0];
    await click(zone());
    await click(collectElements(container.ownerDocument.body, (el) => propsOf(el)['data-zone'] === 'Asia/Shanghai')[0]);
    await click(pref(container, 'on_paused'));
    expect(putNotificationSettings).toHaveBeenLastCalledWith({ on_paused: false }, WORKSPACE);
    expect(zone().textContent).toBe('Asia/Shanghai (UTC+08:00)');
    expect(forms.size).toBe(1);
    await saveForm();
    expect(putNotificationSettings).toHaveBeenLastCalledWith({ quiet_hours_timezone: 'Asia/Shanghai' }, WORKSPACE);
    expect(forms.size).toBe(0);
  });

  test('a switch does not bring back quiet hours another window has changed', async () => {
    let server = sampleSettings({ quiet_hours_enabled: true });
    const putNotificationSettings = vi.fn(async (patch: object) => { server = { ...server, ...patch }; return server; });
    const client = { getNotificationSettings: vi.fn(async () => server), putNotificationSettings } as unknown as BatonApiClient;
    const container = await mountNotifications(client);
    server = { ...server, quiet_hours_start: '23:00' };
    await click(pref(container, 'on_paused'));
    expect(forms.size).toBe(0);
    const start = collectElements(container, (el) => propsOf(el)['data-quiet-hours'] === 'quiet_hours_start')[0];
    expect(start.textContent).toBe('23:00');
  });

  test('a save that fails after Settings closed is still reported', async () => {
    let reject!: (cause: Error) => void;
    const client = { getNotificationSettings: vi.fn(async () => sampleSettings()),
      putNotificationSettings: vi.fn(() => new Promise((_, no) => { reject = no; })) } as unknown as BatonApiClient;
    const onToast = vi.fn();
    const container = await mountNotifications(client, true, undefined, onToast);
    await click(pref(container, 'on_paused'));
    unmountAll();
    await act(async () => reject(new Error('offline')));
    expect(onToast).toHaveBeenLastCalledWith(MESSAGES.en.settings.quietHoursSaveFailed, 'err', SAME_TOAST);
  });

  test('a failure from an earlier visit goes away once the switch is saved', async () => {
    const putNotificationSettings = vi.fn(async (patch: object) => sampleSettings(patch)).mockRejectedValueOnce(new Error('offline'));
    const client = { getNotificationSettings: vi.fn(async () => sampleSettings()), putNotificationSettings } as unknown as BatonApiClient;
    const onToast = vi.fn();
    for (let visit = 0; visit < 2; visit += 1) {
      const container = await mountNotifications(client, true, undefined, onToast);
      await click(pref(container, 'on_ready_for_final_gate'));
      unmountAll();
    }
    expect(new Set(onToast.mock.calls.map(([, , options]) => options.id)).size).toBe(1);
    expect(onToast.mock.calls.map(([, kind]) => kind)).toEqual(['busy', 'err', 'busy', 'ok']);
  });

  test('a switch that cannot be saved says so in a toast, since the form note may be out of view', async () => {
    const client = { getNotificationSettings: vi.fn(async () => sampleSettings()),
      putNotificationSettings: vi.fn(async () => { throw new Error('offline'); }) } as unknown as BatonApiClient;
    const onToast = vi.fn();
    const container = await mountNotifications(client, true, undefined, onToast);
    await click(pref(container, 'on_paused'));
    expect(onToast).toHaveBeenLastCalledWith(MESSAGES.en.settings.quietHoursSaveFailed, 'err', SAME_TOAST);
    expect(collectElements(container, (el) => propsOf(el)['data-quiet-hours-note'] === 'err')).toHaveLength(0);
    expect(pref(container, 'on_paused').attributes['aria-checked']).toBe('true');
  });

  test('each setting has one toast from saving to the result, which leaves when the form says what went wrong', async () => {
    let answer!: { resolve(saved: NotificationSettingsResponse): void; reject(cause: Error): void };
    const client = {
      getNotificationSettings: vi.fn(async () => sampleSettings({ quiet_hours_enabled: true })),
      putNotificationSettings: vi.fn(() => new Promise<NotificationSettingsResponse>((resolve, reject) => { answer = { resolve, reject }; })),
    } as unknown as BatonApiClient;
    forms = new Map();
    let ids: (string | number)[] = [];
    function Page() {
      const { toasts, push } = useToasts();
      ids = toasts.map(({ id }) => id);
      return createElement(Fragment, null, createElement(ToastHost, { toasts }),
        createElement(Notifications, { client, permission: 'granted', requestPermission: async () => {}, local: true, onToast: push }));
    }
    const { container } = await mount(createElement(I18nProvider, null,
      createElement(SettingsDraftsProvider, { value: { forms, changed: () => {} } }, createElement(Page))));
    const toasts = () => collectElements(container, (el) => el.className.startsWith('toast-host__item')).map((el) => el.textContent);
    await click(pref(container, 'on_paused'));
    const { paused, failed, dnd } = SETTINGS_COPY.en.notify;
    expect(toasts()).toEqual([`Saving notification settings${paused}`]);
    await act(async () => answer.reject(new Error('offline')));
    expect(toasts()).toEqual([MESSAGES.en.settings.quietHoursSaveFailed + paused]);
    await click(pref(container, 'on_paused'));
    await act(async () => answer.resolve(sampleSettings({ quiet_hours_enabled: true, on_paused: false })));
    // Another switch adds its own toast instead of taking the place of this one.
    await click(pref(container, 'on_failed'));
    await act(async () => answer.resolve(sampleSettings({ quiet_hours_enabled: true, on_paused: false, on_failed: false })));
    const saved = [paused, failed].map((name) => MESSAGES.en.settings.quietHoursSaved + name);
    expect(toasts()).toEqual(saved);
    // Behind that one its text would change unseen, so it starts over in front. Under its old id sonner would keep its place.
    const [behind] = ids;
    await click(pref(container, 'on_paused'));
    expect(ids).not.toContain(behind);
    expect(toasts()).toEqual([saved[1], `Saving notification settings${paused}`]);
    await act(async () => answer.resolve(sampleSettings({ quiet_hours_enabled: true, on_failed: false })));
    saved.reverse();
    expect(toasts()).toEqual(saved);
    await click(collectElements(container, (el) => propsOf(el)['data-quiet-hours'] === 'quiet_hours_start')[0]);
    await click(collectElements(container.ownerDocument.body, (el) => propsOf(el).role === 'option' && el.textContent === '21')[0]);
    await act(async () => { void [...forms.values()][0].save(); });
    expect(toasts()).toEqual([...saved, `Saving notification settings${dnd}`]);
    await act(async () => answer.reject(new Error('offline')));
    expect(toasts()).toEqual(saved);
    expect(collectElements(container, (el) => propsOf(el)['data-quiet-hours-note'] === 'err')).toHaveLength(1);
  });

  test('the background methods show only while background notifications are on; the events stay usable for the browser', async () => {
    const client = {
      getNotificationSettings: vi.fn(async () => sampleSettings({ enabled: false })),
      putNotificationSettings: vi.fn(async (patch: object) => sampleSettings(patch)),
    } as unknown as BatonApiClient;
    const container = await mountNotifications(client, true);
    for (const key of ['desktop_toast', 'terminal_bell']) expect(pref(container, key), key).toBeUndefined();
    for (const key of ['on_waiting_human', 'on_ready_for_final_gate', 'on_failed', 'on_paused', 'quiet_hours_enabled']) {
      expect(propsOf(pref(container, key)).disabled, key).toBe(false);
    }
    await click(pref(container, 'enabled'));
    expect(pref(container, 'desktop_toast').attributes['aria-checked']).toBe('true');
    expect(container.textContent).toContain(SETTINGS_COPY.en.notify.webhookOff);
  });

  test('409 WORKSPACE_CHANGED keeps the saved value, local edits and refreshes workspace identity', async () => {
    const refreshSpy = vi.spyOn(assistantStore, 'refreshWorkspaceInfo').mockResolvedValue(undefined as never);
    const client = {
      getNotificationSettings: vi.fn(async () => sampleSettings({ quiet_hours_enabled: true })),
      putNotificationSettings: vi.fn(async () => { throw new ApiError(409, 'Workspace changed', { code: 'WORKSPACE_CHANGED' }); }),
    } as unknown as BatonApiClient;

    const container = await mountNotifications(client, true);
    const start = collectElements(container, (el) => propsOf(el)['data-quiet-hours'] === 'quiet_hours_start')[0];
    await click(start);
    await click(collectElements(container.ownerDocument.body, (el) => propsOf(el).role === 'option' && el.textContent === '21')[0]);
    expect(start.textContent).toBe('21:00');
    await saveForm();
    expect(refreshSpy).toHaveBeenCalledTimes(1);
    expect(collectElements(container, (el) => propsOf(el)['data-quiet-hours-note'] === 'err')).toHaveLength(1);
    expect(forms.size).toBe(1);
    await click(pref(container, 'on_failed'));
    expect(pref(container, 'on_failed').attributes['aria-checked']).toBe('true');
  });

  test('load error does not display defaults and remote session stays read-only', async () => {
    const errClient = {
      getNotificationSettings: vi.fn(async () => { throw new Error('boom'); }),
      putNotificationSettings: vi.fn(),
      testNotifications: vi.fn(),
    } as unknown as BatonApiClient;
    const errContainer = await mountNotifications(errClient, true);
    expect(pref(errContainer, 'quiet_hours_enabled')).toBeUndefined();
    expect(errContainer.textContent).toContain('Could not load notification settings.');

    unmountAll();
    const remoteClient = {
      getNotificationSettings: vi.fn(async () => sampleSettings()),
      putNotificationSettings: vi.fn(),
      testNotifications: vi.fn(),
    } as unknown as BatonApiClient;
    const remoteContainer = await mountNotifications(remoteClient, false);
    expect(propsOf(pref(remoteContainer, 'quiet_hours_enabled')).disabled).toBe(true);
    expect(remoteContainer.textContent).toContain(MESSAGES.en.settings.quietHoursLocalOnly);
  });

  test('switching client clears previous workspace test results and ignores stale in-flight save/test responses', async () => {
    let resolveSaveA!: (saved: NotificationSettingsResponse) => void;
    let resolveTestA!: (res: { channels: { channel: string; status: string }[] }) => void;
    const clientA = {
      getNotificationSettings: vi.fn(async () => sampleSettings({
        workspace: { path: '/ws-a', generation: 1 },
        quiet_hours_enabled: true,
        quiet_hours_start: '20:00',
        on_paused: true,
      })),
      putNotificationSettings: vi.fn(() => new Promise<NotificationSettingsResponse>((resolve) => { resolveSaveA = resolve; })),
      testNotifications: vi.fn()
        .mockResolvedValueOnce({ channels: [{ channel: 'desktop_toast', status: 'sent' }] })
        .mockImplementationOnce(() => new Promise((resolve) => { resolveTestA = resolve; })),
    } as unknown as BatonApiClient;

    const clientB = {
      getNotificationSettings: vi.fn(async () => sampleSettings({
        workspace: { path: '/ws-b', generation: 2 },
        quiet_hours_enabled: true,
        quiet_hours_start: '23:00',
        on_paused: false,
      })),
      putNotificationSettings: vi.fn(async (patch: object) => sampleSettings(patch)),
      testNotifications: vi.fn(async () => ({ channels: [] })),
    } as unknown as BatonApiClient;

    let setClient!: (next: BatonApiClient) => void;
    function Harness() {
      const [client, updateClient] = useState<BatonApiClient>(clientA);
      setClient = updateClient;
      return createElement(Notifications, { client, permission: 'granted', requestPermission: async () => {}, local: true });
    }
    const { container } = await mount(createElement(I18nProvider, null,
      createElement(SettingsDraftsProvider, { value: { forms: new Map(), changed: () => {} } }, createElement(Harness))));
    await act(async () => { await Promise.resolve(); });

    // Run a test on Workspace A so result renders.
    const testBtn = () => collectElements(container, (el) => el.hasAttribute('data-notifications-test'))[0];
    await click(testBtn());
    expect(container.textContent).toContain(MESSAGES.en.settings.sent);

    // Start an in-flight save and an in-flight test on Workspace A.
    await click(pref(container, 'on_paused'));
    await click(testBtn());

    // Switch to Workspace B before Workspace A's requests settle.
    await act(async () => { setClient(clientB); });
    await act(async () => { await Promise.resolve(); });

    // Workspace A's test result must be cleared and Workspace B's settings loaded.
    expect(container.textContent).not.toContain(MESSAGES.en.settings.sent);
    expect(pref(container, 'on_paused').attributes['aria-checked']).toBe('false');
    const startPicker = () => collectElements(container, (el) => propsOf(el)['data-quiet-hours'] === 'quiet_hours_start')[0];
    expect(startPicker().textContent).toBe('23:00');

    // Now resolve Workspace A's stale save and test calls — Workspace B must not be clobbered.
    await act(async () => {
      resolveSaveA(sampleSettings({
        workspace: { path: '/ws-a', generation: 1 },
        quiet_hours_enabled: true,
        quiet_hours_start: '20:00',
        on_paused: true,
      }));
      resolveTestA({ channels: [{ channel: 'desktop_toast', status: 'sent' }] });
      await Promise.resolve();
    });

    expect(pref(container, 'on_paused').attributes['aria-checked']).toBe('false');
    expect(startPicker().textContent).toBe('23:00');
    expect(container.textContent).not.toContain(MESSAGES.en.settings.sent);
  });
});
