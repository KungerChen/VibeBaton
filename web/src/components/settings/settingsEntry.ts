import type { Locale } from '../../i18n/messages';
import type { SettingsSection } from '../../lib/hashRoute';

/** One setting the user can look for: its name on screen and where it sits. */
export interface SettingsEntry {
  id: string;
  section: SettingsSection;
  query: Readonly<Record<string, string>>;
  label: Readonly<Record<Locale, string>>;
  where: Readonly<Record<Locale, string>>;
}

let picked: SettingsEntry | null = null;

/** Remember the chosen result, so the page it opens can point at that one row. */
export function pickSetting(entry: SettingsEntry): void {
  picked = entry;
}

/** The names of the row chosen under this location, handed out once. */
export function takePickedNames(locationId: string): readonly string[] {
  if (!picked || picked.id.slice(0, picked.id.lastIndexOf('.')) !== locationId) return [];
  const names = Object.values(picked.label);
  picked = null;
  return names;
}
