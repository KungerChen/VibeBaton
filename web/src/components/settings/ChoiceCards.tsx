import { useId } from 'react';

export interface ChoiceCardsProps<T extends string> {
  label: string;
  value: T;
  options: readonly { value: T; label: string; detail: string }[];
  disabled?: boolean;
  onChange(value: T): void;
}

/** One choice among a few that each need a line of explanation. */
export function ChoiceCards<T extends string>({ label, value, options, disabled, onChange }: ChoiceCardsProps<T>) {
  const name = useId();
  return <div className="settings-choices" role="radiogroup" aria-label={label}>
    {options.map((option) => <label key={option.value} className="settings-choices__option">
      <input type="radio" name={name} value={option.value} checked={option.value === value} disabled={disabled}
        onChange={() => onChange(option.value)} />
      <span>{option.label}<small>{option.detail}</small></span>
    </label>)}
  </div>;
}
