import { useEffect, useId, useState } from 'react';
import type { BatonApiClient, PtyQuotaProbeSettings } from '../../api/client';
import { useI18n } from '../../i18n';
import { Button } from '../ui/button';
import { Input } from '../ui/input';
import { SettingsLoadState, SettingsRow, SettingsSwitchRow } from './SettingsLayout';
import { useSettingsForm } from './settingsDrafts';

export const PTY_QUOTA_INTERVAL_MIN = 1;
export const PTY_QUOTA_INTERVAL_MAX = 1440;

export interface PtyQuotaProbeSettingProps {
  client: Pick<BatonApiClient, 'getPtyQuotaSettings' | 'setPtyQuotaSettings'>;
  onToast(message: string, kind?: 'ok' | 'err'): void;
}

/** Rows for the experimental PTY quota probe, rendered inside Settings > AI tools and keys > Scan. */
export function PtyQuotaProbeSetting({ client, onToast }: PtyQuotaProbeSettingProps) {
  const copy = useI18n().messages.settings.ptyQuota;
  const id = useId();
  const [settings, setSettings] = useState<PtyQuotaProbeSettings>();
  const [draft, setDraft] = useState('');
  const [failed, setFailed] = useState(false);
  const [saving, setSaving] = useState(false);
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    let current = true;
    setFailed(false);
    void client.getPtyQuotaSettings().then(
      (value) => { if (current) { setSettings(value); setDraft(String(value.interval_minutes)); } },
      () => { if (current) setFailed(true); },
    );
    return () => { current = false; };
  }, [client, attempt]);

  async function save(patch: Partial<PtyQuotaProbeSettings>): Promise<boolean> {
    if (saving) return false;
    setSaving(true);
    try {
      const result = await client.setPtyQuotaSettings(patch);
      setSettings(result);
      // Flipping a switch must not discard an interval the user is still typing.
      if (patch.interval_minutes !== undefined) setDraft(String(result.interval_minutes));
      onToast(copy.saved, 'ok');
      return true;
    } catch {
      onToast(copy.saveFailed, 'err');
      return false;
    } finally {
      setSaving(false);
    }
  }

  const interval = /^\d+$/.test(draft.trim()) ? Number(draft.trim()) : NaN;
  const valid = interval >= PTY_QUOTA_INTERVAL_MIN && interval <= PTY_QUOTA_INTERVAL_MAX;
  const sharedSave = useSettingsForm({
    dirty: Boolean(settings?.enabled) && interval !== settings?.interval_minutes, blocked: !valid,
    save: () => save({ interval_minutes: interval }), discard: () => setDraft(String(settings?.interval_minutes ?? '')),
  });

  if (!settings) {
    return <SettingsLoadState failed={failed} message={copy.loadFailed} onRetry={() => setAttempt((count) => count + 1)} />;
  }
  return <>
    <SettingsSwitchRow label={copy.label} description={copy.help} checked={settings.enabled}
      disabled={saving} aria-busy={saving} data-pty-quota="enabled"
      onCheckedChange={(enabled) => { void save({ enabled }); }} />
    {settings.enabled && <>
      <SettingsSwitchRow label={copy.auto} description={copy.autoHelp} checked={settings.auto_probe}
        disabled={saving} aria-busy={saving} data-pty-quota="auto"
        onCheckedChange={(autoProbe) => { void save({ auto_probe: autoProbe }); }} />
      <SettingsRow label={copy.interval} htmlFor={id} description={<span id={`${id}-help`}>
        {valid ? copy.intervalHelp : <span role="alert" className="settings-field-error">{copy.invalid}</span>}</span>}>
        <form className="flex flex-nowrap items-center gap-2 whitespace-nowrap" data-pty-quota="interval"
          onSubmit={(event) => { event.preventDefault(); if (valid && !saving) void save({ interval_minutes: interval }); }}>
          <Input id={id} type="number" inputMode="numeric" min={PTY_QUOTA_INTERVAL_MIN} max={PTY_QUOTA_INTERVAL_MAX}
            step={1} value={draft} disabled={saving} className="w-20 shrink-0 tabular-nums"
            aria-invalid={!valid} aria-describedby={`${id}-help`} onChange={(event) => setDraft(event.target.value)} />
          <span className="shrink-0 text-muted-foreground">{copy.minutes}</span>
          {!sharedSave && interval !== settings.interval_minutes && (
            <Button type="submit" size="sm" variant="outline" data-pty-quota="save" disabled={!valid || saving}>{copy.save}</Button>
          )}
        </form>
      </SettingsRow>
    </>}
  </>;
}
