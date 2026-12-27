import { receiptView } from '../components/guided/gateReceipt';
import type { AttentionCategory } from '../types/graph';
import { formatDurationSec } from '../engine/liveClock';
import { ATTENTION_TITLE_KEYS, MESSAGES, type Locale } from './messages';
import { formatProviderDisplay, translateRole } from './presets';
import { formatRunLimitsSummary, limitPauseNotice } from './runLimits';

const CJK_REGEX = /[\u4e00-\u9fff]/;
const MODEL_ALLOCATED_LABEL = { en: 'Model Allocated', zh: '模型配给' };
const MODEL_ALLOCATED_SUMMARY = { en: 'Allocated a model for the task', zh: '已为任务分配模型' };
const AUTH_FALLBACK_SUMMARY = {
  en: 'Login expired, switched to the fallback model',
  zh: '登录失效，已换用备用模型',
};

const EVENT_KIND_LABELS: Record<string, { en: string; zh: string }> = {
  run_created: { en: 'Run Created', zh: '创建运行' },
  guided_launch_selection: { en: 'Launch Selection', zh: '已记录启动配置' },
  daemon_spawned: { en: 'Daemon Started', zh: '守护进程已启动' },
  daemon_spawn_failed: { en: 'Daemon Start Failed', zh: '守护进程启动失败' },
  executor_recovered: { en: 'Executor Interrupted', zh: '执行进程中断' },
  plan_generated: { en: 'Plan Generated', zh: '生成计划' },
  plan_registered: { en: 'Plan Registered', zh: '注册任务图' },
  plan_lint_reported: { en: 'Plan check completed', zh: '计划检查完成' },
  plan_lint_failed: { en: 'Plan check failed', zh: '计划检查失败' },
  role_invoked: { en: 'Role Invoked', zh: '调用角色' },
  role_completed: { en: 'Role Completed', zh: '角色完成' },
  task_allocated: MODEL_ALLOCATED_LABEL,
  task_model_allocated: MODEL_ALLOCATED_LABEL,
  task_step_up: { en: 'Step-Up Escalation', zh: '智能升档' },
  budget_profile_changed: { en: 'Budget Profile', zh: '预算档位变更' },
  task_started: { en: 'Task Started', zh: '任务开始' },
  task_passed: { en: 'Task Passed', zh: '任务通过' },
  task_failed: { en: 'Task Failed', zh: '任务失败' },
  task_exec_error: { en: 'Execution Error', zh: '执行异常' },
  task_escalated: { en: 'Task Escalated', zh: '熔断升级' },
  manual_escalation: { en: 'Manual Escalation', zh: '人工升级' },
  task_changes: { en: 'Task Changes', zh: '任务改动' },
  task_review_passed: { en: 'Review Passed', zh: '评审通过' },
  task_review_rejected: { en: 'Review Rejected', zh: '评审退回' },
  mechanical_gate_caught: { en: 'Gate Caught', zh: '门禁拦截' },
  whitelist_violation: { en: 'Whitelist Reverted', zh: '越界回滚' },
  quota_rate_limited: { en: 'Quota Cooldown', zh: '限流冷却' },
  quota_cooldown_wait: { en: 'Waiting for Quota', zh: '等待配额恢复' },
  quota_waiting_until_reset: { en: 'Waiting Until Reset', zh: '暂停至配额重置' },
  milestone_passed: { en: 'Milestone Passed', zh: '里程碑通过' },
  milestone_rejected: { en: 'Milestone Rejected', zh: '里程碑退回' },
  review_known_limitations: { en: 'Known Limitations Noted', zh: '记录已知限制' },
  milestone_fix_round: { en: 'Milestone Fix Started', zh: '开始里程碑修复' },
  milestone_fix_round_voided: { en: 'Milestone Fix Voided', zh: '修复轮不计次' },
  milestone_fix_applied: { en: 'Fix Applied', zh: '应用修复' },
  milestone_fix_error: { en: 'Milestone Fix Failed', zh: '里程碑修复失败' },
  milestone_gate_failed: { en: 'Milestone Gate Failed', zh: '里程碑门禁未通过' },
  ready_for_final_gate: { en: 'Ready for Sign-Off', zh: '等待验收' },
  final_gate_started: { en: 'Sign-Off Started', zh: '开始合并' },
  final_gate_failed: { en: 'Sign-Off Failed', zh: '合并未完成' },
  final_gate_approved: { en: 'Sign-Off Approved', zh: '已批准合并' },
  final_gate_rolled_back: { en: 'Sign-Off Rolled Back', zh: '合并已撤销' },
  criterion_binding_confirmed: { en: 'Criterion Binding Confirmed', zh: '已确认验收条件绑定' },
  run_paused: { en: 'Run Paused', zh: '运行暂停' },
  run_resumed: { en: 'Run Resumed', zh: '运行恢复' },
  run_archived: { en: 'Run Archived', zh: '运行已归档' },
  run_unarchived: { en: 'Run Unarchived', zh: '已取消归档' },
  limit_reached: { en: 'Limit Reached', zh: '触及上限' },
  limits_in_force: { en: 'Limits In Force', zh: '生效上限' },
  human_resolved: { en: 'Human Resolved', zh: '人工裁决' },
  human_decision: { en: 'Human Decision', zh: '人工决定' },
  gate_receipt: { en: 'Gate Receipt', zh: '门禁回执' },
  gate_started: { en: 'Gate Started', zh: '门禁开始' },
  plan_flow_selected: { en: 'Flow Chosen', zh: '流程选择' },
  plan_amendment_requested: { en: 'Plan Amendment Requested', zh: '已请求修改计划' },
  plan_schema_error: { en: 'Invalid Execution Plan', zh: '执行计划结构无效' },
  plan_role_normalized: { en: 'Plan Role Corrected', zh: '计划角色已更正' },
  plan_size_exceeded: { en: 'Plan Size Exceeded', zh: '执行计划超出规模上限' },
  panel_team_selected: { en: 'Panel Team Selected', zh: '已选定会诊阵容' },
  panel_trace_recorded: { en: 'Panel Trace Recorded', zh: '已记录会诊溯源' },
  revision_requested: { en: 'Revision Requested', zh: '已要求修订' },
  role_fallback: { en: 'Role Fallback', zh: '启用角色后备配置' },
  stage_completed: { en: 'Stage Completed', zh: '阶段已完成' },
  run_exception: { en: 'Run Exception', zh: '运行发生异常' },
  dag_deadlock: { en: 'Task Graph Deadlock', zh: '任务图出现死锁' },
  git_error: { en: 'Git Error', zh: 'Git 操作失败' },
  git_identity_defaulted: { en: 'Default commit identity set', zh: '已设默认提交身份' },
  task_commit_failed: { en: 'Commit failed, patch saved', zh: '提交失败，改动已存为补丁' },
  backup_tag_failed: { en: 'Backup Tag Failed', zh: '备份标签创建失败' },
  run_completed: { en: 'Run Completed', zh: '运行完成' },
  run_failed: { en: 'Run Failed', zh: '运行失败' },
  event: { en: 'Event', zh: '系统事件' },
  failure_diagnosis_started: { en: 'Diagnosis Started', zh: '开始诊断' },
  failure_diagnosis_completed: { en: 'Diagnosis Completed', zh: '诊断完成' },
  failure_diagnosis_failed: { en: 'Diagnosis Failed', zh: '诊断未完成' },
  failure_diagnosis_skipped: { en: 'Diagnosis Skipped', zh: '跳过诊断' },
  failure_chat_turn: { en: 'Diagnosis Follow-Up', zh: '诊断追问' },
  task_scope_extended: { en: 'Allowed Paths Extended', zh: '白名单已扩大' },
  gate_timeout_extended: { en: 'Gate Timeout Extended', zh: '门禁超时已延长' },
  failure_auto_apply_skipped: { en: 'Automatic Action Skipped', zh: '未自动处置' },
  failure_retried: { en: 'Failure Retried', zh: '失败后重试' },
  handoff_worktree_prepared: { en: 'Takeover Worktree Ready', zh: '接手目录已就绪' },
  manual_handoff_returned: { en: 'Handed Back', zh: '已交还修改' },
  scene_domains_resolved: { en: 'Task Domains Set', zh: '任务领域已确定' },
  scene_fallback: { en: 'Routed Model Fallback', zh: '分工模型改用后备' },
  task_scene_review_unresolved: { en: 'Per-task Review Deferred', zh: '逐任务评审转交里程碑评审' },
  node_model_updated: { en: 'Models Changed', zh: '模型已调整' },
  review_invalid: { en: 'Review Output Invalid', zh: '评审结果无效' },
  review_issues_updated: { en: 'Review Issues Updated', zh: '评审问题已更新' },
  repair_routing: { en: 'Repair Routing', zh: '修复路由' },
  repair_scope_checked: { en: 'Repair Scope Checked', zh: '修复范围已核对' },
  repair_stopped: { en: 'Repair Stopped', zh: '修复已停止' },
};

