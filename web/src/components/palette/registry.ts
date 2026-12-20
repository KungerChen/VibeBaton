import { GLOSSARY_INDEX, searchGlossary, searchGlossaryBilingual, type GlossaryEntry } from '../../data/glossary';
import { MESSAGES, type Locale } from '../../i18n/messages';
import { decisionLocatorToRoute } from '../../lib/decisionLocator';
import type { Route, SettingsSection } from '../../lib/hashRoute';
import type { MotionPreference } from '../../lib/motion';
import type { Theme } from '../../theme';
import type { AttentionCategory, RunListItem } from '../../types/graph';
import type { DockTab } from '../guided/BottomDock';
import { assistantShortcutLabel } from '../assistant/shortcut';
import { stepFromRun } from '../guided/GuidedWorkbench';

export const PALETTE_LIST_CAP = 8;
export const PALETTE_GROUP_ORDER = ['inbox', 'navigation', 'switches', 'runs', 'terms'] as const;
export type PaletteGroup = (typeof PALETTE_GROUP_ORDER)[number];

type PaletteText = Readonly<Record<Locale, string>>;
const COMMAND_LABELS = {
  en: { ...MESSAGES.en.palette.commands, 'switch.assistant': 'Open/Close assistant' },
  zh: { ...MESSAGES.zh.palette.commands, 'switch.assistant': '打开/收起助手' },
};
type CommandId = keyof typeof COMMAND_LABELS.en;
type RunRoute = Extract<Route, { view: 'run' }>;

/** Registry location each palette command opens; dynamic destinations and non-navigation switches map to null. */
export const PALETTE_LOCATION_IDS: Record<CommandId, string | null> = {
  'nav.blueprint': 'page.blueprint',
  'nav.build': 'run.build',
  'nav.signoff': 'run.signoff',
  'nav.lab': 'page.lab',
  'nav.workbench': null,
  'settings.preferences': 'settings.preferences',
  'settings.notifications': 'settings.notifications',
  'settings.providers': 'settings.providers',
  'settings.assistant': 'settings.assistant',
  'settings.project': 'settings.project',
  'settings.data': 'settings.data',
  'dock.timeline': null,
  'dock.terminal': null,
  'dock.gates': null,
  'dock.relay': null,
  'nav.glossary': 'overlay.glossary',
  'nav.briefing': 'overlay.briefing',
  'switch.termLens': null,
  'switch.theme': null,
  'switch.language': null,
  'switch.sound': null,
  'switch.motion': null,
  'switch.typewriter': null,
  'switch.assistant': null,
};

export type PaletteRunItem = Pick<RunListItem, 'id' | 'status'>;
export interface PaletteInboxItem {
  id: string;
  run_id: string;
  kind: AttentionCategory;
  target: Pick<RunRoute, 'stage'>;
  decision_id?: string;
  policy_version?: number;
  workspaceKey?: string;
}

interface PalettePreferences {
  termLens: boolean;
  theme: Theme;
  locale: Locale;
  sound: boolean;
  motion: MotionPreference;
  typewriter: boolean;
}

export interface PaletteContext {
  serverConnected: boolean;
  inLab: boolean;
  followedRun: Pick<RunRoute, 'runId' | 'stage'> | null;
  shownRun?: Pick<RunRoute, 'runId' | 'stage'> | null;
  recentRuns?: readonly PaletteRunItem[];
  inboxItems?: readonly PaletteInboxItem[];
  dockMounted: boolean;
  prefs: PalettePreferences;
}

export interface PaletteHandlers {
  navigate(route: Extract<Route, { view: 'blueprint' | 'run' | 'lab' }>): void;
  backToWorkbench(): void;
  openSettings(section: SettingsSection): void;
  openDockTab(tab: DockTab): void;
  openGlossary(termId?: string): void;
  openBriefing(): void;
  toggleAssistant?(): void;
  setTermLens(on: boolean): void;
  setTheme(theme: Theme): void;
  setLocale(locale: Locale): void;
  setSound(on: boolean): void;
  setMotion(motion: MotionPreference): void;
  setTypewriter(on: boolean): void;
}

export interface PaletteCommand {
  id: string;
  group: PaletteGroup;
  label: PaletteText;
  mono?: boolean;
  description?: PaletteText;
  keywords: readonly string[];
  value?: PaletteText;
  shortcut?: string;
  run(): void;
}

interface PaletteCommandDef {
  id: CommandId;
  group: 'navigation' | 'switches';
  keywords: readonly string[];
  available(context: PaletteContext, handlers: PaletteHandlers): boolean;
  value?(prefs: PalettePreferences): PaletteText;
  shortcut?: string | (() => string);
  run(context: PaletteContext, handlers: PaletteHandlers): void;
}

const alwaysAvailable = () => true;

