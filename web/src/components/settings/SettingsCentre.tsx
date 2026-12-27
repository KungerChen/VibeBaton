import { useCallback, useEffect, useState, type RefObject } from 'react';
import type { ApiMode, BatonApiClient } from '../../api/client';
import { useI18n } from '../../i18n';
import type { SettingsSection } from '../../lib/hashRoute';
import { highlightElement, notifyLandingData, registerLanding, type LandingResult } from '../../lib/locationLanding';
import { assistantStore } from '../assistant/assistantStore';
import { GuidedSetupStep } from '../guided/GuidedSetupStep';
import type { LineupDraft } from '../guided/GuidedBrainstormStep';
import { SettingsCentreOverlay } from './SettingsCentre.overlay';
import { takePickedNames } from './settingsEntry';
import { LANDING_IDS, landingElementId } from './SettingsLayout';
import { RemoteAccessSettings } from './RemoteAccessSettings';
import { ProjectLineups } from './ProjectLineups';
import { ModelPricingGroup } from './ModelPricingGroup';
import { Notifications } from './Notifications';
import { DiagnosisDefaults } from './DiagnosisDefaults';
import { WorktreePresetsSettings } from './WorktreePresetsSettings';
import { CustomProvider, useCustomProvider } from './CustomProvider';
import { General } from './General';
import { Personalization } from './Personalization';
import { ProjectDefaults } from './ProjectDefaults';
import { DataSection } from './DataSection';
import { Appearance } from './Appearance';
import { AssistantSettings } from './AssistantSettings';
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

/** The route already opened the section; scroll to its group, or to the row the user searched for, and mark it. */
function landSettingsGroup(locationId: string): LandingResult {
  const target = document.getElementById?.(landingElementId(locationId));
  if (!target || target.hasAttribute('data-settings-loading')) return 'pending';
  // Folded options open when a link points at them.
  target.querySelectorAll?.('details[data-landing-open]').forEach((details) => details.setAttribute('open', ''));
  holdInView(target, takePickedNames(locationId), target);
  return 'done';
}

/** The one row with this name on screen, unfolded when it sits inside closed options. */
function namedRow(scope: Element, names: readonly string[]): Element | undefined {
  const labels = [...scope.querySelectorAll('.settings-item__label, label, legend, h2, h3, button')];
  const label = labels.find((el) => names.includes(el.textContent!.trim()))
    ?? labels.find((el) => names.some((name) => el.textContent!.trim().startsWith(name)));
  for (let fold = label?.closest('details'); fold; fold = fold.parentElement?.closest('details')) fold.setAttribute('open', '');
  const row = label?.closest('.settings-item, .settings-expression-list__row, .settings-group__head');
  // A row that holds a whole form is marked by its name only.
  return row?.hasAttribute('data-stacked') || row?.tagName === 'DETAILS' ? label : row ?? label;
}

let stopHold: (() => void) | null = null;

/** Lists above often finish loading after the landing and push the target away; hold it until they settle or the user moves. */
function holdInView(scope: Element, names: readonly string[], fallback?: Element) {
  stopHold?.();
  let marked: Element | undefined;
  const pane = scope.closest?.('.settings-content');
  const align = () => {
    const row = names.length ? namedRow(scope, names) ?? (pane ? namedRow(pane, names) : undefined) : undefined;
    const target = row ?? fallback;
    if (!target) return;
    if (target !== marked) {
      marked?.removeAttribute('data-location-highlight');
      marked = target;
      highlightElement(target);
    }
    target.scrollIntoView?.({ block: row ? 'center' : 'start' });
  };
  align();
  if (!pane || typeof ResizeObserver === 'undefined' || typeof MutationObserver === 'undefined') return;
  const sizes = new ResizeObserver(align);
  const rows = new MutationObserver(align);
  const moves = ['wheel', 'touchmove', 'pointerdown', 'keydown'] as const;
  const stop = () => {
    if (stopHold === stop) stopHold = null;
    sizes.disconnect();
    rows.disconnect();
    clearTimeout(timer);
    for (const move of moves) pane.removeEventListener(move, stop);
  };
  stopHold = stop;
  const timer = setTimeout(stop, 6_000);
  for (const move of moves) pane.addEventListener(move, stop, { passive: true });
  for (const child of pane.children) sizes.observe(child);
  rows.observe(pane, { childList: true, subtree: true });
}

export function SettingsCentre(props: SettingsCentreProps) {
  return <SettingsCentreOverlay {...props} content={SettingsContent} />;
}

export default function SettingsContent({ section, onNavigate, client, mode, permission, requestPermission,
  onToast, onDefaultsSaved, defaultsVersion, lineup, pricingWrite, running, landingPending }: SettingsCentreProps) {
  const { locale, messages } = useI18n();
  const copy = messages.settings;
  const local = mode === 'local';
  const [providerCatalogVersion, setProviderCatalogVersion] = useState(0);
  const custom = useCustomProvider();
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
    return () => {
      stopHold?.();
      for (const off of unregister) off();
    };
  }, []);
  // Pages without groups have no landing of their own; a searched row on them is marked here.
  useEffect(() => {
    const names = takePickedNames(`settings.${section}`);
    const pane = names.length ? document.querySelector('.settings-content') : null;
    if (pane) holdInView(pane, names);
  });
  return <>
    {section === 'preferences' && <General client={client} local={local} onToast={onToast} />}
    {section === 'appearance' && <Appearance />}
    {section === 'providers' && local && <GuidedSetupStep locale={locale} api={client} providersOnly deferInitialScan={landingPending}
      activePrimary={false} onReady={() => {}} onCatalogSynced={onDefaultsSaved} onToast={onToast} catalogVersion={providerCatalogVersion}
      openCode={<OpenCodeApiSettings credentials={{ client }} onToast={onToast} onModelsChanged={handleProviderModelsChanged} />}
      custom={{ ready: custom.ready, card: <CustomProvider provider={custom} onToast={onToast} /> }} />}
    {section === 'assistant' && local && <AssistantSettings onToast={onToast} running={running}
      onOpenProviders={() => onNavigate('providers')} onProfileSaved={assistantStore.setProfile} />}
    {section === 'personalization' && <Personalization local={local} onToast={onToast} />}
    {/* In the order a run meets them: who does the work, when it stops to ask, how far it may go, what happens on failure. */}
    {section === 'workflow' && local && <>
      <ProjectDefaults client={client} onToast={onToast} defaultsVersion={defaultsVersion} onSaved={onDefaultsSaved}
        afterRoles={(budget) => <ProjectLineups client={client} budget={budget} draft={lineup} onSaved={onDefaultsSaved} onToast={onToast} />}
        pricing={<ModelPricingGroup client={client} pricingWrite={pricingWrite} />} />
      <DiagnosisDefaults client={client} onToast={onToast} />
      <WorktreePresetsSettings client={client} onToast={onToast} />
    </>}
    {section === 'notifications' && <Notifications {...{ client, permission, requestPermission, local, onSaved: onDefaultsSaved, onToast }} />}
    {section === 'remote' && local && <RemoteAccessSettings client={client} onToast={onToast} />}
    {!local && ['providers', 'assistant', 'workflow', 'remote'].includes(section) && <p>{mode === null ? copy.working : copy.localOnly}</p>}
    {section === 'data' && <DataSection client={client} mode={mode} onToast={onToast} />}
  </>;
}
