import { Fragment, useEffect, useId, useState, type ReactNode } from 'react';
import type { BatonApiClient } from '../../api/client';
import { useI18n } from '../../i18n';
import { notifyLandingData } from '../../lib/locationLanding';
import type { CredentialStatus, CredentialVerifyResult } from '../../types/graph';
import { Button } from '../ui/button';
import { Input } from '../ui/input';
import { ConfirmButton, SettingsGroup, SettingsLoadState, SettingsRow } from './SettingsLayout';
import { useSettingsForm } from './settingsDrafts';

export interface CredentialSettingsProps {
  client: Pick<BatonApiClient, 'listCredentials' | 'saveCredentials'>
    & Partial<Pick<BatonApiClient, 'verifyCredential' | 'getAnthropicWorkspace' | 'updateAnthropicWorkspace'>>;
  onToast(message: string, kind?: 'ok' | 'err'): void;
}

export interface CredentialStatusSource {
  client: CredentialSettingsProps['client'];
  statuses: CredentialStatus[];
  onStatuses(statuses: CredentialStatus[]): void;
}

export const OPENCODE_CREDENTIAL_KEY = 'OPENCODE_API_KEY';
/** This key belongs to the endpoint chosen on the Assistant page, so it is typed there. */
const ASSISTANT_CREDENTIAL_KEY = 'VIBEBATON_ASSISTANT_API_KEY';

/** Every mounted key list, so a key saved in one place shows everywhere at once. */
const statusListeners = new Set<(rows: CredentialStatus[]) => void>();
const publishStatuses = (rows: CredentialStatus[]) => statusListeners.forEach((listen) => listen(rows));

/** The keys Studio keeps, as the server reports them; null until loaded or when there is no client. */
export function useCredentialStatuses(client: CredentialSettingsProps['client'] | undefined) {
  const [statuses, setStatuses] = useState<CredentialStatus[] | null>(null);
  const [failed, setFailed] = useState(false);
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    statusListeners.add(setStatuses);
    return () => { statusListeners.delete(setStatuses); };
  }, []);
  useEffect(() => {
    let current = true;
    setFailed(false);
    if (typeof client?.listCredentials !== 'function') return () => { current = false; };
    void client.listCredentials().then(
      (rows) => { if (current) setStatuses(rows); },
      () => { if (current) setFailed(true); },
    );
    return () => { current = false; };
  }, [client, attempt]);
  return [statuses, publishStatuses, { failed, retry: () => setAttempt((count) => count + 1) }] as const;
}

/** Enter, replace or clear the keys Studio keeps in the local credentials file. Values are write-only here. */
export function CredentialSettings({ client, onToast, renderOpenCode }: CredentialSettingsProps & {
  renderOpenCode?(credentials: CredentialStatusSource): ReactNode;
}) {
  const { messages } = useI18n();
  const copy = messages.credentials;
  const [statuses, setStatuses, load] = useCredentialStatuses(client);

  // The group reports loading until the list arrives or fails; let a pending landing retry then.
  useEffect(() => { if (statuses || load.failed) notifyLandingData(); }, [statuses, load.failed]);

  if (!statuses) {
    return (
      <SettingsGroup id="settings-credentials" loading={!load.failed} title={copy.title} scope="device" note={copy.help}>
        <SettingsLoadState failed={load.failed} onRetry={load.retry} />
      </SettingsGroup>
    );
  }
  const listed = renderOpenCode ? statuses.filter(({ provider_key }) => provider_key !== OPENCODE_CREDENTIAL_KEY) : statuses;
  const isAssistant = ({ provider_key }: CredentialStatus) => provider_key === ASSISTANT_CREDENTIAL_KEY;
  return (
    <SettingsGroup id="settings-credentials" title={copy.title} scope="device" note={copy.help}>
      <CredentialRows client={client} onToast={onToast} statuses={listed.filter((row) => !isAssistant(row))} onStatuses={setStatuses} />
      {renderOpenCode?.({ client, statuses, onStatuses: setStatuses })}
      {/* Last: the runs do not use this key and it is typed on another page. */}
      <CredentialRows client={client} onToast={onToast} statuses={listed.filter(isAssistant)} onStatuses={setStatuses} />
    </SettingsGroup>
  );
}

export interface CredentialRowsProps extends CredentialSettingsProps {
  statuses: CredentialStatus[];
  onStatuses(statuses: CredentialStatus[]): void;
  /** Runs after a key was saved or cleared. */
  onSaved?(): void;
  disabled?: boolean;
  onWriteStateChange?(busy: boolean): void;
  /** Lists these keys in this order instead of `statuses`; a key without a status renders through `renderOther`. */
  keys?: readonly string[];
  renderOther?(key: string): ReactNode;
}

