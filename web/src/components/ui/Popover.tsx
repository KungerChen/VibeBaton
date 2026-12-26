/** open 受控，anchorRef 指向触发器，onClose 返回 false 可拒绝。Escape 由栈关闭顶层并回焦，点外面或触发器滚走也会关闭。 */
import { useEffect, useId, useLayoutEffect, useRef, useState, type ComponentProps, type RefObject } from 'react';
import { createPortal } from 'react-dom';
import { useChildOverlay } from '../../lib/overlay';
import './ui.css';

export interface PopoverProps extends Omit<ComponentProps<'div'>, 'onClose' | 'ref'> {
  open: boolean;
  anchorRef: RefObject<HTMLElement | null>;
  /** 点外面时带上那次点击，其余情况没有事件。 */
  onClose: (event?: Event) => boolean | void;
}

export function menuRows(panel: HTMLElement) {
  return Array.from(panel.querySelectorAll<HTMLButtonElement>(
    '[role="menuitem"],[role="menuitemradio"],[role="menuitemcheckbox"]',
  )).filter(row => !row.disabled && !row.hasAttribute('disabled') && row.getAttribute('aria-disabled') !== 'true');
}

/** 触发器滚出视口，或被滚动容器整个裁掉。 */
function outOfView(anchor: HTMLElement) {
  const a = anchor.getBoundingClientRect();
  let top = 0, bottom = window.innerHeight;
  for (let box = anchor.parentElement; box; box = box.parentElement) {
    const { overflowY, position } = getComputedStyle(box);
    if (overflowY !== 'visible') {
      const rect = box.getBoundingClientRect();
      top = Math.max(top, rect.top);
      bottom = Math.min(bottom, rect.bottom);
    }
    if (position === 'fixed') break;
  }
  return a.bottom <= top || a.top >= bottom;
}

// Tooltip 仅复用布局，不注册浮层，也不传 onLeave。
export function AnchoredSurface({ anchor, onLeave, ...props }: ComponentProps<'div'> & {
  anchor: HTMLElement;
  /** 点了外面，或触发器已滚出可见范围。 */
  onLeave?: PopoverProps['onClose'];
}) {
  const panel = useRef<HTMLDivElement>(null);
  const leave = useRef(onLeave);
  leave.current = onLeave;
  useEffect(() => {
    const outside = (event: Event) => {
      const target = event.target as Node | null;
      if (!anchor.contains?.(target) && !panel.current?.contains(target)) leave.current?.(event);
    };
    document.addEventListener?.('pointerdown', outside, true);
    return () => document.removeEventListener?.('pointerdown', outside, true);
  }, [anchor]);
  useLayoutEffect(() => {
    const node = panel.current;
    if (!node) return;
    // 朝向和高度在打开时定下来，之后内容变短，搜索框也停在原处。
    let above = false;
    let opened = 0;
    let most = 0;
    function place(event?: unknown) {
      if (!node || typeof anchor.getBoundingClientRect !== 'function' || typeof node.getBoundingClientRect !== 'function') return;
      const a = anchor.getBoundingClientRect();
      const view = window.visualViewport ?? { offsetLeft: 0, offsetTop: 0, width: window.innerWidth, height: window.innerHeight };
      const bottom = view.offsetTop + view.height;
      const { type, target } = (event ?? {}) as Partial<Event>;
      if (type === 'scroll' && leave.current && !node.contains(target as Node) && outOfView(anchor)) {
        leave.current();
        return;
      }
      const under = bottom - a.bottom - 12;
      // 触发按钮可能已被屏幕键盘盖住，向上展开时不能再贴着它。
      const line = Math.min(a.top, bottom);
      const over = line - view.offsetTop - 12;
      const full = Math.max(node.getBoundingClientRect().height, node.scrollHeight + node.offsetHeight - node.clientHeight || 0);
      opened ||= full;
      if (type || full > most) {
        most = Math.max(most, full);
        above = most > under && over > under;
      }
      if (leave.current) node.style.minHeight = above ? Math.min(opened, over) + 'px' : '';
      // 各弹层的 max-height 都引用它，自己更小的上限照样有效。
      node.style.setProperty('--room', Math.max(120, above ? over : under) + 'px');
      const { width, height } = node.getBoundingClientRect();
      node.style.left = Math.max(view.offsetLeft + 8, Math.min(a.left, view.offsetLeft + view.width - width - 8)) + 'px';
      node.style.top = (above ? Math.max(view.offsetTop + 8, line - height - 4) : a.bottom + 4) + 'px';
    }
    place();
    if (node.getAttribute?.('role') === 'menu') {
      const rows = menuRows(node);
      (rows.find(row => row.getAttribute('aria-checked') === 'true') ?? rows[0] ?? node).focus?.({ preventScroll: true });
    }
    const observer = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(place);
    observer?.observe(anchor);
    observer?.observe(node);
    if (typeof window !== 'undefined') {
      window.addEventListener('resize', place);
      window.addEventListener('scroll', place, true);
      // 手机弹出键盘只改变可视区，不触发 window 的 resize。
      window.visualViewport?.addEventListener('resize', place);
    }
    return () => {
      observer?.disconnect();
      if (typeof window !== 'undefined') {
        window.removeEventListener('resize', place);
        window.removeEventListener('scroll', place, true);
        window.visualViewport?.removeEventListener('resize', place);
      }
    };
  }, [anchor]);
  const host = (typeof anchor.closest === 'function' ? anchor.closest('dialog') : null)
    ?? anchor.ownerDocument?.body
    ?? (typeof document !== 'undefined' ? document.body : null);
  const surface = <div {...props} ref={panel} />;
  return host && host.nodeType === 1 && typeof host.appendChild === 'function'
    ? createPortal(surface, host)
    : surface;
}

export function Popover({ open, anchorRef, onClose, className = '', ...props }: PopoverProps) {
  const id = useId();
  const [anchor, setAnchor] = useState<HTMLElement | null>(null);
  useLayoutEffect(() => { setAnchor(open ? anchorRef.current : null); }, [open, anchorRef]);
  useChildOverlay(id, open && !!anchor, onClose, anchor);
  return open && anchor ? <AnchoredSurface anchor={anchor} onLeave={onClose} role="dialog" tabIndex={-1}
    {...props} className={`ui-popover ${className}`} /> : null;
}
