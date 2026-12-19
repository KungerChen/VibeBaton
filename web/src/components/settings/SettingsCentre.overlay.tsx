import { TermHostProvider } from '../term/TermHost';
import './SettingsCentre.css';
import { Fragment, Suspense, useEffect, useId, useLayoutEffect, useRef, type ComponentType } from 'react';
import { X } from 'lucide-react';
import { useI18n } from '../../i18n';
import { SETTINGS_SECTIONS } from '../../lib/hashRoute';
import { useExclusiveOverlay } from '../../lib/overlay';
import { syncAssistantHost } from '../assistant/AssistantRoot';
import { ASSISTANT_STRINGS } from '../assistant/strings';
import { ProjectDefaults } from './ProjectDefaults';
import { warmProjectCache } from './projectCache';
import type { SettingsCentreProps } from './SettingsCentre';

// The modal owns focus, the assistant host and unsaved project edits while sections load.
export function SettingsCentreOverlay({ content: Content, ...props }: SettingsCentreProps & {
  content: ComponentType<SettingsCentreProps>;
}) {
  const { section, onNavigate, onClose, client, mode, onToast, defaultsVersion, onDefaultsSaved } = props;
  const { locale, messages } = useI18n();
  const copy = { ...messages.settings, assistant: ASSISTANT_STRINGS[locale].title };
  const title = useId();
  const ref = useRef<HTMLDialogElement>(null);
  const activeNavRef = useRef<HTMLButtonElement>(null);
  const local = mode === 'local';
  const pending = useRef<MutationObserver | null>(null);
  function cancelNavigation() {
    pending.current?.disconnect();
    pending.current = null;
  }
  useLayoutEffect(() => cancelNavigation, [client, section, local]);
  function navigateToGroup(target: string) {
    cancelNavigation();
    const dialog = ref.current;
    if (!dialog) return;
    function scrollIfReady() {
      const group = document.getElementById(target);
      if (!group || !dialog?.contains(group)) return false;
      cancelNavigation();
      group.scrollIntoView({ block: 'start', behavior: 'smooth' });
      return true;
    }
    // The roles response and the lazy settings bundle can finish in either order.
    if (scrollIfReady()) return;
    pending.current = new MutationObserver(scrollIfReady);
    pending.current.observe(dialog, { childList: true, subtree: true });
  }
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
          onClick={() => navigateToGroup(target)}>{label}</button>)}</div>}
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
        {section === 'project' && local && (
          <ProjectDefaults client={client} onToast={onToast} defaultsVersion={defaultsVersion} onSaved={onDefaultsSaved} />
        )}
        <Suspense fallback={<p role="status">{copy.working}</p>}>
          <Content {...props} />
        </Suspense>
      </section>
    </div>
  </dialog></TermHostProvider>;
}
