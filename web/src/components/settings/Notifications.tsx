import { useState } from 'react';
import type { BatonApiClient, NotificationsTestResponse } from '../../api/client';
import { useI18n } from '../../i18n';
import { Button } from '../ui/button';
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
  const settings = messages.settings;
  return <>
    <SettingsGroup id="settings-permission" title={settings.permission} scope="device">
      <SettingsRow label={settings[permission]} description={permission === 'denied' ? settings.deniedHelp : settings.layout.notificationsHelp}>
        {permission === 'default' && <Button size="sm" variant="outline" onClick={requestPermission}>{messages.attention.enableDesktopAlerts}</Button>}
      </SettingsRow>
    </SettingsGroup>
    <SettingsGroup id="settings-channels" title={settings.projectChannels} scope="project">
      <SettingsRow label={settings.test} description={local ? settings.layout.channelsHelp : settings.localOnly}>
        <Button size="sm" variant="outline" disabled={busy || !local} data-notifications-test onClick={testChannels}>
          {busy ? settings.testing : settings.layout.runTest}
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
