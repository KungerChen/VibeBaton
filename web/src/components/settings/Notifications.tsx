import { useEffect, useRef, useState } from 'react';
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
import { Button } from '../ui/button';
import { Switch } from '../ui/switch';
import { SettingsGroup, SettingsRow } from './SettingsLayout';

const channels = new Set(['webhook', 'desktop_toast', 'terminal_bell']);
const reasons = new Set(['not_configured', 'not_windows', 'not_a_tty', 'invalid_url', 'delivery_failed',
  'unresolved', 'toast_failed', 'bell_failed', 'failed', 'skipped', 'unknown']);
const PREF_KEYS = [
  'enabled', 'desktop_toast', 'terminal_bell', 'on_waiting_human', 'on_ready_for_final_gate', 'on_failed', 'on_paused',
  'quiet_hours_enabled', 'quiet_hours_start', 'quiet_hours_end', 'quiet_hours_timezone',
] as const;

function pickDraft(res: NotificationSettingsResponse): NotificationSettings {
  return {
    enabled: res.enabled, desktop_toast: res.desktop_toast, terminal_bell: res.terminal_bell,
    on_waiting_human: res.on_waiting_human, on_ready_for_final_gate: res.on_ready_for_final_gate,
    on_failed: res.on_failed, on_paused: res.on_paused, on_long_cooldown_sec: res.on_long_cooldown_sec,
    quiet_hours_enabled: res.quiet_hours_enabled, quiet_hours_start: res.quiet_hours_start,
    quiet_hours_end: res.quiet_hours_end, quiet_hours_timezone: res.quiet_hours_timezone,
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

export function Notifications({ client, permission, requestPermission, local, onSaved }: {
  client: BatonApiClient; permission: NotificationPermission | 'unsupported';
  requestPermission(): Promise<void>; local: boolean; onSaved?(): void;
}) {
  const { messages } = useI18n();
  const [result, setResult] = useState<NotificationsTestResponse | null>(null);
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);
  const [loaded, setLoaded] = useState<NotificationSettingsResponse | null>(null);
  const [draft, setDraft] = useState<NotificationSettings | null>(null);
  const [loadState, setLoadState] = useState<'loading' | 'error' | 'ready'>('loading');
  const [saving, setSaving] = useState(false);
  const [saveNote, setSaveNote] = useState<{ kind: 'ok' | 'err'; text: string } | null>(null);
  const [readOnlyRemote, setReadOnlyRemote] = useState(!local);
  const loadSeq = useRef(0);
  const [reloadTick, setReloadTick] = useState(0);

  useEffect(() => { setReadOnlyRemote(!local); }, [local]);
  useEffect(() => {
    if (typeof client.getNotificationSettings !== 'function') { setLoadState('error'); return; }
    const seq = ++loadSeq.current;
    setLoadState('loading');
    void client.getNotificationSettings().then((res) => {
      if (seq !== loadSeq.current) return;
      setLoaded(res);
      setDraft(pickDraft(res));
      setLoadState('ready');
    }, () => {
      if (seq !== loadSeq.current) return;
      setLoadState('error');
    });
    return () => { loadSeq.current += 1; };
  }, [client, reloadTick]);

  async function testChannels() {
    setBusy(true); setFailed(false); setResult(null);
    try { setResult(await client.testNotifications()); }
    catch { setFailed(true); }
    finally { setBusy(false); }
  }
  const [enabled, setEnabled] = useState(readBrowserNotificationsEnabled);
  const settings = messages.settings;
  const layout = settings.layout;
  const on = enabled && permission === 'granted';
  const blocked = permission === 'denied' || permission === 'unsupported';
  const description = permission === 'denied' ? settings.deniedHelp
    : permission === 'default' ? layout.browserNotificationsAsk
      : permission === 'granted' && !enabled ? layout.browserNotificationsOff
        : layout.notificationsHelp;
  async function toggle(next: boolean) {
    setEnabled(next);
    writeBrowserNotificationsEnabled(next);
    if (next && permission === 'default') await requestPermission();
  }

  const dirty = Boolean(loaded && draft && PREF_KEYS.some((key) => draft[key] !== loaded[key]));
  const editable = local && !readOnlyRemote && !saving;
  function update<K extends keyof NotificationSettings>(key: K, value: NotificationSettings[K]) {
    setSaveNote(null);
    setDraft((prev) => prev ? { ...prev, [key]: value } : prev);
  }
  async function saveChanges() {
    if (!loaded || !draft || !dirty || !editable) return;
    setSaving(true); setSaveNote(null);
    const patch: Partial<NotificationSettings> = {};
    for (const key of PREF_KEYS) {
      if (draft[key] !== loaded[key]) (patch as Record<string, unknown>)[key] = draft[key];
    }
    try {
      const saved = await client.putNotificationSettings(patch, loaded.workspace);
      setLoaded(saved);
      setDraft(pickDraft(saved));
      setSaveNote({ kind: 'ok', text: settings.quietHoursSaved });
      onSaved?.();
    } catch (err) {
      if (err instanceof ApiError && err.status === 409 && err.code === 'WORKSPACE_CHANGED') {
        setSaveNote({ kind: 'err', text: settings.quietHoursConflict });
        void assistantStore.refreshWorkspaceInfo();
      } else if (err instanceof ApiError && err.status === 403 && err.code === 'LOCAL_DESKTOP_ONLY') {
        setReadOnlyRemote(true);
        setSaveNote({ kind: 'err', text: settings.quietHoursLocalOnly });
      } else {
        setSaveNote({ kind: 'err', text: settings.quietHoursSaveFailed });
      }
    } finally { setSaving(false); }
  }

  return <>
    <SettingsGroup id="settings-permission" title={settings.permission} scope="device">
      <SettingsRow label={layout.browserNotifications} description={<>
        <span data-notification-permission={permission}>{layout.browserPermission}: {settings[permission]}</span>
        {' · '}{description}
      </>}>
        <Switch aria-label={layout.browserNotifications} checked={on} disabled={blocked}
          data-browser-notifications onCheckedChange={(next) => void toggle(next)} />
      </SettingsRow>
    </SettingsGroup>
    <SettingsGroup id="settings-quiet-hours" title={settings.quietHoursTitle} scope="project">
      {loadState === 'loading' && <p role="status" data-settings-loading="true">{settings.quietHoursLoading}</p>}
      {loadState === 'error' && (
        <SettingsRow label={settings.quietHoursLoadFailed}>
          <Button size="sm" variant="outline" onClick={() => setReloadTick((n) => n + 1)}>{settings.quietHoursRetry}</Button>
        </SettingsRow>
      )}
      {loadState === 'ready' && draft && <>
        <SettingsRow label={settings.quietHoursEnabled} description={readOnlyRemote ? settings.quietHoursLocalOnly : settings.quietHoursHelp}>
          <Switch aria-label={settings.quietHoursEnabled} checked={draft.quiet_hours_enabled}
            disabled={!editable} data-quiet-hours-enabled
            onCheckedChange={(next) => update('quiet_hours_enabled', next)} />
        </SettingsRow>
        <SettingsRow label={settings.quietHoursStart}>
          <input type="time" value={draft.quiet_hours_start} disabled={!editable} data-quiet-hours-start
            aria-label={settings.quietHoursStart} onChange={(e) => update('quiet_hours_start', e.target.value)} />
        </SettingsRow>
        <SettingsRow label={settings.quietHoursEnd}>
          <input type="time" value={draft.quiet_hours_end} disabled={!editable} data-quiet-hours-end
            aria-label={settings.quietHoursEnd} onChange={(e) => update('quiet_hours_end', e.target.value)} />
        </SettingsRow>
        <SettingsRow label={settings.quietHoursTimezone}>
          <input type="text" value={draft.quiet_hours_timezone} disabled={!editable} data-quiet-hours-timezone
            aria-label={settings.quietHoursTimezone} placeholder={settings.quietHoursTimezonePlaceholder}
            onChange={(e) => update('quiet_hours_timezone', e.target.value)} />
        </SettingsRow>
        <SettingsRow label={settings.prefsEnabled}>
          <Switch aria-label={settings.prefsEnabled} checked={draft.enabled} disabled={!editable}
            data-notif-pref="enabled" onCheckedChange={(next) => update('enabled', next)} />
        </SettingsRow>
        <SettingsRow label={settings.prefsDesktopToast}>
          <Switch aria-label={settings.prefsDesktopToast} checked={draft.desktop_toast} disabled={!editable}
            data-notif-pref="desktop_toast" onCheckedChange={(next) => update('desktop_toast', next)} />
        </SettingsRow>
        <SettingsRow label={settings.prefsTerminalBell}>
          <Switch aria-label={settings.prefsTerminalBell} checked={draft.terminal_bell} disabled={!editable}
            data-notif-pref="terminal_bell" onCheckedChange={(next) => update('terminal_bell', next)} />
        </SettingsRow>
        <SettingsRow label={settings.prefsWaitingHuman}>
          <Switch aria-label={settings.prefsWaitingHuman} checked={draft.on_waiting_human} disabled={!editable}
            data-notif-pref="on_waiting_human" onCheckedChange={(next) => update('on_waiting_human', next)} />
        </SettingsRow>
        <SettingsRow label={settings.prefsFinalGate}>
          <Switch aria-label={settings.prefsFinalGate} checked={draft.on_ready_for_final_gate} disabled={!editable}
            data-notif-pref="on_ready_for_final_gate" onCheckedChange={(next) => update('on_ready_for_final_gate', next)} />
        </SettingsRow>
        <SettingsRow label={settings.prefsFailed}>
          <Switch aria-label={settings.prefsFailed} checked={draft.on_failed} disabled={!editable}
            data-notif-pref="on_failed" onCheckedChange={(next) => update('on_failed', next)} />
        </SettingsRow>
        <SettingsRow label={settings.prefsPaused}>
          <Switch aria-label={settings.prefsPaused} checked={draft.on_paused} disabled={!editable}
            data-notif-pref="on_paused" onCheckedChange={(next) => update('on_paused', next)} />
        </SettingsRow>
        {dirty && editable && (
          <SettingsRow label={settings.quietHoursSave}>
            <Button size="sm" variant="default" data-primary="true" data-quiet-hours-save
              disabled={saving} onClick={() => void saveChanges()}>
              {saving ? settings.quietHoursSaving : settings.quietHoursSave}
            </Button>
          </SettingsRow>
        )}
        {saveNote && <p role={saveNote.kind === 'err' ? 'alert' : 'status'} data-quiet-hours-note={saveNote.kind}>{saveNote.text}</p>}
      </>}
    </SettingsGroup>
    <SettingsGroup id="settings-channels" title={settings.projectChannels} scope="project">
      <SettingsRow label={settings.test} description={local ? settings.layout.channelsHelp : settings.localOnly}>
        <Button size="sm" variant="outline" disabled={busy || !local} data-notifications-test onClick={testChannels}>
          {busy ? settings.testing : result || failed ? settings.layout.runTestAgain : settings.layout.runTest}
        </Button>
      </SettingsRow>
      {(result || failed) && (
        <SettingsRow label={settings.layout.testResult} stacked>
          {result && <NotificationResults result={result} />}
          {failed && <p role="alert">{settings.failed}</p>}
        </SettingsRow>
      )}
    </SettingsGroup>
  </>;
}