const TIER_LABELS: Record<string, { en: string; zh: string }> = {
  critical: { en: 'Critical', zh: '核心' },
  routine: { en: 'Routine', zh: '常规' },
};

const CLI_REASON_ZH: Record<string, string> = {
  timeout: '超时',
  stalled: '无响应阻塞',
  nonzero_exit: '非零退出码',
  missing_binary: '未找到命令',
};

const MERGE_CONFLICT_REASONS_ZH = new Map([
  ['resolver failed', '冲突解决器执行失败'],
  ['resolution attempts exhausted', '已达冲突解决尝试上限'],
  ['gate checker failed', '门禁检查执行失败'],
  ['gate rejected resolution', '冲突解决结果未通过门禁'],
]);

const MODE_LABELS_ZH: Record<string, string> = {
  overnight: '通宵无人值守',
  interactive: '交互式',
};

const FALLBACK_SUMMARY_BY_KIND: Record<string, { en: string; zh: string }> = {
  task_allocated: MODEL_ALLOCATED_SUMMARY,
  task_model_allocated: MODEL_ALLOCATED_SUMMARY,
  task_started: { en: 'Task has started', zh: '任务已开始' },
  task_passed: { en: 'Task passed its checks', zh: '任务已通过' },
  task_failed: { en: 'Task execution failed', zh: '任务执行失败' },
  task_step_up: { en: 'Task model was stepped up', zh: '任务模型已升档' },
  budget_profile_changed: { en: 'Budget profile updated', zh: '预算档位已更新' },
  mechanical_gate_caught: { en: 'Mechanical gate rejected the result', zh: '机械门禁拦截了本次结果' },
  whitelist_violation: { en: 'Changes outside the allowlist were reverted', zh: '超出白名单的改动已回滚' },
  quota_rate_limited: { en: 'Provider rate limited; waiting for cooldown', zh: '服务商触发限流，等待冷却' },
  quota_waiting_until_reset: {
    en: 'All providers rate-limited; sleeping until quota reset',
    zh: '无可用备用服务商，休眠等待配额重置',
  },
  task_review_passed: { en: 'Micro-review passed', zh: '逐项评审通过' },
  task_review_rejected: { en: 'Review requested fixes', zh: '逐项评审退回修复' },
  milestone_passed: { en: 'Milestone review passed', zh: '里程碑评审通过' },
  milestone_rejected: { en: 'Milestone review requested fixes', zh: '里程碑评审退回（需修复）' },
  review_known_limitations: { en: 'Review noted known limitations that do not block', zh: '评审记录了不阻断的已知限制' },
  milestone_fix_round: { en: 'Started milestone remediation round', zh: '已开始里程碑修复轮' },
  milestone_fix_round_voided: { en: 'Milestone remediation round was not counted', zh: '本次里程碑修复不计入轮次' },
  milestone_fix_applied: { en: 'Milestone fix applied', zh: '已应用里程碑修复' },
  criterion_binding_confirmed: { en: 'Acceptance criterion binding confirmed', zh: '验收条件绑定已确认' },
  run_paused: { en: 'Run was paused', zh: '运行已暂停' },
  run_resumed: { en: 'Run has resumed', zh: '运行已恢复' },
  run_archived: { en: 'Run archived', zh: '运行已归档' },
  run_unarchived: { en: 'Run unarchived', zh: '已取消归档' },
  executor_recovered: { en: 'Background executor exited unexpectedly; run paused for recovery', zh: '后台进程意外中断，已暂停并保留进度' },
  human_resolved: { en: 'Human decision applied', zh: '已处理人工裁决' },
  human_decision: { en: 'Human decision recorded', zh: '已记录人工决定' },
  gate_receipt: { en: 'Gate receipt recorded', zh: '已记录门禁回执' },
  gate_started: { en: 'Gate command started', zh: '门禁命令开始运行' },
  git_identity_defaulted: { en: 'A default commit identity (VibeBaton) was set for this repository; change it with git config.', zh: '已为仓库设置默认提交身份 VibeBaton（可用 git config 修改）' },
  plan_flow_selected: { en: 'Execution flow selected', zh: '已选择执行流程' },
  plan_role_normalized: { en: 'Unknown role in the plan replaced with a configured one', zh: '计划中的未知角色已换成已配置的角色' },
  scene_domains_resolved: { en: "Classified each task's domain for task routing", zh: '已识别各任务所属领域，用于匹配任务分工' },
  scene_fallback: { en: 'Routed model unavailable; switched to a fallback model', zh: '分工模型不可用，已改用后备模型' },
  task_scene_review_unresolved: { en: 'Per-task review was inconclusive; deferred to milestone review', zh: '逐任务评审未得出结论，已转交里程碑评审把关' },
  run_completed: { en: 'Run has completed', zh: '运行已完成' },
  run_failed: { en: 'Run failed', zh: '运行失败' },
  plan_generated: { en: 'Execution plan saved', zh: '执行计划已生成' },
  plan_registered: { en: 'Execution plan registered', zh: '执行计划已注册' },
  plan_lint_reported: { en: 'Plan check recorded its findings', zh: '计划检查已记录结果' },
  plan_lint_failed: { en: 'Plan check could not run', zh: '计划检查未能执行' },
  run_created: { en: 'Run initialized', zh: '运行已初始化' },
  task_exec_error: { en: 'Worker execution failed', zh: '执行器运行异常' },
  ready_for_final_gate: { en: 'All milestones passed; awaiting final gate sign-off', zh: '全部里程碑通过，等待你验收' },
  failure_diagnosis_started: { en: 'Read-only failure diagnosis started', zh: '已开始只读失败诊断' },
  failure_diagnosis_completed: { en: 'Failure diagnosis completed', zh: '失败诊断已完成' },
  failure_diagnosis_failed: { en: 'Failure diagnosis did not finish', zh: '失败诊断未完成' },
  failure_diagnosis_skipped: { en: 'Failure diagnosis skipped', zh: '已跳过失败诊断' },
  failure_chat_turn: { en: 'Diagnosis follow-up answered', zh: '诊断追问已回复' },
  task_scope_extended: { en: 'Files added to the task allowed paths', zh: '已向任务白名单加入文件' },
  gate_timeout_extended: { en: 'Gate timeout extended', zh: '门禁超时已延长' },
  failure_auto_apply_skipped: { en: 'The suggested action was not applied automatically', zh: '建议的处置未自动执行' },
  failure_retried: { en: 'Failed work retried', zh: '已重试失败任务' },
  handoff_worktree_prepared: { en: 'Prepared takeover worktree for manual edits', zh: '已准备人工接手目录' },
  manual_handoff_returned: { en: 'Handed back with manual changes', zh: '已交还修改并继续' },
  node_model_updated: { en: 'Manually changed models for a task or milestone', zh: '已手动调整任务或里程碑的模型' },
  review_invalid: { en: 'Review output was invalid; no repair round was consumed', zh: '评审结果无效，未消耗修复轮次' },
  review_issues_updated: { en: 'Review updated the issue list', zh: '评审已更新问题清单' },
  repair_routing: { en: 'Repair routing recorded', zh: '已记录修复路由' },
  repair_scope_checked: { en: 'Repair scope check recorded', zh: '已记录修复范围核对' },
  repair_stopped: { en: 'Repair stopped', zh: '修复已停止' },
};

const AUTO_APPLY_SKIP_REASONS: Record<string, { en: string; zh: string }> = {
  repeat_after_auto_apply: { en: 'the same task failed again after an automatic action', zh: '同一任务在自动处置后再次失败' },
  auto_apply_chain_limit: { en: 'the engine already applied one action for this failure', zh: '本次失败已自动执行过一次处置' },
  limit_reached: { en: 'the run has reached its usage limit', zh: '运行已触及用量上限' },
  no_diagnosis: { en: 'no diagnosis finished', zh: '没有完成的诊断' },
  superseded: { en: 'the diagnosis belongs to an earlier failure', zh: '诊断属于更早的一次失败' },
  undetermined: { en: 'the cause is unclear', zh: '原因无法判定' },
  no_action: { en: 'the diagnosis suggested no action', zh: '诊断没有给出处置建议' },
  requires_confirmation: { en: 'this action always needs your confirmation', zh: '该处置始终需要人工确认' },
  category_mismatch: { en: 'the action does not fit the failure category', zh: '处置与失败类别不符' },
  path_not_in_out_of_scope_tests: { en: 'a file is not a failing test outside the allowed paths', zh: '有文件不在白名单外的失败测试中' },
  not_timed_out: { en: 'the last gate run did not time out', zh: '最近一次门禁没有超时' },
  retry_rejected: { en: 'the retry was refused', zh: '重试被拒绝' },
  already_applied: { en: 'this action was already applied for this failure', zh: '本次失败已执行过该处置' },
};

