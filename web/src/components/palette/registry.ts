import { MESSAGES, type Locale, type Messages } from '../../i18n/messages';
import type { Route, SettingsSection } from '../../lib/hashRoute';
import type { MotionPreference } from '../../lib/motion';
import type { Theme } from '../../theme';
import type { DockTab } from '../guided/BottomDock';

export const PALETTE_GROUP_ORDER = ['inbox', 'navigation', 'switches', 'runs', 'terms'] as const;
export type PaletteGroup = (typeof PALETTE_GROUP_ORDER)[number];

type PaletteText = Readonly<Record<Locale, string>>;
type CommandId = keyof Messages['palette']['commands'];
type RunRoute = Extract<Route, { view: 'run' }>;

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
  dockMounted: boolean;
  prefs: PalettePreferences;
}

export interface PaletteHandlers {
  navigate(route: Extract<Route, { view: 'blueprint' | 'run' | 'lab' }>): void;
  backToWorkbench(): void;
  openSettings(section: SettingsSection): void;
  openDockTab(tab: DockTab): void;
  openGlossary(): void;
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
  keywords: readonly string[];
  value?: PaletteText;
  shortcut?: string;
  run(): void;
}

interface PaletteCommandDef {
  id: CommandId;
  group: 'navigation' | 'switches';
  keywords: readonly string[];
  available(context: PaletteContext): boolean;
  value?(prefs: PalettePreferences): PaletteText;
  shortcut?: string;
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
    keywords: ['animation', 'reduced', '动画'],
    available: alwaysAvailable,
    value: ({ motion }) => settingsValue(motion),
    run: ({ prefs }, { setMotion }) => setMotion(prefs.motion === 'system' ? 'reduced' : 'system'),
  },
  {
    id: 'switch.typewriter',
    group: 'switches',
    keywords: ['typing', '打字效果'],
    available: alwaysAvailable,
    value: ({ typewriter }) => settingsValue(typewriter ? 'on' : 'off'),
    run: ({ prefs }, { setTypewriter }) => setTypewriter(!prefs.typewriter),
  },
];

export function buildPaletteCommands(context: PaletteContext, handlers: PaletteHandlers): PaletteCommand[] {
  return PALETTE_COMMAND_DEFS.filter((def) => def.available(context)).map((def) => ({
    id: def.id,
    group: def.group,
    keywords: def.keywords,
    label: { en: MESSAGES.en.palette.commands[def.id], zh: MESSAGES.zh.palette.commands[def.id] },
    value: def.value?.(context.prefs),
    shortcut: def.shortcut,
    run: () => def.run(context, handlers),
  }));
}
