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
    'Antigravity 头脑风暴与终审 → Claude 规划与里程碑把关 → Codex 核心攻坚与微审 → DSH 高并发批量执行，适合中大型商业级项目与通宵无人值守。',
  'Lowest-cost setup. One API or CLI runs planning, parallel coding, automated tests, and human preview sign-off.':
    '最低成本配置：单个 API 或 CLI 即可完成规划、并发编程、自动测试与人工预览验收。',
  'Claude plans tasks, DSH implements code, and Codex reviews changes before merging for final human sign-off.':
    'Claude 拆解任务，DSH 编写代码，Codex 审校，通过测试与审校后合入分支，由用户最终验收。',
  'Read-only audit pipeline: runs automated tests and lint checks, followed by Codex security micro-review and Claude Opus architecture review. Never modifies code; hands findings to a human for final sign-off.':
    '只读审计流水线：自动运行测试与静态检查，由 Codex 做安全微审、Claude Opus 做架构评审。全程只读、不改代码，审校结论交由用户最终确认。',
  'Claude Fable plans the work. Claude Opus implements and reviews changes before merging for human sign-off.':
    'Claude Fable 规划任务，Claude Opus 实现并审查变更。变更合入后由用户验收。',
  'Codex Astra plans tasks and reviews the changes implemented by Codex Sol. Tested and reviewed changes merge for human sign-off.':
    'Codex Astra 规划任务并审查 Codex Sol 实现的变更。通过测试与审查的变更合入后由用户验收。',
  'DSH plans batches and executes them across parallel workers. Automated tests check each batch before human sign-off.':
    'DSH 划分批次，再并行执行任务。自动测试逐批验证结果，再交由用户验收。',
  'A read-only specialist panel audits the RFC from three perspectives in parallel. A Claude Sonnet synthesizer merges their reports into one plan, isolated DSH workers implement it, and a mechanical gate plus AI review feed final human sign-off.':
    '只读专家组从三个视角并行审阅需求规格；Claude Sonnet 汇总各方报告形成统一方案，由隔离环境的 DSH 工作节点实现，再经机械门禁与 AI 审校后交由用户最终验收。',

  // flagship_4tier nodes
  'L0 Brainstorm (Antigravity)': 'L0 头脑风暴 (Antigravity)',
  'L1 Tactical Plan (Claude Fable)': 'L1 战术拆解 (Claude Fable)',
  'Tier Router': '任务分级分流',
  'L2 Critical Specialist (Codex Sol)': 'L2 核心攻坚 (Codex Sol)',
  'L3 Bulk Workers (DSH)': 'L3 并发批量 (DSH)',
  'Mechanical Gate (Lint/Test)': '机械门禁（测试/检查）',
  'L2 Micro Review (Codex Astra)': 'L2 微观审校 (Codex Astra)',
  'Milestone Merge': '里程碑分支合入',
  'L1 Milestone Gate (Claude Opus)': 'L1 里程碑把关 (Claude Opus)',
  'L0 Final Sign-Off (Antigravity + User)': 'L0 终审验收 (Antigravity + 用户)',

  // starter_2tier nodes
  'Task Breakdown (Any Reasoning Model)': '方案拆解（任意推理模型）',
  'Parallel Worker (DSH)': '并发执行 (DSH)',
  'Automated Test Gate': '自动测试门禁',
  'Preview & Sign-Off': '预览并确认成果',

  // solo_coder_3tier nodes
  'Task Planning (Claude Fable)': '任务规划 (Claude Fable)',
  'Code Execution (DSH)': '代码实现 (DSH)',
  'Test Gate': '测试门禁',
  'Code Review (Codex Astra)': '代码审校 (Codex Astra)',
  'Branch Merge': '分支合入',
  'Human Sign-Off': '人工验收',

  // review_only_audit nodes
  'Audit Gate (Tests / Lint)': '审计门禁（测试/检查）',
  'Security Micro-Review (Codex Astra)': '安全微审 (Codex Astra)',
  'Architecture Review (Claude Opus)': '架构评审 (Claude Opus)',
  'Human Audit Sign-Off': '人工审计确认',

  // claude_only_3tier nodes
  'Code Execution (Claude Opus)': '代码实现 (Claude Opus)',
  'Code Review (Claude Opus)': '代码审校 (Claude Opus)',

  // codex_only_3tier nodes
  'Task Planning (Codex Astra)': '任务规划 (Codex Astra)',
  'Code Execution (Codex Sol)': '代码实现 (Codex Sol)',

  // deepseek_bulk_factory nodes
  'Batch Planning (DSH)': '批次规划 (DSH)',
  'Parallel Batch Workers (DSH)': '并行批量执行 (DSH)',
  'Test Changes from DSH': '测试 DSH 生成的变更',
  'DSH Batch Sign-Off': '验收 DSH 批量任务',

  // specialist_panel nodes
  'UX & Copy Specialist': '体验与文案专家',
  'Visual & Structure Specialist': '视觉与结构专家',
  'Source & Safety Specialist': '源码与安全专家',
  'Synthesizer': '方案汇总',
  'Isolated Workers': '隔离工作节点',
  'Mechanical Gate': '机械门禁',
  'AI Reviewer': 'AI 审校',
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
  brainstorm_and_final_gate: 'L0 头脑风暴与终审',
  tactical_planner: 'L1 战术规划',
  milestone_reviewer: 'L1 里程碑审校',
  critical_executor: 'L2 核心执行',
  micro_orchestrator: 'L2 微观审校',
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
  if (locale === 'en') return ROLE_LABELS_EN[role] ?? role;
  return ROLE_LABELS_ZH[role] ?? role;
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
  dsh_opencode: 'DSH',
  dsh_deepseek: 'DSH',
  openai_http: 'OpenAI API',
  gemini_http: 'Gemini API',
  anthropic_http: 'Anthropic API',
  opencode_http: 'OpenCode API',
};

export function formatProviderDisplay(provider: string): string {
  return PROVIDER_DISPLAY_NAMES[provider] ?? provider;
}

/** A tool and its model as the Guided drawers show them, for example "Claude Code / sonnet"; empty when neither is known. */
export function formatProviderModel(provider: string | null | undefined, model: string | null | undefined): string {
  return [provider ? formatProviderDisplay(provider) : '', model].filter(Boolean).join(' / ');
}

const PROVIDER_ID_IN_TEXT = new RegExp(
  `(?<![\\w./\\\\-])(?:${Object.keys(PROVIDER_DISPLAY_NAMES).join('|')})(?![\\w-])`, 'g',
);

/** Replace whole built-in provider IDs inside server text (e.g. lineup notes) with display names. */
export function formatProviderIdsInText(text: string): string {
  return text.replace(PROVIDER_ID_IN_TEXT, (provider) => formatProviderDisplay(provider));
}

export function translateHandle(handle: string, locale: Locale): string {
  if (locale === 'en') return handle;
  return HANDLE_LABELS_ZH[handle] ?? handle;
}
