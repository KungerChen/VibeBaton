import { useId, type ReactNode } from 'react';
import { ScopeBadge } from './ScopeBadge';

/** Every routable settings sub-location, in registry order. */
export const LANDING_IDS = [
  'settings.preferences.expression',
  'settings.preferences.appearance',
  'settings.preferences.sound',
  'settings.preferences.reading',
  'settings.notifications.permission',
  'settings.notifications.channels',
  'settings.providers.scan',
  'settings.providers.credentials',
  'settings.providers.tools',
  'settings.assistant.persona',
  'settings.project.run-policy',
  'settings.project.roles',
  'settings.project.diagnosis',
  'settings.data.lineups',
  'settings.data.cases',
  'settings.data.session',
  'settings.data.about',
  'settings.data.pricing',
] as const;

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
