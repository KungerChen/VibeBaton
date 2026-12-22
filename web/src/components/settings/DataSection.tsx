import { version as studioVersion } from '../../../package.json';
import { useEffect, useState, type RefObject } from 'react';
import type { ApiMode, BatonApiClient, WorkspaceInfo } from '../../api/client';
import { readSavedCases, writeSavedCases, SAVED_CASES_KEY } from '../../engine/caseReplay';
import { useI18n } from '../../i18n';
import { highlightElement, notifyLandingData, registerLanding } from '../../lib/locationLanding';
import { isWorkspaceIdentity } from '../../lib/workspaceEvents';
import { browserStorage, clearBrainstorm } from '../guided/GuidedBrainstormStep';
import type { LineupDraft } from '../guided/GuidedBrainstormStep';
import { Button } from '../ui/button';
import { ProjectLineups } from './ProjectLineups';
import { ProjectPricing } from './ProjectPricing';
import { RemoteAccessSettings } from './RemoteAccessSettings';
import { DesktopSettings } from './DesktopSettings';
import { landingElementId, SettingsGroup, SettingsRow } from './SettingsLayout';

const pricingLocation = 'settings.data.pricing';
const pricingId = landingElementId(pricingLocation);

export function DataSection({ client, mode, resetSession, lineup, onLineupSaved, pricingWrite, onToast }: {
  client: BatonApiClient; mode: ApiMode | null; resetSession?: () => Promise<boolean>;
  lineup?: LineupDraft | null; onLineupSaved?(): void; pricingWrite?: RefObject<Promise<void> | null>;
  onToast?: (message: string, kind?: 'ok' | 'err') => void;
}) {
  const { messages } = useI18n();
  const copy = messages.settings;
  const session = messages.guided.m3.session;
  const [cases, setCases] = useState(() => readSavedCases());
  const [workspace, setWorkspace] = useState<WorkspaceInfo | null>(null);
  const [confirm, setConfirm] = useState(false);
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);
  const [pricingOpen, setPricingOpen] = useState(false);
  const local = mode === 'local';
  useEffect(() => {
    if (!local || !pricingWrite) return;
    const unregister = registerLanding(pricingLocation, () => {
      if (!pricingOpen) {
        setPricingOpen(true);
        return 'pending';
      }
      const dialog = document.getElementById(pricingId);
      if (!dialog) return 'pending';
      highlightElement(dialog);
      return 'done';
    });
    queueMicrotask(notifyLandingData);
    return unregister;
  }, [local, pricingOpen, pricingWrite]);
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
  const layout = copy.layout;
  return <>
    {local && <DesktopSettings client={client} onToast={onToast} />}
    {local && <RemoteAccessSettings client={client} onToast={onToast} />}
    {local && <ProjectLineups client={client} draft={lineup ?? null} onSaved={onLineupSaved} onToast={onToast} />}
    {local && <SettingsGroup title={layout.costEstimates} scope="device">
      <SettingsRow label={layout.pricing} description={layout.pricingHelp}>
        <Button size="sm" variant="outline" data-open-pricing onClick={() => setPricingOpen(true)}>{layout.pricingOpen}</Button>
      </SettingsRow>
    </SettingsGroup>}
    {pricingOpen && pricingWrite && <ProjectPricing id={pricingId} nested client={client} pendingChange={pricingWrite} onClose={() => setPricingOpen(false)} />}
    <SettingsGroup id="settings-cases" title={copy.cases} scope="device">
      {!cases.length && <p className="settings-placeholder">{copy.emptyCases}</p>}
      {cases.map((item) => <SettingsRow key={item.case_id} label={item.title}>
        <Button size="sm" variant="ghost" aria-label={copy.remove + ' ' + item.title} onClick={() => remove(item.case_id)}>{copy.remove}</Button>
      </SettingsRow>)}
    </SettingsGroup>
    <SettingsGroup id="settings-session" title={session.draftTitle}>
      <SettingsRow label={layout.draftReset} description={confirm ? session.resetConfirm : layout.resetHelp}>
        {confirm ? (
          <span data-confirm-open="true" className="settings-item__control">
            <Button size="sm" variant="outline" disabled={busy} onClick={reset}>{session.confirmReset}</Button>
            <Button size="sm" variant="ghost" disabled={busy} onClick={() => setConfirm(false)}>{session.cancel}</Button>
          </span>
        ) : <Button size="sm" variant="outline" disabled={mode !== 'local' || (!resetSession && !workspace)} onClick={() => setConfirm(true)}>{layout.draftResetButton}</Button>}
      </SettingsRow>
      {failed && <p className="settings-placeholder" role="alert">{session.resetFailed}</p>}
    </SettingsGroup>
    <SettingsGroup id="settings-about" title={layout.about}>
      <SettingsRow label={copy.version}><span>{typeof client.health?.version === 'string' ? client.health.version : studioVersion}</span></SettingsRow>
      <SettingsRow label={copy.connection}><span>{mode === 'local' ? messages.header.localConnected : mode === 'demo' ? messages.header.standaloneDemo : copy.unknown}</span></SettingsRow>
      <SettingsRow label={copy.workspace}><code data-term-skip="true">{workspace?.path || copy.unknown}</code></SettingsRow>
    </SettingsGroup>
  </>;
}
