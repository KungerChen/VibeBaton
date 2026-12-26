import { useState } from 'react';
import type { GateCommandResult, OutlierResult, PhaseLimits, UnattendedChecklist } from '../../api/client';
import { translateEventKind } from '../../i18n/liveEvents';
import { MESSAGES, type Locale } from '../../i18n/messages';
import { formatReportedUsd } from '../inspector/billingFormat';
import { Button } from '../ui/button';
import { MarkdownAuto } from '../ui/MarkdownAuto';
import { MarkdownInline } from '../ui/MarkdownView';
import { gateResult, receiptHistory, unconfirmed, verdict, type Verdict } from './gateReceipt';
import type { SignOffDeliverable } from './GuidedSignOffPanel';
import { OutcomeSummary } from './SignOffOutcomeCard';
import type { SignOffLineage } from './signOffLineage';
import type { OutcomeItem } from './signOffOutcome';

export type VerificationState = Verdict | 'not_configured' | 'not_returned';

/** What the checks of a merge step showed. An empty list is "not configured" and never counts as passed. */
export function verificationState(gates: unknown): VerificationState {
  if (!Array.isArray(gates)) return 'not_returned';
  if (gates.length === 0) return 'not_configured';
  return gateResult(gates);
}

/** Accept only same-origin root-relative paths (not protocol-relative) or http/https URLs. */
export function sanitizeReportUrl(raw: string): string {
  const trimmed = raw.trim();
  if (!trimmed) return '';
  if (trimmed.startsWith('/') && !trimmed.startsWith('//') && !trimmed.startsWith('/\\')) {
    return trimmed;
  }
  try {
    const parsed = new URL(trimmed);
    return parsed.protocol === 'https:' || parsed.protocol === 'http:' ? trimmed : '';
  } catch {
    return '';
  }
}

export function SignOffChecklist({ data, locale, markOutlier, reportFor }: Pick<SignOffLineage, 'markOutlier' | 'reportFor'> & {
  data: UnattendedChecklist; locale: Locale;
}) {
  const { unattended: t, guided, approvalPolicy } = MESSAGES[locale];
  const { reported, total } = data.coverage;
  const [result, setResult] = useState<OutlierResult | 'saving' | 'failed'>();
  const comparison = data.outlier ?? (typeof result === 'object' ? result : undefined);
  const labels = { ...t, invocations: guided.limits.fields.max_invocations, model_minutes: guided.limits.fields.max_model_minutes };
  const limits = ({ warn, stop }: PhaseLimits[keyof PhaseLimits]) =>
    `${t.warn} ${warn} / ${stop === null ? t.warnOnly : `${t.stop} ${stop}`}`;
  const amount = (usd: number | null) => usd === null ? guided.relay.unknown : formatReportedUsd(usd, locale);
  const kinds = {
    retry: translateEventKind('failure_retried', locale),
    retry_with_scope: translateEventKind('task_scope_extended', locale),
    retry_with_gate_timeout: translateEventKind('gate_timeout_extended', locale),
    milestone_amendment: approvalPolicy.eventLabels.auto_approved + ' · ' + approvalPolicy.kindLabels.milestone_amendment,
  };
  return <section className="guided-sign-off__verification" aria-label={t.checklist}>
    <h3 className="guided-sign-off__files-title">{t.checklist}</h3>
    <code>{data.merge_sha ?? guided.relay.unknown}</code>
    <p>{t.coverage} {reported}/{total} · {t.reported_cost_usd} {amount(reported ? data.usage.reported_cost_usd : null)}
      {reported < total && ` · ${total - reported} × ${guided.relay.unknown}`} · {t.costHint}</p>
    {data.actions.map((action, i) => {
      const href = sanitizeReportUrl(reportFor?.(action.run_id, locale) ?? '');
      return <article key={i} className="mt-2">
        <strong>{kinds[action.kind]}</strong> · {href
          ? <a href={href} target="_blank" rel="noreferrer" className="underline">{action.run_id}</a>
          : action.run_id} / {action.node_id} · {amount(action.cost_usd)}
        <p>{action.reason}</p>
        {action.model_changes.map(({ from, to }, j) => <p key={j}>{from} → {to}</p>)}
        {action.added_paths.length > 0 && <ul aria-label={t.addedPaths}>
          {action.added_paths.map(path => <li key={path}>{t.addedPaths} · <code>{path}</code></li>)}
        </ul>}
        {action.flags.map((flag, j) => <p key={j} className="guided-sign-off__error">
          {t[flag.kind]} · <code>{flag.path} @ {flag.sha}</code>
          {flag.tags?.map(tag => ` · ${t[tag]}`)}
        </p>)}
      </article>;
    })}
    {data.unresolved.map((issue, i) => <p key={i}>{t.unresolved} · {issue}</p>)}
    {comparison ? <ul aria-live="polite">
      {(Object.keys(comparison.before) as (keyof PhaseLimits)[]).map(key => <li key={key}>
        {labels[key]} · {t.change(limits(comparison.before[key]), limits(comparison.after[key]))}
      </li>)}
    </ul> : markOutlier && <Button className="mt-2 h-auto whitespace-normal" disabled={result === 'saving'}
      onClick={async () => {
        setResult('saving');
        try { setResult(await markOutlier()); }
        catch { setResult('failed'); }
      }}>{t.outlier}</Button>}
    {result === 'failed' && <p role="alert">{guided.m3.errors.unknown}</p>}
  </section>;
}

