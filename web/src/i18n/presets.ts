import type { Locale } from './messages';

export const EN_TO_ZH_PRESET_TEXT: Record<string, string> = {
  // Preset names
  'Flagship 4-Tier Factory': '旗舰四层开发工厂',
  'Starter 2-Tier Flow': '极简入门双层流',
  'Solo Coder 3-Tier Flow': '个人开发三层流',
  'Review-Only Audit': '只读审计流水线',
  'Claude-Only 3-Tier Flow': 'Claude 专用三层工作流',
  'Codex-Only 3-Tier Flow': 'Codex 专用三层工作流',
  'DSH Bulk Factory': 'DSH 批量工厂',
  'Specialist Panel': '专家会诊协作',

  // Preset descriptions
  'Antigravity brainstorm & final sign-off -> Claude planning & milestone gate -> Codex critical execution & micro-review -> DSH parallel bulk execution. Built for commercial full-stack projects and overnight unattended runs.':
    'Antigravity 头脑风暴与验收 → Claude 规划与里程碑把关 → Codex 核心攻坚与逐项评审 → DSH 高并发批量执行，适合中大型商业级项目与通宵无人值守。',
  'Lowest-cost setup. One API or CLI runs planning, parallel coding, automated tests, and human preview sign-off.':
    '最低成本配置：单个 API 或 CLI 即可完成规划、并发编程、自动测试与人工预览验收。',
  'Claude plans tasks, DSH implements code, and Codex reviews changes before merging for final human sign-off.':
    'Claude 拆解任务，DSH 编写代码，Codex 评审，通过测试与评审后合并到分支，由用户最终验收。',
  'Read-only audit pipeline: runs automated tests and lint checks, followed by Codex security micro-review and Claude Opus architecture review. Never modifies code; hands findings to a human for final sign-off.':
    '只读审计流水线：自动运行测试与静态检查，由 Codex 做安全逐项评审、Claude Opus 做架构评审。全程只读、不改代码，评审结论交由用户最终确认。',
  'Claude Fable plans the work. Claude Opus implements and reviews changes before merging for human sign-off.':
    'Claude Fable 规划任务，Claude Opus 实现并审查变更。变更合并后由用户验收。',
  'Codex Astra plans tasks and reviews the changes implemented by Codex Sol. Tested and reviewed changes merge for human sign-off.':
    'Codex Astra 规划任务并审查 Codex Sol 实现的变更。通过测试与审查的变更合并后由用户验收。',
  'DSH plans batches and executes them across parallel workers. Automated tests check each batch before human sign-off.':
    'DSH 划分批次，再并行执行任务。自动测试逐批验证结果，再交由用户验收。',
  'A read-only specialist panel audits the RFC from three perspectives in parallel. A Claude Sonnet synthesizer merges their reports into one plan, isolated DSH workers implement it, and a mechanical gate plus AI review feed final human sign-off.':
    '只读专家组从三个视角并行审阅需求规格；Claude Sonnet 汇总各方报告形成统一方案，由隔离环境的 DSH 工作节点实现，再经机械门禁与 AI 评审后交由用户最终验收。',

  // flagship_4tier nodes
  'L0 Brainstorm (Antigravity)': 'L0 头脑风暴 (Antigravity)',
  'L1 Tactical Plan (Claude Fable)': 'L1 战术拆解 (Claude Fable)',
  'Tier Router': '任务分级分流',
  'L2 Critical Specialist (Codex Sol)': 'L2 核心攻坚 (Codex Sol)',
  'L3 Bulk Workers (DSH)': 'L3 并发批量 (DSH)',
  'Mechanical Gate (Lint/Test)': '机械门禁（测试/检查）',
  'L2 Micro Review (Codex Astra)': 'L2 逐项评审 (Codex Astra)',
  'Milestone Merge': '里程碑分支合并',
  'L1 Milestone Gate (Claude Opus)': 'L1 里程碑把关 (Claude Opus)',
  'L0 Final Sign-Off (Antigravity + User)': 'L0 最终验收 (Antigravity + 用户)',

  // starter_2tier nodes
  'Task Breakdown (Any Reasoning Model)': '方案拆解（任意推理模型）',
  'Parallel Worker (DSH)': '并发执行 (DSH)',
  'Automated Test Gate': '自动测试门禁',
  'Preview & Sign-Off': '预览并确认成果',

  // solo_coder_3tier nodes
  'Task Planning (Claude Fable)': '任务规划 (Claude Fable)',
  'Code Execution (DSH)': '代码实现 (DSH)',
  'Test Gate': '测试门禁',
  'Code Review (Codex Astra)': '代码评审 (Codex Astra)',
  'Branch Merge': '分支合并',
  'Human Sign-Off': '人工验收',

  // review_only_audit nodes
  'Audit Gate (Tests / Lint)': '审计门禁（测试/检查）',
  'Security Micro-Review (Codex Astra)': '安全逐项评审 (Codex Astra)',
  'Architecture Review (Claude Opus)': '架构评审 (Claude Opus)',
  'Human Audit Sign-Off': '人工审计确认',

  // claude_only_3tier nodes
  'Code Execution (Claude Opus)': '代码实现 (Claude Opus)',
  'Code Review (Claude Opus)': '代码评审 (Claude Opus)',

  // codex_only_3tier nodes
  'Task Planning (Codex Astra)': '任务规划 (Codex Astra)',
  'Code Execution (Codex Sol)': '代码实现 (Codex Sol)',

  // deepseek_bulk_factory nodes
  'Batch Planning (DSH)': '批次规划 (DSH)',
  'Parallel Batch Workers (DSH)': '并行批量执行 (DSH)',
  'Test Changes from DSH': '测试 DSH 生成的变更',
  'DSH Batch Sign-Off': '验收 DSH 批量任务',

  // OpenCode Go presets. Keep the DSH translations for recipes saved before the switch.
  'OpenCode Go Bulk Factory': 'OpenCode Go 批量工厂',
  'Antigravity brainstorm & final sign-off -> Claude planning & milestone gate -> Codex critical execution & micro-review -> OpenCode Go parallel bulk execution. Built for commercial full-stack projects and overnight unattended runs.':
    'Antigravity 头脑风暴与验收 → Claude 规划与里程碑把关 → Codex 核心攻坚与逐项评审 → OpenCode Go 高并发批量执行，适合中大型商业级项目与通宵无人值守。',
  'Claude plans tasks, OpenCode Go implements code, and Codex reviews changes before merging for final human sign-off.':
    'Claude 拆解任务，OpenCode Go 编写代码，Codex 评审，通过测试与评审后合并到分支，由用户最终验收。',
  'OpenCode Go plans batches and executes them across parallel workers. Automated tests check each batch before human sign-off.':
    'OpenCode Go 划分批次，再并行执行任务。自动测试逐批验证结果，再交由用户验收。',
  'A read-only specialist panel audits the RFC from three perspectives in parallel. A Claude Sonnet synthesizer merges their reports into one plan, isolated OpenCode Go workers implement it, and a mechanical gate plus AI review feed final human sign-off.':
    '只读专家组从三个视角并行审阅需求规格；Claude Sonnet 汇总各方报告形成统一方案，由隔离环境的 OpenCode Go 工作节点实现，再经机械门禁与 AI 评审后交由用户最终验收。',
  'L3 Bulk Workers (OpenCode Go)': 'L3 并发批量 (OpenCode Go)',
  'Parallel Worker (OpenCode Go)': '并发执行 (OpenCode Go)',
  'Code Execution (OpenCode Go)': '代码实现 (OpenCode Go)',
  'Batch Planning (OpenCode Go)': '批次规划 (OpenCode Go)',
  'Parallel Batch Workers (OpenCode Go)': '并行批量执行 (OpenCode Go)',
  'Test Changes from OpenCode Go': '测试 OpenCode Go 生成的变更',
  'OpenCode Go Batch Sign-Off': '验收 OpenCode Go 批量任务',
  'Repository-wide migrations with OpenCode Go': '使用 OpenCode Go 迁移整个仓库',
  'Bulk test generation with OpenCode Go': '使用 OpenCode Go 批量生成测试',

  // specialist_panel nodes
  'UX & Copy Specialist': '体验与文案专家',
  'Visual & Structure Specialist': '视觉与结构专家',
  'Source & Safety Specialist': '源码与安全专家',
  'Synthesizer': '方案汇总',
  'Isolated Workers': '隔离工作节点',
  'Mechanical Gate': '机械门禁',
  'AI Reviewer': 'AI 评审',
};