function runNavigation(stage: RunRoute['stage'], keywords: readonly string[]): PaletteCommandDef {
  return {
    id: `nav.${stage}`,
    group: 'navigation',
    keywords,
    available: ({ serverConnected, followedRun }) => serverConnected && followedRun?.stage === stage,
    run: ({ followedRun }, { navigate }) => {
      if (followedRun) navigate({ view: 'run', runId: followedRun.runId, stage });
    },
  };
}

function settingsCommand(section: SettingsSection, keywords: readonly string[]): PaletteCommandDef {
  return {
    id: `settings.${section}`,
    group: 'navigation',
    keywords,
    available: alwaysAvailable,
    run: (_, { openSettings }) => openSettings(section),
  };
}

function dockCommand(tab: DockTab, keywords: readonly string[]): PaletteCommandDef {
  return {
    id: `dock.${tab}`,
    group: 'navigation',
    keywords,
    available: ({ serverConnected, inLab, dockMounted }) => serverConnected && !inLab && dockMounted,
    run: (_, { openDockTab }) => openDockTab(tab),
  };
}

function settingsValue(key: 'on' | 'off' | Theme | MotionPreference): PaletteText {
  return { en: MESSAGES.en.settings[key], zh: MESSAGES.zh.settings[key] };
}

export const PALETTE_COMMAND_DEFS: readonly PaletteCommandDef[] = [
  {
    id: 'nav.blueprint',
    group: 'navigation',
    keywords: ['plan', 'design', '规划'],
    available: ({ followedRun }) => followedRun === null,
    run: (_, { navigate }) => navigate({ view: 'blueprint' }),
  },
  runNavigation('build', ['construction', 'execution', '构建']),
  runNavigation('signoff', ['sign off', 'review', 'verification', '验证']),
  {
    id: 'nav.lab',
    group: 'navigation',
    keywords: ['playback', 'sandbox', '演练场'],
    available: ({ inLab }) => !inLab,
    run: (_, { navigate }) => navigate({ view: 'lab' }),
  },
  {
    id: 'nav.workbench',
    group: 'navigation',
    keywords: ['return', 'workspace', '工作区'],
    available: ({ inLab }) => inLab,
    run: (_, { backToWorkbench }) => backToWorkbench(),
  },
  settingsCommand('preferences', ['personal', 'device', '设备']),
  settingsCommand('notifications', ['alerts', '提醒']),
  settingsCommand('providers', ['tools', 'models', '模型']),
  settingsCommand('assistant', ['assistant', 'persona', '助手', '人设']),
  settingsCommand('project', ['configuration', 'defaults', '默认配置']),
  settingsCommand('data', ['cases', 'storage', '存储']),
  dockCommand('timeline', ['events', 'history', '事件']),
  dockCommand('terminal', ['console', 'output', '输出']),
  dockCommand('gates', ['checks', 'receipts', '回执']),
  dockCommand('relay', ['handoff', 'swimlanes', '交接']),
  {
    id: 'nav.glossary',
    group: 'navigation',
    keywords: ['dictionary', 'terms', '词典'],
    available: alwaysAvailable,
    run: (_, { openGlossary }) => openGlossary(),
  },
  {
    id: 'nav.briefing',
    group: 'navigation',
    keywords: ['briefing', 'overnight', 'digest', 'since you left', '晨报', '离开期间'],
    available: ({ serverConnected }) => serverConnected,
    run: (_, { openBriefing }) => openBriefing(),
  },
  {
    id: 'switch.termLens',
    group: 'switches',
    keywords: ['terms', 'glossary', '术语标记'],
    available: alwaysAvailable,
    shortcut: 'Alt+T',
    value: ({ termLens }) => settingsValue(termLens ? 'on' : 'off'),
    run: ({ prefs }, { setTermLens }) => setTermLens(!prefs.termLens),
  },
  {
    id: 'switch.theme',
    group: 'switches',
    keywords: ['light', 'dark', '浅色', '深色'],
    available: alwaysAvailable,
    value: ({ theme }) => settingsValue(theme),
    run: ({ prefs }, { setTheme }) => setTheme(prefs.theme === 'dark' ? 'light' : 'dark'),
  },
  {
    id: 'switch.language',
    group: 'switches',
    keywords: ['english', 'chinese', '中文', '英文'],
    available: alwaysAvailable,
    value: ({ locale }) => {
      const name = locale === 'en' ? 'English' : '中文';
      return { en: name, zh: name };
    },
    run: ({ prefs }, { setLocale }) => setLocale(prefs.locale === 'en' ? 'zh' : 'en'),
  },
  {
    id: 'switch.sound',
    group: 'switches',
    keywords: ['audio', '音效'],
    available: alwaysAvailable,
    value: ({ sound }) => settingsValue(sound ? 'on' : 'off'),
    run: ({ prefs }, { setSound }) => setSound(!prefs.sound),
  },
  {
    id: 'switch.motion',
    group: 'switches',
    keywords: ['animation', 'reduced', 'full', '动画', '始终开启'],
    available: alwaysAvailable,
    value: ({ motion }) => settingsValue(motion),
    run: ({ prefs }, { setMotion }) => setMotion(prefs.motion === 'reduced' ? 'system' : 'reduced'),
  },
  {
    id: 'switch.typewriter',
    group: 'switches',
    keywords: ['typing', '打字效果'],
    available: alwaysAvailable,
    value: ({ typewriter }) => settingsValue(typewriter ? 'on' : 'off'),
    run: ({ prefs }, { setTypewriter }) => setTypewriter(!prefs.typewriter),
  },
  {
    id: 'switch.assistant',
    group: 'switches',
    keywords: ['chat', 'help', 'offline guide', '聊天', '离线向导'],
    available: (_, { toggleAssistant }) => toggleAssistant !== undefined,
    shortcut: assistantShortcutLabel,
    run: (_, { toggleAssistant }) => toggleAssistant?.(),
  },
];