const ENGINE_UNDER_SETTING = {
  en: 'Applied by the engine under the project setting',
  zh: '引擎按项目设置执行',
};

function ownEntry<T>(map: Record<string, T>, key: string): T | undefined {
  return Object.hasOwn(map, key) ? map[key] : undefined;
}

function payloadText(value: unknown): string {
  return typeof value === 'string' ? value.trim() : '';
}

function payloadList(value: unknown): string[] {
  return Array.isArray(value) ? value.filter((item): item is string => typeof item === 'string' && item.trim() !== '') : [];
}

/** Phase 11 failure-diagnosis events read their payload; an automatic action never reads as a person's approval. */
function formatFailureEvent(kind: string, locale: Locale, payload: unknown): FormattedLiveEvent | null {
  // Handoff messages carry worktree paths; always show the fixed summary instead.
  if (kind === 'handoff_worktree_prepared' || kind === 'manual_handoff_returned') {
    return { summary: FALLBACK_SUMMARY_BY_KIND[kind][locale] };
  }
  const data = readEventPayload(payload);
  if (!Object.keys(data).length) return null;
  const en = locale === 'en';
  const diagnosis = MESSAGES[locale].guided.m3.diagnosis;
  const auto = data.source === 'auto_apply';
  const attribution = auto ? ENGINE_UNDER_SETTING[locale] : '';
  const withAttribution = (summary: string) => ({ summary: [summary, attribution].filter(Boolean).join(' · ') });
  const reason = payloadText(data.reason);
  const knownReason = reason && Object.hasOwn(diagnosis.reasons, reason)
    ? diagnosis.reasons[reason as keyof typeof diagnosis.reasons]
    : reason;
  switch (kind) {
    case 'failure_diagnosis_started': {
      const target = payloadText(data.target);
      const automatic = data.trigger === 'auto';
      const head = en
        ? (automatic ? 'Automatic read-only diagnosis started' : 'Read-only diagnosis started')
        : (automatic ? '已自动开始只读诊断' : '已开始只读诊断');
      return { summary: target ? (en ? `${head} with ${target}` : `${head}（${target}）`) : head };
    }
    case 'failure_diagnosis_completed': {
      const category = payloadText(data.category);
      const label = Object.hasOwn(diagnosis.categories, category)
        ? diagnosis.categories[category as keyof typeof diagnosis.categories]
        : '';
      const head = FALLBACK_SUMMARY_BY_KIND[kind][locale];
      return { summary: label ? (en ? `${head}: ${label}` : `${head}：${label}`) : head };
    }
    case 'failure_diagnosis_failed':
    case 'failure_diagnosis_skipped': {
      const head = FALLBACK_SUMMARY_BY_KIND[kind][locale];
      return { summary: knownReason ? (en ? `${head}: ${knownReason}` : `${head}：${knownReason}`) : head };
    }
    case 'failure_chat_turn': {
      const turn = data.turn;
      if (typeof turn !== 'number') return { summary: FALLBACK_SUMMARY_BY_KIND[kind][locale] };
      return { summary: en ? `Diagnosis follow-up ${turn} answered` : `第 ${turn} 轮诊断追问已回复` };
    }
    case 'task_scope_extended': {
      const paths = payloadList(data.added_paths);
      const task = payloadText(data.task_id);
      if (!paths.length) return withAttribution(FALLBACK_SUMMARY_BY_KIND[kind][locale]);
      const files = paths.join(', ');
      const count = paths.length;
      return withAttribution(en
        ? `Added ${count} ${count === 1 ? 'file' : 'files'} to the allowed paths${task ? ` of ${task}` : ''}: ${files}`
        : `已向${task ? `任务 ${task} 的` : ''}白名单加入 ${count} 个文件：${paths.join('、')}`);
    }
    case 'gate_timeout_extended': {
      const seconds = data.timeout_sec;
      if (typeof seconds !== 'number') return withAttribution(FALLBACK_SUMMARY_BY_KIND[kind][locale]);
      return withAttribution(en ? `Gate timeout extended to ${seconds} seconds` : `门禁超时已延长至 ${seconds} 秒`);
    }
    case 'failure_auto_apply_skipped': {
      const head = FALLBACK_SUMMARY_BY_KIND[kind][locale];
      const detail = ownEntry(AUTO_APPLY_SKIP_REASONS, reason)?.[locale] ?? reason;
      return { summary: detail ? (en ? `${head}: ${detail}` : `${head}：${detail}`) : head };
    }
    case 'failure_retried': {
      const startedBy = auto ? attribution : (en ? 'Started by you' : '手动发起');
      if (data.mode === 'handoff') {
        return { summary: [FALLBACK_SUMMARY_BY_KIND.manual_handoff_returned[locale], startedBy].join(' · ') };
      }
      const tasks = payloadList(data.task_ids);
      const model = formatProviderReferences(payloadText(data.retry_model));
      const head = model
        ? (en ? `Failed work retried with ${model}` : `已改用 ${model} 重试失败任务`)
        : FALLBACK_SUMMARY_BY_KIND[kind][locale];
      const summary = tasks.length ? (en ? `${head} (${tasks.join(', ')})` : `${head}（${tasks.join('、')}）`) : head;
      return { summary: [summary, startedBy].join(' · ') };
    }
    default:
      return null;
  }
}

export type FormattedLiveEvent = {
  summary: string;
  rawDetail?: string;
  tone?: 'neutral';
};

type MergeConflictEventKind = keyof typeof MESSAGES.en.inspector.mergeConflictEventKinds;
type ApprovalPolicyEventKind = keyof typeof MESSAGES.en.approvalPolicy.eventLabels;

function isMergeConflictEventKind(kind: string): kind is MergeConflictEventKind {
  return Object.hasOwn(MESSAGES.en.inspector.mergeConflictEventKinds, kind);
}

function isApprovalPolicyEventKind(kind: string): kind is ApprovalPolicyEventKind {
  return Object.hasOwn(MESSAGES.en.approvalPolicy.eventLabels, kind);
}

export function translateEventKind(kind: string, locale: Locale): string {
  if (isApprovalPolicyEventKind(kind)) return MESSAGES[locale].approvalPolicy.eventLabels[kind];
  if (isMergeConflictEventKind(kind)) return MESSAGES[locale].inspector.mergeConflictEventKinds[kind];
  if (kind === 'human_attention_required') return MESSAGES[locale].attention.humanAttentionRequired;
  const entry = ownEntry(EVENT_KIND_LABELS, kind);
  if (entry) return entry[locale];
  return locale === 'en' ? kind.replace(/_/g, ' ') : kind;
}

/** The seat a repair-contract call belongs to, such as "Task Review"; null for older calls without a purpose. */
export function translateCallPurpose(purpose: unknown, locale: Locale): string | null {
  return typeof purpose === 'string' && Object.hasOwn(CALL_PURPOSE_LABELS, purpose)
    ? CALL_PURPOSE_LABELS[purpose][locale] : null;
}

export function translateTier(tier: string, locale: Locale): string {
  const entry = ownEntry(TIER_LABELS, tier.toLowerCase());
  return entry ? entry[locale] : tier;
}

export function eventPayload(event: Record<string, unknown>): Record<string, unknown> {
  return readEventPayload(event.payload ?? event.payload_json);
}

function readEventPayload(payload: unknown): Record<string, unknown> {
  let data = payload;
  if (typeof data === 'string') {
    try {
      data = JSON.parse(data);
    } catch {
      return {};
    }
  }
  return data && typeof data === 'object' && !Array.isArray(data)
    ? data as Record<string, unknown>
    : {};
}

type LocalizedText = { en: string; zh: string };

const NEW_REPAIR_EVENT_KINDS = new Set([
  'review_invalid',
  'review_issues_updated',
  'repair_routing',
  'repair_scope_checked',
  'repair_stopped',
]);

