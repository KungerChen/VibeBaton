import { isCrossLanguage } from './engineeringText';
import type { ReactNode } from 'react';
import { MESSAGES, type Locale } from '../../i18n/messages';
import { Button } from '../ui/button';
import { MarkdownDocument } from '../ui/MarkdownDocument';
import { ShortRunId } from './ContextDrawer';
import { LineageSummary, type LineageSummaryProps } from './LineageSummary';
import type { RollbackPreview, TimeMachineTarget } from './lineageTargets';
import './LineageTimeMachine.css';

export type RfcSide =
  | { state: 'none' | 'loading' | 'missing' | 'error' }
  | { state: 'ready'; text: string; truncated?: boolean };

export interface LineageTimeMachineProps {
  locale: Locale;
  summary: LineageSummaryProps;
  outcomeCard?: ReactNode;
  targets: readonly TimeMachineTarget[];
  selectedKey: string | null;
  onSelect: (target: TimeMachineTarget) => void;
  preview: RollbackPreview | null;
  rfc: { current: RfcSide; target: RfcSide } | null;
  busy: boolean;
  canConfirm: boolean;
  onConfirm: () => void;
  onCancel: () => void;
  serverChecksHead?: boolean;
}

type TimeMachineCopy = (typeof MESSAGES)[Locale]['guided']['timeMachine'];

function CommitSha({ sha }: { sha: string | null }) {
  return <code data-term-skip="true" className="lineage-time-machine__sha" title={sha ?? undefined}>{sha ? sha.slice(0, 7) : '—'}</code>;
}

function RfcColumn({ side, label, difference, differenceLabel, copy, locale }: {
  side: RfcSide;
  locale: Locale;
  label: string;
  difference?: string[];
  differenceLabel: string;
  copy: TimeMachineCopy;
}) {
  const original = (text: string, name: string) => {
    const content = (
      <MarkdownDocument
        text={text}
        locale={locale}
        ariaLabel={name}
        tabIndex={0}
        role="region"
      />
    );
    return isCrossLanguage(text, locale)
      ? <details><summary>{MESSAGES[locale].guided.m3.signOff.outcome.originals}</summary>{content}</details> : content;
  };
  const changes = (text: string, name: string) => <pre tabIndex={0} aria-label={name}>{text}</pre>;
  return (
    <div className="lineage-time-machine__rfc-column">
      <strong>{label}</strong>
      {side.state === 'ready' ? (
        <>
          {side.truncated && <span className="lineage-time-machine__truncated">{copy.rfcTruncated}</span>}
          {original(side.text, label)}
          {difference?.length ? <>
            <strong>{differenceLabel}</strong>
            {changes(difference.join('\n'), differenceLabel)}
          </> : null}
        </>
      ) : (
        <p role="status">{side.state === 'loading' ? copy.rfcLoading
          : side.state === 'error' ? copy.rfcError : copy.rfcMissing}</p>
      )}
    </div>
  );
}

function RfcComparison({ mode, rfc, copy, locale }: {
  locale: Locale; mode: RollbackPreview['mode']; rfc: LineageTimeMachineProps['rfc']; copy: TimeMachineCopy;
}) {
  if (mode !== 'revert_revision' || !rfc) {
    const message = mode === 'abandon_all' ? copy.rfcNoneForBase : mode === 'undo' ? copy.rfcSameRevision : copy.rfcMissing;
    return <div className="lineage-time-machine__rfc"><p>{message}</p></div>;
  }

  const { current, target } = rfc;
  let onlyInCurrent: string[] | undefined;
  let onlyInTarget: string[] | undefined;
  if (current.state === 'ready' && target.state === 'ready') {
    if (current.text.trim() === target.text.trim()) {
      return (
        <div className="lineage-time-machine__rfc" role="status">
          <p>{copy.rfcIdentical}</p>
          {(current.truncated || target.truncated) && <span className="lineage-time-machine__truncated">{copy.rfcTruncated}</span>}
        </div>
      );
    }
    const currentLines = new Set(current.text.split(/\r?\n/));
    const targetLines = new Set(target.text.split(/\r?\n/));
    onlyInCurrent = [...currentLines].filter((line) => !targetLines.has(line));
    onlyInTarget = [...targetLines].filter((line) => !currentLines.has(line));
  }
  return (
    <div className="lineage-time-machine__rfc lineage-time-machine__rfc--columns">
      <RfcColumn locale={locale} side={current} label={copy.currentRfc} difference={onlyInCurrent} differenceLabel={copy.onlyInCurrent} copy={copy} />
      <RfcColumn locale={locale} side={target} label={copy.targetRfc} difference={onlyInTarget} differenceLabel={copy.onlyInTarget} copy={copy} />
    </div>
  );
}