/** One editable row per stored key: set, replace, clear and check. Shared by Settings and the blueprint setup. */
export function CredentialRows({ client, onToast, statuses, onStatuses, onSaved, keys, renderOther, disabled, onWriteStateChange }: CredentialRowsProps) {
  const { messages } = useI18n();
  const copy = messages.credentials;
  const id = useId();
  const [editing, setEditing] = useState<string | null>(null);
  const [value, setValue] = useState('');
  const [busy, setBusy] = useState(false);
  const blocked = busy || disabled;
  const [checking, setChecking] = useState<string | null>(null);
  const [results, setResults] = useState<Record<string, CredentialVerifyResult>>({});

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

  async function write(key: string, next: string): Promise<boolean> {
    if (blocked) return false;
    setBusy(true);
    onWriteStateChange?.(true);
    // A new or cleared key makes the last check stale.
    setResults(({ [key]: _stale, ...rest }) => rest);
    try {
      onStatuses(await client.saveCredentials({ [key]: next }));
      onToast(next ? copy.savedToast : copy.clearedToast, 'ok');
      setEditing(null);
      onSaved?.();
      return true;
    } catch (error) {
      onToast(error instanceof Error ? error.message : String(error), 'err');
      return false;
    } finally {
      setValue('');
      setBusy(false);
      onWriteStateChange?.(false);
    }
  }

  // Save sits next to the field; the settings window only steps in when leaving would lose the typed key.
  useSettingsForm({
    dirty: editing !== null && value.trim() !== '', inline: true,
    save: () => editing === null ? Promise.resolve(true) : write(editing, value.trim()),
    discard: () => { setEditing(null); setValue(''); },
  });

  const labels = copy.keyLabels as Record<string, string>;
  const rows = keys
    ? keys.map((key) => statuses.find((status) => status.provider_key === key) ?? key)
    : statuses;
  return (
    <>
      {rows.map((status) => {
        if (typeof status === 'string') return <Fragment key={status}>{renderOther?.(status)}</Fragment>;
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
              if (value.trim() && !blocked) void write(key, value.trim());
            }}>
              <Input id={fieldId} type="password" autoComplete="off" spellCheck={false} placeholder={copy.placeholder}
                value={value} disabled={blocked} onChange={(event) => setValue(event.currentTarget.value)} data-credential-input={key} />
              <Button type="submit" size="sm" variant="outline" disabled={blocked || !value.trim()}>{copy.save}</Button>
              <Button type="button" size="sm" variant="ghost" disabled={blocked}
                onClick={() => { setEditing(null); setValue(''); }}>{copy.cancel}</Button>
            </form>
          ) : <>
            {status.configured && client.verifyCredential && (
              <Button size="sm" variant="outline" disabled={blocked || checking !== null} data-credential-check={key}
                onClick={() => void check(key)}>{checking === key ? copy.checking : copy.check}</Button>
            )}
            {status.source !== 'env' && <>
            {key === ASSISTANT_CREDENTIAL_KEY
              ? <a className="settings-link" href="#/settings/assistant">{copy.setInAssistant}</a>
              : <Button size="sm" variant="outline" disabled={blocked} data-credential-edit={key}
                onClick={() => { setEditing(key); setValue(''); }}>{status.configured ? copy.replace : copy.set}</Button>}
            {status.source === 'local_file' && (
              <ConfirmButton variant="ghost" disabled={blocked} data-credential-clear={key} label={copy.clear}
                consequence={copy.clearConfirm(labels[key] ?? key)} confirmLabel={copy.clearConfirmAction}
                cancelLabel={copy.cancel} onConfirm={() => void write(key, '')} />
            )}
            </>}
          </>}
        </SettingsRow>
        {/* An organization-scoped Anthropic key needs its workspace; show the field right under that key. */}
        {key === 'ANTHROPIC_API_KEY' && status.configured && <AnthropicWorkspaceRow client={client} onToast={onToast} />}
        </Fragment>;
      })}
    </>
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
  const [failed, setFailed] = useState(false);
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    let current = true;
    setFailed(false);
    if (typeof client.getAnthropicWorkspace !== 'function') return () => { current = false; };
    void client.getAnthropicWorkspace().then(({ workspace_id }) => {
      if (current) { setSaved(workspace_id); setValue(workspace_id); }
    }, () => { if (current) setFailed(true); });
    return () => { current = false; };
  }, [client, attempt]);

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

  if (saved === null) {
    return failed ? <SettingsLoadState failed message={<>{copy.workspace.label}: {messages.settings.layout.loadFailed}</>}
      onRetry={() => setAttempt((count) => count + 1)} /> : null;
  }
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