const CALL_PURPOSE_LABELS: Record<string, LocalizedText> = {
  task_execute: { en: 'Task Execution', zh: '任务执行' },
  task_repair: { en: 'Task Repair', zh: '任务修复' },
  task_review: { en: 'Task Review', zh: '任务评审' },
  task_scope_review: { en: 'Task Scope Review', zh: '任务范围评审' },
  milestone_repair: { en: 'Milestone Repair', zh: '里程碑修复' },
  milestone_review: { en: 'Milestone Review', zh: '里程碑评审' },
  merge_conflict: { en: 'Merge Conflict Resolution', zh: '合并冲突处理' },
};

const REPAIR_REASON_LABELS: Record<string, LocalizedText> = {
  first_reject: { en: 'first rejection', zh: '首次打回' },
  second_reject: { en: 'second rejection', zh: '第二次打回' },
  minor_fix: { en: 'minor fix', zh: '小修' },
  self_heal: { en: 'gate self-heal', zh: '门禁自愈' },
  major_rework: { en: 'major rework', zh: '重大返工' },
  regression: { en: 'regression', zh: '回归' },
  repeated_rejection: { en: 'repeated rejection', zh: '连续打回' },
  locked: { en: 'automatic upgrade is locked', zh: '自动升档已锁定' },
  fixed_effort: { en: 'effort step-up is not authorized for this seat', zh: '该席位不允许自动提高推理强度' },
  unknown_effort: { en: 'the current effort level cannot be verified', zh: '无法核实当前推理强度' },
  levels_exhausted: { en: 'no higher effort level is available', zh: '没有可用的更高档位' },
  no_eligible_upgrade: { en: 'no eligible upgrade target', zh: '没有合资格的升档目标' },
  unavailable: { en: 'no target is available', zh: '没有可用目标' },
  provider_removed: { en: 'provider was removed from the workspace', zh: '服务商已从工作区移除' },
  provider_unavailable: { en: 'provider is unavailable', zh: '服务商不可用' },
  invalid_command: { en: 'provider command cannot run repairs', zh: '服务商命令无法执行修复' },
  unsupported_spec: { en: 'model does not support this setting', zh: '型号不支持该设置' },
  budget_exhausted: { en: 'repair budget exhausted', zh: '修复预算已用尽' },
  no_pending_rejection: { en: 'no pending rejection', zh: '没有待处理的打回' },
  no_executor: { en: 'no executor is available', zh: '没有可用执行者' },
  authorization_changed: { en: 'repair authorization changed', zh: '修复授权已变化' },
  unauthorized_writer: { en: 'writer is not authorized', zh: '写入者未获授权' },
  cooldown_exceeded: { en: 'provider cooldown exceeded the wait limit', zh: '服务商冷却超过等待上限' },
  cooldown: { en: 'provider is cooling down', zh: '服务商冷却中' },
  busy: { en: 'provider slot is busy', zh: '服务商并发槽已满' },
  route_changed: { en: 'repair route changed', zh: '修复路由已变化' },
  node_model_updated: { en: 'node model changed', zh: '节点模型已调整' },
  pause_or_limit: { en: 'run paused or reached a limit', zh: '运行已暂停或触及上限' },
  unknown_write: { en: 'writer state could not be confirmed', zh: '无法确认写入状态' },
  blocked: { en: 'repair was blocked by the writer', zh: '修复被写入方阻塞' },
  no_effective_increment: { en: 'repair made no effective change', zh: '修复没有产生有效改动' },
  untrusted_repair_output: { en: 'repair output could not be trusted', zh: '修复输出不可信' },
  missing_repair_template: { en: 'repair template is missing', zh: '缺少修复模板' },
  empty_scope: { en: 'repair scope is empty', zh: '修复范围为空' },
  repair_requires_isolated_checkout: { en: 'an isolated repair checkout is required', zh: '需要隔离的修复工作区' },
  wrong_repair_worktree: { en: 'repair worktree does not match', zh: '修复工作区不匹配' },
  pending_task_decision: { en: 'waiting for human decision', zh: '等待人工处理' },
  pending_milestone_review: { en: 'waiting for milestone review', zh: '等待里程碑评审' },
  review_wait: { en: 'waiting for review', zh: '等待评审' },
  dispatch_unconfirmed: { en: 'dispatch or result could not be confirmed', zh: '无法确认派发或结果' },
  merge_review_unavailable: { en: 'merge review is unavailable', zh: '合并评审不可用' },
  merge_recheck_failed: { en: 'merge recheck failed', zh: '合并复审未通过' },
  merge_candidate_rejected: { en: 'merge candidate was rejected', zh: '合并候选被拒绝' },
  candidate_ref_missing: { en: 'candidate reference is missing', zh: '候选引用缺失' },
  candidate_ref_damaged: { en: 'candidate reference is damaged', zh: '候选引用已损坏' },
};

const REPAIR_UPGRADE_RESTRICTED_REASONS = new Set([
  'locked',
  'fixed_effort',
  'unknown_effort',
  'levels_exhausted',
  'no_eligible_upgrade',
  'unavailable',
  'provider_removed',
  'provider_unavailable',
  'invalid_command',
  'unsupported_spec',
]);

const REPAIR_STATUS_LABELS: Record<string, LocalizedText> = {
  error: { en: 'call failed', zh: '调用失败' },
  cli_error: { en: 'call failed', zh: '调用失败' },
  http_error: { en: 'call failed', zh: '调用失败' },
  nonzero_exit: { en: 'call failed', zh: '调用失败' },
  startup_error: { en: 'startup failed', zh: '启动失败' },
  template_error: { en: 'configuration failed', zh: '配置失败' },
  timeout: { en: 'timed out', zh: '超时' },
  stalled: { en: 'stalled', zh: '无响应' },
  auth_failed: { en: 'login failed', zh: '登录失效' },
  rate_limited: { en: 'rate limited', zh: '触发限流' },
  interrupted: { en: 'interrupted', zh: '已中断' },
  cancelled: { en: 'cancelled', zh: '已取消' },
  stopped: { en: 'not dispatched', zh: '未派发' },
  waited: { en: 'waited for availability', zh: '等待可用目标' },
};

const REVIEW_VERDICT_LABELS: Record<string, LocalizedText> = {
  pass: { en: 'passed', zh: '通过' },
  reject: { en: 'rejected', zh: '打回' },
  minor_fix: { en: 'rejected (minor fix)', zh: '打回（小修）' },
  major_rework: { en: 'rejected (major rework)', zh: '打回（重大返工）' },
  plan_amendment: { en: 'plan amendment requested', zh: '要求修订计划' },
};

const REPAIR_SCOPE_RESULT_LABELS: Record<string, LocalizedText> = {
  authorization_required: { en: 'waiting for human file approval', zh: '等待人工批准文件范围' },
  blocked: { en: 'blocked by the writer', zh: '被写入方标记为阻塞' },
  rejected: { en: 'repair rejected before review', zh: '修复在评审前被拒绝' },
  gate_failed: { en: 'mechanical gate failed', zh: '机械门禁未通过' },
  integration_ready: { en: 'repair integrated, awaiting review', zh: '修复已集成，等待评审' },
  pending_review: { en: 'awaiting review', zh: '等待评审' },
  passed: { en: 'scope check passed', zh: '范围核对通过' },
  ok: { en: 'scope check passed', zh: '范围核对通过' },
};

const REPAIR_VIOLATION_LABELS: Record<string, LocalizedText> = {
  SchemaValidationError: { en: 'repair receipt or evidence invalid', zh: '修复回执或证据无效' },
  GitError: { en: 'Git check failed', zh: 'Git 检查失败' },
  RepairStopped: { en: 'repair stopped', zh: '修复已停止' },
};

function payloadCount(value: unknown): number | null {
  return typeof value === 'number' && Number.isInteger(value) && value >= 0 && value <= 1_000_000
    ? value : null;
}

function payloadPositiveCount(value: unknown): number | null {
  const count = payloadCount(value);
  return count !== null && count > 0 ? count : null;
}

function safeToken(value: unknown, maxLength = 120): string {
  const text = payloadText(value);
  return text && text.length <= maxLength && /^[A-Za-z0-9][A-Za-z0-9._:/@+-]*$/.test(text) ? text : '';
}

function safeReason(value: unknown): string {
  const text = payloadText(value);
  return /^[a-z][a-z0-9_]{0,63}$/.test(text) ? text : '';
}

function safeIssueIds(value: unknown): string[] {
  if (!Array.isArray(value)) return [];
  const ids: string[] = [];
  for (const item of value) {
    const id = safeToken(item, 80);
    if (id && /^[A-Za-z0-9][A-Za-z0-9._:-]*$/.test(id) && !ids.includes(id)) ids.push(id);
  }
  return ids.slice(0, 12);
}

function formatReason(code: string, locale: Locale): string {
  const entry = ownEntry(REPAIR_REASON_LABELS, code);
  if (entry) return entry[locale];
  return locale === 'en' ? code.replace(/_/g, ' ') : code;
}

