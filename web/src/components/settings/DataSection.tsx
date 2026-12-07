import { version as studioVersion } from '../../../package.json';
import { useEffect, useState } from 'react';
import type { ApiMode, BatonApiClient, WorkspaceInfo } from '../../api/client';
import { readSavedCases, writeSavedCases, SAVED_CASES_KEY } from '../../engine/caseReplay';
import { useI18n } from '../../i18n';
import { isWorkspaceIdentity } from '../../lib/workspaceEvents';
import { browserStorage, clearBrainstorm } from '../guided/GuidedBrainstormStep';
import { ScopeBadge } from './ScopeBadge';

export function DataSection({ client, mode, resetSession }: {
  client: BatonApiClient; mode: ApiMode | null; resetSession?: () => Promise<boolean>;
}) {
  const { messages } = useI18n();
  const copy = messages.settings;
  const session = messages.guided.m3.session;
  const [cases, setCases] = useState(() => readSavedCases());
  const [workspace, setWorkspace] = useState<WorkspaceInfo | null>(null);
  const [confirm, setConfirm] = useState(false);
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    let active = true;
    if (mode === 'local') void client.getWorkspaceInfo().then((info) => { if (active) setWorkspace(info); }, () => {});
    return () => { active = false; };
  }, [client, mode]);
  function remove(id: string) {
    writeSavedCases(readSavedCases().filter((item) => item.case_id !== id));
    const saved = readSavedCases();
    setCases(saved);
    if (!saved.some((item) => item.case_id === id)) {
      window.dispatchEvent(new StorageEvent('storage', { key: SAVED_CASES_KEY }));
    }
  }
  async function reset() {
    setBusy(true); setFailed(false);
    try {
      if (resetSession) {
        if (!await resetSession()) { setFailed(true); return; }
      } else if (workspace) {
        const expected = isWorkspaceIdentity(workspace) ? { path: workspace.path, generation: workspace.generation } : undefined;
        await client.resetGuidedSession(expected);
        clearBrainstorm(browserStorage(), workspace.path);
      }
      setConfirm(false);
    } catch { setFailed(true); }
    finally { setBusy(false); }
  }
  return <>
    <section><h3>{copy.cases} <ScopeBadge scope="device" /></h3>
      {!cases.length && <p>{copy.emptyCases}</p>}
      <ul>{cases.map((item) => <li className="settings-row" key={item.case_id}><span>{item.title}</span>
        <button type="button" aria-label={copy.remove + ' ' + item.title} onClick={() => remove(item.case_id)}>{copy.remove}</button>
      </li>)}</ul>
    </section>
    <section><h3>{session.draftTitle}</h3>
      {confirm ? (
        <div data-confirm-open="true">
          <p>{session.resetConfirm}</p>
          <div className="settings-row">
            <button type="button" disabled={busy} onClick={reset}>{session.confirmReset}</button>
            <button type="button" disabled={busy} onClick={() => setConfirm(false)}>{session.cancel}</button>
          </div>
        </div>
      ) : <button type="button" disabled={mode !== 'local' || (!resetSession && !workspace)} onClick={() => setConfirm(true)}>{session.reset}</button>}
      {failed && <p role="alert">{session.resetFailed}</p>}
    </section>
    <dl className="settings-facts">
      <dt>{copy.version}</dt><dd>{typeof client.health?.version === 'string' ? client.health.version : studioVersion}</dd>
      <dt>{copy.connection}</dt><dd>{mode === 'local' ? messages.header.localConnected : mode === 'demo' ? messages.header.standaloneDemo : copy.unknown}</dd>
      <dt>{copy.workspace}</dt><dd data-term-skip="true"><code>{workspace?.path || copy.unknown}</code></dd>
    </dl>
  </>;
}
