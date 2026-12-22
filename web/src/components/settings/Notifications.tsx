import { useEffect, useId, useRef, useState, type ReactNode } from 'react';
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
import { notifyLandingData } from '../../lib/locationLanding';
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

export function Notifications({ client, permission, requestPermission, local, onSaved, onToast }: {
  client: BatonApiClient; permission: NotificationPermission | 'unsupported';
  requestPermission(): Promise<void>; local: boolean; onSaved?(): void;
  onToast?(message: string, kind?: 'ok' | 'err'): void;
}) {
  const { messages } = useI18n();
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
  }, [client, reloadTick]);

  // The groups below only exist once the settings arrive; retry a landing after that commit.
  useEffect(() => { notifyLandingData(); }, [loadState]);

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

  const masterHelpId = useId();
  const eventsNoteId = useId();
  const dirty = Boolean(loaded && draft && FORM_KEYS.some((key) => draft[key] !== loaded[key]));
  const editable = local && !readOnlyRemote && !saving;
  useKeepFocus(saving);
  const mounted = useMounted();
  function update(key: keyof FormDraft, value: string) {
    setSaveNote('');
    setDraft((prev) => prev ? { ...prev, [key]: value } : prev);
  }
  async function save(patch: Partial<NotificationSettings>): Promise<boolean> {
    if (!loaded || !editable) return false;
    setSaving(true); setSaveNote('');
    try {
      const saved = await client.putNotificationSettings(patch, loaded.workspace);
      setLoaded(saved);
      // Keep only what is still being typed; an untouched field takes the server's value, which may be newer.
      setDraft((prev) => {
        const next = pickForm(saved);
        if (prev) for (const key of FORM_KEYS) if (!(key in patch) && prev[key] !== loaded[key]) next[key] = prev[key];
        return next;
      });
      onToast?.(settings.quietHoursSaved, 'ok');
      onSaved?.();
      return true;
    } catch (err) {
      let message: string = settings.quietHoursSaveFailed;
      if (err instanceof ApiError && err.status === 409 && err.code === 'WORKSPACE_CHANGED') {
        message = settings.quietHoursConflict;
        void assistantStore.refreshWorkspaceInfo();
      } else if (err instanceof ApiError && err.status === 403 && err.code === 'LOCAL_DESKTOP_ONLY') {
        setReadOnlyRemote(true);
        message = settings.quietHoursLocalOnly;
      }
      // The note sits below the form; a switch may be flipped far above it, where only a toast is in view.
      if (mounted.current && FORM_KEYS.some((key) => key in patch)) setSaveNote(message);
      else onToast?.(message, 'err');
      return false;
    } finally { setSaving(false); }
  }
  async function saveForm(): Promise<boolean> {
    if (!loaded || !draft || !dirty) return true;
    const patch: Partial<NotificationSettings> = {};
    for (const key of FORM_KEYS) if (draft[key] !== loaded[key]) patch[key] = draft[key];
    return save(patch);
  }
  const sharedSave = useSettingsForm({ dirty, save: saveForm, discard: () => { setSaveNote(''); if (loaded) setDraft(pickForm(loaded)); } });
  const engineOff = loaded?.enabled === false;
  const switchRow = (key: SwitchKey, label: string, description?: ReactNode, blockedBy?: string) => {
    const blockedByMaster = engineOff && blockedBy !== undefined;
    return <SettingsRow key={key} label={label} description={description}>
      <Switch aria-label={label} checked={loaded?.[key] === true} disabled={!editable || blockedByMaster}
        aria-describedby={blockedByMaster ? blockedBy : undefined} data-notif-pref={key}
        onCheckedChange={(next) => void save({ [key]: next })} />
    </SettingsRow>;
  };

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
    <SettingsGroup id="settings-engine-alerts" title={settings.prefsTitle} scope="project"
      note={loadState === 'ready' && readOnlyRemote ? settings.quietHoursLocalOnly : undefined}>
      {loadState !== 'ready' && <SettingsLoadState failed={loadState === 'error'} message={settings.quietHoursLoadFailed}
        onRetry={() => setReloadTick((n) => n + 1)} />}
      {loadState === 'ready' && <>
        {switchRow('enabled', settings.prefsEnabled,
          <span id={masterHelpId}>{settings.prefsEnabledHelp}{engineOff && ` ${settings.prefsMasterOff}`}</span>)}
        {switchRow('desktop_toast', settings.prefsDesktopToast, undefined, masterHelpId)}
        {switchRow('terminal_bell', settings.prefsTerminalBell, undefined, masterHelpId)}
      </>}
    </SettingsGroup>
    {loadState === 'ready' && draft && <>
      <SettingsGroup id="settings-alert-events" title={settings.prefsEvents} scope="project"
        note={engineOff ? <span id={eventsNoteId}>{settings.prefsDisabled}</span> : undefined}>
        {switchRow('on_waiting_human', settings.prefsWaitingHuman, undefined, eventsNoteId)}
        {switchRow('on_ready_for_final_gate', settings.prefsFinalGate, undefined, eventsNoteId)}
        {switchRow('on_failed', settings.prefsFailed, undefined, eventsNoteId)}
        {switchRow('on_paused', settings.prefsPaused, undefined, eventsNoteId)}
      </SettingsGroup>
      <SettingsGroup id="settings-quiet-hours" title={settings.quietHoursTitle} scope="project"
        note={engineOff ? settings.quietHoursStillApply : undefined}>
        {switchRow('quiet_hours_enabled', settings.quietHoursEnabled, settings.quietHoursHelp)}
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
        {dirty && !sharedSave && (
          <div className="settings-item settings-item--action">
            <Button size="sm" variant="default" data-primary="true" data-quiet-hours-save
              disabled={!editable} onClick={() => void saveForm()}>
              {saving ? settings.quietHoursSaving : settings.quietHoursSave}
            </Button>
          </div>
        )}
      </SettingsGroup>
      {saveNote && <p role="alert" className="settings-field-error" data-quiet-hours-note="err">{saveNote}</p>}
    </>}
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