export function LineageTimeMachine({
  locale, summary, outcomeCard, targets, selectedKey, onSelect, preview, rfc, busy, canConfirm, onConfirm, onCancel, serverChecksHead,
}: LineageTimeMachineProps) {
  const { timeMachine: copy, m3 } = MESSAGES[locale].guided;
  return (
    <div className="lineage-time-machine">
      {outcomeCard ? (
        <div className="guided-sign-off__hero" data-preview-open={Boolean(preview)}>
          <LineageSummary {...summary} locale={locale} />
          {outcomeCard}
        </div>
      ) : <LineageSummary {...summary} locale={locale} />}
      <h3>{copy.title}</h3>
      <ol className="lineage-time-machine__rail" aria-label={copy.railAria}>
        {targets.map((target) => (
          <li key={target.key}>
            <button type="button" className="lineage-time-machine__target"
              data-target={target.key} data-mode={target.mode ?? undefined} aria-pressed={selectedKey === target.key}
              disabled={!target.selectable || busy} onClick={() => target.selectable && onSelect(target)}>
              <strong>{copy.kinds[target.kind]}</strong>
              <span className="lineage-time-machine__target-detail">
                {target.runId && <ShortRunId runId={target.runId} />}
                {target.toSha && <CommitSha sha={target.toSha} />}
              </span>
            </button>
            {!target.selectable && target.reason && (
              <span className="lineage-time-machine__reason">{copy.reasons[target.reason]}</span>
            )}
          </li>
        ))}
      </ol>
      {preview && (
        <div className="lineage-time-machine__preview guided-sign-off__confirm" data-confirm-open="true" role="group" aria-label={m3.rollback.confirm}>
          <h4>{copy.previewTitle}</h4>
          <dl className="lineage-time-machine__changes">
            <dt>{copy.branch}</dt><dd><code>{preview.branch}</code></dd>
            <dt>{copy.fromSha} → {copy.toSha}</dt>
            <dd><CommitSha sha={preview.fromSha} /> → <CommitSha sha={preview.toSha} /></dd>
            <dt>{copy.dropped}</dt>
            <dd>{preview.dropped.length ? preview.dropped.map((id) => <ShortRunId key={id} runId={id} />) : copy.droppedMergeOnly}</dd>
            <dt>{copy.kept}</dt>
            <dd>
              {preview.mode === 'undo' ? copy.keptBranchAndResult : preview.kept.length === 0 ? copy.keptBaseCommit : null}
              {preview.kept.map((id) => <ShortRunId key={id} runId={id} />)}
            </dd>
          </dl>
          <h4>{copy.rfcTitle}</h4>
          <RfcComparison locale={locale} mode={preview.mode} rfc={rfc} copy={copy} />
          {serverChecksHead && <p>{m3.rollback.serverChecksHead}</p>}
          <p>{copy.afterRollback}</p>
          <div className="lineage-time-machine__actions">
            <Button variant="destructive" size="sm" disabled={!canConfirm || busy} onClick={onConfirm}>
              {busy ? m3.rollback.working : m3.rollback.confirm}
            </Button>
            <Button variant="secondary" size="sm" disabled={busy} onClick={onCancel}>{m3.rollback.cancel}</Button>
          </div>
        </div>
      )}
    </div>
  );
}
