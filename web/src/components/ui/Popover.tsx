/** open 受控，anchorRef 指向触发器，onClose 返回 false 可拒绝。Escape 由栈关闭顶层并回焦。 */
import { useId, useLayoutEffect, useRef, useState, type ComponentProps, type RefObject } from 'react';
import { createPortal } from 'react-dom';
import { useChildOverlay } from '../../lib/overlay';
import './ui.css';

export interface PopoverProps extends Omit<ComponentProps<'div'>, 'onClose' | 'ref'> {
  open: boolean;
  anchorRef: RefObject<HTMLElement | null>;
  onClose: () => boolean | void;
}

export function menuRows(panel: HTMLElement) {
  return Array.from(panel.querySelectorAll<HTMLButtonElement>(
    '[role="menuitem"],[role="menuitemradio"],[role="menuitemcheckbox"]',
  )).filter(row => !row.disabled && !row.hasAttribute('disabled') && row.getAttribute('aria-disabled') !== 'true');
}

// Tooltip 仅复用布局，不注册浮层。
export function AnchoredSurface({ anchor, ...props }: ComponentProps<'div'> & { anchor: HTMLElement }) {
  const panel = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    const node = panel.current!;
    function place() {
      const a = anchor.getBoundingClientRect();
      const { width, height } = node.getBoundingClientRect();
      const below = a.bottom + 4;
      const top = below + height > window.innerHeight - 8 && a.top > window.innerHeight - a.bottom
        ? a.top - height - 4 : below;
      node.style.left = Math.max(8, Math.min(a.left, window.innerWidth - width - 8)) + 'px';
      node.style.top = Math.max(8, Math.min(top, window.innerHeight - height - 8)) + 'px';
    }
    place();
    if (node.getAttribute('role') === 'menu') {
      const rows = menuRows(node);
      (rows.find(row => row.getAttribute('aria-checked') === 'true') ?? rows[0] ?? node).focus({ preventScroll: true });
    }
    const observer = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(place);
    observer?.observe(anchor);
    observer?.observe(node);
    window.addEventListener('resize', place);
    window.addEventListener('scroll', place, true);
    return () => {
      observer?.disconnect();
      window.removeEventListener('resize', place);
      window.removeEventListener('scroll', place, true);
    };
  }, [anchor]);
  return createPortal(<div {...props} ref={panel} />, anchor.closest('dialog') ?? anchor.ownerDocument.body);
}

export function Popover({ open, anchorRef, onClose, className = '', ...props }: PopoverProps) {
  const id = useId();
  const [anchor, setAnchor] = useState<HTMLElement | null>(null);
  useLayoutEffect(() => { setAnchor(open ? anchorRef.current : null); }, [open, anchorRef]);
  useChildOverlay(id, open && !!anchor, onClose, anchor);
  return open && anchor ? <AnchoredSurface anchor={anchor} role="dialog" tabIndex={-1}
    {...props} className={`ui-popover ${className}`} /> : null;
}