export function buildPaletteCommands(context: PaletteContext, handlers: PaletteHandlers): PaletteCommand[] {
  const commands: PaletteCommand[] = PALETTE_COMMAND_DEFS.filter((def) => def.available(context, handlers)).map((def) => ({
    id: def.id,
    group: def.group,
    keywords: def.keywords,
    label: { en: COMMAND_LABELS.en[def.id], zh: COMMAND_LABELS.zh[def.id] },
    value: def.value?.(context.prefs),
    shortcut: typeof def.shortcut === 'function' ? def.shortcut() : def.shortcut,
    run: () => def.run(context, handlers),
  }));
  if (!context.serverConnected) return commands;

  for (const item of context.inboxItems ?? []) {
    const value = {
      en: MESSAGES.en.guided.inbox.kinds[item.kind] ?? item.kind,
      zh: MESSAGES.zh.guided.inbox.kinds[item.kind] ?? item.kind,
    };
    commands.push({
      id: `inbox.${item.id}`,
      group: 'inbox',
      label: { en: item.run_id, zh: item.run_id },
      mono: true,
      value,
      keywords: ['inbox', 'waiting', '待处理', item.kind, value.en, value.zh],
      run: () => handlers.navigate(
        item.decision_id && item.workspaceKey
          ? decisionLocatorToRoute({
            workspaceKey: item.workspaceKey,
            runId: item.run_id,
            decisionId: item.decision_id,
            policyVersion: item.policy_version,
          })
          : { view: 'run', runId: item.run_id, stage: item.target.stage },
      ),
    });
  }

  for (const run of context.recentRuns ?? []) {
    const stage = run.id === context.shownRun?.runId ? context.shownRun.stage
      : run.id === context.followedRun?.runId ? context.followedRun.stage
      : stepFromRun(run.status) === 'signoff' ? 'signoff' : 'build';
    const value = {
      en: MESSAGES.en.inspector.runStatuses[run.status] ?? run.status,
      zh: MESSAGES.zh.inspector.runStatuses[run.status] ?? run.status,
    };
    commands.push({
      id: `run.${run.id}`,
      group: 'runs',
      label: { en: run.id, zh: run.id },
      mono: true,
      value,
      keywords: ['run', 'runs', '运行', run.status, value.en, value.zh],
      run: () => handlers.navigate({ view: 'run', runId: run.id, stage }),
    });
  }
  return commands;
}

export function buildTermCommands(
  query: string,
  openTerm: (termId: string) => void,
  locale: Locale = 'en',
  loadedEntries?: readonly GlossaryEntry[] | null,
): PaletteCommand[] {
  if (!query.trim()) return [];
  if (loadedEntries) {
    return searchGlossaryBilingual(loadedEntries, query, locale).slice(0, PALETTE_LIST_CAP).map((entry) => ({
      id: `term.${entry.id}`,
      group: 'terms',
      label: { en: entry.term, zh: entry.term },
      description: { en: entry.oneLiner_en, zh: entry.oneLiner_zh },
      keywords: [entry.id, ...(entry.aliases ?? []), entry.oneLiner_en, entry.oneLiner_zh, entry.plainExplain_en, entry.plainExplain_zh],
      run: () => openTerm(entry.id),
    }));
  }
  return searchGlossary(GLOSSARY_INDEX, query).slice(0, PALETTE_LIST_CAP).map((entry) => ({
    id: `term.${entry.id}`,
    group: 'terms',
    label: { en: entry.term, zh: entry.term },
    keywords: [entry.id, ...(entry.aliases ?? [])],
    run: () => openTerm(entry.id),
  }));
}
