import { useEffect, useId, useRef } from 'react';
import type { BriefingResponse, InboxItem } from '../../api/client';
import { MESSAGES, type Locale } from '../../i18n/messages';
import { useExclusiveOverlay } from '../../lib/overlay';
import { Button } from '../ui/button';
import { BriefingRunBlock } from './BriefingRunBlock';
import './OvernightBriefingDialog.css';

export interface OvernightBriefingDialogProps {
  open: boolean;
  locale: Locale;
  briefing: BriefingResponse | null;
  onClose(): void;
  onOpenRun(runId: string, stage: 'build' | 'signoff'): void;
  onOpenItem(item: InboxItem): void;
  onMarkRead(runId?: string): void | Promise<void>;
}

function canRestoreFocus(element: HTMLElement | null): element is HTMLElement {
  return Boolean(
    element
    && element !== document.body
    && element.isConnected
    && !element.closest?.('[hidden]')
    && element.getAttribute?.('aria-hidden') !== 'true',
  );
}

export function OvernightBriefingDialog({
  open,
  locale,
  briefing,
  onClose,
  onOpenRun,
  onOpenItem,
  onMarkRead,
}: OvernightBriefingDialogProps) {
  const copy = MESSAGES[locale].guided.briefing;
  const dialogRef = useRef<HTMLDialogElement>(null);
  const closeRef = useRef<HTMLButtonElement>(null);
  const titleId = useId();
  useExclusiveOverlay('briefing', open, onClose);
  const cursor = briefing?.cursor;

  const state = briefing === null
    ? 'loading'
    : briefing.cursor === null
      ? 'no-cursor'
      : briefing.runs.length === 0
        ? 'empty'
        : 'digest';

  useEffect(() => {
    const dialog = dialogRef.current;
    if (!open || !dialog) return;
    const previousFocus = document.activeElement as HTMLElement | null;
    if (!dialog.open) dialog.showModal?.();
    closeRef.current?.focus();

    return () => {
      const active = document.activeElement as HTMLElement | null;
      const shouldRestore = active === document.body || Boolean(active && dialog.contains(active));
      if (dialog.open) dialog.close?.();
      if (!shouldRestore) return;
      if (canRestoreFocus(previousFocus)) {
        previousFocus.focus();
        return;
      }
      const paletteTrigger = typeof document.querySelector === 'function'
        ? document.querySelector<HTMLElement>('button[data-palette-trigger="true"]')
        : null;
      paletteTrigger?.focus();
    };
  }, [open]);

  if (!open) return null;

  const cursorText = cursor
    ? copy.since(new Date(cursor.at * 1000).toLocaleString(locale, {
      dateStyle: 'medium',
      timeStyle: 'short',
    }))
    : null;

  return (
    <dialog
      ref={dialogRef}
      className="overnight-briefing"
      aria-labelledby={titleId}
      aria-modal="true"
      data-briefing-dialog="true"
      data-briefing-state={state}
      data-term-skip="true"
      onCancel={(event) => {
        event.preventDefault();
        event.stopPropagation();
        onClose();
      }}
      onKeyDown={(event) => {
        if (event.key === 'Escape' && !event.defaultPrevented) {
          event.preventDefault();
          event.stopPropagation();
          onClose();
        }
      }}
      onClick={(event) => {
        if (event.target === event.currentTarget) onClose();
      }}
    >
      <header className="overnight-briefing__header">
        <div className="overnight-briefing__heading">
          <h2 className="overnight-briefing__title" id={titleId}>{copy.title}</h2>
          {cursorText && <p className="overnight-briefing__cursor">{cursorText}</p>}
        </div>
        <div className="overnight-briefing__header-actions">
          {state === 'digest' && (
            <Button
              data-briefing-mark-all="true"
              variant="outline"
              onClick={() => void onMarkRead()}
            >
              {copy.markAll}
            </Button>
          )}
          <Button
            ref={closeRef}
            size="icon-sm"
            variant="ghost"
            aria-label={MESSAGES[locale].glossary.close}
            onClick={onClose}
          >
            <svg
              width="16"
              height="16"
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              strokeWidth="2"
              strokeLinecap="round"
              aria-hidden="true"
            >
              <path d="M6 6l12 12M18 6L6 18" />
            </svg>
          </Button>
        </div>
      </header>

      <div className="overnight-briefing__body">
        {state === 'loading' && <p className="overnight-briefing__empty">{copy.loading}</p>}
        {state === 'no-cursor' && <p className="overnight-briefing__empty">{copy.noCursor}</p>}
        {state === 'empty' && <p className="overnight-briefing__empty">{copy.empty}</p>}
        {state === 'digest' && briefing && cursor && (
          <div className="overnight-briefing__runs">
            {briefing.runs.map((run) => (
              <BriefingRunBlock
                key={run.run_id}
                run={run}
                cursorEventId={cursor.event_id}
                locale={locale}
                onOpenRun={onOpenRun}
                onOpenItem={onOpenItem}
                onMarkRead={onMarkRead}
              />
            ))}
          </div>
        )}
      </div>
    </dialog>
  );
}
