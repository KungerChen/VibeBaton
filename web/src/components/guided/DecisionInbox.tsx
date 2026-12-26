import { notifyLandingData } from '../../lib/locationLanding';
import { useOverlay } from '../../lib/overlay';
import './DecisionInbox.css';
import { Archive, Inbox } from 'lucide-react';
import { useEffect, useId, useLayoutEffect, useRef, useState } from 'react';
import type { BatonApiClient, BriefingResponse, InboxItem } from '../../api/client';
import { formatBlockedScope } from '../../i18n/blockedScope';
import { MESSAGES, type Locale } from '../../i18n/messages';
import { limitPauseNotice } from '../../i18n/runLimits';
import { syncAssistantHost } from '../assistant/AssistantRoot';
import { Button } from '../ui/button';
import { MarkdownInline } from '../ui/MarkdownView';
import { Popover } from '../ui/Popover';
import { BriefingRunBlock } from './BriefingRunBlock';
import { ShortRunId } from './ContextDrawer';
import { decisionReasonNotice } from './GuidedDecisionModal';

export type { InboxItem } from '../../api/client';

const openRequests = new Set<(section?: 'briefing') => void>();

/** Opens a mounted decision inbox (optionally focusing the Since-you-left section); retries on mount. */
export function openDecisionInbox(section?: 'briefing'): void | 'pending' {
  if (openRequests.size === 0) return 'pending';
  openRequests.forEach((request) => request(section));
}

export interface DecisionInboxBriefingProp {
  attention: boolean;
  data?: BriefingResponse | null;
  failed?: boolean;
  client?: BatonApiClient;
  workspaceKey?: string;
  onOpen?(): void;
  onOpenRun?(runId: string, stage: 'build' | 'signoff'): void;
  onMarkRead?(runId?: string): void | Promise<void>;
}

interface DecisionInboxProps {
  locale: Locale;
  items: readonly InboxItem[];
  window?: number;
  onOpen(item: InboxItem): void;
  onArchive?(item: InboxItem): void | Promise<void>;
  briefing?: DecisionInboxBriefingProp;
}

