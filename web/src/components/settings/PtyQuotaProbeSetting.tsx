import { useEffect, useId, useState } from 'react';
import type { BatonApiClient, PtyQuotaProbeSettings } from '../../api/client';
import { useI18n } from '../../i18n';
import { Input } from '../ui/input';
import { SettingsRow, SettingsSwitchRow } from './SettingsLayout';

export const PTY_QUOTA_INTERVAL_MIN = 1;
export const PTY_QUOTA_INTERVAL_MAX = 1440;

export interface PtyQuotaProbeSettingProps {
  client: Pick<BatonApiClient, 'getPtyQuotaSettings' | 'setPtyQuotaSettings'>;
  onToast(message: string, kind?: 'ok' | 'err'): void;
}

/** Whole minutes clamped to 1..1440; anything that is not an integer keeps the saved value. */
export function clampPtyQuotaInterval(draft: string, saved: number): number {
  const text = draft.trim();
  if (!/^-?\d+$/.test(text)) return saved;
  return Math.min(PTY_QUOTA_INTERVAL_MAX, Math.max(PTY_QUOTA_INTERVAL_MIN, Number(text)));
}

/** Rows for the experimental PTY quota probe, rendered inside Settings > Preferences > Advanced. */
export function PtyQuotaProbeSetting({ client, onToast }: PtyQuotaProbeSettingProps) {
  const copy = useI18n().messages.settings.ptyQuota;
  const id = useId();
  const [settings, setSettings] = useState<PtyQuotaProbeSettings>();
  const [draft, setDraft] = useState('');
  const [failed, setFailed] = useState(false);
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    let current = true;
    void client.getPtyQuotaSettings().then(
      (value) => { if (current) { setSettings(value); setDraft(String(value.interval_minutes)); } },
      () => { if (current) setFailed(true); },
    );
    return () => { current = false; };
  }, [client]);

  async function save(patch: Partial<PtyQuotaProbeSettings>) {
    if (saving) return;
    setSaving(true);
    try {
      const result = await client.setPtyQuotaSettings(patch);
      setSettings(result);
      setDraft(String(result.interval_minutes));
      onToast(copy.saved, 'ok');
    } catch {
      if (settings) setDraft(String(settings.interval_minutes));
      onToast(copy.saveFailed, 'err');
    } finally {
      setSaving(false);
    }
  }

  function commitInterval() {
    if (!settings) return;
    const next = clampPtyQuotaInterval(draft, settings.interval_minutes);
    setDraft(String(next));
    if (next !== settings.interval_minutes) void save({ interval_minutes: next });
  }

  if (failed) return <SettingsRow label={<span role="alert">{copy.loadFailed}</span>} />;
  if (!settings) return null;
  return <>
    <SettingsSwitchRow label={copy.label} description={copy.help} checked={settings.enabled}
      disabled={saving} aria-busy={saving} data-pty-quota="enabled"
      onCheckedChange={(enabled) => { void save({ enabled }); }} />
    {settings.enabled && <>
      <SettingsSwitchRow label={copy.auto} description={copy.autoHelp} checked={settings.auto_probe}
        disabled={saving} aria-busy={saving} data-pty-quota="auto"
        onCheckedChange={(autoProbe) => { void save({ auto_probe: autoProbe }); }} />
      <SettingsRow label={copy.interval} htmlFor={id} description={copy.intervalHelp}>
        <span className="flex flex-nowrap items-center gap-2 whitespace-nowrap" data-pty-quota="interval">
          <Input id={id} type="number" inputMode="numeric" min={PTY_QUOTA_INTERVAL_MIN} max={PTY_QUOTA_INTERVAL_MAX}
            step={1} value={draft} disabled={saving} className="w-20 shrink-0 tabular-nums"
            onChange={(event) => setDraft(event.target.value)} onBlur={commitInterval}
            onKeyDown={(event) => { if (event.key === 'Enter') event.currentTarget.blur(); }} />
          <span className="shrink-0 text-muted-foreground">{copy.minutes}</span>
        </span>
      </SettingsRow>
    </>}
  </>;
}
