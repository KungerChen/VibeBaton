import { TermHostProvider } from '../term/TermHost';
import './SettingsCentre.css';
import { Suspense, useEffect, useId, useLayoutEffect, useRef, useState, type ComponentType } from 'react';
import { Search, X } from 'lucide-react';
import { useI18n } from '../../i18n';
import { SETTINGS_SECTIONS } from '../../lib/hashRoute';
import { useOverlay, handleOverlayEscape } from '../../lib/overlay';
import { syncAssistantHost } from '../assistant/AssistantRoot';
import { ProjectDefaults } from './ProjectDefaults';
import { warmProjectCache } from './projectCache';
import { SettingsScopeProvider } from './ScopeBadge';
import { searchSettings } from './searchIndex';
import { SettingsDraftsProvider, SettingsSaveBar, useSettingsDrafts } from './settingsDrafts';
import type { SettingsCentreProps } from './SettingsCentre';

const PROJECT_FROM = SETTINGS_SECTIONS.indexOf('project');
const NAV_GROUPS = [['navDevice', SETTINGS_SECTIONS.slice(0, PROJECT_FROM)], ['navProject', SETTINGS_SECTIONS.slice(PROJECT_FROM)]] as const;

// The modal owns focus, the assistant host and unsaved edits while sections load.
export function SettingsCentreOverlay({ content: Content, ...props }: SettingsCentreProps & {
  content: ComponentType<SettingsCentreProps>;
}) {
  const { section, onNavigate, onClose, client, mode, onToast, defaultsVersion, onDefaultsSaved, running } = props;
  const { locale, messages } = useI18n();
  const copy = messages.settings;
  const title = useId();
  const ref = useRef<HTMLDialogElement>(null);
  const activeNavRef = useRef<HTMLButtonElement>(null);
  const local = mode === 'local';
  const scope = SETTINGS_SECTIONS.indexOf(section) < PROJECT_FROM ? 'device' : 'project';
  const draftState = useSettingsDrafts(section);
  const [query, setQuery] = useState('');
  const found = searchSettings(query);
  const [project, setProject] = useState('');
  useEffect(() => {
    let active = true;
    if (local) void client.getWorkspaceInfo().then(
      ({ path }) => { if (active) setProject(path?.split(/[\\/]/).filter(Boolean).at(-1) ?? ''); }, () => {});
    return () => { active = false; };
  }, [client, local]);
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
    onClick={(event) => { if (event.target === event.currentTarget) close(); }}>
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
              if (event.key === 'Enter' && found[0]) { onNavigate(found[0].section, found[0].query); setQuery(''); }
              // The first Escape clears the search, the next one closes Settings.
              else if (event.key === 'Escape') setQuery('');
              else return;
              event.preventDefault();
              event.stopPropagation();
            }} />
        </label>
        {query.trim() ? <div className="settings-search__results" role="group" aria-label={copy.search.results}>
          {found.map((entry) => <button key={entry.id} type="button" className="settings-search__result" data-settings-result={entry.id}
            onClick={() => { onNavigate(entry.section, entry.query); setQuery(''); }}>
            {entry.label[locale]}<small>{entry.where[locale]}</small>
          </button>)}
          <p role="status">{found.length ? '' : copy.search.none}</p>
        </div> : NAV_GROUPS.map(([group, sections]) => <div key={group} role="group" className="settings-nav-group" aria-labelledby={title + group}>
          <span id={title + group} className="settings-nav-group__title">
            {copy[group]}{group === 'navProject' && project && <strong title={project} data-term-skip="true">{project}</strong>}
          </span>
          {sections.map((item) => <button key={item} ref={section === item ? activeNavRef : undefined} type="button"
            data-settings-nav={item} aria-current={section === item ? 'page' : undefined}
            onClick={() => onNavigate(item)}>{copy[item]}</button>)}
        </div>)}
      </nav>
      <SettingsScopeProvider value={scope}><SettingsDraftsProvider value={draftState.drafts}>
      <section className="settings-content" key={section} aria-label={copy[section]}>
        <div className="settings-section-head">
          <h2>{copy[section]}</h2>
          <p className="settings-hint">{copy.intros[section]}</p>
          {scope === 'project' && local && running && <p role="status" className="settings-hint">{copy.runningNotice}</p>}
        </div>
        {(section === 'project' || section === 'roles') && local && (
          <ProjectDefaults part={section === 'project' ? 'policy' : 'roles'} client={client} onToast={onToast}
            defaultsVersion={defaultsVersion} onSaved={onDefaultsSaved} />
        )}
        <Suspense fallback={<p role="status">{copy.working}</p>}>
          <Content {...props} />
        </Suspense>
      </section>
      </SettingsDraftsProvider></SettingsScopeProvider>
      <SettingsSaveBar state={draftState} />
    </div>
  </dialog></TermHostProvider>;
}
