import { cva, type VariantProps } from 'class-variance-authority';
import type { ComponentProps } from 'react';
import { cn } from '../../lib/utils';

export const buttonVariants = cva(
  'inline-flex items-center justify-center gap-1.5 whitespace-nowrap rounded-lg text-sm font-medium transition-colors duration-150 ease-[var(--ease)] cursor-pointer disabled:pointer-events-none disabled:opacity-45 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-1 focus-visible:ring-offset-background [&_svg]:pointer-events-none [&_svg]:shrink-0',
  {
    variants: {
      variant: {
        default:
          'bg-primary text-primary-foreground shadow-xs hover:brightness-110 active:scale-[0.98]',
        secondary:
          'bg-secondary text-secondary-foreground border border-border hover:bg-[var(--panel-hover)] hover:text-text-strong',
        outline:
          'border border-border bg-card text-foreground shadow-xs hover:border-border-strong hover:bg-[var(--panel-hover)] hover:text-text-strong',
        ghost:
          'text-muted-foreground hover:bg-[var(--panel-hover)] hover:text-text-strong',
        destructive:
          'border border-[var(--status-failed-border)] bg-[var(--status-failed-soft)] text-[var(--status-failed)] hover:brightness-95',
        selected:
          'border border-[var(--selected-border)] bg-[var(--selected-bg)] text-[var(--selected-fg)] font-semibold',
      },
      size: {
        default: 'h-8 px-3 py-1.5',
        sm: 'h-7 rounded-md px-2.5 text-xs',
        xs: 'h-6 rounded-md px-2 text-xs',
        icon: 'h-8 w-8 p-0',
        'icon-sm': 'h-7 w-7 rounded-md p-0',
      },
    },
    defaultVariants: {
      variant: 'outline',
      size: 'default',
    },
  },
);

export type ButtonProps = ComponentProps<'button'> & VariantProps<typeof buttonVariants> & {
  primary?: boolean;
};

export function Button({
  className,
  variant,
  primary,
  size,
  type = 'button',
  ...props
}: ButtonProps) {
  const isPrimary = primary ?? variant === 'default';
  const visualVariant = variant === 'default' && !isPrimary ? 'outline' : variant;
  return (
    <button
      type={type}
      data-primary={isPrimary ? 'true' : undefined}
      className={cn(buttonVariants({ variant: visualVariant, size }), className)}
      {...props}
    />
  );
}
