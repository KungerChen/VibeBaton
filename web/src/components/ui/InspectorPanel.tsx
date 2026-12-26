import { X } from 'lucide-react';
import { useId, useLayoutEffect, useRef, useState, type CSSProperties, type ReactNode } from 'react';
import { useI18n } from '../../i18n';
import { clickedBackdrop, handleOverlayEscape, reconcileDialogClose, useOverlay } from '../../lib/overlay';
import { SplitHandle } from '../SplitHandle';
import { clampPaneWidth } from '../splitPane';
import { TermHostProvider } from '../term/TermHost';
import type { InspectorPanelProps } from '../types';
import { Button } from './button';
import { canOpenModalDialog } from './Modal';
import './ui.css';

export const INSPECTOR_WIDTH_KEY = 'vibebaton.inspectorPanel.width';
const DEFAULT_WIDTH = 380;
const MIN_WIDTH = 320;
const MAX_WIDTH = 480;

function readWidth(): number {
  try {
    const saved = Number(window.localStorage.getItem(INSPECTOR_WIDTH_KEY)?.trim() || NaN);
    if (Number.isFinite(saved)) return clampPaneWidth(Math.round(saved), MIN_WIDTH, MAX_WIDTH);
  } catch { /* 存储不可用时使用默认宽度。 */ }
  return DEFAULT_WIDTH;
}

/** 挂载即打开，卸载即关闭。原生 dialog 进入顶层，不受祖先包含块影响。 */
function ModalFrame({ onClose, children, ...aria }: {
  onClose(): void | boolean; children: ReactNode; 'aria-label'?: string; 'aria-labelledby'?: string;
}) {
  const id = useId();
  const dialogRef = useRef<HTMLDialogElement>(null);
  const accepted = useOverlay(id, true, onClose, 'exclusive');

  useLayoutEffect(() => {
    const dialog = dialogRef.current;
    if (!accepted.current || !dialog || !canOpenModalDialog(true, dialog)) return;
    function nativeClose() {
      if (dialog && !dialog.open && !reconcileDialogClose(id) && dialog.isConnected) dialog.showModal();
    }
    dialog.addEventListener('close', nativeClose);
    dialog.showModal();
    return () => {
      dialog.removeEventListener('close', nativeClose);
      if (dialog.open) dialog.close();
    };
  }, [accepted, id]);

  return (
    <TermHostProvider>
      <dialog ref={dialogRef} className="sheet" data-term-host="true" {...aria} onKeyDown={handleOverlayEscape}
        onClick={event => {
          if (clickedBackdrop(event)) onClose();
        }}>
        {children}
      </dialog>
    </TermHostProvider>
  );
}

/** 窄屏形态只由 ui.css 的 workbench 容器查询切换，DOM 与内部状态不变。 */
export function InspectorPanel({ title, actions, ariaLabel, modal, onClose, children }: InspectorPanelProps) {
  const { messages } = useI18n();
  const titleId = useId();
  const [width, setWidth] = useState(readWidth);
  const aria = ariaLabel ? { 'aria-label': ariaLabel } : { 'aria-labelledby': titleId };
  const style = { '--inspector-panel-width': `${width}px` } as CSSProperties;

  function resize(next: number) {
    const rounded = Math.round(next);
    setWidth(rounded);
    try { window.localStorage.setItem(INSPECTOR_WIDTH_KEY, String(rounded)); } catch { /* 本次调整仍然有效。 */ }
  }

  // 手柄放在末尾，模态打开时初始焦点不会落到它上面。
  const content = (
    <>
      <div className="inspector-panel__header">
        <h2 className="inspector-panel__title" id={titleId}>{title}</h2>
        {actions}
        {onClose && (
          <Button variant="ghost" size="icon-sm" className="sheet__close"
            aria-label={messages.inspector.panelCloseAria} onClick={() => onClose()}>
            <X size={16} aria-hidden="true" />
          </Button>
        )}
      </div>
      <div className="sheet__body">{children}</div>
      <SplitHandle side="right" ariaLabel={messages.splitPane.inspectorHandleLabel} hint={messages.splitPane.resizeHint}
        value={width} min={MIN_WIDTH} max={MAX_WIDTH} defaultValue={DEFAULT_WIDTH} onChange={resize} />
    </>
  );

  return modal
    ? <ModalFrame onClose={onClose} {...aria}><div className="inspector-panel" style={style}>{content}</div></ModalFrame>
    : <aside className="inspector-panel" style={style} {...aria}>{content}</aside>;
}