export function DecisionInbox({ locale, items, window: runWindow, onOpen, onArchive, briefing }: DecisionInboxProps) {
  const copy = MESSAGES[locale].guided.inbox;
  const briefingCopy = MESSAGES[locale].guided.briefing;
  const limitsCopy = MESSAGES[locale].guided.limits;
  const [open, setOpen] = useState(false);
  const openRef = useRef(open);
  openRef.current = open;
  const pendingSectionRef = useRef<'briefing' | null>(null);
  const [archivingRuns, setArchivingRuns] = useState<ReadonlySet<string>>(() => new Set());
  const archivingRef = useRef(new Set<string>());
  const trigger = useRef<HTMLButtonElement>(null);
  const briefingRef = useRef<HTMLElement>(null);
  const popoverId = useId();
  // 互斥层负责替换其他顶层浮层；触发器回焦交给 Popover 的子层。
  useOverlay(popoverId, open, () => setOpen(false), 'exclusive', null);

  useEffect(() => {
    const request = (section?: 'briefing') => {
      if (section === 'briefing') {
        if (openRef.current) {
          briefingRef.current?.scrollIntoView?.({ block: 'nearest' });
          briefingRef.current?.focus?.({ preventScroll: true });
          return;
        }
        pendingSectionRef.current = 'briefing';
      } else {
        pendingSectionRef.current = null;
      }
      setOpen(true);
    };
    openRequests.add(request);
    notifyLandingData();
    return () => { openRequests.delete(request); };
  }, []);

  useEffect(() => {
    if (!open) {
      pendingSectionRef.current = null;
      return;
    }
    notifyLandingData();
    queueMicrotask(notifyLandingData);
    // The popover is portalled to the end of the page, so focus has to move into it. It mounts one render later.
    queueMicrotask(() => {
      if (pendingSectionRef.current === 'briefing') {
        pendingSectionRef.current = null;
        if (briefingRef.current) {
          briefingRef.current.scrollIntoView?.({ block: 'nearest' });
          briefingRef.current.focus?.({ preventScroll: true });
          return;
        }
      }
      const panel = document.getElementById?.(popoverId);
      if (!panel || panel.contains(document.activeElement)) return;
      (panel.querySelector<HTMLElement>('.decision-inbox__item') ?? panel).focus({ preventScroll: true });
    });
  }, [open, popoverId]);

  useLayoutEffect(() => {
    syncAssistantHost();
  }, [open, items.length]);

  /** A click in the assistant or on a toast does not close the list: an archived row that is undone comes back to it. */
  function close(event?: Event) {
    if ((event?.target as Element | null)?.closest?.('.assistant-root, .toast-host')) return false;
    setOpen(false);
  }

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

  const data = briefing?.data;
  const cursor = data?.cursor ?? null;
  const briefingState = briefing?.failed
    ? 'error'
    : data === undefined || data === null
      ? 'loading'
      : cursor === null
        ? 'no-cursor'
        : data.runs.length === 0
          ? 'empty'
          : 'digest';
  const cursorText = cursor
    ? briefingCopy.since(new Date(cursor.at * 1000).toLocaleString(locale, {
      dateStyle: 'medium',
      timeStyle: 'short',
    }))
    : null;
  const showBriefingSection = Boolean(briefing && (briefing.data !== undefined || briefing.failed || briefing.onOpenRun || briefing.onMarkRead));

  return (
    <div className="decision-inbox">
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
      <Popover open={open} anchorRef={trigger} onClose={close}
        id={popoverId} aria-label={copy.label} className="decision-inbox__popover" data-decision-inbox-popover="true">
        {items.length > 0 ? (
          <ul className="decision-inbox__list">
            {items.map((item, index) => {
              const { task_id, milestone_id, stage } = item.target;
              const target = task_id ? copy.targetTask(task_id) : milestone_id ? copy.targetMilestone(milestone_id)
                : stage === 'signoff' ? copy.targetSignOff : copy.targetRun;
              const notice = item.limit ? null : decisionReasonNotice(item, locale);
              const holdsUp = formatBlockedScope(item.blocked, locale);
              const inFlight = item.kind === 'paused' ? item.in_flight_review : null;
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
                    {inFlight && (
                      <span className="decision-inbox__blocked" data-in-flight-review={inFlight.target_id}>
                        {briefingCopy.inFlightReview(inFlight.target_id || item.run_id)}
                      </span>
                    )}
                    {holdsUp ? <span className="decision-inbox__blocked" data-field="blocked">{holdsUp}</span> : null}
                  </button>
                  {/* Archiving takes the whole run, so a run with several decisions offers it once. */}
                  {onArchive && items.findIndex((other) => other.run_id === item.run_id) === index && (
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
        {showBriefingSection && briefing ? (
          <section
            ref={briefingRef}
            className="decision-inbox__since"
            tabIndex={-1}
            data-briefing-section="true"
            data-briefing-state={briefingState}
            aria-label={briefingCopy.title}
          >
            <header className="overnight-briefing__header">
              <div className="overnight-briefing__heading">
                <h3 className="overnight-briefing__section-title">{briefingCopy.title}</h3>
                {cursorText && <p className="overnight-briefing__cursor">{cursorText}</p>}
              </div>
              {briefingState === 'digest' && briefing.onMarkRead && (
                <Button size="sm" variant="outline" data-briefing-mark-all="true"
                  onClick={() => void briefing.onMarkRead?.()}>
                  {briefingCopy.markAll}
                </Button>
              )}
            </header>
            <div className="overnight-briefing__body">
              {briefingState === 'loading' && <p className="overnight-briefing__empty">{briefingCopy.loading}</p>}
              {briefingState === 'error' && (
                <p className="overnight-briefing__empty" role="alert">
                  {briefingCopy.loadFailed}
                </p>
              )}
              {briefingState === 'no-cursor' && <p className="overnight-briefing__empty">{briefingCopy.noCursor}</p>}
              {briefingState === 'empty' && <p className="overnight-briefing__empty">{briefingCopy.empty}</p>}
              {briefingState === 'digest' && data && cursor && (
                <div className="overnight-briefing__runs">
                  {data.runs.map((run) => (
                    <BriefingRunBlock
                      key={run.run_id}
                      run={run}
                      cursorEventId={cursor.event_id}
                      locale={locale}
                      client={briefing.client}
                      workspaceKey={briefing.workspaceKey}
                      onOpenRun={(nextRunId, stage) => {
                        setOpen(false);
                        trigger.current?.focus();
                        briefing.onOpenRun?.(nextRunId, stage);
                      }}
                      onOpenItem={(item) => {
                        setOpen(false);
                        trigger.current?.focus();
                        onOpen(item);
                      }}
                      onMarkRead={(runId) => briefing.onMarkRead?.(runId)}
                    />
                  ))}
                </div>
              )}
            </div>
          </section>
        ) : briefing?.onOpen ? (
          <button type="button" className="decision-inbox__briefing" data-briefing-entry="true"
            onClick={() => { trigger.current?.focus(); setOpen(false); briefing.onOpen?.(); }}>
            {briefingCopy.entryLabel}
          </button>
        ) : null}
      </Popover>
    </div>
  );
}
