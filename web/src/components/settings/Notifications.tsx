import { useEffect, useRef, useState, type ReactNode } from 'react';
import {
  ApiError,
  type BatonApiClient,
  type NotificationSettings,
  type NotificationSettingsResponse,
  type NotificationsTestResponse,
} from '../../api/client';
import { useI18n } from '../../i18n';
import { readBrowserNotificationsEnabled, writeBrowserNotificationsEnabled } from '../../engine/attentionAlerts';
import { assistantStore } from '../assistant/assistantStore';
import type { ToastItem, ToastOptions } from '../types';
import { Button } from '../ui/button';
import { Switch } from '../ui/switch';
import { SETTINGS_COPY } from './copy';
import { notifyLandingData } from '../../lib/locationLanding';
import { TimePicker, TimeZonePicker } from './PickerField';
import { SettingsGroup, SettingsLoadState, SettingsRow, useKeepFocus, useMounted } from './SettingsLayout';
import { useSettingsForm } from './settingsDrafts';

const channels = new Set(['webhook', 'desktop_toast', 'terminal_bell']);
const reasons = new Set(['not_configured', 'not_windows', 'not_a_tty', 'invalid_url', 'delivery_failed',
  'unresolved', 'toast_failed', 'bell_failed', 'failed', 'skipped', 'unknown']);
/** Text and times wait for Save; every switch saves on its own. */
const FORM_KEYS = ['quiet_hours_start', 'quiet_hours_end', 'quiet_hours_timezone'] as const;
type FormDraft = Pick<NotificationSettings, (typeof FORM_KEYS)[number]>;
type SwitchKey = 'enabled' | 'desktop_toast' | 'terminal_bell' | 'on_waiting_human' | 'on_ready_for_final_gate'
  | 'on_failed' | 'on_paused' | 'quiet_hours_enabled';

function pickForm(res: NotificationSettingsResponse): FormDraft {
  return {
    quiet_hours_start: res.quiet_hours_start, quiet_hours_end: res.quiet_hours_end, quiet_hours_timezone: res.quiet_hours_timezone,
  };
}

export function NotificationResults({ result }: { result: NotificationsTestResponse }) {
  const { messages: { settings } } = useI18n();
  if (result.channels.length === 0) return <p role="status">{settings.noChannels}</p>;
  return <ul aria-live="polite">{result.channels.map(({ channel, status, reason }, i) => {
    const reasonCode = reason ? (reasons.has(reason) ? reason : 'unknown') : null;
    return <li className="settings-row" key={i}>
      <span data-channel={channels.has(channel) ? channel : 'unknown'}>
        {channels.has(channel) ? settings.channelNames[channel as keyof typeof settings.channelNames] : settings.unknown}
      </span>
      <strong>{status === 'sent' || status === 'failed' || status === 'skipped' ? settings[status] : settings.unknown}</strong>
      {reasonCode && <span data-reason={reasonCode}>{settings.reasonText[reasonCode as keyof typeof settings.reasonText]}</span>}
    </li>;
  })}</ul>;
}

/** The toast of each setting, the last one in front. Kept here, since an error outlives this page. */
const toastIds = new Map<string, string>();

