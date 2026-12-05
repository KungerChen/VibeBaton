import type {
  BriefingCounts,
  BriefingRunDigest,
  InboxItem,
} from '../../api/client';
import {
  formatLiveEventMessage,
  localizeFinalGateSummary,
  translateEventKind,
} from '../../i18n/liveEvents';
import { MESSAGES, type Locale } from '../../i18n/messages';
import { limitPauseNotice } from '../../i18n/runLimits';
import { Badge } from '../ui/badge';
import { Button } from '../ui/button';
import { ShortRunId } from './ContextDrawer';

const COUNT_KEYS: readonly (keyof BriefingCounts)[] = [
  'run_completed',
  'run_failed',
  'run_paused',
  'run_resumed',
  'milestones_passed',
  'milestones_rejected',
  'tasks_passed',
  'tasks_failed',
  'tasks_escalated',
  'gate_passed',
  'gate_failed',
  'decisions_resolved',
  'other',
];

// Shown only for runs that have them, so a run without a failure keeps its familiar block.
const FAILURE_COUNT_KEYS: readonly (keyof BriefingCounts)[] = [
  'diagnoses',
  'failure_actions',
  'failure_actions_auto',
  'diagnosis_activity',
];

type BriefingBadgeVariant = 'outline' | 'passed' | 'failed' | 'waiting';

function validTimestampDate(value: unknown): Date | null {
  if (typeof value !== 'number' || !Number.isFinite(value)) return null;
  const parsed = new Date(value * 1000);
  return Number.isNaN(parsed.getTime()) ? null : parsed;
}

function formatBriefingTime(value: unknown, locale: Locale): string {
  const parsed = validTimestampDate(value);
  if (!parsed) return MESSAGES[locale].guided.relay.unknown;
  return parsed.toLocaleString(locale, {
    dateStyle: 'medium',
    timeStyle: 'short',
  });
}

function countBadgeVariant(key: keyof BriefingCounts, value: number): BriefingBadgeVariant {
  if (key === 'gate_passed' && value > 0) return 'passed';
  if (
    value > 0
    && (key === 'run_failed'
      || key === 'milestones_rejected'
      || key === 'tasks_failed'
      || key === 'gate_failed')
  ) {
    return 'failed';
  }
  return 'outline';
}

function notableBadgeVariant(type: BriefingRunDigest['notable'][number]['type']): BriefingBadgeVariant {
  if (type === 'limit_reached') return 'waiting';
  return type === 'run_failed'
    || type === 'milestone_rejected'
    || type === 'task_failed'
    || type === 'gate_failed'
    ? 'failed'
    : 'outline';
}

function waitingBadgeVariant(item: InboxItem): BriefingBadgeVariant {
  if (item.severity === 'error') return 'failed';
  return item.kind === 'waiting_human' || item.kind === 'paused' || item.kind === 'ready_for_final_gate'
    ? 'waiting'
    : 'outline';
}

export interface BriefingRunBlockProps {
  run: BriefingRunDigest;
  cursorEventId: number;
  locale: Locale;
  onOpenRun(runId: string, stage: 'build' | 'signoff'): void;
  onOpenItem(item: InboxItem): void;
  onMarkRead(runId: string): void | Promise<void>;
}

