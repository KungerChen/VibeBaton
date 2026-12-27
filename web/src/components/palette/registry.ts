import { GLOSSARY_INDEX, searchGlossary, searchGlossaryBilingual, type GlossaryEntry } from '../../data/glossary';
import { MESSAGES, type Locale } from '../../i18n/messages';
import { decisionLocatorToRoute } from '../../lib/decisionLocator';
import type { Route, SettingsSection } from '../../lib/hashRoute';
import type { AttentionCategory, LiveRunSnapshot, RunListItem } from '../../types/graph';
import type { DockTab } from '../guided/BottomDock';
import { assistantShortcutLabel } from '../assistant/shortcut';
import { landingStageForRun } from '../guided/GuidedWorkbench';
import { pickSetting, type SettingsEntry } from '../settings/settingsEntry';

export const PALETTE_LIST_CAP = 8;
export const PALETTE_GROUP_ORDER = ['inbox', 'navigation', 'settings', 'switches', 'tasks', 'runs', 'terms'] as const;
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
  'settings.appearance': 'settings.appearance',
  'settings.personalization': 'settings.personalization',
  'settings.data': 'settings.data',
  'settings.remote': 'settings.remote',
  'settings.workflow': 'settings.workflow',
  'dock.timeline': null,
  'dock.terminal': null,
  'dock.gates': null,
  'dock.relay': null,
  'nav.glossary': 'overlay.glossary',
  'nav.briefing': 'overlay.briefing',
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

export interface PaletteContext {
  serverConnected: boolean;
  inLab: boolean;
  followedRun: Pick<RunRoute, 'runId' | 'stage'> | null;
  shownRun?: Pick<RunRoute, 'runId' | 'stage'> | null;
  recentRuns?: readonly PaletteRunItem[];
  inboxItems?: readonly PaletteInboxItem[];
  dockMounted: boolean;
  /** Single settings, once their index has loaded. */
  settings?: readonly SettingsEntry[];
}

/** The run on screen, passed only once its snapshot is ready. */
export interface PaletteTasks {
  route: RunRoute;
  snapshot: Pick<LiveRunSnapshot, 'run' | 'tasks'>;
  navigate(route: RunRoute): void;
}

export interface PaletteHandlers {
  navigate(route: Extract<Route, { view: 'blueprint' | 'run' | 'lab' }>): void;
  backToWorkbench(): void;
  openSettings(section: SettingsSection, query?: Readonly<Record<string, string>>): void;
  openDockTab(tab: DockTab): void;
  openGlossary(termId?: string): void;
  openBriefing(): void;
  toggleAssistant?(): void;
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
  shortcut?: string | (() => string);
  run(context: PaletteContext, handlers: PaletteHandlers): void;
}

const alwaysAvailable = () => true;

function statusText(status: string): PaletteText {
  return { en: MESSAGES.en.inspector.runStatuses[status] ?? status, zh: MESSAGES.zh.inspector.runStatuses[status] ?? status };
}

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
  settingsCommand('preferences', ['general', 'language', '偏好', '语言']),
  settingsCommand('notifications', ['alerts', '提醒']),
  settingsCommand('providers', ['tools', 'keys', 'models', '供应商', '密钥', '模型']),
  settingsCommand('assistant', ['assistant', 'persona', '助手', '人设']),
  settingsCommand('appearance', ['theme', 'font', '主题', '字体']),
  settingsCommand('personalization', ['memory', 'instructions', '记忆', '指令']),
  settingsCommand('data', ['cases', 'version', 'experiments', '案例', '版本', '实验']),
  settingsCommand('remote', ['mobile', 'pairing', 'LAN', '配对', '局域网']),
  settingsCommand('workflow', ['lineup', 'pricing', 'approvals', 'limits', '阵容', '角色', '审批', '单价']),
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
    shortcut: typeof def.shortcut === 'function' ? def.shortcut() : def.shortcut,
    run: () => def.run(context, handlers),
  }));
  for (const entry of context.settings ?? []) {
    commands.push({
      id: `setting.${entry.id}`,
      group: 'settings',
      label: entry.label,
      value: entry.where,
      keywords: [],
      run: () => { pickSetting(entry); handlers.openSettings(entry.section, entry.query); },
    });
  }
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
      : landingStageForRun(run.status) ?? 'build';
    const value = statusText(run.status);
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

export function buildTaskCommands(query: string, tasks?: PaletteTasks | null): PaletteCommand[] {
  if (!tasks || !query.trim()) return [];
  const { route: { runId, workspaceKey, workspacePath }, snapshot: { run, tasks: rows }, navigate } = tasks;
  // The run's status decides where a task opens: a paused run can still show a Sign-Off address.
  const stage = landingStageForRun(run?.status);
  if (run?.id !== runId || !stage) return [];
  return rows.flatMap(({ id, title, status }): PaletteCommand[] => {
    if (typeof id !== 'string' || !id.trim()) return [];
    const name = typeof title === 'string' ? title.trim() : '';
    const rawStatus = typeof status === 'string' && status ? status : 'UNKNOWN';
    const value = statusText(rawStatus);
    return [{
      // Names the run too, so a choice made while the panel loads cannot open another run's task.
      id: `task.${workspaceKey ?? ''}/${runId}/${id}`,
      group: 'tasks',
      label: { en: id, zh: id },
      mono: true,
      description: name ? { en: name, zh: name } : undefined,
      value,
      keywords: [name, rawStatus, value.en, value.zh],
      run: () => navigate({
        view: 'run', runId, stage, workspaceKey, workspacePath, location: `run.${stage}.task`, params: { task: id },
      }),
    }];
  });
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
