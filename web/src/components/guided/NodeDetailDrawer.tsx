import './NodeDetailDrawer.css';
import { useEffect, useEffectEvent, useId, useLayoutEffect, useRef, useState } from 'react';
import { BatonApiClient, type RunTaskDetail } from '../../api/client';
import { formatDurationSec } from '../../engine/liveClock';
import { formatLiveEventMessage, translateEventKind } from '../../i18n/liveEvents';
import type { Locale } from '../../i18n/messages';
import { MESSAGES } from '../../i18n/messages';
import { formatProviderModel } from '../../i18n/presets';
import { containTabFocus } from '../../lib/focusTrap';
import { DrawerDetails } from './ContextDrawer';
import { TermScope } from '../term/TermScope';
import { MarkdownAuto } from '../ui/MarkdownAuto';
import { MarkdownInline } from '../ui/MarkdownView';
import { localizeGuidedError } from './guidedErrors';

export type NodeDetailFetcher = (runId: string, taskId: string) => Promise<RunTaskDetail>;

export interface NodeDetailDrawerProps {
  runId: string;
  taskId: string | null;
  onClose(): void;
  locale: Locale;
  /** Injected in tests and by the Guided workbench; the default probes the local API first. */
  fetcher?: NodeDetailFetcher;
  /** Whether an event of this task carried a cost (see `taskCostReported`); only then is a zero shown as $0.00. */
  costReported?: boolean;
  /** Inside the context drawer: no scrim, no dialog, no Escape handler; the facts go under technical details. */
  inline?: boolean;
  primary?: boolean;
  /** Inline only: replaces the back button's label when it returns somewhere other than the run overview. */
  backLabel?: string;
  /** Inline only: what the run snapshot recorded for this task, shown with the technical details. */
  audit?: { task: Record<string, unknown> | null; events: readonly Record<string, unknown>[] };
}

function parseAllowedFiles(value: unknown): string[] {
  if (Array.isArray(value)) {
    return value.filter((item): item is string => typeof item === 'string' && item.trim() !== '');
  }
  if (typeof value === 'string') {
    const trimmed = value.trim();
    if (!trimmed) return [];
    if (trimmed.startsWith('[')) {
      try {
        const parsed: unknown = JSON.parse(trimmed);
        if (Array.isArray(parsed)) {
          return parsed.filter((item): item is string => typeof item === 'string' && item.trim() !== '');
        }
      } catch {
        // Fall through to plain splitting.
      }
    }
    return trimmed.split(',').map((item) => item.trim()).filter(Boolean);
  }
  return [];
}

function count(value: unknown): number {
  return typeof value === 'number' && Number.isFinite(value) ? value : 0;
}

/** The task's counters, latest error, allowed files and events. */
function TaskAudit({ audit, locale }: { audit: NonNullable<NodeDetailDrawerProps['audit']>; locale: Locale }) {
  const copy = MESSAGES[locale].inspector;
  const { task, events } = audit;
  const lastError = typeof task?.last_error === 'string' ? task.last_error : '';
  const files = parseAllowedFiles(task?.allowed_files);
  return (
    <section className="node-detail-drawer__section" data-field="audit">
      {task ? (
        <p data-field="counters">
          {copy.taskDetailCounters(count(task.self_heal_count), count(task.review_reject_count), count(task.escalated))}
        </p>
      ) : null}
      {lastError ? (
        <>
          <h3>{copy.taskDetailLastError}</h3>
          <pre className="node-detail-drawer__error-text" data-field="last-error">{lastError}</pre>
        </>
      ) : null}
      {files.length ? (
        <>
          <h3>{copy.taskDetailFiles}</h3>
          <ul className="node-detail-drawer__files" data-field="allowed-files">
            {files.map((file) => <li key={file} data-term-skip="true"><code>{file}</code></li>)}
          </ul>
        </>
      ) : null}
      <h3>{copy.taskDetailEvents}</h3>
      {events.length ? (
        <ul className="node-detail-drawer__events" data-field="task-events">
          {events.map((event, index) => {
            const kind = typeof event.kind === 'string' ? event.kind : 'event';
            const message = typeof event.message === 'string' ? event.message : '';
            const label = translateEventKind(kind, locale);
            const formatted = formatLiveEventMessage(kind, message, locale, event.payload ?? event.payload_json);
            return (
              <li key={typeof event.id === 'number' ? event.id : `event-${index}`}>
                <strong>{label}</strong>
                {formatted.summary !== label && <> · <MarkdownInline text={formatted.summary} locale={locale} /></>}
                {formatted.rawDetail && (
                  <details className="node-detail-drawer__raw">
                    <summary>{copy.originalNote}</summary>
                    <pre className="node-detail-drawer__raw-text">{formatted.rawDetail}</pre>
                  </details>
                )}
              </li>
            );
          })}
        </ul>
      ) : <p className="node-detail-drawer__empty">{copy.taskDetailNoEvents}</p>}
    </section>
  );
}

export interface DetailSummary {
  status: string;
  summary: string;
  model: string;
  elapsed: string;
  cost: string;
  tests: string;
  changedFiles: string[];
  verdict: string;
}

