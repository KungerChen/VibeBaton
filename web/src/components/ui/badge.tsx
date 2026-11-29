import { cva, type VariantProps } from 'class-variance-authority';
import type { ComponentProps } from 'react';
import { cn } from '../../lib/utils';

export const badgeVariants = cva(
  'inline-flex items-center gap-1.5 whitespace-nowrap rounded-full border px-2 py-0.5 text-2xs font-semibold leading-tight transition-colors',
  {
    variants: {
      variant: {
        default: 'border-[var(--selected-border)] bg-[var(--selected-bg)] text-[var(--selected-fg)]',
        secondary: 'border-border bg-secondary text-secondary-foreground',
        outline: 'border-border-strong bg-transparent text-muted-foreground',
        progress: 'border-[var(--status-progress-border)] bg-[var(--status-progress-soft)] text-[var(--status-progress)]',
        passed: 'border-[var(--status-passed-border)] bg-[var(--status-passed-soft)] text-[var(--status-passed)]',
        waiting: 'border-[var(--status-waiting-border)] bg-[var(--status-waiting-soft)] text-[var(--status-waiting)]',
        failed: 'border-[var(--status-failed-border)] bg-[var(--status-failed-soft)] text-[var(--status-failed)]',
        idle: 'border-[var(--status-idle-border)] bg-[var(--status-idle-soft)] text-[var(--status-idle)]',
      },
    },
    defaultVariants: {
      variant: 'secondary',
    },
  },
);

export type BadgeProps = ComponentProps<'span'> & VariantProps<typeof badgeVariants>;

export function Badge({ className, variant, ...props }: BadgeProps) {
  return <span className={cn(badgeVariants({ variant }), className)} {...props} />;
}
