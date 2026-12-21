/** 受控 value / onChange，options 的 value 唯一。Tab 进入选中或首个可用项，四向键循环选择。 */
import { useRef, type ReactNode } from 'react';
import './ui.css';

export interface SegmentedProps<T extends string> {
  'aria-label': string;
  options: readonly { value: T; label: ReactNode; disabled?: boolean }[];
  value: T;
  onChange: (value: T) => void;
  className?: string;
}

export function Segmented<T extends string>({ options, value, onChange, className = '', ...aria }: SegmentedProps<T>) {
  const group = useRef<HTMLDivElement>(null);
  const enabled = options.filter(item => !item.disabled);
  const stop = enabled.find(item => item.value === value) ?? enabled[0];
  return <div {...aria} ref={group} role="radiogroup" className={`ui-segmented ${className}`}>
    {options.map(item => <button key={item.value} type="button" role="radio"
      aria-checked={item.value === value} disabled={item.disabled} tabIndex={item === stop ? 0 : -1}
      onClick={() => onChange(item.value)}
      onKeyDown={event => {
        const step = event.key === 'ArrowLeft' || event.key === 'ArrowUp' ? -1
          : event.key === 'ArrowRight' || event.key === 'ArrowDown' ? 1 : 0;
        if (!step || item.disabled) return;
        event.preventDefault();
        const next = enabled[(enabled.indexOf(item) + step + enabled.length) % enabled.length];
        group.current?.querySelectorAll<HTMLButtonElement>('[role="radio"]')[options.indexOf(next)].focus();
        onChange(next.value);
      }}>{item.label}</button>)}
  </div>;
}
