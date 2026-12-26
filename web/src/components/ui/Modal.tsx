import { TermHostProvider } from '../term/TermHost';
import { useOverlay, clickedBackdrop, reconcileDialogClose, handleOverlayEscape } from '../../lib/overlay';
import './ui.css';
import { X } from 'lucide-react';
import { useEffect, useId, useRef } from 'react';
import { useI18n } from '../../i18n';
import type { ModalProps } from '../types';
import { Button } from './button';

export function canOpenModalDialog(
  open: boolean,
  dialog: (Pick<HTMLDialogElement, 'open'> & Partial<Pick<HTMLDialogElement, 'closest'>>) | null,
): boolean {
  if (!open || !dialog || dialog.open) return false;
  return typeof dialog.closest === 'function' ? dialog.closest('[hidden]') === null : true;
}

export function Modal({ open, title, wide = false, nested = false, onClose, children }: ModalProps) {
  const { messages } = useI18n();
  const dialogRef = useRef<HTMLDialogElement>(null);
  const titleId = useId();
  const accepted = useOverlay(titleId, open, onClose, nested ? 'child' : 'exclusive');

  useEffect(() => {
    const dialog = dialogRef.current;
    if (!accepted.current || !dialog || !canOpenModalDialog(open, dialog)) return;

    if (typeof dialog.showModal !== 'function') {
      dialog.setAttribute('open', '');
      return () => dialog.removeAttribute('open');
    }

    function nativeClose() {
      if (dialog && !dialog.open && !reconcileDialogClose(titleId) && dialog.isConnected) dialog.showModal();
    }
    dialog.addEventListener('close', nativeClose);
    dialog.showModal();
    return () => {
      dialog.removeEventListener('close', nativeClose);
      if (dialog.open) dialog.close();
    };
  }, [accepted, open, nested, titleId]);

  return (
    <TermHostProvider><dialog data-term-host="true"
      className="modal"
      ref={dialogRef}
      aria-labelledby={titleId}
      onKeyDown={handleOverlayEscape}
      onClick={(event) => {
        if (clickedBackdrop(event)) onClose();
      }}
    >
      <div className={`modal__panel${wide ? ' modal__panel--wide' : ''} panel`}>
        <div className="modal__header">
          <h2 className="panel__title" id={titleId}>{title}</h2>
          <Button
            variant="ghost"
            size="icon-sm"
            className="modal__close"
            aria-label={messages.inspector.modalCloseAria}
            onClick={onClose}
          >
            <X size={16} aria-hidden="true" />
          </Button>
        </div>
        {children}
      </div>
    </dialog></TermHostProvider>
  );
}
