import { MESSAGES, type Locale } from '../../i18n/messages';
import type { SettingsSection } from '../../lib/hashRoute';
import { STUDIO_LOCATIONS } from '../../lib/locations.gen';
import { ASSISTANT_STRINGS } from '../assistant/strings';
import { SETTINGS_COPY } from './copy';
import type { SettingsEntry } from './settingsEntry';

/** Names come from the same messages the settings pages show, so search never drifts from the screen. */
const NAMES: Readonly<Record<string, (locale: Locale) => readonly string[]>> = {
  'settings.preferences.storage': (l) => { const s = SETTINGS_COPY[l].storage; return [s.project, s.data]; },
  'settings.preferences.sound': (l) => [MESSAGES[l].settings.language, MESSAGES[l].header.soundTitle],
  'settings.preferences.appearance': (l) => { const f = SETTINGS_COPY[l].fonts; return [MESSAGES[l].settings.theme, f.ui, f.code, f.size]; },
  'settings.appearance.motion': (l) => { const m = SETTINGS_COPY[l].motion; return [m.motion, m.typing]; },
  'settings.providers.tools': (l) => [SETTINGS_COPY[l].providers.connected, MESSAGES[l].guided.setup.syncModels],
  'settings.providers.credentials': (l) => { const p = SETTINGS_COPY[l].providers; return [p.available, p.custom, ...Object.values(MESSAGES[l].credentials.keyLabels)]; },
  'settings.assistant.model': (l) => [SETTINGS_COPY[l].model.label],
  'settings.assistant.persona': (l) => { const p = SETTINGS_COPY[l].persona; return [p.title, ASSISTANT_STRINGS[l].persona.name, p.style, ...Object.values(p.traits)]; },
  'settings.assistant': (l) => { const s = ASSISTANT_STRINGS[l].settings; const c = SETTINGS_COPY[l]; return [s.showThinking, c.model.advanced, c.usage.title]; },
  'settings.personalization.instructions': (l) => { const i = SETTINGS_COPY[l].instructions; return [i.title, i.callMe, i.about, i.text]; },
  'settings.preferences.expression': (l) => [SETTINGS_COPY[l].signoff.title],
  'settings.preferences.reading': (l) => [MESSAGES[l].settings.lens],
  'settings.personalization.memory': (l) => { const m = SETTINGS_COPY[l].memory; return [m.use, m.manage]; },
  'settings.project.roles': (l) => [MESSAGES[l].settings.layout.rolesAndModels],
  'settings.workflow.automatic': (l) => [SETTINGS_COPY[l].workflow.budget, MESSAGES[l].settings.layout.autoTeam],
  'settings.data.lineups': (l) => [MESSAGES[l].guided.setup.savedProfilesTitle],
  'settings.project.run-policy': (l) => {
    const m = MESSAGES[l];
    return [m.approvalPolicy.projectTitle, m.unattended.title, m.unattended.confirmNodeBudget, m.unattended.useRecommended];
  },
  'settings.workflow.limits': (l) => [MESSAGES[l].guided.limits.title],
  'settings.data.pricing': (l) => [MESSAGES[l].settings.layout.pricing],
  'settings.project.diagnosis': (l) => [MESSAGES[l].settings.layout.diagnosis],
  'settings.project.worktree-presets': (l) => { const w = MESSAGES[l].projectDefaults.worktreePresets; return [w.title, w.sharedDirsLabel, w.copyFilesLabel]; },
  'settings.notifications.alert-events': (l) => { const n = SETTINGS_COPY[l].notify; return [n.events, n.approval, n.ready, n.failed, n.paused]; },
  'settings.notifications.permission': (l) => { const n = SETTINGS_COPY[l].notify; return [n.browser, n.background]; },
  'settings.notifications.quiet-hours': (l) => [SETTINGS_COPY[l].notify.dndSwitch],
  'settings.remote': (l) => { const r = MESSAGES[l].guided.remoteAccess; return [r.groupTitle, r.enableLabel, r.plaintextLanLabel, r.remoteFinalizeLabel, r.remoteLaunchLabel]; },
  'settings.data.desktop': (l) => { const d = MESSAGES[l].settings.desktop; return [d.showConsoleLabel, d.restartLabel]; },
  'settings.data.cases': (l) => [MESSAGES[l].settings.cases],
  'settings.preferences.advanced': (l) => { const s = MESSAGES[l].settings; return [SETTINGS_COPY[l].experiments.title, s.cliScanCache.label, s.ptyQuota.label, s.regression.label]; },
  'settings.data.about': (l) => [MESSAGES[l].settings.version, MESSAGES[l].settings.workspace],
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
