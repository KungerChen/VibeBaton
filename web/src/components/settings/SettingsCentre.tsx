import { useCallback, useEffect, useState, type RefObject } from 'react';
import type { ApiMode, BatonApiClient } from '../../api/client';
import { useI18n } from '../../i18n';
import type { SettingsSection } from '../../lib/hashRoute';
import { highlightElement, notifyLandingData, registerLanding, type LandingResult } from '../../lib/locationLanding';
import { assistantStore } from '../assistant/assistantStore';
import { GuidedSetupStep } from '../guided/GuidedSetupStep';
import type { LineupDraft } from '../guided/GuidedBrainstormStep';
import { SettingsCentreOverlay } from './SettingsCentre.overlay';
import { LANDING_IDS, landingElementId } from './SettingsLayout';
import { Preferences } from './Preferences';
import { PtyQuotaProbeSetting } from './PtyQuotaProbeSetting';
import { RemoteAccessSettings } from './RemoteAccessSettings';
import { ProjectLineups } from './ProjectLineups';
import { ModelPricingGroup } from './ModelPricingGroup';
import { Notifications } from './Notifications';
import { DiagnosisDefaults } from './DiagnosisDefaults';
import { WorktreePresetsSettings } from './WorktreePresetsSettings';
import { DataSection } from './DataSection';
import { AssistantSettings } from './AssistantSettings';
import { CliScanCacheSetting } from './CliScanCacheSetting';
import { CredentialSettings } from './CredentialSettings';
import { OpenCodeApiSettings } from './OpenCodeApiSettings';
import { invalidateProjectModelCatalog } from './projectCache';

export { LANDING_IDS };

export interface SettingsCentreProps {
  section: SettingsSection;
  onNavigate(section: SettingsSection, query?: Readonly<Record<string, string>>): void;
  onClose(): void;
  client: BatonApiClient;
  mode: ApiMode | null;
  permission: NotificationPermission | 'unsupported';
  requestPermission(): Promise<void>;
  running?: boolean;
  landingPending?: boolean;
  defaultsVersion?: number;
  onDefaultsSaved?(): void;
  onToast(message: string, kind?: 'ok' | 'err'): void;
  lineup: LineupDraft | null;
  pricingWrite: RefObject<Promise<void> | null>;
}

/** The route already opened the section; scroll to its group and mark it. */
function landSettingsGroup(locationId: string): LandingResult {
  const target = document.getElementById?.(landingElementId(locationId));
  if (!target || target.hasAttribute('data-settings-loading')) return 'pending';
  // Folded options open when a link points at them.
  target.querySelectorAll?.('details[data-landing-open]').forEach((details) => details.setAttribute('open', ''));
  highlightElement(target);
  keepAtTop(target);
  return 'done';
}

/** Lists above a group often finish loading after the landing and push it away; hold it until they settle or the user moves. */
function keepAtTop(target: Element) {
  const pane = target.closest?.('.settings-content');
  if (!pane || typeof ResizeObserver === 'undefined') return;
  const align = () => target.scrollIntoView({ block: 'start' });
  const observer = new ResizeObserver(align);
  const moves = ['wheel', 'touchmove', 'pointerdown', 'keydown'] as const;
  const stop = () => {
    observer.disconnect();
    clearTimeout(timer);
    for (const move of moves) pane.removeEventListener(move, stop);
  };
  const timer = setTimeout(stop, 6_000);
  for (const move of moves) pane.addEventListener(move, stop, { passive: true });
  for (const child of pane.children) observer.observe(child);
  align();
}

export function SettingsCentre(props: SettingsCentreProps) {
  return <SettingsCentreOverlay {...props} content={SettingsContent} />;
}

export default function SettingsContent({ section, client, mode, permission, requestPermission,
  onToast, onDefaultsSaved, lineup, pricingWrite, running, landingPending }: SettingsCentreProps) {
  const { locale, messages } = useI18n();
  const copy = messages.settings;
  const local = mode === 'local';
  const [providerCatalogVersion, setProviderCatalogVersion] = useState(0);
  const handleProviderModelsChanged = useCallback(() => {
    invalidateProjectModelCatalog(client);
    setProviderCatalogVersion((version) => version + 1);
    onDefaultsSaved?.();
  }, [client, onDefaultsSaved]);
  useEffect(() => {
    const unregister = LANDING_IDS.filter((id) => id !== 'settings.data.pricing')
      .map((id) => registerLanding(id, () => landSettingsGroup(id)));
    // Retry once this commit's registration and the section's groups are mounted.
    queueMicrotask(notifyLandingData);
    return () => { for (const off of unregister) off(); };
  }, []);
  return <>
    {section === 'preferences' && <Preferences />}
    {section === 'notifications' && <Notifications {...{ client, permission, requestPermission, local, onSaved: onDefaultsSaved, onToast }} />}
    {section === 'providers' && local && <>
      {/* Most-used first: the tools and their checks, then keys, then the scan cache. */}
      <GuidedSetupStep locale={locale} api={client} providersOnly deferInitialScan={landingPending}
        activePrimary={false} onReady={() => {}} onCatalogSynced={onDefaultsSaved}
        onToast={onToast} catalogVersion={providerCatalogVersion} />
      <CredentialSettings client={client} onToast={onToast}
        renderOpenCode={(credentials) => (
          <OpenCodeApiSettings credentials={credentials} onToast={onToast}
            onModelsChanged={handleProviderModelsChanged} />
        )} />
      <CliScanCacheSetting client={client} onToast={onToast}>
        <PtyQuotaProbeSetting client={client} onToast={onToast} />
      </CliScanCacheSetting>
    </>}
    {section === 'remote' && local && <RemoteAccessSettings client={client} onToast={onToast} />}
    {section === 'assistant' && local && <AssistantSettings onToast={onToast} running={running}
      onProfileSaved={assistantStore.setProfile} />}
    {section === 'project' && local && <>
      <DiagnosisDefaults client={client} onToast={onToast} />
      <WorktreePresetsSettings client={client} onToast={onToast} />
    </>}
    {section === 'roles' && local && <>
      <ProjectLineups client={client} draft={lineup} onSaved={onDefaultsSaved} onToast={onToast} />
      <ModelPricingGroup client={client} pricingWrite={pricingWrite} />
    </>}
    {!local && ['project', 'roles', 'providers', 'assistant', 'remote'].includes(section) && <p>{mode === null ? copy.working : copy.localOnly}</p>}
    {section === 'data' && <DataSection client={client} mode={mode} onToast={onToast} />}
  </>;
}
