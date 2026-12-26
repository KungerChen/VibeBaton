/** 同 Popover，子项为 menuitem / menuitemradio / menuitemcheckbox。上下循环、Home / End 跳转，Escape 关闭回焦。 */
import { menuRows, Popover, type PopoverProps } from './Popover';

export type MenuProps = Omit<PopoverProps, 'role'> & { 'aria-label': string };

export function Menu({ className = '', onKeyDown, ...props }: MenuProps) {
  return <Popover {...props} role="menu" className={`ui-menu ${className}`} onKeyDown={event => {
    onKeyDown?.(event);
    if (event.defaultPrevented || !['ArrowUp', 'ArrowDown', 'Home', 'End'].includes(event.key)) return;
    const rows = menuRows(event.currentTarget);
    if (!rows.length) return;
    event.preventDefault();
    const current = rows.indexOf(event.target as HTMLButtonElement);
    const next = event.key === 'Home' ? 0 : event.key === 'End' ? rows.length - 1
      : current + (event.key === 'ArrowUp' ? -1 : 1);
    rows[(next + rows.length) % rows.length].focus();
  }} />;
}
