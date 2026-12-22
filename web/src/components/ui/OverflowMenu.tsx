/** 溢出菜单：label 同时作触发器名称、提示与菜单名称，className 加在触发器上。选中后先关闭菜单再调用 onSelect。 */
import { Ellipsis } from 'lucide-react';
import { useEffect, useRef, useState, type ReactNode } from 'react';
import { flushSync } from 'react-dom';
import { IconButton } from './IconButton';
import { Menu } from './Menu';
import { Tooltip } from './Tooltip';

export interface OverflowMenuItem {
  id: string;
  label: string;
  icon?: ReactNode;
  onSelect(): void;
}

export interface OverflowMenuProps {
  label: string;
  items: readonly OverflowMenuItem[];
  className?: string;
}

export function OverflowMenu({ label, items, className }: OverflowMenuProps) {
  const anchorRef = useRef<HTMLButtonElement>(null);
  const [open, setOpen] = useState(false);
  // 视口变宽清空 items 后，再变窄时不应自动弹开。
  if (open && !items.length) setOpen(false);
  // Popover 不处理外部点击；视口变宽使触发器隐藏时也应关闭菜单。
  useEffect(() => {
    if (!open) return;
    const outside = (event: Event) => {
      const target = event.target as Element | null;
      if (!anchorRef.current?.contains(target) && !target?.closest?.('.overflow-menu')) setOpen(false);
    };
    const checkVisible = () => {
      const rect = anchorRef.current?.getBoundingClientRect?.();
      if (rect && rect.width === 0 && rect.height === 0) {
        setOpen(false);
        const fallback = anchorRef.current?.closest?.('.header-bar__right')?.querySelector?.('button:not([data-overflow-trigger])') as HTMLElement | null;
        fallback?.focus?.({ preventScroll: true });
      }
    };
    document.addEventListener('pointerdown', outside, true);
    window.addEventListener('resize', checkVisible);
    const observer = typeof ResizeObserver !== 'undefined' && anchorRef.current ? new ResizeObserver(checkVisible) : null;
    if (observer && anchorRef.current) observer.observe(anchorRef.current);
    return () => {
      document.removeEventListener('pointerdown', outside, true);
      window.removeEventListener('resize', checkVisible);
      observer?.disconnect();
    };
  }, [open]);

  if (!items.length) return null;
  return <>
    <Tooltip content={label} disabled={open}>
      <IconButton ref={anchorRef} variant="ghost" size="icon-sm" className={className} aria-label={label}
        aria-haspopup="menu" aria-expanded={open} data-overflow-trigger="true" onClick={() => setOpen(value => !value)}>
        <Ellipsis size={16} aria-hidden="true" />
      </IconButton>
    </Tooltip>
    <Menu open={open} anchorRef={anchorRef} onClose={() => setOpen(false)} aria-label={label} className="overflow-menu">
      {items.map(item => <button key={item.id} type="button" role="menuitem"
        className="flex cursor-pointer items-center gap-2 text-left text-sm" onClick={() => {
          // 同步卸载菜单并注销浮层，onSelect 打开的抽屉或弹窗才能独占浮层栈。
          flushSync(() => setOpen(false));
          // 浮层栈的回焦排在微任务里，晚于新弹层登记 opener，这里先同步回焦。
          anchorRef.current?.focus({ preventScroll: true });
          item.onSelect();
        }}>
        {item.icon}{item.label}
      </button>)}
    </Menu>
  </>;
}
