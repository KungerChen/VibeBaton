import type { ComponentProps } from 'react';
import { cn } from '../../lib/utils';

export interface SwitchProps extends Omit<ComponentProps<'button'>, 'onChange'> {
  checked: boolean;
  onCheckedChange(checked: boolean): void;
}

export function Switch({
  checked,
  onCheckedChange,
  className,
  disabled,
  ...props
}: SwitchProps) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={checked}
      disabled={disabled}
      onClick={() => onCheckedChange(!checked)}
      className={cn(
        'relative inline-flex h-5 w-9 shrink-0 cursor-pointer items-center rounded-full border p-0.5 transition-colors duration-150 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:cursor-not-allowed disabled:opacity-50',
        // 关闭时只画轮廓：禁用后变淡，也不会和「开着但禁用」看混。
        checked ? 'border-transparent bg-primary' : 'border-[var(--switch-off)] bg-transparent',
        className,
      )}
      {...props}
    >
      <span
        aria-hidden="true"
        className={cn(
          'pointer-events-none block rounded-full transition-transform duration-150',
          checked ? 'h-4 w-4 translate-x-4 bg-primary-foreground shadow-sm' : 'h-3 w-3 translate-x-0.5 bg-[var(--switch-off)]',
        )}
      />
    </button>
  );
}
