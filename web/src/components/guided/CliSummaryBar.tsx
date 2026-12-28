import { useId } from 'react';
import { cliEntryReady, type CliRegistryScanResponse, type CliScanStatus } from '../../api/client';
import { useI18n } from '../../i18n';
import { Button } from '../ui/button';
import './CliSummaryBar.css';

export interface CliSummaryBarProps {
  scan: CliRegistryScanResponse['scan'] | null;
  scanning: boolean;
  onScan(): void;
  onOpenDetails(): void;
  /** The details list is open: the same button then closes it, so focus never lands on a removed control. */
  detailsOpen?: boolean;
  onCloseDetails?(): void;
}

/** Counts by scan status; a ready tool that still needs a key is counted as `keys_missing`, not ready. */
function countStatuses(scan: CliRegistryScanResponse['scan'] | null): Record<CliScanStatus | 'keys_missing', number> {
  const counts: Record<CliScanStatus | 'keys_missing', number> = {
    ready: 0,
    installed_unauthenticated: 0,
    missing: 0,
    prereq_missing: 0,
    keys_missing: 0,
  };
  for (const entry of scan?.drivers ?? []) counts[entry.status === 'ready' && !cliEntryReady(entry) ? 'keys_missing' : entry.status] += 1;
  return counts;
}

/** A presentational leaf: its parent owns the scan, the details panel and all API calls. */
export function CliSummaryBar({ scan, scanning, onScan, onOpenDetails, detailsOpen = false, onCloseDetails }: CliSummaryBarProps) {
  const { messages } = useI18n();
  const copy = messages.guided.m3.cliSummary;
  const titleId = useId();
  const counts = countStatuses(scan);
  const empty = !scan || scan.drivers.length === 0;

  return (
    <section className="cli-summary-bar" aria-labelledby={titleId}>
      <h2 className="cli-summary-bar__title" id={titleId}>{copy.title}</h2>
      {scan ? (
        <ul className="cli-summary-bar__counts">
          {([
            ['ready', copy.ready],
            ['installed_unauthenticated', copy.needsSignIn],
            ['missing', copy.missing],
            ['keys_missing', messages.guided.setup.keysMissing],
            ['prereq_missing', copy.prerequisite],
          ] as const).map(([status, label]) => (
            counts[status] || (status !== 'keys_missing' && status !== 'prereq_missing') ? (
              <li key={status} className="cli-summary-bar__count" data-status={status} data-count={counts[status]}>
                <span>{label}</span>
                <strong>{counts[status]}</strong>
              </li>
            ) : null
          ))}
        </ul>
      ) : null}
      {empty ? <span className="cli-summary-bar__empty">{copy.empty}</span> : null}
      <div className="cli-summary-bar__actions">
        <Button size="sm" variant="ghost" disabled={scanning} onClick={onScan}>
          {scanning ? copy.scanning : scan ? copy.rescan : copy.scan}
        </Button>
        <Button size="sm" variant="ghost" aria-expanded={detailsOpen}
          onClick={detailsOpen && onCloseDetails ? onCloseDetails : onOpenDetails}>
          {detailsOpen && onCloseDetails ? copy.hideDetails : copy.details}
        </Button>
      </div>
    </section>
  );
}