/**
 * Elapsed task runtime. `billingFormat` only formats USD and token counts, and `playbackLabels`
 * only builds replay labels, so this reuses the snapshot clock formatter used by run durations.
 */
export function formatElapsed(sec: number, locale: Locale): string {
  return formatDurationSec(sec, locale);
}

function displayToken(value: string): string {
  return value.replace(/_/g, ' ');
}

// Billed task costs are dollar amounts, so the drawer always shows two decimal places.
// billingFormat.formatUsd keeps four decimals below $1 because it also formats per-token rates.
function formatBilledUsd(value: number, locale: Locale): string {
  if (!Number.isFinite(value)) return '—';
  return value.toLocaleString(locale, {
    style: 'currency',
    currency: 'USD',
    currencyDisplay: 'narrowSymbol',
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  });
}

/**
 * Whether any event of this task carried a numeric `cost_usd`. The task detail adds up exactly those,
 * and sends 0 when there are none, so this tells a real $0.00 from a cost nobody reported.
 */
export function taskCostReported(events: readonly Record<string, unknown>[], taskId: string): boolean {
  return events.some((event) => {
    if (event.task_id !== taskId) return false;
    let payload = event.payload ?? event.payload_json;
    if (typeof payload === 'string') {
      try { payload = JSON.parse(payload); } catch { return false; }
    }
    const cost = (payload as { cost_usd?: unknown } | null | undefined)?.cost_usd;
    return typeof cost === 'number' && Number.isFinite(cost);
  });
}

/** Format every value the drawer renders, keeping the raw task payload out of the JSX. */
export function summarizeDetail(detail: RunTaskDetail, locale: Locale, costReported?: boolean): DetailSummary {
  const copy = MESSAGES[locale].guided.nodeDetail;
  return {
    status: copy.statuses[detail.status] ?? displayToken(detail.status),
    summary: detail.summary,
    model: formatProviderModel(detail.provider, detail.model) || '—',
    elapsed: formatElapsed(detail.elapsed_sec, locale),
    // A zero is only real when an event confirms a reported cost; any amount above zero was reported.
    cost: detail.cost_usd === 0 && costReported !== true
      ? MESSAGES[locale].inspector.billingNotReported : formatBilledUsd(detail.cost_usd, locale),
    tests: copy.testStatuses[detail.test_status] ?? displayToken(detail.test_status),
    changedFiles: [...detail.changed_files],
    verdict: detail.review_verdict ? (copy.verdicts[detail.review_verdict] ?? displayToken(detail.review_verdict)) : '—',
  };
}

const fallbackClient = new BatonApiClient();

async function defaultFetcher(runId: string, taskId: string, locale?: Locale): Promise<RunTaskDetail> {
  // A standalone drawer has no access to App's initialized client, so leave demo mode first.
  if (fallbackClient.mode === 'demo') await fallbackClient.init();
  return fallbackClient.getRunTaskDetail(runId, taskId, locale);
}

type LoadState =
  | { key: string; phase: 'ready'; detail: RunTaskDetail }
  | { key: string; phase: 'error'; message: string };

function taskKey(runId: string, taskId: string, locale: Locale): string {
  return `${runId}\u0000${taskId}\u0000${locale}`;
}

/**
 * Read-only inspector for one run task. It loads `RunTaskDetail` on open and presents the
 * summary, status, model, runtime, cost, tests, changed files and review verdict in plain words.
 */
