import { translateRole } from '../../i18n/presets';
import type { Locale } from '../../i18n/messages';

type Field = 'task' | 'note' | 'criterion';
type Pair = readonly [en: string, zh: string];

// Reusable engineering phrases. Match whole clauses before extracting topics so that
// qualifications such as "no data loss" and "would overwrite" keep their meaning.
const phrases: Pair[] = [
  ['opening a pre-existing sqlite database without the new columns migrates it additively with no data loss', '打开缺少新列的旧数据库时会自动补齐列并保留原有数据'],
  ['running the migration twice is a no-op', '重复执行迁移不会再次改动数据'],
  ['additive runs schema', '兼容旧数据的运行记录结构'], ['superseded status', '由后续运行接替的状态'],
  ['git_ops signatures', '版本管理函数签名'], ['test harness', '测试框架'], ['golden test', '基准测试'],
  ['sha resolution', '提交标识解析'], ['branch-at-sha', '从指定提交创建分支'],
  ['drift detection', '基准变化检测'], ['isolated re-integration', '在隔离工作区重新整合'], ['revert/reset', '撤销与重置'],
  ['per-run rfc snapshot', '为每次运行保存蓝图快照'], ['sha recording', '记录提交标识'],
  ['single active run', '同一时间仅允许一次运行'], ['superseded guards', '拦截已被接替的运行'], ['safe stop', '安全停止'],
  ['idempotent launch', '避免重复启动'], ['revision', '蓝图修订'], ['approve-and-merge with drift check', '核对基准后批准合并'],
  ['rollback', '回退'], ['stop-and-replan', '停止并重新规划'], ['legacy database migration matrix', '旧版数据库在不同配置下的迁移'],
  ['git rollback and drift matrix', '分支回退及基准变化的多种组合'], ['run-scoped rfc snapshot immutability', '每次运行的蓝图快照均保持原样'],
  ['superseded and stale-tab api rejection matrix', '接口拒绝已被接替的运行和过期页面请求的各种情形'],
  ['a->b->c lineage end-to-end across db, git_ops, engine and web api', '贯通数据库、版本管理、执行引擎和网页接口，验证连续三代运行的溯源关系'],
  ['guided session store', '引导会话存储'], ['guide size field', '引导流程的规模字段'], ['recommend_workflow interface', '工作流推荐接口'],
  ['rfc draft injection', '向讨论提供蓝图草稿'], ['responding model', '标明实际回应的模型'],
  ['offline-overwrite guard', '防止离线结果覆盖已有草稿'], ['revision fast-track', '修订快捷流程'],
  ['deterministic recommend_workflow with provider readiness and panel synthesizer preflight', '按固定规则推荐工作流，并在启动前检查服务与综合模型是否就绪'],
  ['guide block size parsing table', '引导内容中各类规模值的解析'], ['guided session persistence edge cases', '引导会话存储的边界情形'],
  ['recommend_workflow size x readiness matrix', '不同规模与就绪状态下的工作流推荐'],
  ['session endpoints', '会话接口'], ['brainstorm api additions', '新增的蓝图讨论接口'],
  ['recommendation and launch preflight in web_server', '网页服务中的工作流推荐与启动检查'],
  ['api client types', '接口客户端类型'], ['full bilingual copy', '完整的双语文案'], ['session hook', '会话状态管理'],
  ['golden example component', '基准示例组件'], ['clisummarybar (compact cli readiness summary)', '精简的命令行工具就绪摘要'],
  ['installconfirmpopover (inline command confirmation)', '在当前位置确认安装命令的弹窗'],
  ['l0modelswitcher (top-bar model selector)', '顶栏模型选择器'], ['workflowswitchpill (iteration 2+ recommendation change hint)', '从第二轮开始提示工作流推荐变化'],
  ['lineagesummary (a/b/c commit lineage display)', '展示三代提交关系的溯源摘要'],
  ['streamlined guidedsetupstep (no role table, collapsible cli summary, install popover, sign-in highlight, focus rescan)', '精简工作区设置，移除角色表，支持折叠工具摘要、确认安装、突出登录入口并在窗口重新聚焦时扫描'],
  ['guidedbrainstormstep with l0 switcher, offline-guard retry, revision fast-track, launch bar and lineup drawer', '在蓝图讨论页切换模型、重试离线请求、快速修订、启动运行并查看团队阵容'],
  ['non-blocking human-gate drawer, failed banner and safe stop & replan in guidedworkbench', '在施工页通过侧栏处理人工审批，显示失败提示并支持安全停止与重新规划'],
  ['sha-aware sign-off, request changes revision and undo/rollback in guidedsignoffpanel', '按提交标识验收，支持提出修订、撤销与回退'],
  ['4-stage loop wiring', '串联四个引导阶段'], ['session restore', '恢复会话'], ['exports', '模块导出'],
  ['i18n parity', '双语文案一致性'], ['end-to-end loop test', '全流程测试'], ['log entry', '施工日志'],
  ['fix the missing theme transition in settings and the height of the pricing table', '修复设置里主题切换无动效与价格表高度'],
  ['fix the theme transition and adjust the height of the pricing table', '修复主题切换动画并调整价格表高度'],
  ['show formatted terminal output below the sign-off panel', '验收下方终端输出按排版显示'],
  ['keyboard navigation', '键盘导航'], ['the pricing table supports keyboard navigation', '价格表支持键盘导航'],
  ['json data', '结构化数据'], ['json', '结构化数据'], ['sql', '数据库查询'], ['css', '界面样式'],
  ['database migration', '数据库迁移'], ['keyboard shortcut', '键盘快捷键'], ['theme transition', '主题切换动画'],
  ['pricing table', '价格表'], ['terminal output', '终端输出'], ['offline mode', '离线模式'], ['file path', '文件路径'],
  ['error handling', '错误处理'], ['unit tests', '单元测试'], ['test coverage', '测试覆盖'], ['user interface', '用户界面'],
  ['request validation', '请求校验'], ['integration tests', '集成测试'], ['test fixtures', '测试样例'],
  ['session persistence', '会话持久化'], ['database', '数据库'], ['schema', '数据结构'], ['migration', '迁移'],
  ['lineage', '运行溯源'], ['workflow', '工作流'], ['recommendation', '推荐规则'], ['readiness', '就绪状态'],
  ['session', '会话'], ['snapshot', '快照'], ['branch', '分支'], ['commit', '提交'], ['merge', '合并'],
  ['tests', '测试'], ['blueprint', '蓝图'], ['search', '搜索'], ['settings', '设置'], ['layout', '排版'],
  ['theme', '主题'], ['terminal', '终端'], ['output', '输出'], ['authentication', '身份验证'],
  ['engine', '执行引擎'], ['web api', '网页接口'], ['api', '接口'], ['rfc', '蓝图'], ['cli', '命令行工具'],
];

