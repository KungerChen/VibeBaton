/** 单个可透传 aria-describedby 的触发器，content 为纯文本，延迟单位毫秒。悬停或聚焦显示，Escape 立即隐藏，焦点不动。 */
import { cloneElement, useId, useLayoutEffect, useRef, useState, type ReactElement } from 'react';
import { AnchoredSurface } from './Popover';

export interface TooltipProps {
  children: ReactElement<{ 'aria-describedby'?: string }>;
  content: string;
  showDelay?: number;
  hideDelay?: number;
  disabled?: boolean;
}

export function Tooltip({ children, content, showDelay = 400, hideDelay = 100, disabled = false }: TooltipProps) {
  const id = useId();
  const anchor = useRef<HTMLSpanElement>(null);
  const [hover, setHover] = useState(false);
  const [focus, setFocus] = useState(false);
  const [visible, setVisible] = useState(false);
  if (disabled && visible) setVisible(false);
  const active = !disabled && (hover || focus);
  useLayoutEffect(() => {
    if (!active && !visible) return;
    const timer = setTimeout(() => setVisible(active), active ? showDelay : hideDelay);
    function escape(event: KeyboardEvent) {
      if (event.key !== 'Escape' || event.isComposing) return;
      clearTimeout(timer);
      if (visible) {
        event.preventDefault();
        event.stopPropagation();
      }
      setVisible(false);
      setHover(false);
      setFocus(false);
    }
    document.addEventListener('keydown', escape, true);
    return () => {
      clearTimeout(timer);
      document.removeEventListener('keydown', escape, true);
    };
  }, [active, visible, showDelay, hideDelay]);

  const description = [children.props['aria-describedby'], visible && id].filter(Boolean).join(' ');
  return <span className="ui-tooltip-trigger" ref={anchor}
    onMouseEnter={() => setHover(true)} onMouseLeave={() => setHover(false)}
    onFocus={() => setFocus(true)} onBlur={() => setFocus(false)}>
    {cloneElement(children, { 'aria-describedby': description || undefined })}
    {visible && anchor.current && <AnchoredSurface anchor={anchor.current} role="tooltip"
      className="ui-tooltip" id={id}>{content}</AnchoredSurface>}
  </span>;
}