function formatTargetSpec(model: string, effort: string, speed: string): string {
  const base = model.includes('@') ? model : effort ? `${model}@${effort}` : model;
  return speed && base.includes('@') ? `${base}+${speed}` : base;
}

function formatTarget(
  role: string, provider: string, model: string, effort: string, speed: string, locale: Locale,
): string {
  const target = `${formatProviderDisplay(provider)}/${formatTargetSpec(model, effort, speed)}`;
  if (!role) return target;
  const roleLabel = translateRole(role, locale);
  return locale === 'en' ? `${roleLabel} (${target})` : `${roleLabel}（${target}）`;
}

function formatPayloadTarget(value: unknown, locale: Locale): string {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return '';
  const data = value as Record<string, unknown>;
  const provider = safeToken(data.provider);
  const model = safeToken(data.model);
  if (!provider || !model) return '';
  return formatTarget(safeToken(data.role), provider, model, safeToken(data.effort), safeToken(data.speed), locale);
}

function reviewInvalidErrorLabel(error: string, locale: Locale): string {
  const lower = error.toLowerCase();
  const en = locale === 'en';
  const ids = Array.from(new Set(error.match(/\b[A-Z]\d{3,}\b/g) ?? [])).slice(0, 12);
  const withIds = (enText: string, zhText: string) => {
    if (!ids.length) return en ? enText : zhText;
    return en ? `${enText} for ${ids.join(', ')}` : `${zhText}（${ids.join('、')}）`;
  };
  if (/(missing_issue_check|issue_checks|issue check|must recheck|invalid disposition for)/.test(lower)) {
    return withIds('missing a required issue conclusion', '缺少必核问题的结论');
  }
  if (/(json|utf-8|encoding|fence|expected review object|truncated|malformed)/.test(lower)) {
    return en ? 'invalid JSON or encoding' : 'JSON 或编码无效';
  }
  if (/(target_id|candidate_id|review_id|candidate|target)/.test(lower)) {
    return en ? 'target or candidate mismatch' : '目标或候选不匹配';
  }
  if (/(verdict|pass|escalat)/.test(lower)) {
    return withIds('inconsistent verdict', '结论不一致');
  }
  if (/deferral/.test(lower)) {
    return en ? 'invalid scope deferral' : '范围挂账无效';
  }
  if (/(evidence|refs|receipt|criterion|handoff)/.test(lower)) {
    return en ? 'missing or invalid evidence' : '证据缺失或无效';
  }
  if (/change/.test(lower)) return en ? 'invalid change check' : '变更核对无效';
  if (/issue/.test(lower)) return withIds('incomplete issue check', '问题核对不完整');
  return en ? 'review output did not pass validation' : '评审结果未通过校验';
}

function formatReviewInvalid(data: Record<string, unknown>, locale: Locale): FormattedLiveEvent | null {
  const reviewId = safeToken(data.review_id, 80);
  const action = payloadText(data.action).toLowerCase();
  const error = payloadText(data.error);
  if (!reviewId && !action && !error && data.review_kind === undefined) return null;
  const en = locale === 'en';
  const prefix = reviewId ? (en ? `Review ${reviewId}` : `评审 ${reviewId}`) : (en ? 'Review output' : '评审结果');
  const errorLabel = reviewInvalidErrorLabel(error, locale);
  if (action === 'wait') {
    return { summary: en
      ? `${prefix}: ${errorLabel}; waiting for human decision. No repair round was consumed.`
      : `${prefix}：${errorLabel}，等待人工处理。未消耗修复轮次。` };
  }
  if (action === 'correct') {
    return { summary: en
      ? `${prefix}: ${errorLabel}; requesting format correction and re-reviewing. No repair round was consumed.`
      : `${prefix}：${errorLabel}，正在格式补正并重新评审。未消耗修复轮次。` };
  }
  return { summary: en
    ? `${prefix}: ${errorLabel}; review correction pending. No repair round was consumed.`
    : `${prefix}：${errorLabel}，等待评审补正。未消耗修复轮次。` };
}

function formatReviewIssuesUpdated(data: Record<string, unknown>, locale: Locale): FormattedLiveEvent | null {
  const verdict = payloadText(data.verdict).toLowerCase();
  const reviewId = safeToken(data.review_id, 80);
  const recognized = Boolean(verdict || reviewId || data.review_kind !== undefined
    || ['new_finding', 'persistent', 'regression', 'resolved'].some((key) => Array.isArray(data[key])));
  if (!recognized) return null;
  const en = locale === 'en';
  const subject = reviewId ? (en ? `Review ${reviewId}` : `评审 ${reviewId}`) : (en ? 'Review' : '评审');
  const verdictLabel = ownEntry(REVIEW_VERDICT_LABELS, verdict)?.[locale];
  const parts = [verdictLabel ? `${subject} ${verdictLabel}` : subject];
  const groups: [string, LocalizedText][] = [
    ['new_finding', { en: 'new', zh: '新增' }],
    ['persistent', { en: 'still open', zh: '仍未解决' }],
    ['regression', { en: 'regression', zh: '回归' }],
    ['resolved', { en: 'resolved', zh: '已解决' }],
  ];
  for (const [key, label] of groups) {
    const ids = safeIssueIds(data[key]);
    if (!ids.length) continue;
    parts.push(en
      ? `${ids.length} ${label.en} (${ids.join(', ')})`
      : `${label.zh} ${ids.length} 项（${ids.join('、')}）`);
  }
  parts.push(...formatRepairBudget(data, locale));
  return { summary: parts.join(' · ') };
}

function formatRejectionCount(count: number, locale: Locale): string {
  return locale === 'en' ? `${count} ${count === 1 ? 'rejection' : 'rejections'}` : `${count} 次打回`;
}

function formatRepairBudget(data: Record<string, unknown>, locale: Locale): string[] {
  const parts: string[] = [];
  const en = locale === 'en';
  const rejects = payloadCount(data.valid_rejects);
  if (rejects !== null) parts.push(formatRejectionCount(rejects, locale));
  const used = payloadCount(data.repairs_used);
  const limit = payloadCount(data.repair_limit);
  if (used !== null && limit !== null) {
    parts.push(en ? `repair rounds ${used}/${limit}` : `修复轮次 ${used}/${limit}`);
  } else if (used !== null) {
    parts.push(en ? `repair rounds used ${used}` : `已用修复轮次 ${used}`);
  } else if (limit !== null) {
    parts.push(en ? `repair limit ${limit}` : `修复轮次上限 ${limit}`);
  }
  return parts;
}

function routingResultStatus(status: string, locale: Locale): string {
  if (!status || status === 'ok' || status === 'dispatched') return '';
  const entry = ownEntry(REPAIR_STATUS_LABELS, status);
  if (entry) return entry[locale];
  if (/^[a-z][a-z0-9_]{0,63}$/.test(status)) return locale === 'en' ? status.replace(/_/g, ' ') : status;
  return '';
}

