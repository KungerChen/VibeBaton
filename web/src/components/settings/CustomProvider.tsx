import { useEffect, useId, useState, type FormEvent } from 'react';
import { useI18n } from '../../i18n';
import { assistantApi, assistantModelsFromError, type AssistantApiClient } from '../assistant/api';
import type { AssistantConfig } from '../assistant/types';
import { Button } from '../ui/button';
import { Input, Textarea } from '../ui/input';
import { SETTINGS_COPY } from './copy';
import { ConfirmButton, SettingsRow } from './SettingsLayout';
import { useSettingsForm } from './settingsDrafts';

export type CustomProviderClient = Pick<AssistantApiClient, 'getConfig' | 'updateConfig' | 'getModels'>;
type Custom = NonNullable<AssistantConfig['custom']>;
interface Draft { base_url: string; key: string; headers: string; models: string }

const lines = (text: string) => text.split(/\r?\n/).map((line) => line.trim()).filter(Boolean);
const draftOf = (custom: Custom | undefined): Draft => ({
  base_url: custom?.base_url ?? '', key: '', models: custom?.models.join('\n') ?? '',
  headers: Object.entries(custom?.headers ?? {}).map(([name, value]) => `${name}: ${value}`).join('\n'),
});

/** The provider the user describes: where it is, its key and, when it cannot list them, its models. */
export function useCustomProvider(client: CustomProviderClient = assistantApi) {
  const [config, setConfig] = useState<AssistantConfig | null>(null);
  const [listing, setListing] = useState<{ count: number; error?: string } | null>(null);
  useEffect(() => {
    let active = true;
    client.getConfig?.().then((saved) => { if (active) setConfig(saved); }, () => {});
    return () => { active = false; };
  }, [client]);
  const address = config?.custom?.base_url;
  useEffect(() => {
    let active = true;
    setListing(null);
    if (address) client.getModels().catch((cause: unknown) => assistantModelsFromError(cause)).then((found) => {
      const own = found?.providers.find(({ name }) => name === 'custom');
      if (active && own) setListing({ count: own.models.length, error: own.error });
    });
    return () => { active = false; };
  }, [client, address, config]);
  return { client, config, setConfig, listing, ready: Boolean(address) };
}

export function CustomProvider({ provider: { client, config, setConfig, listing, ready }, onToast }: {
  provider: ReturnType<typeof useCustomProvider>; onToast(message: string, kind?: 'ok' | 'err'): void;
}) {
  const { locale } = useI18n();
  const copy = SETTINGS_COPY[locale].providers;
  const id = useId();
  const [draft, setDraft] = useState<Draft | null>(null);
  const [busy, setBusy] = useState(false);
  const stored = draftOf(config?.custom);
  const value = draft ?? stored;
  const valid = /^https?:\/\/[^\s/]+/.test(value.base_url.trim());
  const dirty = draft !== null && JSON.stringify(draft) !== JSON.stringify(stored);
  const edit = (patch: Partial<Draft>) => setDraft({ ...value, ...patch });

  async function write(custom: Custom, key: string | undefined, message: string): Promise<boolean> {
    if (!config) return false;
    setBusy(true);
    try {
      setConfig(await client.updateConfig({ custom, ...(key === undefined ? {} : { api_key: key }),
        // A removed provider cannot stay selected.
        ...(!custom.base_url && config.mode === 'api' && config.api.source === 'custom' ? { mode: 'default' } : {}) }));
      setDraft(null);
      onToast(message, 'ok');
      return true;
    } catch (error) {
      onToast(error instanceof Error ? error.message : String(error), 'err');
      return false;
    } finally { setBusy(false); }
  }
  const save = () => write({
    base_url: value.base_url.trim(), models: lines(value.models),
    headers: Object.fromEntries(lines(value.headers).filter((line) => line.indexOf(':') > 0)
      .map((line) => [line.slice(0, line.indexOf(':')).trim(), line.slice(line.indexOf(':') + 1).trim()])),
  }, value.key || undefined, copy.saved);
  useSettingsForm({ dirty, blocked: !valid, inline: true, save, discard: () => setDraft(null) });

  return <article className="provider-card" data-provider-card="custom" data-provider-ready={ready}>
    <div className="provider-card__main">
      <div className="provider-card__head"><span className="provider-card__name">{copy.custom}</span>
        <p className="provider-card__hint">{ready ? <code>{config?.custom?.base_url}</code> : copy.customHelp}</p></div>
      <div className="provider-card__verdict"><div aria-live="polite">
        <p className="provider-card__status" data-provider-status={listing?.error ? 'failed' : 'unknown'}>
          {ready ? listing ? copy.listed.replace('{count}', String(listing.count)) : '' : copy.customMissing}</p>
        {ready && <p className="provider-card__hint">{listing?.error ?? copy.customFor}</p>}
      </div></div>
    </div>
    <details className="provider-card__details" data-custom-provider>
      <summary>{ready ? copy.manage : copy.setUp}</summary>
      <form className="settings-card" onSubmit={(event: FormEvent) => { event.preventDefault(); if (valid && !busy) void save(); }}>
        <SettingsRow label={copy.baseUrl} htmlFor={`${id}-url`} stacked description={value.base_url && !valid
          && <span role="alert" className="settings-field-error">{copy.invalidUrl}</span>}>
          <Input id={`${id}-url`} type="url" spellCheck={false} placeholder="https://api.example.com/v1" value={value.base_url} disabled={busy}
            data-custom-field="base_url" onChange={(event) => edit({ base_url: event.currentTarget.value })} />
        </SettingsRow>
        <SettingsRow label={copy.key} htmlFor={`${id}-key`} stacked>
          <Input id={`${id}-key`} type="password" autoComplete="off" value={value.key} disabled={busy} data-custom-field="key"
            placeholder={config?.api_key_masked ? copy.keyKeep : ''} onChange={(event) => edit({ key: event.currentTarget.value })} />
        </SettingsRow>
        <SettingsRow label={copy.headers} htmlFor={`${id}-headers`} stacked>
          <Textarea id={`${id}-headers`} rows={2} spellCheck={false} placeholder={copy.headersHint} value={value.headers} disabled={busy}
            data-custom-field="headers" onChange={(event) => edit({ headers: event.currentTarget.value })} />
        </SettingsRow>
        <SettingsRow label={copy.models} htmlFor={`${id}-models`} description={copy.modelsHint} stacked>
          <Textarea id={`${id}-models`} rows={2} spellCheck={false} value={value.models} disabled={busy}
            data-custom-field="models" onChange={(event) => edit({ models: event.currentTarget.value })} />
        </SettingsRow>
        <div className="settings-item settings-item--action">
          {ready && <ConfirmButton variant="ghost" disabled={busy} label={copy.remove} consequence={copy.removeConfirm} confirmLabel={copy.remove}
            cancelLabel={copy.cancel} onConfirm={() => void write({ base_url: '', headers: {}, models: [] }, '', copy.removed)} />}
          <Button type="submit" size="sm" variant="outline" disabled={busy || !valid || !dirty}>{copy.save}</Button>
        </div>
      </form>
    </details>
  </article>;
}
