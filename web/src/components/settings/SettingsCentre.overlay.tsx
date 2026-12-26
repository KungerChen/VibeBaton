import { TermHostProvider } from '../term/TermHost';
import './SettingsCentre.css';
import { Suspense, useEffect, useId, useLayoutEffect, useRef, useState, type ComponentType } from 'react';
import { Bell, Bot, Cpu, Palette, Plug, Search, Settings2, Smartphone, UserRound, Workflow, X, type LucideIcon } from 'lucide-react';
import { useI18n } from '../../i18n';
import { SETTINGS_SECTIONS, type SettingsSection } from '../../lib/hashRoute';
import { useOverlay, clickedBackdrop, handleOverlayEscape } from '../../lib/overlay';
import { syncAssistantHost } from '../assistant/AssistantRoot';
import { warmProjectCache } from './projectCache';
import { SettingsScopeProvider } from './ScopeBadge';
import { pickSetting, type SettingsEntry } from './settingsEntry';
import { SettingsDraftsProvider, SettingsSaveBar, useSettingsDrafts } from './settingsDrafts';
import type { SettingsCentreProps } from './SettingsCentre';

const ICONS: Record<SettingsSection, LucideIcon> = {
  preferences: Settings2, appearance: Palette, providers: Plug, assistant: Bot, personalization: UserRound, workflow: Workflow,
  notifications: Bell, remote: Smartphone, data: Cpu,
};

// The modal owns focus, the assistant host and unsaved edits while sections load.
export function SettingsCentreOverlay({ content: Content, ...props }: SettingsCentreProps & {
  content: ComponentType<SettingsCentreProps>;
}) {
  const { section, onNavigate, onClose, client, mode, running } = props;
  const { locale, messages } = useI18n();
  const copy = messages.settings;
  const title = useId();
  const ref = useRef<HTMLDialogElement>(null);
  const activeNavRef = useRef<HTMLButtonElement>(null);
  const local = mode === 'local';
  const scope = section === 'workflow' || section === 'notifications' ? 'project' : 'device';
  const draftState = useSettingsDrafts(section);
  const [query, setQuery] = useState('');
  // The index carries the text of every page, so it loads with them instead of with the first screen.
  const [search, setSearch] = useState<((query: string) => SettingsEntry[]) | null>(null);
  useEffect(() => {
    let active = true;
    void import('./searchIndex').then(({ searchSettings }) => { if (active) setSearch(() => searchSettings); }, () => {});
    return () => { active = false; };
  }, []);
  const found = search?.(query) ?? [];
  function openResult(entry: SettingsEntry) {
    pickSetting(entry);
    onNavigate(entry.section, entry.query);
    setQuery('');
  }
  function close() {
    if (draftState.hold(onClose)) return false;
    onClose();
    return true;
  }
  const accepted = useOverlay('settings', true, close, 'route');
  useEffect(() => {
    if (local) warmProjectCache(client);
  }, [client, local]);
  useLayoutEffect(() => {
    const dialog = ref.current;
    if (!dialog) return;
    if (!accepted.current) return;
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
  return <TermHostProvider><dialog ref={ref} role="dialog" aria-modal="true" aria-labelledby={title} className="settings-centre"
    data-settings-centre="true" data-term-host="true"
    onKeyDown={handleOverlayEscape}
    onClick={(event) => { if (clickedBackdrop(event)) close(); }}>
    <div className="settings-shell">
      <header className="settings-header"><h2 id={title}>{copy.title}</h2>
        <button type="button" data-settings-close aria-label={messages.glossary.close} onClick={close}><X size={16} /></button>
      </header>
      <nav aria-label={copy.title}>
        <label className="settings-search">
          <Search size={14} aria-hidden="true" />
          <input type="search" value={query} placeholder={copy.search.placeholder} aria-label={copy.search.placeholder}
            data-settings-search="true" onChange={(event) => setQuery(event.currentTarget.value)}
            onKeyDown={(event) => {
              if (event.nativeEvent.isComposing || !query) return;
              if (event.key === 'Enter' && found[0]) openResult(found[0]);
              // The first Escape clears the search, the next one closes Settings.
              else if (event.key === 'Escape') setQuery('');
              else return;
              event.preventDefault();
              event.stopPropagation();
            }} />
        </label>
        {query.trim() ? <div className="settings-search__results" role="group" aria-label={copy.search.results}>
          {found.map((entry) => <button key={entry.id} type="button" className="settings-search__result" data-settings-result={entry.id}
            onClick={() => openResult(entry)}>
            {entry.label[locale]}<small>{entry.where[locale]}</small>
          </button>)}
          <p role="status">{found.length || !search ? '' : copy.search.none}</p>
        </div> : <div className="settings-nav-group">
          {SETTINGS_SECTIONS.map((item) => {
            const Icon = ICONS[item];
            return <button key={item} ref={section === item ? activeNavRef : undefined} type="button"
              data-settings-nav={item} aria-current={section === item ? 'page' : undefined}
              onClick={() => onNavigate(item)}><Icon size={16} aria-hidden="true" />{copy[item]}</button>;
          })}
        </div>}
      </nav>
      <SettingsScopeProvider value={scope}><SettingsDraftsProvider value={draftState.drafts}>
      <section className="settings-content" key={section} aria-label={copy[section]}>
        <div className="settings-section-head">
          <h2>{copy[section]}</h2>
          <p className="settings-hint">{copy.intros[section]}</p>
          {scope === 'project' && local && running && <p role="status" className="settings-hint">{copy.runningNotice}</p>}
        </div>
        <Suspense fallback={<p role="status">{copy.working}</p>}>
          <Content {...props} />
        </Suspense>
      </section>
      </SettingsDraftsProvider></SettingsScopeProvider>
      <SettingsSaveBar state={draftState} />
    </div>
  </dialog></TermHostProvider>;
}
