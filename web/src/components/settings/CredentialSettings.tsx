import { useEffect, useId, useState } from 'react';
import type { BatonApiClient } from '../../api/client';
import { useI18n } from '../../i18n';
import type { CredentialStatus } from '../../types/graph';
import { Button } from '../ui/button';
import { Input } from '../ui/input';
import { SettingsGroup, SettingsRow } from './SettingsLayout';

export interface CredentialSettingsProps {
  client: Pick<BatonApiClient, 'listCredentials' | 'saveCredentials'>;
  onToast(message: string, kind?: 'ok' | 'err'): void;
}

/** Enter, replace or clear the keys Studio keeps in the local credentials file. Values are write-only here. */
export function CredentialSettings({ client, onToast }: CredentialSettingsProps) {
  const { messages } = useI18n();
  const copy = messages.credentials;
  const id = useId();
  const [statuses, setStatuses] = useState<CredentialStatus[] | null>(null);
  const [editing, setEditing] = useState<string | null>(null);
  const [value, setValue] = useState('');
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    let current = true;
    if (typeof client.listCredentials !== 'function') return () => { current = false; };
    void client.listCredentials().then((rows) => { if (current) setStatuses(rows); }, () => {});
    return () => { current = false; };
  }, [client]);

  async function write(key: string, next: string) {
    setBusy(true);
    try {
      setStatuses(await client.saveCredentials({ [key]: next }));
      onToast(next ? copy.savedToast : copy.clearedToast, 'ok');
      setEditing(null);
    } catch (error) {
      onToast(error instanceof Error ? error.message : String(error), 'err');
    } finally {
      setValue('');
      setBusy(false);
    }
  }

  if (!statuses) return null;
  const labels = copy.keyLabels as Record<string, string>;
  return (
    <SettingsGroup title={copy.title} scope="device" note={copy.help}>
      {statuses.map((status) => {
        const key = status.provider_key;
        const fieldId = `${id}-${key}`;
        const state = status.source === 'env' ? copy.fromEnv
          : status.configured ? `${copy.savedAs} ${status.masked}` : copy.notSet;
        return <SettingsRow key={key} label={labels[key] ?? key} description={<><code>{key}</code> · {state}</>}
          htmlFor={editing === key ? fieldId : undefined}>
          {editing === key ? (
            <form className="settings-credential-form" onSubmit={(event) => {
              event.preventDefault();
              if (value.trim() && !busy) void write(key, value.trim());
            }}>
              <Input id={fieldId} type="password" autoComplete="off" spellCheck={false} placeholder={copy.placeholder}
                value={value} onChange={(event) => setValue(event.currentTarget.value)} data-credential-input={key} />
              <Button type="submit" size="sm" variant="outline" disabled={busy || !value.trim()}>{copy.save}</Button>
              <Button type="button" size="sm" variant="ghost" disabled={busy}
                onClick={() => { setEditing(null); setValue(''); }}>{copy.cancel}</Button>
            </form>
          ) : status.source === 'env' ? null : <>
            <Button size="sm" variant="outline" disabled={busy} data-credential-edit={key}
              onClick={() => { setEditing(key); setValue(''); }}>{status.configured ? copy.replace : copy.set}</Button>
            {status.source === 'local_file' && (
              <Button size="sm" variant="ghost" disabled={busy} data-credential-clear={key}
                onClick={() => void write(key, '')}>{copy.clear}</Button>
            )}
          </>}
        </SettingsRow>;
      })}
    </SettingsGroup>
  );
}