function formatRepairRouting(data: Record<string, unknown>, locale: Locale): FormattedLiveEvent | null {
  const phase = payloadText(data.phase).toLowerCase();
  const status = payloadText(data.status).toLowerCase();
  const reason = safeReason(data.reason);
  const round = payloadPositiveCount(data.round);
  const planned = formatPayloadTarget(data.planned_target, locale)
    || formatPayloadTarget(data.candidate_target, locale);
  const original = formatPayloadTarget(data.original_target, locale);
  const actual = formatPayloadTarget(data.actual_target, locale);
  const recognized = Boolean(phase || status || reason || round !== null || planned || original || actual
    || data.valid_rejects !== undefined || data.repairs_used !== undefined || data.repair_limit !== undefined);
  if (!recognized) return null;
  const en = locale === 'en';
  const roundHead = round !== null
    ? (en ? `Repair round ${round}` : `修复第 ${round} 轮`)
    : (en ? 'Repair' : '修复');
  const budget = formatRepairBudget(data, locale);
  const reasonLabel = reason ? formatReason(reason, locale) : '';
  const restricted = Boolean(reason && REPAIR_UPGRADE_RESTRICTED_REASONS.has(reason));
  const reasonPart = reasonLabel
    ? (restricted
      ? (en ? `Upgrade restricted: ${reasonLabel}` : `升档受限：${reasonLabel}`)
      : (en ? `reason: ${reasonLabel}` : `原因：${reasonLabel}`))
    : '';
  const originalPart = (hide: string) => (
    original && original !== hide ? (en ? `from ${original}` : `原目标 ${original}`) : ''
  );
  const isResult = phase === 'result' || (!phase && Boolean(actual));
  if (isResult) {
    if (actual) {
      const parts = [en ? `${roundHead} actual call: ${actual}` : `${roundHead}实际调用：${actual}`];
      const previous = originalPart(actual);
      if (previous) parts.push(previous);
      if (data.availability_fallback === true) parts.push(en ? 'availability fallback' : '可用性回退');
      if (data.capability_upgrade === true) parts.push(en ? 'capability step-up' : '能力升档');
      if (data.role_takeover === true) parts.push(en ? 'role takeover' : '角色接管');
      if (reasonPart) parts.push(reasonPart);
      const statusLabel = routingResultStatus(status, locale);
      if (statusLabel) parts.push(statusLabel);
      parts.push(...budget);
      return { summary: parts.join(' · ') };
    }
    const parts = [en ? `${roundHead} result · no model was called` : `${roundHead}结果 · 未实际调用模型`];
    if (planned) parts.push(en ? `planned target ${planned}` : `计划目标 ${planned}`);
    if (reasonPart) parts.push(reasonPart);
    const statusLabel = routingResultStatus(status, locale);
    if (statusLabel) parts.push(statusLabel);
    parts.push(...budget);
    return { summary: parts.join(' · ') };
  }
  const planPrevious = originalPart(planned);
  if (status === 'wait') {
    const parts = [en ? `${roundHead} plan · waiting for an available target` : `${roundHead}计划 · 等待可用目标`];
    if (planned) parts.push(en ? `planned target ${planned}` : `计划目标 ${planned}`);
    if (planPrevious) parts.push(planPrevious);
    if (reasonPart) parts.push(reasonPart);
    parts.push(...budget);
    return { summary: parts.join(' · ') };
  }
  if (status === 'stop') {
    const parts = [en
      ? `${roundHead} plan · stopped before dispatch; no model was called`
      : `${roundHead}计划 · 派发前停止，未调用模型`];
    if (reasonPart) parts.push(reasonPart);
    if (planned) parts.push(en ? `planned target ${planned}` : `计划目标 ${planned}`);
    if (planPrevious) parts.push(planPrevious);
    parts.push(...budget);
    return { summary: parts.join(' · ') };
  }
  const parts = [en ? `${roundHead} plan` : `${roundHead}计划`];
  parts.push(planned
    ? (en ? `planned target ${planned}` : `计划目标 ${planned}`)
    : (en ? 'no target planned' : '未记录计划目标'));
  if (planPrevious) parts.push(planPrevious);
  parts.push(...budget);
  if (reasonPart) parts.push(reasonPart);
  return { summary: parts.join(' · ') };
}

function formatRepairScopeChecked(data: Record<string, unknown>, locale: Locale): FormattedLiveEvent | null {
  const result = payloadText(data.result).toLowerCase();
  const issueIds = safeIssueIds(data.issue_ids);
  const files = payloadCount(data.file_count);
  const blocks = payloadCount(data.block_count);
  const repairsUsed = payloadCount(data.repairs_used);
  const violation = payloadText(data.violation);
  const recognized = Boolean(result || issueIds.length || files !== null || blocks !== null
    || repairsUsed !== null || violation || data.evidence_key !== undefined);
  if (!recognized) return null;
  const en = locale === 'en';
  const resultLabel = ownEntry(REPAIR_SCOPE_RESULT_LABELS, result)?.[locale]
    ?? (en ? 'scope check recorded' : '已记录范围核对');
  const parts = [en ? `Repair scope check: ${resultLabel}` : `修复范围核对：${resultLabel}`];
  if (issueIds.length) parts.push(en ? `issues ${issueIds.join(', ')}` : `问题 ${issueIds.join('、')}`);
  if (files !== null && blocks !== null) {
    parts.push(en
      ? `${files} ${files === 1 ? 'file' : 'files'}, ${blocks} ${blocks === 1 ? 'block' : 'blocks'}`
      : `${files} 个文件、${blocks} 个变更块`);
  } else if (files !== null) {
    parts.push(en ? `${files} ${files === 1 ? 'file' : 'files'}` : `${files} 个文件`);
  } else if (blocks !== null) {
    parts.push(en ? `${blocks} ${blocks === 1 ? 'block' : 'blocks'}` : `${blocks} 个变更块`);
  }
  if (repairsUsed !== null) parts.push(en ? `repair rounds used ${repairsUsed}` : `已用修复轮次 ${repairsUsed}`);
  if (data.environment_error === true) parts.push(en ? 'gate environment error' : '门禁环境异常');
  const violationLabel = ownEntry(REPAIR_VIOLATION_LABELS, violation)?.[locale];
  if (violationLabel) parts.push(violationLabel);
  return { summary: parts.join(' · ') };
}

function formatRepairStopped(data: Record<string, unknown>, locale: Locale): FormattedLiveEvent | null {
  const reason = safeReason(data.reason);
  const recognized = Boolean(reason || data.unresolved !== undefined || data.repairs_used !== undefined
    || data.repair_limit !== undefined || data.valid_rejects !== undefined);
  if (!recognized) return null;
  const en = locale === 'en';
  const reasonLabel = reason ? formatReason(reason, locale) : '';
  const restricted = Boolean(reason && REPAIR_UPGRADE_RESTRICTED_REASONS.has(reason));
  const parts: string[] = [];
  if (restricted && reasonLabel) parts.push(en ? `Upgrade restricted: ${reasonLabel}` : `升档受限：${reasonLabel}`);
  parts.unshift(reasonLabel && !restricted
    ? (en ? `Repair stopped: ${reasonLabel}` : `修复已停止：${reasonLabel}`)
    : (en ? 'Repair stopped' : '修复已停止'));
  parts.push(...formatRepairBudget(data, locale));
  const unresolved = safeIssueIds(data.unresolved);
  if (unresolved.length) {
    parts.push(en ? `unresolved ${unresolved.join(', ')}` : `未解决 ${unresolved.join('、')}`);
  }
  return { summary: parts.join(' · ') };
}

function formatRepairEvent(kind: string, locale: Locale, payload: unknown): FormattedLiveEvent | null {
  if (!NEW_REPAIR_EVENT_KINDS.has(kind)) return null;
  const data = readEventPayload(payload);
  if (!Object.keys(data).length) return null;
  switch (kind) {
    case 'review_invalid': return formatReviewInvalid(data, locale);
    case 'review_issues_updated': return formatReviewIssuesUpdated(data, locale);
    case 'repair_routing': return formatRepairRouting(data, locale);
    case 'repair_scope_checked': return formatRepairScopeChecked(data, locale);
    case 'repair_stopped': return formatRepairStopped(data, locale);
    default: return null;
  }
}

function formatRoleCallEvent(
  kind: string, rawMessage: string, locale: Locale, payload: unknown,
): FormattedLiveEvent | null {
  if (kind !== 'role_invoked' && kind !== 'role_completed') return null;
  const data = readEventPayload(payload);
  const purposeKey = payloadText(data.purpose);
  const purposeLabel = ownEntry(CALL_PURPOSE_LABELS, purposeKey)?.[locale];
  if (!purposeLabel) return null;
  const en = locale === 'en';
  let purpose = purposeLabel;
  const correction = payloadPositiveCount(data.correction);
  if (correction !== null && purposeKey.endsWith('_review')) {
    purpose = en ? `${purpose} · Format Correction ${correction}` : `${purpose} · 格式补正 ${correction}`;
  }
  const round = payloadPositiveCount(data.round);
  if (round !== null && (purposeKey === 'task_repair' || purposeKey === 'milestone_repair')) {
    purpose = en ? `${purpose} · Round ${round}` : `${purpose} · 第 ${round} 轮`;
  }
  const invokedMatch = kind === 'role_invoked'
    ? /^Invoking\s+([a-z0-9_]+)\s*\(([^)]+)\)\s*$/i.exec(rawMessage) : null;
  const completedMatch = kind === 'role_completed'
    ? /^Completed\s+([a-z0-9_]+)\s*\(([^)]+)\)\s+in\s+([\d.]+)s(?:\s*\(([^)]+)\))?\s*$/i.exec(rawMessage) : null;
  const roleToken = safeToken(data.role);
  const provider = safeToken(data.provider);
  const model = safeToken(data.model);
  let roleLabel = '';
  let targetLabel = '';
  if (roleToken && provider && model) {
    roleLabel = translateRole(roleToken, locale);
    targetLabel = formatTarget('', provider, model, safeToken(data.effort), safeToken(data.speed), locale);
  } else {
    const match = invokedMatch ?? completedMatch;
    if (!match) return null;
    const matchedTarget = safeToken(match[2], 160);
    if (!matchedTarget) return null;
    roleLabel = translateRole(match[1], locale);
    targetLabel = formatProviderReferences(matchedTarget);
  }
  if (kind === 'role_invoked') {
    return { summary: en
      ? `${purpose} · Invoking ${roleLabel} (${targetLabel})`
      : `${purpose} · 调用 ${roleLabel}（${targetLabel}）` };
  }
  let duration = completedMatch ? completedMatch[3] : '';
  if (!duration && typeof data.duration_sec === 'number' && Number.isFinite(data.duration_sec) && data.duration_sec >= 0) {
    duration = data.duration_sec.toFixed(1);
  }
  let statusLabel = completedMatch ? safeToken(completedMatch[4], 40) : '';
  if (!statusLabel) statusLabel = safeToken(data.status, 40);
  const durationPart = duration ? (en ? ` in ${duration}s` : `，用时 ${duration} 秒`) : '';
  const statusPart = statusLabel ? ` · ${statusLabel}` : '';
  return { summary: en
    ? `${purpose} · Completed ${roleLabel} (${targetLabel})${durationPart}${statusPart}`
    : `${purpose} · 完成 ${roleLabel}（${targetLabel}）${durationPart}${statusPart}` };
}

