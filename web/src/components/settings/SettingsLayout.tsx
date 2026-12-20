import { useId, type ReactNode } from 'react';
import { STUDIO_LOCATIONS } from '../../lib/locations.gen';
import { Switch, type SwitchProps } from '../ui/switch';
import { ScopeBadge } from './ScopeBadge';

/** Every routable settings sub-location, in registry order. */
export const LANDING_IDS = STUDIO_LOCATIONS
  .filter(({ id, route, kind }) => id.startsWith('settings.') && route !== null && kind !== 'page')
  .map(({ id }) => id);

/** The element a group landing scrolls to, e.g. settings.preferences.sound -> settings-sound. */
export function landingElementId(locationId: string): string {
  return 'settings-' + locationId.slice(locationId.lastIndexOf('.') + 1);
}

export interface SettingsGroupProps {
  title: ReactNode;
  /** Where these settings are stored; shown once for the whole group. */
  scope?: 'device' | 'project';
  /** One quiet line under the title, e.g. which file the group writes to. */
  note?: ReactNode;
  id?: string;
  /** True while the group's data is loading; a landing retries instead of settling. */
  loading?: boolean;
  children: ReactNode;
}

/** A titled card of setting rows: the one layout every settings section uses. */
export function SettingsGroup({ title, scope, note, id, loading, children }: SettingsGroupProps) {
  const titleId = useId();
  return (
    <section className="settings-group" id={id} data-settings-loading={loading ? 'true' : undefined} aria-labelledby={titleId}>
      <div className="settings-group__head">
        <h3 id={titleId}>{title}{scope && <ScopeBadge scope={scope} />}</h3>
        {note && <p className="settings-group__note">{note}</p>}
      </div>
      <div className="settings-card">{children}</div>
    </section>
  );
}

export interface SettingsRowProps {
  label: ReactNode;
  description?: ReactNode;
  /** Id of the control the label names; omit when the control labels itself. */
  htmlFor?: string;
  /** Puts the control under the text at full width, for wide controls such as tables or pickers. */
  stacked?: boolean;
  children?: ReactNode;
}

/** Name and one line of help on the left, the control on the right. */
export function SettingsRow({ label, description, htmlFor, stacked = false, children }: SettingsRowProps) {
  const descriptionId = useId();
  return (
    <div className="settings-item" data-stacked={stacked || undefined}>
      <div className="settings-item__text">
        {htmlFor
          ? <label className="settings-item__label" htmlFor={htmlFor}>{label}</label>
          : <span className="settings-item__label">{label}</span>}
        {description && <p id={descriptionId} className="settings-item__description">{description}</p>}
      </div>
      {children !== undefined && <div className="settings-item__control">{children}</div>}
    </div>
  );
}

export function SettingsSwitchRow({ label, description, ...props }: Pick<SettingsRowProps, 'label' | 'description'> & SwitchProps) {
  const id = useId();
  return (
    <SettingsRow label={<span id={id}>{label}</span>}
      description={description && <span id={`${id}-help`}>{description}</span>}>
      <Switch {...props} aria-labelledby={id} aria-describedby={description ? `${id}-help` : undefined} />
    </SettingsRow>
  );
}