export function Notifications({ client, permission, requestPermission, local, onSaved, onToast }: {
  client: BatonApiClient; permission: NotificationPermission | 'unsupported';
  requestPermission(): Promise<void>; local: boolean; onSaved?(): void;
  onToast?(message: string, kind?: ToastItem['kind'], options?: ToastOptions): void;
}) {
  const { locale, messages } = useI18n();
  const [result, setResult] = useState<NotificationsTestResponse | null>(null);
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);
  const [loaded, setLoaded] = useState<NotificationSettingsResponse | null>(null);
  const [draft, setDraft] = useState<FormDraft | null>(null);
  const [loadState, setLoadState] = useState<'loading' | 'error' | 'ready'>('loading');
  const [saving, setSaving] = useState(false);
  const [saveNote, setSaveNote] = useState('');
  const [readOnlyRemote, setReadOnlyRemote] = useState(!local);
  const loadSeq = useRef(0);
  const [reloadTick, setReloadTick] = useState(0);

  useEffect(() => { setReadOnlyRemote(!local); }, [local]);
  useEffect(() => {
    setResult(null);
    setFailed(false);
    setBusy(false);
    setSaving(false);
    setSaveNote('');
  }, [client]);
  useEffect(() => {
    if (typeof client.getNotificationSettings !== 'function') { setLoadState('error'); return; }
    const seq = ++loadSeq.current;
    setLoadState('loading');
    void client.getNotificationSettings().then((res) => {
      if (seq !== loadSeq.current) return;
      setLoaded(res);
      setDraft(pickForm(res));
      setLoadState('ready');
    }, () => {
      if (seq !== loadSeq.current) return;
      setLoadState('error');
    });
    return () => { loadSeq.current += 1; };
    // Until the server has answered, the client only has sample values.
  }, [client, local, reloadTick]);

  // The groups below only exist once the settings arrive; retry a landing after that commit.
  useEffect(() => { notifyLandingData(); }, [loadState]);

  async function testChannels() {
    const seq = loadSeq.current;
    setBusy(true); setFailed(false); setResult(null);
    try {
      const next = await client.testNotifications();
      if (seq !== loadSeq.current || !mounted.current) return;
      setResult(next);
    } catch {
      if (seq !== loadSeq.current || !mounted.current) return;
      setFailed(true);
    } finally {
      if (seq === loadSeq.current && mounted.current) setBusy(false);
    }
  }
  const [enabled, setEnabled] = useState(readBrowserNotificationsEnabled);
  const settings = messages.settings;
  const copy = SETTINGS_COPY[locale].notify;
  const on = enabled && permission === 'granted';
  const blocked = permission === 'denied' || permission === 'unsupported';
  async function toggle(next: boolean) {
    setEnabled(next);
    writeBrowserNotificationsEnabled(next);
    if (next && permission === 'default') await requestPermission();
  }

  const dirty = Boolean(loaded && draft && FORM_KEYS.some((key) => draft[key] !== loaded[key]));
  const editable = local && !readOnlyRemote && !saving;
  useKeepFocus(saving);
  const mounted = useMounted();
  function update(key: keyof FormDraft, value: string) {
    setSaveNote('');
    setDraft((prev) => prev ? { ...prev, [key]: value } : prev);
  }
  async function save(patch: Partial<NotificationSettings>, name: string): Promise<boolean> {
    if (!loaded || !editable) return false;
    const seq = loadSeq.current;
    setSaving(true); setSaveNote('');
    // Each setting has its own toast, so switches flipped in a row stack up. Behind the toast of another one its text
    // would change unseen; there it starts over in front.
    const key = Object.keys(patch).join();
    if (toastIds.has(key) && [...toastIds.keys()].at(-1) !== key) {
      onToast?.('', 'busy', { id: toastIds.get(key) });
      toastIds.delete(key);
    }
    if (!toastIds.has(key)) toastIds.set(key, `notification-${key}-${performance.now()}`);
    const toast = { id: toastIds.get(key), detail: name };
    onToast?.(locale === 'zh' ? '正在保存通知设置' : 'Saving notification settings', 'busy', toast);
    try {
      const saved = await client.putNotificationSettings(patch, loaded.workspace);
      if (seq === loadSeq.current && mounted.current) {
        setLoaded(saved);
        // Keep only what is still being typed; an untouched field takes the server's value, which may be newer.
        setDraft((prev) => {
          const next = pickForm(saved);
          if (prev) for (const key of FORM_KEYS) if (!(key in patch) && prev[key] !== loaded[key]) next[key] = prev[key];
          return next;
        });
      }
      onToast?.(settings.quietHoursSaved, 'ok', toast);
      onSaved?.();
      return true;
    } catch (err) {
      let message: string = settings.quietHoursSaveFailed;
      const current = seq === loadSeq.current && mounted.current;
      if (err instanceof ApiError && err.status === 409 && err.code === 'WORKSPACE_CHANGED') {
        message = settings.quietHoursConflict;
        void assistantStore.refreshWorkspaceInfo();
      } else if (err instanceof ApiError && err.status === 403 && err.code === 'LOCAL_DESKTOP_ONLY') {
        if (current) setReadOnlyRemote(true);
        message = settings.quietHoursLocalOnly;
      }
      // The note sits below the form; a switch may be flipped far above it, where only a toast is in view.
      const inForm = current && FORM_KEYS.some((key) => key in patch);
      if (inForm) setSaveNote(message);
      // Empty text takes the saving toast away.
      onToast?.(inForm ? '' : message, 'err', toast);
      return false;
    } finally {
      if (seq === loadSeq.current && mounted.current) setSaving(false);
    }
  }
  async function saveForm(): Promise<boolean> {
    if (!loaded || !draft || !dirty) return true;
    const patch: Partial<NotificationSettings> = {};
    for (const key of FORM_KEYS) if (draft[key] !== loaded[key]) patch[key] = draft[key];
    return save(patch, copy.dnd);
  }
  useSettingsForm({ dirty, save: saveForm, discard: () => { setSaveNote(''); if (loaded) setDraft(pickForm(loaded)); } });
  const switchRow = (key: SwitchKey, label: string, description?: ReactNode) => <SettingsRow key={key} label={label} description={description}>
    <Switch aria-label={label} checked={loaded?.[key] === true} disabled={!editable} data-notif-pref={key}
      onCheckedChange={(next) => void save({ [key]: next }, label)} />
  </SettingsRow>;
  const time = (key: 'quiet_hours_start' | 'quiet_hours_end', label: string) => <TimePicker label={label} value={draft?.[key] ?? ''} disabled={!editable}
    data-quiet-hours={key} onChange={(value) => update(key, value)} />;
  const loading = loadState !== 'ready' && <SettingsLoadState failed={loadState === 'error'} message={settings.quietHoursLoadFailed}
    onRetry={() => setReloadTick((n) => n + 1)} />;

  return <>
    <SettingsGroup id="settings-alert-events" title={copy.events} scope="project" loading={loadState === 'loading'}
      note={loadState === 'ready' && readOnlyRemote ? settings.quietHoursLocalOnly : undefined}>
      {loading || <>
        {switchRow('on_waiting_human', copy.approval, copy.approvalHelp)}
        {switchRow('on_ready_for_final_gate', copy.ready, copy.readyHelp)}
        {switchRow('on_failed', copy.failed, copy.failedHelp)}
        {switchRow('on_paused', copy.paused, copy.pausedHelp)}
      </>}
    </SettingsGroup>
    <SettingsGroup id="settings-permission" title={copy.methods} scope="project">
      <SettingsRow label={copy.browser} description={<span data-notification-permission={permission}>
        {permission === 'denied' ? copy.browserDenied : permission === 'unsupported' ? copy.browserUnsupported : copy.browserHelp}</span>}>
        <Switch aria-label={copy.browser} checked={on} disabled={blocked}
          data-browser-notifications onCheckedChange={(next) => void toggle(next)} />
      </SettingsRow>
      {loadState === 'ready' && <>
        {switchRow('enabled', copy.background, copy.backgroundHelp)}
        {/* The ways to send one only matter while background notifications are on. */}
        {loaded?.enabled && <div className="settings-subrows">
          {switchRow('desktop_toast', copy.desktop)}
          {switchRow('terminal_bell', copy.bell)}
          <SettingsRow label={copy.webhook} description={loaded.webhook_url_masked ? <code>{loaded.webhook_url_masked}</code> : copy.webhookOff} />
          <SettingsRow label={copy.test} description={local ? copy.testHelp : settings.localOnly}>
            <Button size="sm" variant="outline" disabled={busy || !local} data-notifications-test onClick={testChannels}>
              {busy ? settings.testing : result || failed ? settings.layout.runTestAgain : settings.layout.runTest}
            </Button>
          </SettingsRow>
          {(result || failed) && <SettingsRow label={settings.layout.testResult} stacked>
            {result && <NotificationResults result={result} />}
            {failed && <p role="alert">{settings.failed}</p>}
          </SettingsRow>}
        </div>}
      </>}
    </SettingsGroup>
    {loadState === 'ready' && draft && <SettingsGroup id="settings-quiet-hours" title={copy.dnd} scope="project">
      {switchRow('quiet_hours_enabled', copy.dndSwitch, copy.dndHelp)}
      {loaded?.quiet_hours_enabled && <>
        <SettingsRow label={copy.range} description={draft.quiet_hours_start > draft.quiet_hours_end && copy.rangeNextDay}>
          <div className="settings-time-range">
            {time('quiet_hours_start', copy.start)}<span aria-hidden="true">–</span>{time('quiet_hours_end', copy.end)}
          </div>
        </SettingsRow>
        <SettingsRow label={copy.zone}>
          <TimeZonePicker label={copy.zone} value={draft.quiet_hours_timezone} disabled={!editable} data-quiet-hours-timezone=""
            onChange={(value) => update('quiet_hours_timezone', value)} />
        </SettingsRow>
      </>}
      {saveNote && <p role="alert" className="settings-placeholder settings-field-error" data-quiet-hours-note="err">{saveNote}</p>}
    </SettingsGroup>}
  </>;
}
