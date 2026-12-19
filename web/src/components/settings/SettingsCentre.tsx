import { TermHostProvider } from '../term/TermHost';
import './SettingsCentre.css';
import { Fragment, useEffect, useId, useLayoutEffect, useRef, type RefObject } from 'react';
import { X } from 'lucide-react';
import type { ApiMode, BatonApiClient } from '../../api/client';
import { useI18n } from '../../i18n';
import { SETTINGS_SECTIONS, type SettingsSection } from '../../lib/hashRoute';
import { highlightElement, notifyLandingData, registerLanding, type LandingResult } from '../../lib/locationLanding';
import { useExclusiveOverlay } from '../../lib/overlay';
import { syncAssistantHost } from '../assistant/AssistantRoot';
import { assistantStore } from '../assistant/assistantStore';
import { ASSISTANT_STRINGS } from '../assistant/strings';
import { GuidedSetupStep } from '../guided/GuidedSetupStep';
import type { LineupDraft } from '../guided/GuidedBrainstormStep';
import { LANDING_IDS, landingElementId } from './SettingsLayout';
import { Preferences } from './Preferences';
import { RegressionSetting } from './RegressionSetting';
import { Notifications } from './Notifications';
import { ProjectDefaults } from './ProjectDefaults';
import { DiagnosisDefaults } from './DiagnosisDefaults';
import { WorktreePresetsSettings } from './WorktreePresetsSettings';
import { warmProjectCache } from './projectCache';
import { DataSection } from './DataSection';
import { AssistantSettings } from './AssistantSettings';
import { CliScanCacheSetting } from './CliScanCacheSetting';
import { CredentialSettings } from './CredentialSettings';
import { OpenCodeApiSettings } from './OpenCodeApiSettings';

export { LANDING_IDS };

export interface SettingsCentreProps {
  section: SettingsSection;
  onNavigate(section: SettingsSection): void;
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
  resetSession?: () => Promise<boolean>;
}

/** The route already opened the section; scroll to its group and mark it. */
function landSettingsGroup(locationId: string): LandingResult {
  const target = document.getElementById?.(landingElementId(locationId));
  if (!target || target.hasAttribute('data-settings-loading')) return 'pending';
  highlightElement(target);
  return 'done';
}

export function SettingsCentre({ section, onNavigate, onClose, client, mode, permission, requestPermission,
  onToast, defaultsVersion, onDefaultsSaved, lineup, pricingWrite, resetSession, running, landingPending }: SettingsCentreProps) {
  const { locale, messages } = useI18n();
  const copy = { ...messages.settings, assistant: ASSISTANT_STRINGS[locale].title };
  const title = useId();
  const ref = useRef<HTMLDialogElement>(null);
  const activeNavRef = useRef<HTMLButtonElement>(null);
  const local = mode === 'local';
  useExclusiveOverlay('settings', true, onClose);
  useEffect(() => {
    if (local) warmProjectCache(client);
  }, [client, local]);
  useLayoutEffect(() => {
    const dialog = ref.current;
    if (!dialog) return;
    if (!dialog.open) dialog.showModal();
    syncAssistantHost();
    return () => {
      if (dialog.open) dialog.close();
      syncAssistantHost();
    };
  }, []);
  useEffect(() => {
    const dialog = ref.current;
    if (!dialog) return;
    const active = dialog.ownerDocument.activeElement;
    if (!active || !dialog.contains(active)) activeNavRef.current?.focus();
  }, [section]);
  useEffect(() => {
    const unregister = LANDING_IDS.filter((id) => id !== 'settings.data.pricing')
      .map((id) => registerLanding(id, () => landSettingsGroup(id)));
    // Retry once this commit's registration and the section's groups are mounted.
    queueMicrotask(notifyLandingData);
    return () => { for (const off of unregister) off(); };
  }, []);
  return <TermHostProvider><dialog ref={ref} role="dialog" aria-modal="true" aria-labelledby={title} className="settings-centre"
    data-settings-centre="true" data-term-host="true"
    onCancel={(event) => {
      event.preventDefault();
      event.stopPropagation();
      onClose();
    }}
    onKeyDown={(event) => {
      if (event.key !== 'Escape' || event.defaultPrevented) return;
      event.preventDefault();
      event.stopPropagation?.();
      if (!event.repeat) onClose();
    }}
    onClick={(event) => { if (event.target === event.currentTarget) onClose(); }}>
    <div className="settings-shell">
      <header className="settings-header"><h2 id={title}>{copy.title}</h2>
        <button type="button" data-settings-close aria-label={messages.glossary.close} onClick={onClose}><X size={16} /></button>
      </header>
      <nav aria-label={copy.title}>{SETTINGS_SECTIONS.map((item) => <Fragment key={item}>
        <button ref={section === item ? activeNavRef : undefined} type="button" data-settings-nav={item} aria-current={section === item ? 'page' : undefined}
          onClick={() => onNavigate(item)}>{copy[item]}</button>
        {item === 'project' && section === 'project' && local && <div className="settings-subnav">{([
          ['settings-run-policy', copy.layout.runPolicy], ['settings-roles', copy.layout.rolesAndModels], ['settings-diagnosis', copy.layout.diagnosis],
        ] as const).map(([target, label]) => <button key={target} type="button" className="settings-subnav__item"
          onClick={() => document.getElementById(target)?.scrollIntoView({ block: 'start', behavior: 'smooth' })}>{label}</button>)}</div>}
      </Fragment>)}
      </nav>
      <section className="settings-content" key={section} aria-label={copy[section]}>
        {(section !== 'assistant' || !local) && (
          section === 'project' && local ? (
            <div className="settings-section-head">
              <h2>{copy[section]}</h2>
              <p className="settings-hint">{messages.settings.appliesImmediately}</p>
            </div>
          ) : <h2>{copy[section]}</h2>
        )}
        {section === 'preferences' && <>
          <Preferences />
          {local && <RegressionSetting client={client} onToast={onToast} />}
        </>}
        {section === 'notifications' && <Notifications {...{ client, permission, requestPermission, local }} />}
        {section === 'providers' && local && <>
          {/* Most-used first: the tools and their checks, then keys, then the scan cache. */}
          <GuidedSetupStep locale={locale} api={client} providersOnly deferInitialScan={landingPending}
            activePrimary={false} onReady={() => {}} onCatalogSynced={onDefaultsSaved} />
          <CredentialSettings client={client} onToast={onToast}
            renderOpenCode={(credentials) => (
              <OpenCodeApiSettings credentials={credentials} onToast={onToast} onModelsChanged={onDefaultsSaved} />
            )} />
          <CliScanCacheSetting client={client} onToast={onToast} />
        </>}
        {section === 'assistant' && local && <AssistantSettings onToast={onToast} running={running}
          onProfileSaved={assistantStore.setProfile} />}
        {section === 'project' && local && <>
          <ProjectDefaults client={client} onToast={onToast} defaultsVersion={defaultsVersion} onSaved={onDefaultsSaved} />
          <DiagnosisDefaults client={client} onToast={onToast} />
          <WorktreePresetsSettings client={client} onToast={onToast} />
        </>}
        {!local && (section === 'project' || section === 'providers' || section === 'assistant') && <p>{mode === null ? copy.working : copy.localOnly}</p>}
        {section === 'data' && <DataSection client={client} mode={mode} resetSession={resetSession} lineup={lineup} onLineupSaved={onDefaultsSaved} pricingWrite={pricingWrite} onToast={onToast} />}
      </section>
    </div>
  </dialog></TermHostProvider>;
}