const scopes: Pair[] = [
  ['routine tests', '常规测试'], ['integration', '集成验证'], ['lineage contract', '运行溯源契约'],
  ['git_ops lineage primitives', '版本溯源操作'], ['engine run lifecycle', '引擎运行生命周期'],
  ['web api', '网页接口'], ['contract', '接口约定'], ['brainstorm hardening', '强化蓝图讨论'],
  ['frontend contract', '前端接口约定'], ['leaf component', '界面组件'],
];

const verbs: [RegExp, string, string][] = [
  [/^add(?:ed)?\b|^新增|^添加/i, 'Add', '添加'], [/^implement(?:ed)?\b|^实现/i, 'Implement', '实现'],
  [/^fix(?:ed)?\b|^修复/i, 'Fix', '修复'], [/^updat(?:e|ed)\b|^更新/i, 'Update', '更新'],
  [/^verif(?:y|ied)\b|^验证/i, 'Verify', '验证'], [/^support(?:ed)?\b|^支持/i, 'Support', '支持'],
  [/^refactor(?:ed)?\b|^重构/i, 'Refactor', '重构'], [/^remov(?:e|ed)\b|^移除|^删除/i, 'Remove', '移除'],
  [/^migrat(?:e|ed)\b|^迁移/i, 'Migrate', '迁移'], [/^wir(?:e|ed)\b|^接入/i, 'Connect', '接入'],
  [/^surfac(?:e|ed)\b|^展示/i, 'Display', '展示'], [/^record(?:ed)?\b|^记录/i, 'Record', '记录'],
  [/^ensur(?:e|ed)\b|^确保/i, 'Ensure', '确保'],
];

