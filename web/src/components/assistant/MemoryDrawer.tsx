import { useId, useLayoutEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { X } from 'lucide-react';
import type { Locale } from '../../i18n/messages';
import { notifyLandingData } from '../../lib/locationLanding';
import { useExclusiveOverlay } from '../../lib/overlay';
import { Button } from '../ui/button';
import { ExportBar, type ExportBarProps } from './ExportBar';
import { LogsTab, type LogsTabClient } from './LogsTab';
import { MemoryTab, type MemoryTabProps } from './MemoryTab';
import { ASSISTANT_STRINGS } from './strings';
import { workspaceName, type WorkspaceIdentity } from './types';
import './MemoryDrawer.css';

const TABS = ['memory', 'logs'] as const;
type MemoryDrawerTab = typeof TABS[number];
type MemoryDrawerClient = NonNullable<MemoryTabProps['client']> & LogsTabClient & NonNullable<ExportBarProps['client']>;

export interface MemoryDrawerProps {
  open: boolean;
  onClose(): void;
  locale: Locale;
  /** The current project, independently of the conversation's mode or origin. */
  workspace: WorkspaceIdentity | null;
  client?: MemoryDrawerClient;
}

function DrawerContents({ id, tab, locale, workspace, client }:
  Pick<MemoryDrawerProps, 'locale' | 'workspace' | 'client'> & { id: string; tab: MemoryDrawerTab }) {
  const [memoryIds, setMemoryIds] = useState<readonly string[]>([]);
  const [sessionIds, setSessionIds] = useState<readonly string[]>([]);
  const panels = workspace ? {
    memory: <MemoryTab locale={locale} client={client} workspace={workspace} onSelectionChange={setMemoryIds} />,
    logs: <LogsTab locale={locale} client={client} expectedWorkspace={workspace} onSelectionChange={setSessionIds} />,
  } : null;

  return <>
    {TABS.map((key) => (
      <div
        className="assistant-memory-drawer__tab-panel"
        key={key}
        id={`${id}-${key}-panel`}
        role="tabpanel"
        aria-labelledby={`${id}-${key}-tab`}
        hidden={tab !== key}
        tabIndex={0}
      >
        {panels?.[key]}
      </div>
    ))}
    {workspace && <footer className="assistant-memory-drawer__export">
      <ExportBar locale={locale} client={client} expectedWorkspace={workspace}
        selectedMemoryIds={memoryIds} selectedSessionIds={sessionIds} primary={false} />
    </footer>}
  </>;
}

export function MemoryDrawer({ open, onClose, locale, workspace, client }: MemoryDrawerProps) {
  const copy = ASSISTANT_STRINGS[locale].memoryDrawer;
  const id = useId();
  const titleId = `${id}-title`;
  const projectId = `${id}-project`;
  const dialogRef = useRef<HTMLDialogElement>(null);
  const closeRef = useRef<HTMLButtonElement>(null);
  const [tab, setTab] = useState<MemoryDrawerTab>('memory');
  useExclusiveOverlay(id, open, onClose);

  useLayoutEffect(() => {
    const dialog = dialogRef.current;
    if (!open || !dialog) return;
    const opener = dialog.ownerDocument.activeElement as HTMLElement | null;
    dialog.showModal();
    closeRef.current?.focus();
    queueMicrotask(notifyLandingData);
    return () => {
      if (dialog.open) dialog.close();
      if (opener?.isConnected) opener.focus({ preventScroll: true });
    };
  }, [open]);

  if (!open || typeof document === 'undefined') return null;
  // The assistant portal moves into active dialogs, so the drawer lives outside it.
  return createPortal(
    <dialog
      ref={dialogRef}
      className="assistant-memory-drawer"
      data-assistant-memory-drawer="true"
      aria-labelledby={titleId}
      aria-describedby={projectId}
      aria-modal="true"
      onCancel={(event) => {
        event.preventDefault();
        event.stopPropagation();
        onClose();
      }}
      onKeyDown={(event) => {
        if (event.key !== 'Escape' || event.defaultPrevented
          || event.nativeEvent.isComposing || event.keyCode === 229) return;
        event.preventDefault();
        event.stopPropagation();
        if (!event.repeat) onClose();
      }}
      onClick={(event) => {
        if (event.target === event.currentTarget) onClose();
      }}
    >
      <div className="assistant-memory-drawer__panel">
        <header className="assistant-memory-drawer__header">
          <div className="assistant-memory-drawer__heading">
            <h2 id={titleId}>{copy.title}</h2>
            <p id={projectId} className="assistant-memory-drawer__project" title={workspace?.path}>
              {workspace ? copy.project.replace('{project}', () => workspaceName(workspace.path)) : copy.noProject}
            </p>
          </div>
          <Button ref={closeRef} size="icon" variant="ghost" aria-label={copy.close} onClick={onClose}>
            <X size={16} strokeWidth={1.5} aria-hidden="true" />
          </Button>
        </header>
        <div className="assistant-memory-drawer__tabs" role="tablist" aria-labelledby={titleId}>
          {TABS.map((key) => (
            <Button
              key={key}
              id={`${id}-${key}-tab`}
              role="tab"
              size="sm"
              variant={tab === key ? 'selected' : 'ghost'}
              aria-selected={tab === key}
              aria-controls={`${id}-${key}-panel`}
              tabIndex={tab === key ? 0 : -1}
              onClick={() => setTab(key)}
              onKeyDown={(event) => {
                if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return;
                event.preventDefault();
                const next = key === 'memory' ? 'logs' : 'memory';
                setTab(next);
                event.currentTarget.ownerDocument.getElementById(`${id}-${next}-tab`)?.focus();
              }}
            >
              {copy.tabs[key]}
            </Button>
          ))}
        </div>
        {/* A project switch drops the old lists, draft, confirmations and export selection in one render. */}
        <DrawerContents key={workspace ? JSON.stringify([workspace.path, workspace.generation]) : ''}
          id={id} tab={tab} locale={locale} workspace={workspace} client={client} />
      </div>
    </dialog>,
    document.body,
  );
}