const ROLE_LABELS_EN: Record<string, string> = {
  brainstorm_and_final_gate: 'L0 Brainstorm & Final Gate',
  tactical_planner: 'L1 Tactical Planner',
  milestone_reviewer: 'L1 Milestone Reviewer',
  critical_executor: 'L2 Critical Executor',
  micro_orchestrator: 'L2 Micro Reviewer',
  bulk_worker: 'L3 Bulk Worker',
  specialist_reviewer: 'Panel Specialist',
  synthesizer: 'Panel Synthesizer',
};

const ROLE_LABELS_ZH: Record<string, string> = {
  brainstorm_and_final_gate: 'L0 头脑风暴与验收',
  tactical_planner: 'L1 战术规划',
  milestone_reviewer: 'L1 里程碑评审',
  critical_executor: 'L2 核心执行',
  micro_orchestrator: 'L2 逐项评审',
  bulk_worker: 'L3 并发批量执行',
  specialist_reviewer: '会诊专家',
  synthesizer: '会诊汇总',
};

const HANDLE_LABELS_ZH: Record<string, string> = {
  in: '输入',
  out: '输出',
  fix: '修复',
  dag: '任务图',
  rfc: '需求规格',
  critical: '核心',
  routine: '常规',
  pass: '通过',
  fail: '失败',
  minor_fix: '返修',
  escalate: '升级',
  approve: '批准',
  reject: '驳回',
};