export function BriefingRunBlock({
  run,
  cursorEventId,
  locale,
  onOpenRun,
  onOpenItem,
  onMarkRead,
}: BriefingRunBlockProps) {
  const copy = MESSAGES[locale].guided.briefing;
  const inboxCopy = MESSAGES[locale].guided.inbox;
  const limitsCopy = MESSAGES[locale].guided.limits;
  const statusLabel = MESSAGES[locale].inspector.runStatuses[run.status] ?? run.status;

  return (
    <section className="overnight-briefing__run" data-briefing-run={run.run_id}>
      <header className="overnight-briefing__run-header">
        <div className="overnight-briefing__run-heading">
          <h3 className="overnight-briefing__run-title"><ShortRunId runId={run.run_id} /></h3>
          <Badge variant={run.status === 'FAILED' ? 'failed' : 'outline'}>{statusLabel}</Badge>
        </div>
        <div className="overnight-briefing__run-meta">
          <span>{copy.eventCount(run.event_count)}</span>
          <span>{copy.range(
            formatBriefingTime(run.first_event_at, locale),
            formatBriefingTime(run.last_event_at, locale),
          )}</span>
        </div>
      </header>

      {run.since.event_id !== cursorEventId && (
        <p className="overnight-briefing__run-since">
          {copy.runSince(formatBriefingTime(run.since.at, locale))}
        </p>
      )}

      <dl className="overnight-briefing__counts">
        {[...COUNT_KEYS, ...FAILURE_COUNT_KEYS.filter((key) => (run.counts[key] ?? 0) > 0)].map((key) => {
          const value = run.counts[key] ?? 0;
          return (
            <div className="overnight-briefing__count" data-briefing-count={key} key={key}>
              <dt>{copy.counts[key]}</dt>
              <dd><Badge variant={countBadgeVariant(key, value)}>{value}</Badge></dd>
            </div>
          );
        })}
      </dl>

      <section className="overnight-briefing__section" aria-label={copy.notableTitle}>
        <h4 className="overnight-briefing__section-title">{copy.notableTitle}</h4>
        {run.notable_total === 0 ? (
          <p className="overnight-briefing__note">{copy.notableNone}</p>
        ) : (
          <ol className="overnight-briefing__notable-list">
            {run.notable.map((event) => {
              const eventLabel = translateEventKind(
                event.type === 'gate_failed' ? 'gate_receipt' : event.type,
                locale,
              );
              const rawTrimmed = event.message.trim();
              let message = '';
              if (rawTrimmed) {
                const formatted = formatLiveEventMessage(event.kind, rawTrimmed, locale, event.limit);
                message = formatted.rawDetail && formatted.rawDetail !== formatted.summary
                  ? `${formatted.summary} · ${formatted.rawDetail}`
                  : formatted.summary;
              }
              return (
                <li className="overnight-briefing__notable" key={event.event_id}>
                  <div className="overnight-briefing__notable-heading">
                    {(() => {
                      const eventDate = validTimestampDate(event.created_at);
                      return (
                        <time dateTime={eventDate ? eventDate.toISOString() : undefined}>
                          {formatBriefingTime(event.created_at, locale)}
                        </time>
                      );
                    })()}
                    <Badge variant={notableBadgeVariant(event.type)}>{eventLabel}</Badge>
                    {event.type === 'gate_failed' && event.exit_code !== null && (
                      <span>{copy.exitCode(event.exit_code)}</span>
                    )}
                  </div>
                  {(event.milestone_id || event.task_id) && (
                    <div className="overnight-briefing__event-ids">
                      {event.milestone_id && <code>{event.milestone_id}</code>}
                      {event.task_id && <code>{event.task_id}</code>}
                    </div>
                  )}
                  {message && <p className="overnight-briefing__message">{message}</p>}
                </li>
              );
            })}
          </ol>
        )}
        {run.notable_total > run.notable.length && (
          <p className="overnight-briefing__note">
            {copy.notableMore(run.notable.length, run.notable_total)}
          </p>
        )}
      </section>

      {run.waiting.length > 0 && (
        <section className="overnight-briefing__section" aria-label={copy.waitingTitle}>
          <h4 className="overnight-briefing__section-title">{copy.waitingTitle}</h4>
          <div className="overnight-briefing__waiting-list">
            {run.waiting.map((item) => {
              const { task_id, milestone_id, stage } = item.target;
              const target = task_id
                ? inboxCopy.targetTask(task_id)
                : milestone_id
                  ? inboxCopy.targetMilestone(milestone_id)
                  : stage === 'signoff'
                    ? inboxCopy.targetSignOff
                    : inboxCopy.targetRun;
              return (
                <Button
                  className="overnight-briefing__waiting-item"
                  data-briefing-waiting={item.id}
                  key={item.id}
                  variant="outline"
                  onClick={() => onOpenItem(item)}
                >
                  <span className="overnight-briefing__waiting-heading">
                    <Badge variant={waitingBadgeVariant(item)}>
                      {item.limit ? limitsCopy.badge : inboxCopy.kinds[item.kind]}
                    </Badge>
                    <span>{target}</span>
                  </span>
                  <span className="overnight-briefing__waiting-message">
                    {item.limit
                      ? limitPauseNotice(item.limit, locale) ?? item.message
                      : localizeFinalGateSummary(item.message, locale)}
                  </span>
                </Button>
              );
            })}
          </div>
        </section>
      )}

      <div className="overnight-briefing__actions">
        <Button
          data-briefing-open="true"
          variant="outline"
          onClick={() => onOpenRun(run.run_id, run.target.stage)}
        >
          {run.target.stage === 'build' ? copy.openBuild : copy.openSignOff}
        </Button>
        <Button
          data-briefing-mark-run="true"
          variant="ghost"
          onClick={() => void onMarkRead(run.run_id)}
        >
          {copy.markRun}
        </Button>
      </div>
    </section>
  );
}
