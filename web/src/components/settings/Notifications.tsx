import { useState } from 'react';
import type { BatonApiClient, NotificationsTestResponse } from '../../api/client';
import { useI18n } from '../../i18n';
import { readBrowserNotificationsEnabled, writeBrowserNotificationsEnabled } from '../../engine/attentionAlerts';
import { Button } from '../ui/button';
import { Switch } from '../ui/switch';
import { SettingsGroup, SettingsRow } from './SettingsLayout';

const channels = new Set(['webhook', 'desktop_toast', 'terminal_bell']);
const reasons = new Set(['not_configured', 'not_windows', 'not_a_tty', 'invalid_url', 'delivery_failed',
  'unresolved', 'toast_failed', 'bell_failed', 'failed', 'skipped', 'unknown']);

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

export function Notifications({ client, permission, requestPermission, local }: {
  client: BatonApiClient; permission: NotificationPermission | 'unsupported'; requestPermission(): Promise<void>; local: boolean;
}) {
  const { messages } = useI18n();
  const [result, setResult] = useState<NotificationsTestResponse | null>(null);
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);
  async function testChannels() {
    setBusy(true); setFailed(false); setResult(null);
    try { setResult(await client.testNotifications()); }
    catch { setFailed(true); }
    finally { setBusy(false); }
  }
  const [enabled, setEnabled] = useState(readBrowserNotificationsEnabled);
  const settings = messages.settings;
  const layout = settings.layout;
  // The switch shows whether alerts will actually appear: it needs both this device's choice and browser permission.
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