export function translatePresetText(text: string, locale: Locale): string {
  // Older preset files and shared recipes can carry the previous wording.
  const canonical = text.replace(/\bDeepSeek\s+API\b/g, 'DSH');
  if (!Object.hasOwn(EN_TO_ZH_PRESET_TEXT, canonical)) return text;
  return locale === 'en' ? canonical : EN_TO_ZH_PRESET_TEXT[canonical];
}

export function translateRole(role: string, locale: Locale): string {
  const labels = locale === 'en' ? ROLE_LABELS_EN : ROLE_LABELS_ZH;
  return Object.hasOwn(labels, role) ? labels[role] : role;
}

/**
 * Display names for the built-in provider IDs, matching the CLI registry driver names shown in
 * Guided Workspace (src/vibebaton/cli_registry). HTTP providers say "API" to tell them apart from
 * the subscription CLIs. Stored and submitted values stay the provider IDs.
 */
const PROVIDER_DISPLAY_NAMES: Record<string, string> = {
  claude_sub: 'Claude Code',
  codex_sub: 'OpenAI Codex',
  gemini_sub: 'Gemini CLI',
  agy_sub: 'Antigravity CLI',
  opencode_cli: 'OpenCode CLI',
  dsh_account: 'DeepSeek Harness · DeepSeek Account',
  dsh_opencode: 'DeepSeek Harness · OpenCode Go',
  dsh_deepseek: 'DeepSeek Harness · DeepSeek',
  openai_http: 'OpenAI API',
  gemini_http: 'Gemini API',
  anthropic_http: 'Anthropic API',
  deepseek_http: 'DeepSeek API',
  opencode_http: 'OpenCode API',
};

const DYNAMIC_PROVIDER_DISPLAY_NAMES: Record<string, string> = {};

function escapeRegExp(value: string): string {
  return value.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
}

function buildProviderIdRegex(): RegExp {
  const keys = new Set([...Object.keys(PROVIDER_DISPLAY_NAMES), ...Object.keys(DYNAMIC_PROVIDER_DISPLAY_NAMES)]);
  const alternatives = [...keys].sort((a, b) => b.length - a.length).map(escapeRegExp);
  alternatives.push('dsh_[a-z0-9_]+');
  return new RegExp(`(?<![\\w./\\\\-])(?:${alternatives.join('|')})(?![\\w-])`, 'g');
}

let providerIdInText = buildProviderIdRegex();

let nameRequest = 0;
const nameOrder = new Map<string, number>();
export const beginProviderNames = () => ++nameRequest;

/** Register dynamic provider display names discovered on the server (e.g. local DSH channels). */
export function registerProviderDisplayNames(names?: Record<string, string> | null, order = beginProviderNames()): void {
  if (!names) return;
  let changed = false;
  for (const [key, label] of Object.entries(names)) {
    if (!key || typeof label !== 'string' || !label.trim() || order < (nameOrder.get(key) ?? 0)) continue;
    nameOrder.set(key, order);
    if (DYNAMIC_PROVIDER_DISPLAY_NAMES[key] !== label) {
      DYNAMIC_PROVIDER_DISPLAY_NAMES[key] = label;
      changed = true;
    }
  }
  if (changed) providerIdInText = buildProviderIdRegex();
}

