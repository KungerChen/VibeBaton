import { useId } from 'react';
import { useI18n } from '../../i18n';
import { Button } from '../ui/button';
import { ShortRunId } from './ContextDrawer';
import { recoveryCopy } from './recoveryCopy';
import './GuidedFailedBanner.css';

export interface GuidedFailedBannerProps {
  detail?: string | null;
  /** Supply only when the current run can be stopped for replan. */
  onStopAndReplan?: () => void;
  /** Supply only when the failed run can be retried from its failed work. */
  onRetry?: () => void;
  /** Supply only when the server can plan a recovery: the banner then just opens the recovery window. */
  recovery?: { runId: string; onOpen: () => void };
  busy?: boolean;
  primary?: boolean;
}

/** A presentational leaf: its parent owns the run state and all API calls. */
export function GuidedFailedBanner({ detail, onStopAndReplan, onRetry, recovery, busy = false, primary = true }: GuidedFailedBannerProps) {
  const { locale, messages } = useI18n();
  const copy = messages.guided.m3.failed;
  const titleId = useId();

  if (recovery) return (
    <div className="guided-workbench__notice" role="status">
      <ShortRunId runId={recovery.runId} />
      <button className="guided-workbench__button" aria-haspopup="dialog" onClick={recovery.onOpen}
        data-primary={primary ? 'true' : undefined}>{recoveryCopy[locale].title}</button>
    </div>
  );
  return (
    <section className="guided-failed-banner" role="alert" aria-labelledby={titleId}>
      <div className="guided-failed-banner__content">
        <h2 id={titleId}>{copy.title}</h2>
        <p>{copy.description}</p>
        <p className="guided-failed-banner__detail"><strong>{copy.details}:</strong> {detail?.trim() || copy.noDetails}</p>
        {onStopAndReplan ? <p>{copy.replanHint}</p> : null}
      </div>
      {onRetry || onStopAndReplan ? (
        <div className="guided-failed-banner__actions">
          {onRetry ? (
            <Button variant="default" primary={primary} disabled={busy} onClick={onRetry}>{copy.retry}</Button>
          ) : null}
          {onStopAndReplan ? (
            <Button variant={onRetry ? 'outline' : 'default'} primary={primary && !onRetry} disabled={busy} onClick={onStopAndReplan}>
              {busy ? copy.stopping : copy.replan}
            </Button>
          ) : null}
        </div>
      ) : null}
    </section>
  );
}