/** The verification result in one of its states; only "passed" is shown in green. */
export function VerificationResult({ gates, locale }: { gates: unknown; locale: Locale }) {
  const copy = MESSAGES[locale].guided.m3.signOff;
  const state = verificationState(gates);
  const labels = {
    unconfirmed: unconfirmed(locale), passed: copy.verificationPassed, failed: copy.verificationFailed,
    not_configured: copy.noGates, not_returned: copy.verificationNotReturned,
  };
  const label = labels[state];
  const listed = Array.isArray(gates) ? gates as GateCommandResult[] : [];
  return (
    <section className="guided-sign-off__verification" data-verification={state} aria-label={copy.verification}>
      <strong>{copy.verification}{locale === 'zh' ? '：' : ': '}{label}</strong>
      {state === 'not_returned' ? <p>{copy.verificationNotReturnedHint}</p> : null}
      {listed.length ? <ul>{receiptHistory(listed, locale).map(({ receipt: gate, history }, index) => (
        <li key={`${gate.command}-${index}`}>
          <code data-term-skip="true">{gate.command}</code> — {history}{labels[verdict(gate)]}
          {gate.environment_error ? <> ({copy.background.couldNotRun(gate.environment_error)})</> : <> ({gate.exit_code})</>}
          {(gate.stderr || gate.stdout || gate.output_tail) ? (
            <details><summary>{copy.outcome.originals}</summary><pre>{gate.stderr || gate.stdout || gate.output_tail}</pre></details>
          ) : null}
        </li>
      ))}</ul> : null}
    </section>
  );
}

/** Every task with its status and summary. */
export function SignOffDeliverables({ tasks, items, locale }: {
  tasks: readonly SignOffDeliverable[]; items: ReadonlyMap<string, OutcomeItem>; locale: Locale;
}) {
  const statuses = MESSAGES[locale].inspector.runStatuses;
  return (
    <ul className="guided-sign-off__deliverable-list">
      {tasks.map(task => {
        const item = items.get('task-' + task.id)!;
        return (
          <li key={task.id} className="guided-sign-off__deliverable">
            <div className="guided-sign-off__deliverable-head">
              <strong className="guided-sign-off__deliverable-title">
                <MarkdownInline text={item.title} locale={locale} />
              </strong>
              <span className="guided-sign-off__deliverable-status" data-status={task.status}>
                {statuses[task.status] ?? statuses.UNKNOWN}
              </span>
            </div>
            {item.summary && (
              <OutcomeSummary text={item.summary} className="guided-sign-off__deliverable-summary" termLocale={locale} />
            )}
          </li>
        );
      })}
    </ul>
  );
}

/** The task and criterion texts as they were written. */
export function SignOffOriginals({ records, locale }: { records: readonly string[]; locale: Locale }) {
  return (
    <ol className="guided-sign-off__originals">
      {records.map((record, index) => <li key={index}><MarkdownAuto text={record} locale={locale} /></li>)}
    </ol>
  );
}