export function formatProviderDisplay(provider: string): string {
  if (Object.hasOwn(DYNAMIC_PROVIDER_DISPLAY_NAMES, provider)) {
    return DYNAMIC_PROVIDER_DISPLAY_NAMES[provider];
  }
  if (Object.hasOwn(PROVIDER_DISPLAY_NAMES, provider)) {
    return PROVIDER_DISPLAY_NAMES[provider];
  }
  if (provider.startsWith('dsh_') && provider.length > 4) {
    return `DeepSeek Harness · ${provider.slice(4)}`;
  }
  return provider;
}

/** A tool and its model as the Guided drawers show them, for example "Claude Code / sonnet"; empty when neither is known. */
export function formatProviderModel(provider: string | null | undefined, model: string | null | undefined): string {
  return [provider ? formatProviderDisplay(provider) : '', model].filter(Boolean).join(' / ');
}

/** Replace whole built-in and DSH provider IDs inside server text (e.g. lineup notes) with display names. */
export function formatProviderIdsInText(text: string): string {
  return text.replace(providerIdInText, (provider) => formatProviderDisplay(provider));
}

export const DSH_GROUP_VALUE = '__dsh__';

export function isDshProvider(provider: string): boolean {
  return provider.startsWith('dsh_');
}

export function formatDshChannelLabel(provider: string, locale: Locale = 'en'): string {
  if (provider === 'dsh_account') return locale === 'zh' ? 'DeepSeek 官方账号' : 'DeepSeek Account';
  if (provider === 'dsh_deepseek') return locale === 'zh' ? 'DeepSeek 官方 API' : 'DeepSeek Official API';
  if (provider === 'dsh_opencode') return 'OpenCode Go';
  const dynamic = Object.hasOwn(DYNAMIC_PROVIDER_DISPLAY_NAMES, provider)
    ? DYNAMIC_PROVIDER_DISPLAY_NAMES[provider]
    : '';
  if (dynamic) {
    return dynamic.startsWith('DeepSeek Harness · ')
      ? dynamic.slice('DeepSeek Harness · '.length)
      : dynamic;
  }
  const builtin = Object.hasOwn(PROVIDER_DISPLAY_NAMES, provider)
    ? PROVIDER_DISPLAY_NAMES[provider]
    : '';
  if (builtin) {
    return builtin.startsWith('DeepSeek Harness · ')
      ? builtin.slice('DeepSeek Harness · '.length)
      : builtin;
  }
  return isDshProvider(provider) && provider.length > 4 ? provider.slice(4) : provider;
}

const DSH_CHANNEL_PRIORITY: Record<string, number> = {
  dsh_account: 0,
  dsh_deepseek: 1,
  dsh_opencode: 2,
};

export interface GroupedProviderSelect {
  toolOptions: { value: string; label: string }[];
  dshChannels: string[];
  selectedToolValue(currentProvider: string): string;
  resolveToolSelection(selectedValue: string, currentProvider: string): string;
}

/** Collapse all ``dsh_*`` channels into a single ``DeepSeek Harness`` option for provider pickers. */
export function groupProvidersForSelect(providers: readonly string[]): GroupedProviderSelect {
  const dshChannels = providers.filter(isDshProvider).sort((a, b) => {
    const pa = Object.hasOwn(DSH_CHANNEL_PRIORITY, a) ? DSH_CHANNEL_PRIORITY[a] : 99;
    const pb = Object.hasOwn(DSH_CHANNEL_PRIORITY, b) ? DSH_CHANNEL_PRIORITY[b] : 99;
    return pa - pb;
  });
  const toolOptions: { value: string; label: string }[] = [];
  let dshAdded = false;
  for (const provider of providers) {
    if (isDshProvider(provider)) {
      if (!dshAdded) {
        toolOptions.push({ value: DSH_GROUP_VALUE, label: 'DeepSeek Harness' });
        dshAdded = true;
      }
      continue;
    }
    toolOptions.push({ value: provider, label: formatProviderDisplay(provider) });
  }
  return {
    toolOptions,
    dshChannels,
    selectedToolValue(currentProvider: string): string {
      return isDshProvider(currentProvider) && dshChannels.length > 0 ? DSH_GROUP_VALUE : currentProvider;
    },
    resolveToolSelection(selectedValue: string, currentProvider: string): string {
      if (selectedValue !== DSH_GROUP_VALUE) return selectedValue;
      return isDshProvider(currentProvider) && dshChannels.includes(currentProvider)
        ? currentProvider
        : (dshChannels[0] ?? 'dsh_opencode');
    },
  };
}

export function translateHandle(handle: string, locale: Locale): string {
  if (locale === 'en') return handle;
  return Object.hasOwn(HANDLE_LABELS_ZH, handle) ? HANDLE_LABELS_ZH[handle] : handle;
}
