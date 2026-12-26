import { useId, type ReactNode } from 'react';
import { useI18n } from '../../i18n';
import {
  APPROVAL_GATES,
  APPROVAL_PRESETS,
  derivePreset,
  gatesForPreset,
  type ApprovalGate,
} from '../../policy/approvalPolicy';
import './ApprovalPolicyPicker.css';

export interface ApprovalPolicyPickerProps {
  gates: readonly ApprovalGate[];
  onChange(gates: ApprovalGate[]): void;
  scope: 'project' | 'run';
  disabled?: boolean;
  /** Shown after the title inside the legend, e.g. a scope badge. */
  titleAddon?: ReactNode;
  /** One line under the title saying what the choice controls. */
  description?: ReactNode;
}

const presets = Object.keys(APPROVAL_PRESETS) as (keyof typeof APPROVAL_PRESETS)[];

/** Controlled gate selection. The caller owns persistence and the primary action. */
export function ApprovalPolicyPicker({ gates, onChange, scope, disabled = false, titleAddon, description }: ApprovalPolicyPickerProps) {
  const { messages } = useI18n();
  const copy = messages.approvalPolicy;
  const id = useId();
  const selected = new Set(gates);
  const preset = derivePreset(selected);

  function changeGate(gate: Exclude<ApprovalGate, 'final_merge'>, checked: boolean) {
    const next = new Set(selected);
    if (checked) next.add(gate);
    else next.delete(gate);
    onChange(APPROVAL_GATES.filter((key) => key === 'final_merge' || next.has(key)));
  }

  return (
    <div className="approval-policy-picker">
      <fieldset
        className="approval-policy-picker__group"
        role="radiogroup"
        aria-labelledby={`${id}-label`}
        aria-describedby={description ? `${id}-description` : undefined}
        disabled={disabled}
      >
        <legend className="approval-policy-picker__legend" id={`${id}-label`}>
          {scope === 'project' ? copy.projectTitle : copy.runTitle}
          {titleAddon ? <> {titleAddon}</> : null}
        </legend>
        {description ? <p className="approval-policy-picker__description" id={`${id}-description`}>{description}</p> : null}
        <div className="approval-policy-picker__options">
          {presets.map((name) => (
            <label className="approval-policy-picker__option" key={name}>
              <input
                type="radio"
                name={`${id}-preset`}
                value={name}
                checked={preset === name}
                onChange={() => onChange(gatesForPreset(name))}
              />
              <span>{copy.presets[name]}</span>
              {name === 'smart_guard' && <span className="approval-policy-picker__badge">{copy.recommended}</span>}
            </label>
          ))}
        </div>
      </fieldset>
      <p className="approval-policy-picker__current" role="status">
        <span>{copy.currentPreset}</span>{' '}
        <strong>{copy.presets[preset]}</strong>
      </p>
      <details className="approval-policy-picker__details">
        <summary>
          {copy.gates}{' '}
          <span className="approval-policy-picker__count">{copy.gateCount(selected.size, APPROVAL_GATES.length)}</span>
        </summary>
        <fieldset className="approval-policy-picker__group" disabled={disabled}>
          <legend className="sr-only">{copy.gates}</legend>
          <div className="approval-policy-picker__options">
            {APPROVAL_GATES.map((gate) => {
              const locked = gate === 'final_merge';
              return (
                <label className="approval-policy-picker__option" key={gate}>
                  <input
                    type="checkbox"
                    value={gate}
                    checked={locked || selected.has(gate)}
                    disabled={locked}
                    onChange={locked ? undefined : (event) => changeGate(gate, event.currentTarget.checked)}
                  />
                  <span>{copy.kindLabels[gate]}</span>
                  {locked && <span className="approval-policy-picker__badge">{copy.required}</span>}
                </label>
              );
            })}
          </div>
        </fieldset>
      </details>
    </div>
  );
}
