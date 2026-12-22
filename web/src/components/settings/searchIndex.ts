import { MESSAGES, type Locale } from '../../i18n/messages';
import type { SettingsSection } from '../../lib/hashRoute';
import { STUDIO_LOCATIONS } from '../../lib/locations.gen';
import { ASSISTANT_STRINGS } from '../assistant/strings';

/** One setting the user can look for: its name on screen and where it sits. */
export interface SettingsEntry {
  id: string;
  section: SettingsSection;
  query: Readonly<Record<string, string>>;
  label: Readonly<Record<Locale, string>>;
  where: Readonly<Record<Locale, string>>;
}

/** Names come from the same messages the settings pages show, so search never drifts from the screen. */
const NAMES: Readonly<Record<string, (locale: Locale) => readonly string[]>> = {
  'settings.preferences.appearance': (l) => { const s = MESSAGES[l].settings; return [s.theme, s.language, s.motion]; },
  'settings.preferences.expression': (l) => { const s = MESSAGES[l].settings.expression; return [s.title, s.tone.title, s.clarity.title, s.structure.title]; },
  'settings.preferences.sound': (l) => { const h = MESSAGES[l].header; return [h.soundTitle, h.soundVolumeLabel]; },
  'settings.preferences.reading': (l) => [MESSAGES[l].guided.brainstorm.typewriter, MESSAGES[l].settings.lens],
  'settings.providers.tools': (l) => [MESSAGES[l].guided.setup.aiTools, MESSAGES[l].guided.setup.syncModels],
  'settings.providers.credentials': (l) => [MESSAGES[l].credentials.title, ...Object.values(MESSAGES[l].credentials.keyLabels)],
  'settings.providers.scan': (l) => [MESSAGES[l].settings.cliScanCache.label, MESSAGES[l].settings.ptyQuota.label],
  'settings.assistant': (l) => { const s = ASSISTANT_STRINGS[l].settings; return [s.connection, s.showThinking, s.advanced, s.usage]; },
  'settings.assistant.persona': (l) => { const p = ASSISTANT_STRINGS[l].persona; return [p.title, p.name, p.avatar, p.personality]; },
  'settings.remote': (l) => { const r = MESSAGES[l].guided.remoteAccess; return [r.groupTitle, r.enableLabel, r.plaintextLanLabel, r.remoteFinalizeLabel]; },
  'settings.data.desktop': (l) => { const d = MESSAGES[l].settings.desktop; return [d.showConsoleLabel, d.restartLabel]; },
  'settings.data.cases': (l) => [MESSAGES[l].settings.cases],
  'settings.preferences.advanced': (l) => [MESSAGES[l].settings.regression.label],
  'settings.data.about': (l) => [MESSAGES[l].settings.version, MESSAGES[l].settings.workspace],
  'settings.project.run-policy': (l) => {
    const m = MESSAGES[l];
    return [m.projectDefaults.budget, m.unattended.title, m.unattended.confirmNodeBudget, m.unattended.useRecommended,
      m.approvalPolicy.projectTitle, m.guided.limits.title];
  },
  'settings.project.diagnosis': (l) => [MESSAGES[l].settings.layout.diagnosis],
  'settings.project.worktree-presets': (l) => { const w = MESSAGES[l].projectDefaults.worktreePresets; return [w.title, w.sharedDirsLabel, w.copyFilesLabel]; },
  'settings.project.roles': (l) => [MESSAGES[l].settings.layout.rolesAndModels],
  'settings.data.lineups': (l) => [MESSAGES[l].guided.setup.savedProfilesTitle, MESSAGES[l].settings.layout.autoTeam],
  'settings.data.pricing': (l) => [MESSAGES[l].settings.layout.pricing],
  'settings.notifications.permission': (l) => [MESSAGES[l].settings.layout.browserNotifications],
  'settings.notifications.engine-alerts': (l) => { const s = MESSAGES[l].settings; return [s.prefsEnabled, s.prefsDesktopToast, s.prefsTerminalBell]; },
  'settings.notifications.alert-events': (l) => { const s = MESSAGES[l].settings; return [s.prefsEvents, s.prefsWaitingHuman, s.prefsFinalGate, s.prefsFailed, s.prefsPaused]; },
  'settings.notifications.quiet-hours': (l) => { const s = MESSAGES[l].settings; return [s.quietHoursTitle, s.quietHoursTimezone]; },
  'settings.notifications.channels': (l) => [MESSAGES[l].settings.projectChannels],
};

export const SETTINGS_ENTRIES: readonly SettingsEntry[] = STUDIO_LOCATIONS.flatMap((location) => {
  const names = NAMES[location.id];
  if (!names) return [];
  const page = location.kind === 'page' ? location : STUDIO_LOCATIONS.find(({ id }) => id === location.parent)!;
  const [en, zh] = [names('en'), names('zh')];
  return en.map((label, index) => ({
    id: `${location.id}.${index}`,
    section: page.id.slice('settings.'.length) as SettingsSection,
    query: location.route?.query ?? {},
    label: { en: label, zh: zh[index] },
    where: { en: page.label_en, zh: page.label_zh },
  }));
});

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

export function searchSettings(query: string): SettingsEntry[] {
  const text = query.trim().toLowerCase();
  if (!text) return [];
  const rank = ({ label }: SettingsEntry) => {
    const names = [label.en.toLowerCase(), label.zh.toLowerCase()];
    return names.some((name) => name.startsWith(text)) ? 0 : names.some((name) => name.includes(text)) ? 1 : 2;
  };
  return SETTINGS_ENTRIES.map((entry) => [rank(entry), entry] as const).filter(([order]) => order < 2)
    .sort(([a], [b]) => a - b).map(([, entry]) => entry);
}