function formatMergeConflictMessage(
  kind: MergeConflictEventKind,
  message: string,
  locale: Locale,
  payload: unknown,
): FormattedLiveEvent {
  const { conflicted_files, source_branch, target_branch, reason } = readEventPayload(payload);
  const parts = [MESSAGES[locale].inspector.mergeConflictEventKinds[kind]];

  if (Array.isArray(conflicted_files)) {
    const count = conflicted_files.length;
    parts.push(locale === 'en'
      ? `${count} conflicted ${count === 1 ? 'file' : 'files'}`
      : `${count} 个冲突文件`);
  }

  const branches = [source_branch, target_branch]
    .filter((branch) => typeof branch === 'string' && branch.trim())
    .join(' → ');
  if (branches) parts.push(branches);

  if (typeof reason === 'string' && reason.trim()) {
    const detail = reason.trim();
    parts.push(locale === 'zh' ? MERGE_CONFLICT_REASONS_ZH.get(detail) ?? detail : detail);
  }

  return { summary: parts.join(' · '), ...(message ? { rawDetail: message } : {}) };
}

function formatAttentionMessage(message: string, locale: Locale, payload: unknown): FormattedLiveEvent {
  const data = readEventPayload(payload);
  const { category, title } = data;
  const attention = MESSAGES[locale].attention;
  const knownCategory = typeof category === 'string' && Object.hasOwn(ATTENTION_TITLE_KEYS, category)
    ? category as AttentionCategory
    : null;
  const badge = knownCategory ? attention.badges[knownCategory] : attention.humanAttentionRequired;
  const limitNotice = limitPauseNotice(data, locale);
  if (limitNotice) {
    return {
      summary: [badge, limitNotice].filter(Boolean).join(' · '),
      ...(message ? { rawDetail: message } : {}),
    };
  }
  const fallbackTitle = knownCategory ? attention[ATTENTION_TITLE_KEYS[knownCategory]] : '';
  const payloadTitle = typeof title === 'string' ? title.trim() : '';
  return {
    summary: [badge, payloadTitle || fallbackTitle].filter(Boolean).join(' · '),
    ...(message ? { rawDetail: message } : {}),
  };
}

function formatProviderReferences(message: string): string {
  return message.replace(
    /(?<![\w./\\-])dsh_(?:opencode|deepseek)(?![\w-]|\.\w)/gi,
    (provider: string) => formatProviderDisplay(provider.toLowerCase()),
  );
}

