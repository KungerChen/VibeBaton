import { useEffect, useId, useRef, useState } from 'react';
import type { ActionDockProps } from '../types';
import { Button } from './button';
import { Popover } from './Popover';
import './ui.css';

export function ActionDock({ summary, secondaryActions, primary, primaryClassName, yieldPrimary }: ActionDockProps) {
  const anchorRef = useRef<HTMLButtonElement>(null);
  const reasonId = useId();
  const [expanded, setExpanded] = useState(false);
  const blocked = primary.reason != null;
  const showReason = blocked && !yieldPrimary;
  if (!showReason && expanded) setExpanded(false);
  useEffect(() => {
    if (!expanded || typeof document === 'undefined') return;
    const onPointerDown = (event: Event) => {
      const target = event.target as Element | null;
      if (!target) return;
      if (anchorRef.current?.contains?.(target)) return;
      if (target.closest?.('.action-dock__reason')) return;
      setExpanded(false);
    };
    document.addEventListener('pointerdown', onPointerDown, true);
    return () => document.removeEventListener('pointerdown', onPointerDown, true);
  }, [expanded, reasonId]);

  return (
    <div className="action-dock">
      <div className="action-dock__summary">{summary}</div>
      <div className="action-dock__secondary">{secondaryActions}</div>
      <Button ref={anchorRef} className={['action-dock__primary', primaryClassName].filter(Boolean).join(' ')} variant="default" primary={!yieldPrimary}
        disabled={primary.disabled} aria-busy={primary.disabled || undefined}
        aria-disabled={blocked || undefined} aria-haspopup={blocked ? 'dialog' : undefined}
        aria-expanded={blocked ? expanded : undefined} aria-controls={expanded ? reasonId : undefined}
        aria-describedby={expanded ? reasonId : undefined}
        onKeyDown={event => {
          if (!showReason || event.defaultPrevented || event.nativeEvent?.isComposing) return;
          if (event.key === 'Enter' || event.key === ' ') {
            event.preventDefault();
            setExpanded(true);
          }
        }}
        onClick={() => {
          if (showReason) setExpanded(value => !value);
          else if (!blocked && !primary.disabled) primary.onClick();
        }}>
        {primary.label}
      </Button>
      <Popover open={expanded} anchorRef={anchorRef} onClose={() => setExpanded(false)}
        id={reasonId} aria-label={primary.label} className="action-dock__reason">
        {primary.reason}
      </Popover>
    </div>
  );
}
