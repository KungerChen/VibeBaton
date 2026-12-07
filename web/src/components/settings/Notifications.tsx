import { useState } from 'react';
import type { BatonApiClient, NotificationsTestResponse } from '../../api/client';
import { useI18n } from '../../i18n';
import { ScopeBadge } from './ScopeBadge';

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
  return <>
    <section><h3>{messages.settings.permission} <ScopeBadge scope="device" /></h3>
      <div className="settings-row"><span>{messages.settings[permission]}</span>
        {permission === 'default' && <button type="button" onClick={requestPermission}>{messages.attention.enableDesktopAlerts}</button>}
      </div>
      {permission === 'denied' && <p>{messages.settings.deniedHelp}</p>}
    </section>
    <section><h3>{messages.settings.projectChannels}</h3>
      <button type="button" disabled={busy || !local} data-notifications-test onClick={testChannels}>{busy ? messages.settings.testing : messages.settings.test}</button>
      {!local && <p>{messages.settings.localOnly}</p>}
      {result && <NotificationResults result={result} />}
      {failed && <p role="alert">{messages.settings.failed}</p>}
    </section>
  </>;
}