function finalGateSummary(message: string, locale: Locale): string | null {
  const noGate = /^All\s+(\d+)\s+milestone\(s\)\s+passed AI reviews and are merged into\s+'([^']+)'\.\s*No mechanical gate ran in this run\.\s*Ready for L0 final gate review before merging to\s+'([^']+)'\.?$/i.exec(message);
  if (noGate) {
    const [, count, devBranch, baseBranch] = noGate;
    return locale === 'en' ? message
      : `全部 ${count} 个里程碑已通过 AI 评审并合并到 '${devBranch}'（未执行机械门禁），等待你验收并合并到 '${baseBranch}'`;
  }
  const passed = /^All\s+(\d+)\s+milestone\(s\)\s+passed mechanical gates and AI reviews and are merged into\s+'([^']+)'\.\s*Ready for L0 final gate review before merging to\s+'([^']+)'\.?$/i.exec(message);
  if (!passed) return null;
  const [, count, devBranch, baseBranch] = passed;
  return locale === 'en' ? message
    : `全部 ${count} 个里程碑已通过机械门禁与 AI 评审并合并到 '${devBranch}'，等待你验收并合并到 '${baseBranch}'`;
}

export function localizeFinalGateSummary(message: string, locale: Locale): string {
  return finalGateSummary(message, locale) ?? message;
}

/** Structured events accept a decoded payload or the snapshot's payload_json string. */
export function formatLiveEventMessage(
  kind: string,
  rawMessage: string,
  locale: Locale,
  payload?: unknown,
): FormattedLiveEvent {
  const trimmed = rawMessage.trim();
  if (kind === 'gate_receipt') {
    const { label } = receiptView(readEventPayload(payload), locale);
    const summary = locale === 'zh' ? '门禁回执 · ' + label : 'Gate receipt · ' + label;
    return { summary, ...(trimmed ? { rawDetail: trimmed } : {}) };
  }
  if (isApprovalPolicyEventKind(kind)) {
    const summary = MESSAGES[locale].approvalPolicy.eventLabels[kind];
    return { summary, tone: 'neutral', ...(trimmed && trimmed !== summary ? { rawDetail: trimmed } : {}) };
  }
  if (isMergeConflictEventKind(kind)) {
    return formatMergeConflictMessage(kind, trimmed, locale, payload);
  }
  if (kind === 'human_attention_required') {
    return formatAttentionMessage(trimmed, locale, payload);
  }
  if (kind === 'limit_reached') {
    const notice = limitPauseNotice(readEventPayload(payload), locale);
    if (notice) return { summary: notice };
  }
  if (kind === 'quota_waiting_until_reset') {
    const data = readEventPayload(payload);
    const provider = typeof data.provider === 'string' ? formatProviderDisplay(data.provider) : '';
    const waitSec = typeof data.wait_sec === 'number' && Number.isFinite(data.wait_sec) ? Math.max(0, data.wait_sec) : 0;
    const resetAt = typeof data.reset_at === 'number' && Number.isFinite(data.reset_at) && data.reset_at > 0
      ? data.reset_at
      : null;
    const resetClock = resetAt !== null
      ? (() => {
        const dt = new Date(resetAt * 1000);
        if (!Number.isFinite(dt.getTime())) return null;
        return `${String(dt.getHours()).padStart(2, '0')}:${String(dt.getMinutes()).padStart(2, '0')}`;
      })()
      : null;
    const duration = formatDurationSec(waitSec, locale, true);
    if (locale === 'en') {
      const target = provider || 'Provider';
      const atClock = resetClock ? ` (resets ${resetClock})` : '';
      return {
        summary: `No fallback ready; sleeping ${duration} until ${target} quota resets${atClock}`,
      };
    }
    const target = provider || '当前服务商';
    const atClock = resetClock ? `（预计 ${resetClock} 重置）` : '';
    return {
      summary: `无可用备用服务商，休眠 ${duration} 等待 ${target} 配额重置${atClock}`,
    };
  }
  if (kind === 'quota_rate_limited') {
    const data = readEventPayload(payload);
    const quotaKind = typeof data.quota_kind === 'string' ? data.quota_kind : '';
    const provider = typeof data.provider === 'string' ? formatProviderDisplay(data.provider) : '';
    if (quotaKind === 'billing_exhausted') {
      const target = provider || (locale === 'en' ? 'Provider' : '服务商');
      return {
        summary: locale === 'en'
          ? `${target} credit or monthly cap exhausted`
          : `${target} 余额或月度硬上限已耗尽`,
      };
    }
    if (typeof data.reset_at === 'number' && Number.isFinite(data.reset_at) && data.reset_at > 0) {
      const dt = new Date(data.reset_at * 1000);
      const clock = Number.isFinite(dt.getTime())
        ? `${String(dt.getHours()).padStart(2, '0')}:${String(dt.getMinutes()).padStart(2, '0')}`
        : null;
      const waitSec = typeof data.wait_sec === 'number' && Number.isFinite(data.wait_sec) ? Math.max(0, data.wait_sec) : 0;
      const target = provider || (locale === 'en' ? 'Provider' : '服务商');
      if (clock) {
        return {
          summary: locale === 'en'
            ? `${target} rate-limited; resets at ${clock} (${formatDurationSec(waitSec, locale, true)})`
            : `${target} 触发限流，预计 ${clock} 重置（剩余 ${formatDurationSec(waitSec, locale, true)}）`,
        };
      }
      return {
        summary: locale === 'en'
          ? `${target} rate-limited (${formatDurationSec(waitSec, locale, true)})`
          : `${target} 触发限流（剩余 ${formatDurationSec(waitSec, locale, true)}）`,
      };
    }
  }
  if (kind === 'role_fallback' && readEventPayload(payload).reason === 'auth_failed') {
    return { summary: AUTH_FALLBACK_SUMMARY[locale] };
  }
  const failureEvent = formatFailureEvent(kind, locale, payload);
  if (failureEvent) return failureEvent;
  if (kind === 'limits_in_force') {
    const data = readEventPayload(payload);
    if (typeof data.max_invocations === 'number'
      && typeof data.max_model_minutes === 'number'
      && typeof data.max_reported_cost_usd === 'number') {
      return {
        summary: `${MESSAGES[locale].guided.limits.title}: ${formatRunLimitsSummary({
          max_invocations: data.max_invocations,
          max_model_minutes: data.max_model_minutes,
          max_reported_cost_usd: data.max_reported_cost_usd,
        }, locale)}`,
      };
    }
  }
  const repairEvent = formatRepairEvent(kind, locale, payload);
  if (repairEvent) return repairEvent;
  const roleCall = formatRoleCallEvent(kind, trimmed, locale, payload);
  if (roleCall) return roleCall;
  if (NEW_REPAIR_EVENT_KINDS.has(kind)) {
    const summary = FALLBACK_SUMMARY_BY_KIND[kind][locale];
    return { summary, ...(trimmed && trimmed !== summary ? { rawDetail: trimmed } : {}) };
  }
  if (!trimmed) {
    const fallback = ownEntry(FALLBACK_SUMMARY_BY_KIND, kind)?.[locale];
    return { summary: fallback ?? (locale === 'en' ? 'Event recorded' : '已记录事件') };
  }

  let match = /^Invoking\s+([a-z0-9_]+)\s*\(([^)]+)\)\s*$/i.exec(trimmed);
  if (match) {
    const [, role, target] = match;
    const roleLabel = translateRole(role, locale);
    const displayTarget = formatProviderReferences(target);
    return {
      summary: locale === 'en'
        ? `Invoking ${roleLabel} (${displayTarget})`
        : `调用 ${roleLabel}（${displayTarget}）`,
    };
  }

  match = /^Completed\s+([a-z0-9_]+)\s*\(([^)]+)\)\s+in\s+([\d.]+)s(?:\s*\(([^)]+)\))?\s*$/i.exec(trimmed);
  if (match) {
    const [, role, target, durationSec, statusLabel] = match;
    const roleLabel = translateRole(role, locale);
    const displayTarget = formatProviderReferences(target);
    const statusSuffix = statusLabel ? ` · ${statusLabel}` : '';
    return {
      summary: locale === 'en'
        ? `Completed ${roleLabel} (${displayTarget}) in ${durationSec}s${statusSuffix}`
        : `完成 ${roleLabel}（${displayTarget}），用时 ${durationSec} 秒${statusSuffix}`,
    };
  }

  match = /^Run created in\s+(\S+)\s+mode$/i.exec(trimmed);
  if (match) {
    const [, mode] = match;
    return {
      summary: locale === 'en'
        ? trimmed
        : `已创建运行（${ownEntry(MODE_LABELS_ZH, mode) ?? mode}模式）`,
    };
  }

  match = /^Registered\s+(\d+)\s+milestone\(s\)\s+and\s+(\d+)\s+task\(s\)$/i.exec(trimmed);
  if (match) {
    const [, milestones, tasks] = match;
    return {
      summary: locale === 'en' ? trimmed : `已注册 ${milestones} 个里程碑与 ${tasks} 个任务`,
    };
  }

  match = /^Plan saved to\s+(.+)$/i.exec(trimmed);
  if (match) {
    const [, path] = match;
    return {
      summary: locale === 'en' ? trimmed : `执行计划已保存至 ${path}`,
    };
  }

  match = /^Task\s+(\S+)\s+merged into\s+(.+)$/i.exec(trimmed);
  if (match) {
    const [, taskId, branch] = match;
    return {
      summary: locale === 'en' ? trimmed : `任务 ${taskId} 已合并到分支 ${branch}`,
    };
  }

  match = /^Milestone\s+(\S+)\s+merged into\s+(.+)$/i.exec(trimmed);
  if (match) {
    const [, milestoneId, branch] = match;
    return {
      summary: locale === 'en' ? trimmed : `里程碑 ${milestoneId} 已合并到分支 ${branch}`,
    };
  }

  match = /^Applied remediation round\s+(\d+)\s+onto\s+(.+)$/i.exec(trimmed);
  if (match) {
    const [, round, branch] = match;
    return {
      summary: locale === 'en' ? trimmed : `已对分支 ${branch} 应用第 ${round} 轮修复`,
    };
  }

  match = /^Started milestone remediation round\s+(\d+)$/i.exec(trimmed);
  if (match) {
    const [, round] = match;
    return {
      summary: locale === 'en' ? trimmed : `开始第 ${round} 轮里程碑修复`,
    };
  }

  match = /^Voided milestone fix round\s+(\d+)\s+after\s+(.+)$/i.exec(trimmed);
  if (match) {
    const [, round, reason] = match;
    if (locale === 'en') return { summary: trimmed };
    const normalized = reason.trim().toLowerCase();
    if (normalized === 'authentication expired') {
      return { summary: `登录失效，第 ${round} 轮里程碑修复不计入轮次` };
    }
    if (normalized === 'a gate command could not start') {
      return { summary: `门禁命令无法启动，第 ${round} 轮里程碑修复不计入轮次` };
    }
    return { summary: `第 ${round} 轮里程碑修复不计入轮次`, rawDetail: trimmed };
  }

  match = /^Escalated to\s+([a-z0-9_]+)$/i.exec(trimmed);
  if (match) {
    const [, role] = match;
    const roleLabel = translateRole(role, locale);
    return {
      summary: locale === 'en' ? `Escalated to ${roleLabel}` : `已升级移交至 ${roleLabel}`,
    };
  }

  const finalSummary = finalGateSummary(trimmed, locale);
  if (finalSummary !== null) return { summary: finalSummary };

  match = /^CLI execution failed\s*\(([^)]+)\)(?::\s*([\s\S]*))?$/i.exec(trimmed);
  if (match) {
    const [, reason, detail] = match;
    const reasonZh = ownEntry(CLI_REASON_ZH, reason) ?? reason;
    const hasDetail = Boolean(detail && detail.trim());
    return {
      summary: locale === 'en' ? `CLI execution failed (${reason})` : `CLI 执行失败（${reasonZh}）`,
      ...(hasDetail ? { rawDetail: trimmed } : {}),
    };
  }

  match = /^MINOR_FIX\s*\(#(\d+)\):\s*([\s\S]*)$/i.exec(trimmed);
  if (match) {
    const [, round, note] = match;
    const hasCjk = CJK_REGEX.test(note);
    if (locale === 'en' && hasCjk) {
      return {
        summary: `Review requested minor fix (#${round})`,
        rawDetail: trimmed,
      };
    }
    if (locale === 'zh' && !hasCjk) {
      return {
        summary: `评审退回修改（第 ${round} 轮）`,
        rawDetail: trimmed,
      };
    }
    return {
      summary: locale === 'en' ? `Minor fix (#${round}): ${note}` : `评审退回修改（第 ${round} 轮）：${note}`,
    };
  }

  const containsCjk = CJK_REGEX.test(trimmed);
  if (locale === 'en' && containsCjk) {
    return {
      summary: ownEntry(FALLBACK_SUMMARY_BY_KIND, kind)?.en ?? 'Original non-English note recorded',
      rawDetail: trimmed,
    };
  }

  const displayMessage = formatProviderReferences(trimmed);
  if (locale === 'zh' && !containsCjk) {
    if (displayMessage !== trimmed && !/\s/.test(trimmed)) {
      return { summary: displayMessage };
    }
    return {
      summary: ownEntry(FALLBACK_SUMMARY_BY_KIND, kind)?.zh ?? ownEntry(EVENT_KIND_LABELS, kind)?.zh ?? '已记录系统事件',
      rawDetail: trimmed,
    };
  }

  return { summary: displayMessage };
}