export function NodeDetailDrawer({
  runId,
  taskId,
  onClose,
  locale,
  fetcher,
  costReported,
  inline,
  audit,
  primary = false,
  backLabel,
}: NodeDetailDrawerProps) {
  const copy = MESSAGES[locale].guided.nodeDetail;
  const headingId = useId();
  const drawerRef = useRef<HTMLElement>(null);
  const overlayOpen = Boolean(taskId) && !inline;
  const [state, setState] = useState<LoadState | null>(null);
  // Read again when the live task moves on; the previous detail stays shown until the new one arrives.
  const liveStatus = audit?.task?.status;
  const liveUpdatedAt = audit?.task?.updated_at;

  const loadDetail = useEffectEvent((id: string) => (
    fetcher ? fetcher(runId, id) : defaultFetcher(runId, id, locale)
  ));

  useEffect(() => {
    if (!taskId) return;
    const key = taskKey(runId, taskId, locale);
    let active = true;
    void loadDetail(taskId).then(
      (detail) => {
        if (active) setState({ key, phase: 'ready', detail });
      },
      (error: unknown) => {
        if (active) {
          setState({ key, phase: 'error', message: localizeGuidedError(error, locale) });
        }
      },
    );
    return () => {
      active = false;
    };
  }, [runId, taskId, locale, liveStatus, liveUpdatedAt]);

  useLayoutEffect(() => {
    const drawer = drawerRef.current;
    if (!overlayOpen || !drawer || typeof document === 'undefined') return;
    const previousFocus = document.activeElement as HTMLElement | null;
    if (drawer.contains(previousFocus)) return;
    drawer.focus({ preventScroll: true });
    return () => {
      if (previousFocus?.isConnected) previousFocus.focus?.({ preventScroll: true });
    };
  }, [overlayOpen]);

  useEffect(() => {
    if (!overlayOpen || typeof document === 'undefined') return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== 'Escape' || event.defaultPrevented || document.querySelector('dialog[open]')) return;
      onClose();
    };
    document.addEventListener('keydown', onKeyDown);
    return () => document.removeEventListener('keydown', onKeyDown);
  }, [overlayOpen, onClose]);

  const key = taskId ? taskKey(runId, taskId, locale) : null;
  const current = key !== null && state?.key === key ? state : null;
  const detail = current !== null && current.phase === 'ready' ? current.detail : null;
  const errorMessage = current !== null && current.phase === 'error' ? current.message : null;
  const hasError = current !== null && current.phase === 'error';
  const summary = detail ? summarizeDetail(detail, locale, costReported) : null;

  if (!taskId) return null;

  const facts = detail && summary ? (
    <>
      <dl className="node-detail-drawer__facts">
        <div className="node-detail-drawer__fact">
          <dt>{copy.model}</dt>
          <dd data-field="model"><code>{summary.model}</code></dd>
        </div>
        <div className="node-detail-drawer__fact">
          <dt>{copy.elapsed}</dt>
          <dd data-field="elapsed">{summary.elapsed}</dd>
        </div>
        <div className="node-detail-drawer__fact">
          <dt>{copy.cost}</dt>
          <dd data-field="cost">{summary.cost}</dd>
        </div>
        <div className="node-detail-drawer__fact">
          <dt>{copy.tests}</dt>
          <dd data-field="tests" data-test-status={detail.test_status}>{summary.tests}</dd>
        </div>
        <div className="node-detail-drawer__fact">
          <dt>{copy.verdict}</dt>
          <dd data-field="verdict">{summary.verdict}</dd>
        </div>
      </dl>

      <section className="node-detail-drawer__section">
        <h3>{copy.changedFiles}</h3>
        {summary.changedFiles.length > 0 ? (
          <ul className="node-detail-drawer__files" data-field="changed-files" data-term-skip="true">
            {summary.changedFiles.map((file, index) => (
              <li key={`${file}-${index}`}><code>{file}</code></li>
            ))}
          </ul>
        ) : (
          <p className="node-detail-drawer__empty" aria-hidden="true">—</p>
        )}
      </section>
    </>
  ) : null;

  const content = (
    <>
        <header className="node-detail-drawer__header">
          <div className="node-detail-drawer__heading">
            {!inline ? <p className="node-detail-drawer__eyebrow">{copy.title}</p> : null}
            <h2 id={headingId} className="node-detail-drawer__title">
              <MarkdownInline text={detail?.title ?? taskId ?? ''} locale={locale} />
            </h2>
            <div className="node-detail-drawer__meta-row">
              {detail && summary && (
                <span className="node-detail-drawer__status-pill" data-status={detail.status} data-field="status">
                  {summary.status}
                </span>
              )}
              <code className="node-detail-drawer__task-id" title={detail?.task_id ?? taskId}>
                {detail?.task_id ?? taskId}
              </code>
            </div>
          </div>
          <button type="button" className="node-detail-drawer__close" data-primary={primary ? 'true' : undefined} onClick={onClose}>
            {inline ? backLabel ?? copy.backToOverview : copy.close}
          </button>
        </header>

        {hasError ? (
          <div className="node-detail-drawer__error" role="alert">
            <p className="node-detail-drawer__error-label">{copy.loadFailed}</p>
            <p>{errorMessage}</p>
          </div>
        ) : detail && summary ? (
          <>
            <section className="node-detail-drawer__section">
              <h3>{copy.summary}</h3>
              <MarkdownAuto
                className="node-detail-drawer__summary"
                text={summary.summary}
                locale={locale}
                termLocale={locale}
              />
            </section>

            {inline ? (
              <DrawerDetails panel="task" locale={locale}>
                {facts}
                {audit ? <TaskAudit audit={audit} locale={locale} /> : null}
              </DrawerDetails>
            ) : facts}
          </>
        ) : (
          <div className="node-detail-drawer__loading" role="status" aria-busy="true" aria-label={copy.title}>
            <span className="node-detail-drawer__spinner" aria-hidden="true" />
          </div>
        )}
    </>
  );

  if (inline) {
    return (
      <section className="node-detail-drawer node-detail-drawer--inline" aria-label={copy.title}>
        {content}
      </section>
    );
  }

  return (
    <div className="node-detail-drawer__root" data-term-host="true">
      <div className="node-detail-drawer__scrim" onClick={onClose} aria-hidden="true" />
      <aside
        ref={drawerRef}
        className="node-detail-drawer"
        role="dialog"
        aria-modal="true"
        aria-labelledby={headingId}
        tabIndex={-1}
        onKeyDown={(event) => containTabFocus(event.currentTarget, event)}
      >
        {content}
      </aside>
    </div>
  );
}