const han = /\p{Script=Han}/u;
const latin = /\p{Script=Latin}/u;
const normalize = (s: string) => s.trim().replace(/^[`'"]+|[。.!！`'"]+$/g, '').toLowerCase();
const english = new Map(phrases.map(([en, zh]) => [en, zh]));
const chinese = new Map(phrases.map(([en, zh]) => [zh, en]));
const capitalize = (s: string) => s[0].toUpperCase() + s.slice(1);

function joinWords(words: string[], locale: Locale): string {
  if (locale === 'zh') return words.join('、');
  return words.length < 2 ? words.join('') : words.slice(0, -1).join(', ') + ' and ' + words.at(-1);
}

function rewriteClause(value: string, locale: Locale): string | undefined {
  const s = normalize(value);
  const dictionary = locale === 'zh' ? english : chinese;
  const whole = dictionary.get(s);
  if (whole) return locale === 'en' ? capitalize(whole) : whole;
  const action = verbs.find(([pattern]) => pattern.test(s));
  const list = (action ? s.replace(action[0], '') : s).trim()
    .split(/[,;，；、]/);
  function lookup(word: string) { return dictionary.get(word.trim().replace(/^(the|a|an) /, '')); }
  const objects = list.flatMap(part => lookup(part) ?? part.split(/\s+and\s+|以及|与|和/).map(lookup));
  if (!objects.length || !objects.every((word): word is string => Boolean(word))) return;
  const text = joinWords(objects, locale);
  return action ? (locale === 'zh' ? action[2] + text : action[1] + ' ' + text) : locale === 'en' ? capitalize(text) : text;
}

function scopeLabel(value: string): string | undefined {
  const prefix = normalize(value).replace(/^m\d+\s+/, '');
  const step = /^step (\d+)$/.exec(prefix);
  if (step) return '第' + step[1] + '步';
  return scopes.find(([en]) => prefix === en)?.[1] ?? (/^engine\b/.test(prefix) ? '执行引擎' : undefined);
}

// For open-ended prose, name the topics the author mentioned. Topic descriptions
// deliberately do not infer the outcome of a task, a check or a negated claim.
function topics(value: string, locale: Locale): string[] {
  let remaining = normalize(value);
  const matches: string[] = [];
  for (const [en, zh] of phrases) {
    const needle = locale === 'zh' ? en : zh;
    const at = remaining.indexOf(needle);
    if (at < 0 || (locale === 'zh' && (/[a-z]/.test(remaining[at - 1] ?? '') || /[a-z]/.test(remaining[at + needle.length] ?? '')))) continue;
    matches.push(locale === 'zh' ? zh : en);
    remaining = remaining.replaceAll(needle, ' ');
    if (matches.length === 4) break;
  }
  return [...new Set(matches)];
}

const fileTopics: [RegExp, Pair][] = [
  [/(?:^|[/\\])(?:test[s_]|[^/\\]+\.test\.)/i, ['automated tests', '自动化测试']],
  [/\.(?:css|scss|tsx|vue)$/i, ['the user interface', '界面呈现']],
  [/\.(?:md|rst)$/i, ['the documentation', '项目文档']],
  [/\.(?:sql|sqlite)$/i, ['database storage', '数据库存储']],
  [/\.(?:toml|ya?ml|json)$/i, ['project configuration', '项目配置']],
  [/\.(?:py|ts|js|go|rs)$/i, ['application logic', '程序逻辑']],
];

export function isCrossLanguage(value: string, locale: Locale): boolean {
  return (locale === 'zh' ? latin : han).test(value);
}

export function engineeringText(value: string, locale: Locale, field: Field, files: readonly string[] = [], role?: string): string {
  const raw = value.trim();
  if (!raw || !isCrossLanguage(raw, locale)) return raw;
  const prefix = locale === 'zh' ? /^([^:：]{1,45})[:：]\s*(.+)$/s.exec(raw) : null;
  const scope = prefix && scopeLabel(prefix[1]);
  const body = scope && prefix ? prefix[2] : raw;
  const translated = rewriteClause(body, locale) ?? (() => {
    const clauses = body.split(/\s*;\s*|，(?=重复)|；/);
    if (clauses.length < 2) return;
    const parts = clauses.map(clause => rewriteClause(clause, locale));
    if (parts.every((part): part is string => Boolean(part))) return parts.join(locale === 'zh' ? '，' : '. ');
  })();
  if (translated) return (scope ? scope + '：' : '') + translated;
  // Mixed Chinese prose commonly embeds an engineering term such as "API".
  if (locale === 'zh' && han.test(raw)) {
    const local = raw.replace(/[a-z][a-z_0-9.-]*/gi, word => english.get(normalize(word)) ?? word);
    if (!latin.test(local)) return local;
  }
  const found = topics(body, locale);
  if (!found.length) {
    for (const [pattern, pair] of fileTopics) {
      if (files.some(file => pattern.test(file))) found.push(pair[locale === 'zh' ? 1 : 0]);
    }
  }
  if (!found.length && role) {
    const name = translateRole(role, locale);
    if (name !== role && !isCrossLanguage(name, locale)) return locale === 'zh'
      ? '此项由' + name + '负责，具体要求见原始记录。'
      : 'Assigned to the ' + name.toLowerCase() + '. See the original record for the requirements.';
  }
  const subject = joinWords(found, locale);
  if (locale === 'zh') {
    const label = scope || ({ task: '任务', criterion: '验收条件', note: '交付说明' }[field]);
    return subject ? label + '涉及' + subject : label + '的具体要求见原始记录';
  }
  const label = { task: 'The task', criterion: 'The acceptance criterion', note: 'The delivery note' }[field];
  return subject ? label + ' concerns ' + subject + '.' : label + ' is described in the original record.';
}
