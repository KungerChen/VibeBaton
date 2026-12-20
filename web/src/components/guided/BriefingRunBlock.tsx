import { useEffect, useId, useState } from 'react';
import type {
  BatonApiClient,
  BriefingCounts,
  BriefingRunDigest,
  GateReceipt,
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
import { MarkdownAuto } from '../ui/MarkdownAuto';
import { MarkdownInline } from '../ui/MarkdownView';
import { ShortRunId } from './ContextDrawer';
import { decisionReasonNotice } from './GuidedDecisionModal';
import './GuidedSignOffPanel.css';

export interface ApprovalActivityCounts {
  human_approvals?: number;
  policy_auto_handled?: number;
  scope_deferred?: number;
  scope_deferred_resolved?: number;
  auto_approved?: number;
  policy_updated?: number;
  open_scope_deferrals?: number;
}

// The extra wire fields are optional for installations running an earlier Studio server.
type PolicyBriefingDigest = BriefingRunDigest & Pick<ApprovalActivityCounts,
  'human_approvals' | 'policy_auto_handled' | 'open_scope_deferrals'> & {
  counts: BriefingCounts & Pick<ApprovalActivityCounts,
    'scope_deferred' | 'scope_deferred_resolved' | 'auto_approved' | 'policy_updated'> & {
      plan_lint_warnings?: number;
    };
};

interface ScopeDeferral {
  deferral_id: string;
  milestone_id: string | null;
  source_task_id: string | null;
  criterion_refs: string[];
  items: { missing_behavior?: string }[];
  resolved_event_id: number | null;
  gate_receipt_event_id: number | null;
}

interface ScopeDeferralsResponse {
  run_id: string;
  scope_deferrals: ScopeDeferral[];
}

const approvalActivityCopy = {
  en: {
    title: 'Approval activity', deferrals: 'Scope deferrals', openDeferrals: 'Open scope deferrals',
    decisionsResolved: 'Decisions resolved',
    sourceTask: 'Source task', milestone: 'Milestone', criteria: 'Acceptance criteria',
    pending: 'Open', closed: 'Closed', viewReceipt: 'View milestone gate receipt',
    loading: 'Loading scope deferrals', unavailable: 'Scope deferrals unavailable',
    receiptUnavailable: 'Milestone gate receipt unavailable',
  },
  zh: {
    title: '审批记录', deferrals: '范围缺口', openDeferrals: '待补齐的范围缺口',
    decisionsResolved: '已处理的裁决',
    sourceTask: '来源任务', milestone: '里程碑', criteria: '验收条款',
    pending: '待补齐', closed: '已补齐', viewReceipt: '查看里程碑门禁回执',
    loading: '正在读取范围缺口', unavailable: '无法读取范围缺口',
    receiptUnavailable: '里程碑门禁回执不可用',
  },
} satisfies Record<Locale, Record<string, string>>;

function useScopeDeferrals(
  runId: string,
  revision: number | string,
  hasHistory: boolean,
  loadReceipts: boolean,
  client?: BatonApiClient,
  workspaceKey?: string,
) {
  const [history, setHistory] = useState<{
    runId: string;
    revision: number | string;
    workspaceKey?: string;
    deferrals: ScopeDeferral[] | null;
    receipts: readonly GateReceipt[];
  }>();
  useEffect(() => {
    if (!hasHistory || !client) return;
    let current = true;
    void (async () => {
      try {
        // The overview digest is cursor-relative and caps its notable events. The run query is complete.
        const response = await client.getBriefingRun<ScopeDeferralsResponse>(runId);
        if (!current) return;
        if (response.run_id !== runId || !Array.isArray(response.scope_deferrals)) throw new Error('Invalid scope deferrals');
        const deferrals = response.scope_deferrals;
        const handoffs = loadReceipts && deferrals.some((item) => item.gate_receipt_event_id !== null)
          ? await client.getRunHandoffs(runId).catch(() => null)
          : null;
        if (!current) return;
        const receipts = handoffs?.run_id === runId ? handoffs.receipts ?? [] : [];
        setHistory({ runId, revision, workspaceKey, deferrals, receipts });
      } catch {
        if (current) setHistory({ runId, revision, workspaceKey, deferrals: null, receipts: [] });
      }
    })();
    return () => { current = false; };
  }, [runId, revision, hasHistory, loadReceipts, client, workspaceKey]);
  return history?.runId === runId && history.revision === revision && history.workspaceKey === workspaceKey
    ? history
    : undefined;
}

/** Cursor-relative activity in the briefing, full-run activity on sign-off. */
export function ApprovalActivity({ runId, counts, revision, locale, receipts: suppliedReceipts, client, workspaceKey }: {
  runId: string;
  counts: ApprovalActivityCounts;
  revision: number | string;
  locale: Locale;
  receipts?: readonly GateReceipt[] | null;
  client?: BatonApiClient;
  workspaceKey?: string;
}) {
  const copy = approvalActivityCopy[locale];
  const policy = MESSAGES[locale].approvalPolicy;
  const briefing = MESSAGES[locale].guided.briefing;
  const id = useId();
  const hasHistory = counts.scope_deferred !== undefined || (counts.open_scope_deferrals ?? 0) > 0;
  const history = useScopeDeferrals(runId, revision, hasHistory, suppliedReceipts === undefined, client, workspaceKey);
  const deferrals = history?.deferrals;
  const receipts = suppliedReceipts ?? history?.receipts ?? [];
  const receiptMilestones = new Map(deferrals?.filter((item) => item.resolved_event_id !== null)
    .map((item) => [item.gate_receipt_event_id, item.milestone_id]));
  const recordedReceipts = new Map(receipts.filter((receipt) => receipt.scope === 'milestone' && receipt.exit_code === 0
    && receiptMilestones.get(receipt.event_id) === receipt.target_id).map((receipt) => [receipt.event_id, receipt]));
  const labels: Record<keyof ApprovalActivityCounts, string> = {
    human_approvals: policy.humanApproval,
    policy_auto_handled: policy.policyAutoHandled,
    auto_approved: policy.eventLabels.auto_approved,
    policy_updated: policy.eventLabels.approval_policy_updated,
    scope_deferred: policy.eventLabels.scope_deferred,
    scope_deferred_resolved: policy.eventLabels.scope_deferred_resolved,
    open_scope_deferrals: copy.openDeferrals,
  };
  const values = {
    ...counts,
    open_scope_deferrals: counts.open_scope_deferrals ?? deferrals?.filter((item) => item.resolved_event_id === null).length,
  };
  const receiptId = (eventId: number) => `${id}-receipt-${eventId}`;
  if (!Object.values(values).some((value) => value !== undefined)) return null;

  return (
    <section className="approval-activity" aria-label={copy.title} data-approval-activity={runId}>
      <h4 className="approval-activity__title">{copy.title}</h4>
      <dl className="approval-activity__counts">
        {(Object.keys(labels) as (keyof ApprovalActivityCounts)[]).map((key) => values[key] !== undefined && (
          <div className="approval-activity__count" key={key} data-policy-count={key}>
            <dt>{labels[key]}</dt><dd>{values[key]}</dd>
          </div>
        ))}
      </dl>
      {hasHistory && !deferrals ? (
        <p role="status">{deferrals === null ? copy.unavailable : copy.loading}</p>
      ) : null}
      {deferrals?.length ? (
        <>
          <h4 className="approval-activity__title">{copy.deferrals}</h4>
          <ul className="approval-activity__deferrals">
            {deferrals.map((item) => {
              const closed = item.resolved_event_id !== null;
              const receipt = closed && item.gate_receipt_event_id !== null
                ? recordedReceipts.get(item.gate_receipt_event_id) : undefined;
              return (
                <li className="approval-activity__deferral" key={item.deferral_id} data-scope-deferral={item.deferral_id}
                  data-deferral-status={closed ? 'closed' : 'open'}>
                  <p className="approval-activity__meta">
                    <strong>{closed ? copy.closed : copy.pending}</strong>
                    {item.source_task_id && <span>{copy.sourceTask} <code>{item.source_task_id}</code></span>}
                    {item.milestone_id && <span>{copy.milestone} <code>{item.milestone_id}</code></span>}
                  </p>
                  {item.criterion_refs.length > 0 && <p>{copy.criteria} {item.criterion_refs.join(', ')}</p>}
                  {item.items.map(({ missing_behavior }, index) => missing_behavior && (
                    <MarkdownAuto key={index} text={missing_behavior} locale={locale} />
                  ))}
                  {receipt ? (
                    <a className="approval-activity__receipt-link" href={`#${encodeURIComponent(receiptId(receipt.event_id))}`}
                      data-deferral-receipt={receipt.event_id} onClick={(event) => {
                        event.preventDefault();
                        const target = document.getElementById(receiptId(receipt.event_id)) as HTMLDetailsElement | null;
                        if (target) {
                          target.open = true;
                          target.scrollIntoView?.({ block: 'nearest' });
                          target.querySelector('summary')?.focus();
                        }
                      }}>{copy.viewReceipt}</a>
                  ) : closed && suppliedReceipts !== null ? <p>{copy.receiptUnavailable}</p> : null}
                </li>
              );
            })}
          </ul>
          {[...recordedReceipts.values()].map((receipt) => (
            <details className="approval-activity__receipt" key={receipt.event_id} id={receiptId(receipt.event_id)}
              data-milestone-receipt={receipt.event_id}>
              <summary>{copy.milestone} <code>{receipt.target_id}</code> {briefing.exitCode(receipt.exit_code)}</summary>
              <p><code>{receipt.command}</code></p>
              {receipt.output_tail && <pre>{receipt.output_tail}</pre>}
            </details>
          ))}
        </>
      ) : null}
    </section>
  );
}

const INTERVENTION_CATEGORIES = [
  'decision',
  'failure_action',
  'run_control',
  'outcome',
  'policy',
  'scope_extension',
] as const;

type BriefingCountKey = keyof BriefingCounts | 'plan_lint_warnings';

const COUNT_KEYS: readonly BriefingCountKey[] = [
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
  'plan_lint_warnings',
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

function countBadgeVariant(key: BriefingCountKey, value: number): BriefingBadgeVariant {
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
  run: PolicyBriefingDigest;
  cursorEventId: number;
  locale: Locale;
  client?: BatonApiClient;
  workspaceKey?: string;
  onOpenRun(runId: string, stage: 'build' | 'signoff'): void;
  onOpenItem(item: InboxItem): void;
  onMarkRead(runId: string): void | Promise<void>;
}

export function BriefingRunBlock({
  run,
  cursorEventId,
  locale,
  client,
  workspaceKey,
  onOpenRun,
  onOpenItem,
  onMarkRead,
}: BriefingRunBlockProps) {
  const copy = MESSAGES[locale].guided.briefing;
  const inboxCopy = MESSAGES[locale].guided.inbox;
  const limitsCopy = MESSAGES[locale].guided.limits;
  const signOffCopy = MESSAGES[locale].guided.signOff;
  const statusLabel = MESSAGES[locale].inspector.runStatuses[run.status] ?? run.status;
  const hasApprovalCounts = run.policy_auto_handled !== undefined;
  const interventions = run.human_interventions;
  const interventionLabels: Record<(typeof INTERVENTION_CATEGORIES)[number], string> = {
    decision: signOffCopy.interventionDecision,
    failure_action: signOffCopy.interventionFailureAction,
    run_control: signOffCopy.interventionRunControl,
    outcome: signOffCopy.interventionOutcome,
    policy: signOffCopy.interventionPolicy,
    scope_extension: signOffCopy.interventionScopeExtension,
  };
  const interventionBreakdown = interventions
    ? INTERVENTION_CATEGORIES
      .filter((category) => interventions.by_category[category] > 0)
      .map((category) => `${interventionLabels[category]} ${interventions.by_category[category]}`)
      .join(' · ') || (interventions.total === 0 ? signOffCopy.interventionNone : '')
    : '';
  const interventionSummary = interventions
    ? `${copy.humanInterventions(interventions.total)}${interventionBreakdown ? (locale === 'zh' ? `（${interventionBreakdown}）` : ` (${interventionBreakdown})`) : ''}`
      + ` · ${signOffCopy.interventionExcludesNote}`
    : null;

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

      {interventions && (
        <p className="overnight-briefing__note" data-briefing-human-interventions={interventions.total}>
          {interventionSummary}
        </p>
      )}

      <dl className="approval-activity__counts">
        {[...COUNT_KEYS, ...FAILURE_COUNT_KEYS.filter((key) => (run.counts[key] ?? 0) > 0)].map((key) => {
          const value = run.counts[key];
          if (value === undefined) return null;
          const variant = countBadgeVariant(key, value);
          const label = key === 'decisions_resolved' && hasApprovalCounts
            ? approvalActivityCopy[locale].decisionsResolved : copy.counts[key];
          return (
            <div className="approval-activity__count" data-briefing-count={key} key={key}>
              <dt>{label}</dt>
              <dd>{variant === 'outline' ? value : <Badge variant={variant}>{value}</Badge>}</dd>
            </div>
          );
        })}
      </dl>

      <ApprovalActivity runId={run.run_id} revision={run.last_event_id} locale={locale} client={client} workspaceKey={workspaceKey} counts={{
        human_approvals: run.human_approvals,
        policy_auto_handled: run.policy_auto_handled,
        open_scope_deferrals: run.open_scope_deferrals,
        auto_approved: run.counts.auto_approved,
        policy_updated: run.counts.policy_updated,
        scope_deferred: run.counts.scope_deferred,
        scope_deferred_resolved: run.counts.scope_deferred_resolved,
      }} />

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
              const environmentError = event.environment_error;
              const rawTrimmed = environmentError ? '' : event.message.trim();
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
                    {environmentError ? (
                      <span data-gate-environment-error="true">{copy.couldNotRun(environmentError)}</span>
                    ) : event.type === 'gate_failed' && event.exit_code !== null && (
                      <span>{copy.exitCode(event.exit_code)}</span>
                    )}
                  </div>
                  {(event.milestone_id || event.task_id) && (
                    <div className="overnight-briefing__event-ids">
                      {event.milestone_id && <code>{event.milestone_id}</code>}
                      {event.task_id && <code>{event.task_id}</code>}
                    </div>
                  )}
                  {message && <MarkdownAuto className="overnight-briefing__message" text={message} locale={locale} />}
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
              const reasonNotice = item.limit ? null : decisionReasonNotice(item, locale);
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
                  <span className="overnight-briefing__waiting-message"
                    data-auth-expired={reasonNotice?.reason === 'auth_expired' ? 'true' : undefined}
                    data-gate-environment-error={reasonNotice?.reason === 'gate_environment_error' ? 'true' : undefined}>
                    <MarkdownInline
                      text={reasonNotice
                        ? reasonNotice.text
                        : item.limit
                          ? limitPauseNotice(item.limit, locale) ?? item.message
                          : localizeFinalGateSummary(item.message, locale)}
                      locale={locale}
                      disableLinks
                    />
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
