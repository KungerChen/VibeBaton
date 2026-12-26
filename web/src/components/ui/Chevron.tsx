import { cn } from '../../lib/utils';
import './ui.css';

/** The arrow of a control that drops down (always open) or folds. */
export function Chevron({ open = true, className }: { open?: boolean; className?: string }) {
  return <span className={cn('chevron', className)} data-open={open} aria-hidden="true" />;
}
