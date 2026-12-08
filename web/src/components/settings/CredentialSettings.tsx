import { Fragment, useEffect, useId, useState } from 'react';
import type { BatonApiClient } from '../../api/client';
import { useI18n } from '../../i18n';
import { notifyLandingData } from '../../lib/locationLanding';
import type { CredentialStatus, CredentialVerifyResult } from '../../types/graph';
import { Button } from '../ui/button';
import { Input } from '../ui/input';
import { SettingsGroup, SettingsRow } from './SettingsLayout';

export interface CredentialSettingsProps {
  client: Pick<BatonApiClient, 'listCredentials' | 'saveCredentials'>
    & Partial<Pick<BatonApiClient, 'verifyCredential' | 'getAnthropicWorkspace' | 'updateAnthropicWorkspace'>>;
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
  const [checking, setChecking] = useState<string | null>(null);
  const [results, setResults] = useState<Record<string, CredentialVerifyResult>>({});

  useEffect(() => {
    let current = true;
    if (typeof client.listCredentials !== 'function') return () => { current = false; };
    void client.listCredentials().then((rows) => { if (current) setStatuses(rows); }, () => {});
    return () => { current = false; };
  }, [client]);

  async function check(key: string) {
    if (!client.verifyCredential) return;
    setChecking(key);
    try {
      const result = await client.verifyCredential(key);
      setResults((current) => ({ ...current, [key]: result }));
    } catch (error) {
      onToast(error instanceof Error ? error.message : String(error), 'err');
    } finally {
      setChecking(null);
    }
  }

  function verdict(result: CredentialVerifyResult): string {
    const base = copy.verify[result.status];
    if (result.status === 'invalid') return `${base} (HTTP ${result.http_status})`;
    if (result.status === 'unsupported' && result.reason === 'no_endpoint') return `${base}: ${copy.reasons.no_endpoint}`;
    if (result.status !== 'unknown') return base;
    const reason = copy.reasons[result.reason as keyof typeof copy.reasons] ?? copy.reasons.unexpected_status;
    return `${base}: ${reason}${result.http_status ? ` (HTTP ${result.http_status})` : ''}`;
  }

  async function write(key: string, next: string) {
    setBusy(true);
    // A new or cleared key makes the last check stale.
    setResults(({ [key]: _stale, ...rest }) => rest);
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

  // The settings-credentials anchor appears only after the list loads; let a pending landing retry.
  useEffect(() => { if (statuses) notifyLandingData(); }, [statuses]);

  if (!statuses) return null;
  const labels = copy.keyLabels as Record<string, string>;
  return (
    <SettingsGroup id="settings-credentials" title={copy.title} scope="device" note={copy.help}>
      {statuses.map((status) => {
        const key = status.provider_key;
        const fieldId = `${id}-${key}`;
        const state = status.source === 'env' ? copy.fromEnv
          : status.configured ? `${copy.savedAs} ${status.masked}` : copy.notSet;
        const result = results[key];
        return <Fragment key={key}><SettingsRow label={labels[key] ?? key} description={<><code>{key}</code> · {state}
          {result && <span className="settings-credential-verdict" data-credential-verdict={result.status}>{verdict(result)}</span>}</>}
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
          ) : <>
            {status.configured && client.verifyCredential && (
              <Button size="sm" variant="outline" disabled={busy || checking !== null} data-credential-check={key}
                onClick={() => void check(key)}>{checking === key ? copy.checking : copy.check}</Button>
            )}
            {status.source !== 'env' && <>
            <Button size="sm" variant="outline" disabled={busy} data-credential-edit={key}
              onClick={() => { setEditing(key); setValue(''); }}>{status.configured ? copy.replace : copy.set}</Button>
            {status.source === 'local_file' && (
              <Button size="sm" variant="ghost" disabled={busy} data-credential-clear={key}
                onClick={() => void write(key, '')}>{copy.clear}</Button>
            )}
            </>}
          </>}
        </SettingsRow>
        {/* An organization-scoped Anthropic key needs its workspace; show the field right under that key. */}
        {key === 'ANTHROPIC_API_KEY' && status.configured && <AnthropicWorkspaceRow client={client} onToast={onToast} />}
        </Fragment>;
      })}
    </SettingsGroup>
  );
}

/** The workspace an organization-scoped Anthropic key must name. Not a secret, so it is shown and editable. */
function AnthropicWorkspaceRow({ client, onToast }: CredentialSettingsProps) {
  const { messages } = useI18n();
  const copy = messages.credentials;
  const fieldId = useId();
  const [saved, setSaved] = useState<string | null>(null);
  const [value, setValue] = useState('');
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    let current = true;
    if (typeof client.getAnthropicWorkspace !== 'function') return () => { current = false; };
    void client.getAnthropicWorkspace().then(({ workspace_id }) => {
      if (current) { setSaved(workspace_id); setValue(workspace_id); }
    }, () => {});
    return () => { current = false; };
  }, [client]);

  async function write(next: string) {
    if (!client.updateAnthropicWorkspace) return;
    setBusy(true);
    try {
      const { workspace_id } = await client.updateAnthropicWorkspace(next);
      setSaved(workspace_id);
      setValue(workspace_id);
      onToast(workspace_id ? copy.workspace.saved : copy.workspace.cleared, 'ok');
    } catch (error) {
      onToast(error instanceof Error ? error.message : String(error), 'err');
    } finally {
      setBusy(false);
    }
  }

  if (saved === null) return null;
  return <SettingsRow label={copy.workspace.label} description={copy.workspace.help} htmlFor={fieldId} stacked>
    <form className="settings-credential-form" data-anthropic-workspace onSubmit={(event) => {
      event.preventDefault();
      if (!busy && value.trim() !== saved) void write(value.trim());
    }}>
      <Input id={fieldId} autoComplete="off" spellCheck={false} placeholder={copy.workspace.placeholder}
        value={value} onChange={(event) => setValue(event.currentTarget.value)} />
      <Button type="submit" size="sm" variant="outline" disabled={busy || value.trim() === saved}>{copy.save}</Button>
      {saved && <Button type="button" size="sm" variant="ghost" disabled={busy} onClick={() => void write('')}>{copy.clear}</Button>}
    </form>
  </SettingsRow>;
}
