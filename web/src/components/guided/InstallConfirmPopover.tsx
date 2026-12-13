import { useEffect, useId, useRef } from 'react';
import { useI18n } from '../../i18n';
import { Button } from '../ui/button';
import './InstallConfirmPopover.css';

export interface InstallConfirmPopoverProps {
  title: string;
  description: string;
  /** The registry argv the server will run, shown verbatim. */
  command: readonly string[];
  open: boolean;
  busy: boolean;
  primary?: boolean;
  error?: string | null;
  onConfirm(): void;
  onCancel(): void;
}

/**
 * A presentational inline confirmation: the parent owns the install call and
 * only an explicit Confirm can start it. Escape and outside clicks cancel.
 */
export function InstallConfirmPopover({
  title,
  description,
  command: argv,
  open,
  busy,
  primary = true,
  error,
  onConfirm,
  onCancel,
}: InstallConfirmPopoverProps) {
  const { messages } = useI18n();
  const copy = messages.guided.m3.installConfirm;
  const rootRef = useRef<HTMLDivElement>(null);
  const titleId = useId();
  const descriptionId = useId();
  const command = argv.join(' ');
  const failure = error?.trim() || null;

  useEffect(() => {
    if (!open || typeof document === 'undefined') return;
    const onPointerDown = (event: PointerEvent) => {
      if (!rootRef.current?.contains(event.target as Node)) onCancel();
    };
    // Capture phase: an enclosing dialog (Settings) closes itself on Escape and
    // stops propagation, so a bubbling listener would never see the key.
    // preventDefault also keeps a native modal <dialog> from firing cancel.
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== 'Escape') return;
      event.preventDefault();
      event.stopPropagation();
      onCancel();
    };
    document.addEventListener('pointerdown', onPointerDown);
    document.addEventListener('keydown', onKeyDown, true);
    return () => {
      document.removeEventListener('pointerdown', onPointerDown);
      document.removeEventListener('keydown', onKeyDown, true);
    };
  }, [open, onCancel]);

  if (!open) return null;

  return (
    <div className="guided-install-confirm" data-confirm-open="true" ref={rootRef}>
      <div
        className="guided-install-confirm__panel"
        role="dialog"
        aria-labelledby={titleId}
        aria-describedby={descriptionId}
        aria-busy={busy || undefined}
      >
        <h2 className="guided-install-confirm__title" id={titleId}>{title}</h2>
        <p className="guided-install-confirm__description" id={descriptionId}>{description}</p>
        <p className="guided-install-confirm__command-label">{copy.command}</p>
        <pre className="guided-install-confirm__command"><code>{command}</code></pre>
        {failure ? (
          <p className="guided-install-confirm__error" role="alert">
            {copy.failed} {failure}
          </p>
        ) : null}
        <div className="guided-install-confirm__actions">
          <Button variant="ghost" size="sm" onClick={onCancel}>
            {copy.cancel}
          </Button>
          <Button variant="default" primary={primary} size="sm" disabled={busy} onClick={onConfirm}>
            {busy ? copy.installing : copy.confirm}
          </Button>
        </div>
      </div>
    </div>
  );
}
