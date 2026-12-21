import { useEffect, useId, useLayoutEffect, useRef, useState } from 'react';
import { useI18n } from '../../i18n';
import { Button } from '../ui/button';
import { Popover } from '../ui/Popover';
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

function previousElement(node: HTMLElement): HTMLElement | null {
  if (node.previousElementSibling) return node.previousElementSibling as HTMLElement;
  const siblings = node.parentNode?.childNodes ? Array.from(node.parentNode.childNodes) : [];
  for (let index = siblings.indexOf(node) - 1; index >= 0; index--) {
    if (siblings[index].nodeType === 1) return siblings[index] as HTMLElement;
  }
  return null;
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
  const anchorRef = useRef<HTMLElement | null>(null);
  const [anchorHost, setAnchorHost] = useState<HTMLDivElement | null>(null);
  const titleId = useId();
  const descriptionId = useId();
  const command = argv.join(' ');
  const failure = error?.trim() || null;

  useLayoutEffect(() => {
    if (!open) {
      anchorRef.current = null;
      setAnchorHost(null);
      return;
    }
    const node = rootRef.current;
    if (!node) return;
    anchorRef.current = previousElement(node) ?? node;
    setAnchorHost(node);
  }, [open]);

  useEffect(() => {
    if (!open || typeof document === 'undefined') return;
    const onPointerDown = (event: PointerEvent) => {
      const target = event.target as Element | null;
      if (rootRef.current?.contains(target) || target?.closest?.('.guided-install-confirm__panel')) return;
      onCancel();
    };
    document.addEventListener('pointerdown', onPointerDown);
    return () => {
      document.removeEventListener('pointerdown', onPointerDown);
    };
  }, [open, onCancel]);

  if (!open) return null;

  const panelContent = (
    <>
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
    </>
  );

  if (typeof document === 'undefined') {
    return (
      <div className="guided-install-confirm">
        <div role="dialog" tabIndex={-1} className="ui-popover guided-install-confirm__panel"
          data-confirm-open="true" aria-labelledby={titleId} aria-describedby={descriptionId}
          aria-busy={busy || undefined}>
          {panelContent}
        </div>
      </div>
    );
  }

  return (
    <div className="guided-install-confirm" ref={rootRef}>
      {anchorHost && <Popover open={open} anchorRef={anchorRef} onClose={onCancel} className="guided-install-confirm__panel"
        data-confirm-open="true" aria-labelledby={titleId} aria-describedby={descriptionId}
        aria-busy={busy || undefined}>
        {panelContent}
      </Popover>}
    </div>
  );
}
