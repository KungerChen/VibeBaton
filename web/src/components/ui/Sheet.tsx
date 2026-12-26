import { X } from 'lucide-react';
import { useId, useLayoutEffect, useRef } from 'react';
import { useI18n } from '../../i18n';
import { clickedBackdrop, handleOverlayEscape, reconcileDialogClose, useOverlay } from '../../lib/overlay';
import { TermHostProvider } from '../term/TermHost';
import type { SheetProps } from '../types';
import { Button } from './button';
import { canOpenModalDialog } from './Modal';
import './ui.css';

export function Sheet({ open, onClose, triggerRef, title, nested = false, children }: SheetProps) {
  const { messages } = useI18n();
  const dialogRef = useRef<HTMLDialogElement>(null);
  const titleId = useId();
  const trigger = triggerRef?.current ?? undefined;
  const accepted = useOverlay(titleId, open, onClose, nested ? 'child' : 'exclusive', trigger);

  // 原生模态边界隔离背景焦点，关闭时保留表单节点和本地状态。
  useLayoutEffect(() => {
    const dialog = dialogRef.current;
    if (!accepted.current || !dialog || !canOpenModalDialog(open, dialog)) return;
    function nativeClose() {
      if (dialog && !dialog.open && !reconcileDialogClose(titleId) && dialog.isConnected) dialog.showModal();
    }
    dialog.addEventListener('close', nativeClose);
    dialog.showModal();
    return () => {
      dialog.removeEventListener('close', nativeClose);
      if (dialog.open) dialog.close();
    };
  }, [accepted, open, titleId, trigger]);

  return (
    <TermHostProvider>
      <dialog ref={dialogRef} className="sheet" data-term-host="true" aria-labelledby={titleId}
        hidden={!open} inert={!open} onKeyDown={handleOverlayEscape}
        onClick={event => {
          if (clickedBackdrop(event)) onClose();
        }}>
        <div className="sheet__panel">
          <div className="sheet__header">
            <h2 className="sheet__title" id={titleId}>{title}</h2>
            <Button variant="ghost" size="icon-sm" className="sheet__close"
              aria-label={messages.inspector.modalCloseAria} onClick={() => onClose()}>
              <X size={16} aria-hidden="true" />
            </Button>
          </div>
          <div className="sheet__body">{children}</div>
        </div>
      </dialog>
    </TermHostProvider>
  );
}
