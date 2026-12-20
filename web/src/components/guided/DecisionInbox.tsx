import { notifyLandingData } from '../../lib/locationLanding';
import { useExclusiveOverlay } from '../../lib/overlay';
import './DecisionInbox.css';
import { Archive, Inbox } from 'lucide-react';
import { useEffect, useId, useLayoutEffect, useRef, useState } from 'react';
import type { InboxItem } from '../../api/client';
import { formatBlockedScope } from '../../i18n/blockedScope';
import { MESSAGES, type Locale } from '../../i18n/messages';
import { limitPauseNotice } from '../../i18n/runLimits';
import { syncAssistantHost } from '../assistant/AssistantRoot';
import { Button } from '../ui/button';
import { MarkdownInline } from '../ui/MarkdownView';
import { ShortRunId } from './ContextDrawer';
import { decisionReasonNotice } from './GuidedDecisionModal';

export type { InboxItem } from '../../api/client';

const openRequests = new Set<() => void>();

/** Opens a mounted decision inbox; a landing retries once the inbox exists. */
export function openDecisionInbox(): void | 'pending' {
  if (openRequests.size === 0) return 'pending';
  openRequests.forEach((request) => request());
}

interface DecisionInboxProps {
  locale: Locale;
  items: readonly InboxItem[];
  window?: number;
  onOpen(item: InboxItem): void;
  onArchive?(item: InboxItem): void | Promise<void>;
  briefing?: {
    attention: boolean;
    onOpen(): void;
  };
}

export function DecisionInbox({ locale, items, window: runWindow, onOpen, onArchive, briefing }: DecisionInboxProps) {
  const copy = MESSAGES[locale].guided.inbox;
  const briefingCopy = MESSAGES[locale].guided.briefing;
  const limitsCopy = MESSAGES[locale].guided.limits;
  const [open, setOpen] = useState(false);
  const [archivingRuns, setArchivingRuns] = useState<ReadonlySet<string>>(() => new Set());
  const archivingRef = useRef(new Set<string>());
  const container = useRef<HTMLDivElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const popoverId = useId();
  useExclusiveOverlay(popoverId, open, () => setOpen(false));

  useEffect(() => {
    const request = () => setOpen(true);
    openRequests.add(request);
    // A landing dispatched before this mount retries now that the inbox can consume it.
    notifyLandingData();
    return () => { openRequests.delete(request); };
  }, []);

  useEffect(() => {
    if (open) notifyLandingData();
  }, [open]);

  useLayoutEffect(() => {
    syncAssistantHost();
  }, [open, items.length]);

  useEffect(() => {
    if (!open) return;
    function onOutside(event: MouseEvent) {
      const target = event.target as Element | null;
      if (container.current?.contains(target) || target?.closest?.('.assistant-root')) return;
      setOpen(false);
    }
    function onEscape(event: KeyboardEvent) {
      if (event.key !== 'Escape' || event.defaultPrevented) return;
      if (container.current?.contains(document.activeElement)) trigger.current?.focus();
      setOpen(false);
    }
    document.addEventListener('mousedown', onOutside);
    document.addEventListener('keydown', onEscape);
    return () => {
      document.removeEventListener('mousedown', onOutside);
      document.removeEventListener('keydown', onEscape);
    };
  }, [open]);

  async function handleArchive(item: InboxItem) {
    if (!onArchive || archivingRef.current.has(item.run_id)) return;
    archivingRef.current.add(item.run_id);
    setArchivingRuns(new Set(archivingRef.current));
    try {
      await onArchive(item);
    } catch {
      // Host reports archive failures via toast.
    } finally {
      archivingRef.current.delete(item.run_id);
      setArchivingRuns(new Set(archivingRef.current));
    }
  }

  return (
    <div className="decision-inbox" ref={container}>
      <Button ref={trigger} size="sm" aria-expanded={open ? 'true' : 'false'} aria-controls={open ? popoverId : undefined}
        aria-label={briefing?.attention ? `${copy.buttonAria(items.length)}. ${briefingCopy.markAria}` : copy.buttonAria(items.length)}
        onClick={() => setOpen((current) => !current)}>
        <Inbox size={14} aria-hidden="true" />
        {copy.label}
        {items.length > 0 && <span className="decision-inbox__count" aria-hidden="true">{items.length}</span>}
        {briefing?.attention && (
          <span className="decision-inbox__since-badge" data-briefing-mark="true">{briefingCopy.title}</span>
        )}
      </Button>
      {open && (
        <section id={popoverId} aria-label={copy.label} className="decision-inbox__popover" data-decision-inbox-popover="true">
          {items.length > 0 ? (
            <ul className="decision-inbox__list">
              {items.map((item) => {
                const { task_id, milestone_id, stage } = item.target;
                const target = task_id ? copy.targetTask(task_id) : milestone_id ? copy.targetMilestone(milestone_id)
                  : stage === 'signoff' ? copy.targetSignOff : copy.targetRun;
                const notice = item.limit ? null : decisionReasonNotice(item, locale);
                const holdsUp = formatBlockedScope(item.blocked, locale);
                return (
                  <li key={item.id} className="decision-inbox__row">
                    <button type="button" className="decision-inbox__item" data-inbox-run={item.run_id}
                      onClick={() => { setOpen(false); trigger.current?.focus(); onOpen(item); }}>
                      <span className="decision-inbox__item-heading">
                        <ShortRunId runId={item.run_id} />
                        <span className="decision-inbox__kind" data-kind={item.kind} data-severity={item.severity}
                          data-limit={item.limit?.limit}>
                          {item.limit ? limitsCopy.badge : copy.kinds[item.kind]}
                        </span>
                        <span>{target}</span>
                      </span>
                      <span className="decision-inbox__message"
                        data-auth-expired={notice?.reason === 'auth_expired' ? 'true' : undefined}
                        data-gate-environment-error={notice?.reason === 'gate_environment_error' ? 'true' : undefined}>
                        {notice ? <MarkdownInline text={notice.text} locale={locale} disableLinks />
                          : <MarkdownInline text={item.limit ? limitPauseNotice(item.limit, locale) ?? item.message : item.message} locale={locale} disableLinks />}
                      </span>
                      {holdsUp ? <span className="decision-inbox__blocked" data-field="blocked">{holdsUp}</span> : null}
                    </button>
                    {onArchive && (
                      <button
                        type="button"
                        className="decision-inbox__archive"
                        data-archive-run={item.run_id}
                        aria-label={copy.archiveAria(item.run_id)}
                        disabled={archivingRuns.has(item.run_id)}
                        onClick={() => void handleArchive(item)}
                      >
                        <Archive size={13} aria-hidden="true" />
                        <span>{copy.archive}</span>
                      </button>
                    )}
                  </li>
                );
              })}
            </ul>
          ) : <p className="decision-inbox__note">{copy.empty}</p>}
          {runWindow !== undefined && <p className="decision-inbox__note">{copy.windowNote(runWindow)}</p>}
          {briefing && (
            <button type="button" className="decision-inbox__briefing" data-briefing-entry="true"
              onClick={() => { trigger.current?.focus(); setOpen(false); briefing.onOpen(); }}>
              {briefingCopy.entryLabel}
            </button>
          )}
        </section>
      )}
    </div>
  );
}
