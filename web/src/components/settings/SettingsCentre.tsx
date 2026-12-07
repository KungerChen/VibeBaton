import { TermHostProvider } from '../term/TermHost';
import './SettingsCentre.css';
import { useEffect, useId, useRef, type RefObject } from 'react';
import { X } from 'lucide-react';
import type { ApiMode, BatonApiClient } from '../../api/client';
import { useI18n } from '../../i18n';
import { SETTINGS_SECTIONS, type SettingsSection } from '../../lib/hashRoute';
import { useExclusiveOverlay } from '../../lib/overlay';
import { ASSISTANT_STRINGS } from '../assistant/strings';
import { GuidedSetupStep } from '../guided/GuidedSetupStep';
import type { LineupDraft } from '../guided/GuidedBrainstormStep';
import { Preferences } from './Preferences';
import { Notifications } from './Notifications';
import { ProjectDefaults } from './ProjectDefaults';
import { DiagnosisDefaults } from './DiagnosisDefaults';
import { ProjectPricing } from './ProjectPricing';
import { warmProjectCache } from './projectCache';
import { ProjectLineups } from './ProjectLineups';
import { DataSection } from './DataSection';
import { AssistantSettings } from './AssistantSettings';
import { CliScanCacheSetting } from './CliScanCacheSetting';

export interface SettingsCentreProps {
  section: SettingsSection;
  onNavigate(section: SettingsSection): void;
  onClose(): void;
  client: BatonApiClient;
  mode: ApiMode | null;
  permission: NotificationPermission | 'unsupported';
  requestPermission(): Promise<void>;
  running?: boolean;
  defaultsVersion?: number;
  onDefaultsSaved?(): void;
  onToast(message: string, kind?: 'ok' | 'err'): void;
  lineup: LineupDraft | null;
  pricingWrite: RefObject<Promise<void> | null>;
  resetSession?: () => Promise<boolean>;
}

export function SettingsCentre({ section, onNavigate, onClose, client, mode, permission, requestPermission,
  onToast, defaultsVersion, onDefaultsSaved, lineup, pricingWrite, resetSession, running }: SettingsCentreProps) {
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
  useEffect(() => {
    const dialog = ref.current;
    dialog?.showModal();
    return () => { if (dialog?.open) dialog.close(); };
  }, []);
  useEffect(() => {
    const dialog = ref.current;
    if (!dialog) return;
    const active = dialog.ownerDocument.activeElement;
    if (!active || !dialog.contains(active)) activeNavRef.current?.focus();
  }, [section]);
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
      <nav aria-label={copy.title}>{SETTINGS_SECTIONS.map((item) =>
        <button ref={section === item ? activeNavRef : undefined} type="button" key={item} data-settings-nav={item} aria-current={section === item ? 'page' : undefined}
          onClick={() => onNavigate(item)}>{copy[item]}</button>)}</nav>
      <section className="settings-content" key={section} aria-label={copy[section]}>
        {(section !== 'assistant' || !local) && <h2>{copy[section]}</h2>}
        {section === 'preferences' && <Preferences />}
        {section === 'notifications' && <Notifications {...{ client, permission, requestPermission, local }} />}
        {section === 'providers' && local && <>
          <CliScanCacheSetting client={client} onToast={onToast} />
          <GuidedSetupStep locale={locale} api={client} providersOnly activePrimary={false} onReady={() => {}} />
        </>}
        {section === 'assistant' && local && <AssistantSettings onToast={onToast} running={running} />}
        {section === 'project' && local && <>
          <p className="settings-hint">{messages.settings.appliesImmediately}</p>
          <ProjectDefaults client={client} onToast={onToast} defaultsVersion={defaultsVersion} onSaved={onDefaultsSaved} />
          <DiagnosisDefaults client={client} onToast={onToast} />
          <h3 className="settings-group-title">{messages.settings.deviceGroup}</h3>
          <ProjectLineups client={client} draft={lineup} onSaved={onDefaultsSaved} />
          <ProjectPricing client={client} pendingChange={pricingWrite} />
        </>}
        {!local && (section === 'project' || section === 'providers' || section === 'assistant') && <p>{mode === null ? copy.working : copy.localOnly}</p>}
        {section === 'data' && <DataSection client={client} mode={mode} resetSession={resetSession} />}
      </section>
    </div>
  </dialog></TermHostProvider>;
}
