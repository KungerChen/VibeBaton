import { receiptCases } from '../components/guided/gateReceipt.testSupport';
import { describe, expect, test } from 'vitest';
import { LEGACY_REPAIR_EVENTS, V1_REPAIR_EVENTS, type RepairFixtureEvent } from '../engine/repairEvents.fixture';
import { formatLiveEventMessage, localizeFinalGateSummary, translateCallPurpose, translateEventKind, translateTier } from './liveEvents';

const CJK_REGEX = /[\u4e00-\u9fff]/;

const REAL_STAGE2_SAMPLES: readonly { kind: string; message: string }[] = [
  { kind: 'run_created', message: 'Run created in overnight mode' },
  { kind: 'role_invoked', message: 'Invoking tactical_planner (claude_sub/fable@high)' },
  { kind: 'plan_registered', message: 'Registered 3 milestone(s) and 15 task(s)' },
  { kind: 'plan_generated', message: 'Plan saved to D:\\Projects\\VibeBaton\\.baton\\runs\\run-1\\01_PLAN.dag.json' },
  { kind: 'role_invoked', message: 'Invoking critical_executor (codex_sub/gpt-6.2-sol@max)' },
  { kind: 'role_invoked', message: 'Invoking bulk_worker (dsh_opencode/deepseek-v4.1-flash@max)' },
  { kind: 'task_passed', message: 'Task M1-T1 merged into milestone/e815d5-m1' },
  {
    kind: 'milestone_rejected',
    message: "M2 delivers what the RFC asks for: the Vite/TS/Vitest config (base './'), graph types, and presets.",
  },
  { kind: 'milestone_fix_applied', message: 'Applied remediation round 1 onto milestone/e815d5-m2' },
  { kind: 'milestone_passed', message: 'Milestone M2 merged into dev' },
  {
    kind: 'task_review_rejected',
    message: 'MINOR_FIX (#1): 场景顺序、播放控件、倍速切换符合契约，唯一阻塞项是键盘方向键绕过禁用检查。',
  },
  {
    kind: 'task_review_passed',
    message: 'PlaybackBar 遵循现有 PlaybackBarProps，三个场景按顺序显示，组件测试全部通过。',
  },
  {
    kind: 'task_exec_error',
    message: 'CLI execution failed (timeout): dsh: reasoning:\nLet me start by exploring the workspace.',
  },
  { kind: 'task_escalated', message: 'Escalated to critical_executor' },
  {
    kind: 'ready_for_final_gate',
    message: "All 3 milestone(s) passed mechanical gates and AI reviews and are merged into 'dev'. Ready for L0 final gate review before merging to 'main'.",
  },
];

describe('liveEvents i18n', () => {
  test.each([
    ['task_model_allocated', '已为任务分配模型'],
    ['task_allocated', '已为任务分配模型'],
    ['task_started', '任务已开始'],
    ['task_passed', '任务已通过'],
    ['task_failed', '任务执行失败'],
    ['task_step_up', '任务模型已升档'],
    ['budget_profile_changed', '预算档位已更新'],
    ['mechanical_gate_caught', '机械门禁拦截了本次结果'],
    ['whitelist_violation', '超出白名单的改动已回滚'],
    ['quota_rate_limited', '服务商触发限流，等待冷却'],
    ['milestone_fix_applied', '已应用里程碑修复'],
    ['criterion_binding_confirmed', '验收条件绑定已确认'],
    ['run_paused', '运行已暂停'],
    ['run_resumed', '运行已恢复'],
    ['executor_recovered', '后台进程意外中断，已暂停并保留进度'],
    ['human_resolved', '已处理人工裁决'],
    ['human_decision', '已记录人工决定'],
    ['gate_receipt', '门禁回执 · 未确认'],
    ['plan_flow_selected', '已选择执行流程'],
    ['plan_role_normalized', '计划中的未知角色已换成已配置的角色'],
    ['run_completed', '运行已完成'],
    ['run_failed', '运行失败'],
    ['role_completed', '角色完成'],
    ['future_external_event', '已记录系统事件'],
  ])('uses a localized %s summary without losing the original note', (kind, summary) => {
    const note = 'An unrecognized provider note.\nFull second line.';
    expect(formatLiveEventMessage(kind, '  ' + note + '  ', 'zh')).toEqual({ summary, rawDetail: note });
  });

  test('labels an auth-failed role fallback as a login expiry in both locales', () => {
    const payload = { reason: 'auth_failed', fallback: 'codex_sub' };
    expect(formatLiveEventMessage('role_fallback', 'Switched to the fallback', 'en', payload))
      .toEqual({ summary: 'Login expired, switched to the fallback model' });
    expect(formatLiveEventMessage('role_fallback', 'Switched to the fallback', 'zh', payload))
      .toEqual({ summary: '登录失效，已换用备用模型' });
    expect(formatLiveEventMessage('role_fallback', '', 'zh', JSON.stringify(payload)))
      .toEqual({ summary: '登录失效，已换用备用模型' });
    expect(formatLiveEventMessage('role_fallback', 'Rate limited', 'en', { reason: 'rate_limited' }).summary)
      .toBe('Rate limited');
  });

  test('English mode produces zero CJK characters across all real Stage 2 events while preserving rawDetail', () => {
    for (const sample of REAL_STAGE2_SAMPLES) {
      const kindEn = translateEventKind(sample.kind, 'en');
      const formattedEn = formatLiveEventMessage(sample.kind, sample.message, 'en');

      expect(kindEn, sample.kind).not.toMatch(CJK_REGEX);
      expect(formattedEn.summary, `${sample.kind}: ${formattedEn.summary}`).not.toMatch(CJK_REGEX);

      if (CJK_REGEX.test(sample.message)) {
        expect(formattedEn.rawDetail).toBe(sample.message);
      }
    }

    expect(translateTier('critical', 'en')).toBe('Critical');
    expect(translateTier('routine', 'en')).toBe('Routine');
    expect(translateEventKind('role_completed', 'en')).toBe('Role Completed');
    expect(translateEventKind('role_completed', 'zh')).toBe('角色完成');
    expect(translateEventKind('executor_recovered', 'en')).toBe('Executor Interrupted');
    expect(translateEventKind('executor_recovered', 'zh')).toBe('执行进程中断');
  });

  test.each(['en', 'zh'] as const)('uses DeepSeek Harness provider labels in %s event summaries', (locale) => {
    for (const [target, label] of [
      ['dsh_opencode/deepseek-v4.1-flash@max', 'DeepSeek Harness · OpenCode Go/deepseek-v4.1-flash@max'],
      ['dsh_opencode:deepseek-v4.1-flash@max', 'DeepSeek Harness · OpenCode Go:deepseek-v4.1-flash@max'],
      ['dsh_opencode', 'DeepSeek Harness · OpenCode Go'],
      ['dsh_deepseek', 'DeepSeek Harness · DeepSeek'],
    ]) {
      const invoked = formatLiveEventMessage('role_invoked', `Invoking bulk_worker (${target})`, locale);
      const completed = formatLiveEventMessage(
        'role_completed', `Completed bulk_worker (${target}) in 42.3s (OK)`, locale,
      );

      for (const { summary } of [invoked, completed]) {
        expect(summary).toContain(label);
        expect(summary).not.toContain('dsh_opencode');
      }
      expect(formatLiveEventMessage('event', target, locale)).toEqual({ summary: label });
    }
  });

  test('Chinese mode localizes all engine event kinds and messages without leaking English phrases', () => {
    for (const sample of REAL_STAGE2_SAMPLES) {
      const kindZh = translateEventKind(sample.kind, 'zh');
      const formattedZh = formatLiveEventMessage(sample.kind, sample.message, 'zh');

      expect(kindZh, sample.kind).toMatch(CJK_REGEX);
      expect(formattedZh.summary, `${sample.kind}: ${formattedZh.summary}`).toMatch(CJK_REGEX);
      expect(formattedZh.summary).not.toMatch(/Invoking|merged into|Escalated to|MINOR_FIX|Applied remediation|Run created/i);
    }

    expect(translateTier('critical', 'zh')).toBe('核心');
    expect(translateTier('routine', 'zh')).toBe('常规');
  });

  test.each([
    {
      kind: 'merge_conflict_detected',
      enLabel: 'Merge conflict detected',
      zhLabel: '检测到合并冲突',
      enSummary: 'Merge conflict detected · 2 conflicted files · task/merge-work → dev',
      zhSummary: '检测到合并冲突 · 2 个冲突文件 · task/merge-work → dev',
    },
    {
      kind: 'merge_conflict_resolved',
      enLabel: 'Merge conflict resolved',
      zhLabel: '合并冲突已解决',
      enSummary: 'Merge conflict resolved · 2 conflicted files · task/merge-work → dev',
      zhSummary: '合并冲突已解决 · 2 个冲突文件 · task/merge-work → dev',
    },
    {
      kind: 'merge_conflict_failed',
      reason: 'resolution attempts exhausted',
      enLabel: 'Merge conflict resolution failed',
      zhLabel: '合并冲突解决失败',
      enSummary: 'Merge conflict resolution failed · 2 conflicted files · task/merge-work → dev · resolution attempts exhausted',
      zhSummary: '合并冲突解决失败 · 2 个冲突文件 · task/merge-work → dev · 已达冲突解决尝试上限',
    },
  ])('localizes $kind with the file count and branch names', ({ kind, reason, enLabel, zhLabel, enSummary, zhSummary }) => {
    const payload = {
      conflicted_files: ['src/graph.ts', 'src/messages.ts'],
      source_branch: 'task/merge-work',
      target_branch: 'dev',
      reason,
    };

    expect(translateEventKind(kind, 'en')).toBe(enLabel);
    expect(translateEventKind(kind, 'zh')).toBe(zhLabel);
    expect(formatLiveEventMessage(kind, '', 'en', payload).summary).toBe(enSummary);
    expect(formatLiveEventMessage(kind, '', 'zh', payload).summary).toBe(zhSummary);
  });

  test('formats serialized conflict payloads from a live snapshot and preserves the original note', () => {
    const rawMessage = 'Squash merge failed in task/merge-work';
    const payloadJson = JSON.stringify({ conflicted_files: ['src/graph.ts'], reason: 'gate rejected resolution' });

    expect(formatLiveEventMessage('merge_conflict_failed', rawMessage, 'en', payloadJson)).toEqual({
      summary: 'Merge conflict resolution failed · 1 conflicted file · gate rejected resolution',
      rawDetail: rawMessage,
    });
    expect(formatLiveEventMessage('merge_conflict_failed', rawMessage, 'zh', payloadJson)).toEqual({
      summary: '合并冲突解决失败 · 1 个冲突文件 · 冲突解决结果未通过门禁',
      rawDetail: rawMessage,
    });
  });

  test('uses the localized conflict label for missing or malformed payloads', () => {
    expect(formatLiveEventMessage('merge_conflict_detected', '', 'en')).toEqual({
      summary: 'Merge conflict detected',
    });
    expect(formatLiveEventMessage('merge_conflict_detected', 'Merge conflict in task/merge-work', 'zh', '{')).toEqual({
      summary: '检测到合并冲突',
      rawDetail: 'Merge conflict in task/merge-work',
    });
  });
});

describe('approval policy events', () => {
  test.each([
    ['scope_deferred', 'Scope deferred', '范围缺口已延后'],
    ['scope_deferred_resolved', 'Scope deferral resolved', '延后的范围缺口已补齐'],
    ['auto_approved', 'Auto-approved by policy', '已按策略自动放行'],
    ['approval_policy_updated', 'Approval policy updated', '审批策略已更新'],
    ['waiting_human_decision', 'Waiting for human decision', '等待人工裁决'],
    ['milestone_signoff_recorded', 'Milestone sign-off recorded', '已登记里程碑验收'],
    ['scope_deferred_fix_started', 'Deferred scope repair started', '开始补齐范围缺口'],
    ['scope_deferred_fix_finished', 'Deferred scope repair finished', '范围缺口补齐流程已结束'],
  ])('labels %s in both languages with neutral tone', (kind, en, zh) => {
    const rawDetail = 'M1-T1 requires a follow-up check.';
    for (const [locale, summary] of [['en', en], ['zh', zh]] as const) {
      expect(translateEventKind(kind, locale)).toBe(summary);
      expect(formatLiveEventMessage(kind, '', locale)).toEqual({ summary, tone: 'neutral' });
      expect(formatLiveEventMessage(kind, rawDetail, locale)).toEqual({ summary, tone: 'neutral', rawDetail });
    }
  });
});

describe('human_attention_required', () => {
  const kind = 'human_attention_required';

  test('localizes the event kind and uses the category badge and supplied title', () => {
    const payload = { category: 'waiting_human', title: 'Resolve the merge blocker' };
    const detail = 'Task M1-T1 exhausted its merge attempts.';

    expect(translateEventKind(kind, 'en')).toBe('Human attention required');
    expect(translateEventKind(kind, 'zh')).toBe('需要人工处理');
    expect(formatLiveEventMessage(kind, detail, 'en', payload)).toEqual({
      summary: 'Human decision · Resolve the merge blocker',
      rawDetail: detail,
    });
    expect(formatLiveEventMessage(kind, detail, 'zh', JSON.stringify(payload))).toEqual({
      summary: '人工裁决 · Resolve the merge blocker',
      rawDetail: detail,
    });
  });

  test.each([
    ['waiting_human', 'Human decision · Approval needed', '人工裁决 · 等待审批'],
    ['ready_for_final_gate', 'Final gate · Ready to merge', '验收 · 等待合并'],
    ['failed', 'Failed · Run failed', '失败 · 运行失败'],
    ['paused', 'Paused · Run paused', '暂停 · 运行暂停'],
    ['long_cooldown', 'Quota cooldown · Provider quota cooldown', '配额冷却 · 服务商配额冷却中'],
  ])('uses localized fallback copy for %s', (category, en, zh) => {
    const payload = { category, title: ' ' };
    expect(formatLiveEventMessage(kind, '', 'en', payload)).toEqual({ summary: en });
    expect(formatLiveEventMessage(kind, '', 'zh', payload)).toEqual({ summary: zh });
  });

  test.each([undefined, '{', { category: 'constructor' }])('uses a generic label for unusable payload %j', (payload) => {
    const detail = 'Review the latest run events.';
    expect(formatLiveEventMessage(kind, '', 'en', payload)).toEqual({ summary: 'Human attention required' });
    expect(formatLiveEventMessage(kind, detail, 'zh', payload)).toEqual({
      summary: '需要人工处理',
      rawDetail: detail,
    });
  });
});

describe('final gate summaries', () => {
  const noGate = "All 2 milestone(s) passed AI reviews and are merged into 'dev'. "
    + "No mechanical gate ran in this run. Ready for L0 final gate review before merging to 'main'.";
  const noGateZh = "全部 2 个里程碑已通过 AI 评审并合并到 'dev'（未执行机械门禁），等待你验收并合并到 'main'";
  const withGates = "All 2 milestone(s) passed mechanical gates and AI reviews and are merged into 'dev'. "
    + "Ready for L0 final gate review before merging to 'main'.";

  test('localizes the no-mechanical-gate summary in both languages', () => {
    expect(localizeFinalGateSummary(noGate, 'en')).toBe(noGate);
    expect(localizeFinalGateSummary(noGate, 'zh')).toBe(noGateZh);
  });

  test('still recognizes the older wording that says the gates passed', () => {
    expect(localizeFinalGateSummary(withGates, 'en')).toBe(withGates);
    expect(localizeFinalGateSummary(withGates, 'zh'))
      .toBe("全部 2 个里程碑已通过机械门禁与 AI 评审并合并到 'dev'，等待你验收并合并到 'main'");
  });

  test('leaves every other message as written', () => {
    const other = 'Milestone M1 merged into dev';
    expect(localizeFinalGateSummary(other, 'en')).toBe(other);
    expect(localizeFinalGateSummary(other, 'zh')).toBe(other);
  });
});

describe('git identity events', () => {
  test.each([
    {
      locale: 'en',
      label: 'Default commit identity set',
      summary: 'A default commit identity (VibeBaton) was set for this repository; change it with git config.',
    },
    {
      locale: 'zh',
      label: '已设默认提交身份',
      summary: '已为仓库设置默认提交身份 VibeBaton（可用 git config 修改）',
    },
  ] as const)('labels git_identity_defaulted in $locale and resolves its fallback summary', ({
    locale, label, summary,
  }) => {
    expect(translateEventKind('git_identity_defaulted', locale)).toBe(label);
    expect(formatLiveEventMessage('git_identity_defaulted', '', locale)).toEqual({ summary });
  });
});

describe('task commit failure events', () => {
  test.each([
    ['en', 'Commit failed, patch saved'],
    ['zh', '提交失败，改动已存为补丁'],
  ] as const)('labels task_commit_failed in %s', (locale, label) => {
    expect(translateEventKind('task_commit_failed', locale)).toBe(label);
  });
});

describe('plan lint events', () => {
  test.each([
    {
      kind: 'plan_lint_reported',
      enLabel: 'Plan check completed',
      zhLabel: '计划检查完成',
      enSummary: 'Plan check recorded its findings',
      zhSummary: '计划检查已记录结果',
    },
    {
      kind: 'plan_lint_failed',
      enLabel: 'Plan check failed',
      zhLabel: '计划检查失败',
      enSummary: 'Plan check could not run',
      zhSummary: '计划检查未能执行',
    },
  ])('localizes $kind in the label and summary tables for en and zh', ({
    kind, enLabel, zhLabel, enSummary, zhSummary,
  }) => {
    expect(translateEventKind(kind, 'en')).toBe(enLabel);
    expect(translateEventKind(kind, 'zh')).toBe(zhLabel);
    expect(formatLiveEventMessage(kind, '', 'en')).toEqual({ summary: enSummary });
    expect(formatLiveEventMessage(kind, '', 'zh')).toEqual({ summary: zhSummary });
  });

  test.each([
    ['plan_lint_reported', 'Plan check could not read the RFC snapshot.'],
    ['plan_lint_failed', 'Evidence file missing: 01_PLAN.dag.json'],
  ])('never renders the %s raw key in either language', (kind, note) => {
    const rawKeyPattern = /plan[_ ]lint/i;
    for (const locale of ['en', 'zh'] as const) {
      expect(translateEventKind(kind, locale)).not.toMatch(rawKeyPattern);
      expect(formatLiveEventMessage(kind, '', locale).summary).not.toMatch(rawKeyPattern);
      expect(formatLiveEventMessage(kind, note, locale).summary).not.toMatch(rawKeyPattern);
    }
  });
});

describe('scene mode events', () => {
  test.each([
    {
      kind: 'scene_domains_resolved',
      enLabel: 'Task Domains Set',
      zhLabel: '任务领域已确定',
      enSummary: "Classified each task's domain for task routing",
      zhSummary: '已识别各任务所属领域，用于匹配任务分工',
    },
    {
      kind: 'scene_fallback',
      enLabel: 'Routed Model Fallback',
      zhLabel: '分工模型改用后备',
      enSummary: 'Routed model unavailable; switched to a fallback model',
      zhSummary: '分工模型不可用，已改用后备模型',
    },
    {
      kind: 'task_scene_review_unresolved',
      enLabel: 'Per-task Review Deferred',
      zhLabel: '逐任务评审转交里程碑评审',
      enSummary: 'Per-task review was inconclusive; deferred to milestone review',
      zhSummary: '逐任务评审未得出结论，已转交里程碑评审把关',
    },
  ])('localizes $kind in the label and summary tables for en and zh', ({
    kind, enLabel, zhLabel, enSummary, zhSummary,
  }) => {
    expect(translateEventKind(kind, 'en')).toBe(enLabel);
    expect(translateEventKind(kind, 'zh')).toBe(zhLabel);
    expect(formatLiveEventMessage(kind, '', 'en')).toEqual({ summary: enSummary });
    expect(formatLiveEventMessage(kind, '', 'zh')).toEqual({ summary: zhSummary });
  });
});

describe('review tier events', () => {
  test('localizes the known-limitations event label and fallback summary', () => {
    expect(translateEventKind('review_known_limitations', 'en')).toBe('Known Limitations Noted');
    expect(translateEventKind('review_known_limitations', 'zh')).toBe('记录已知限制');
    expect(formatLiveEventMessage('review_known_limitations', '', 'en')).toEqual({
      summary: 'Review noted known limitations that do not block',
    });
    expect(formatLiveEventMessage('review_known_limitations', '', 'zh')).toEqual({
      summary: '评审记录了不阻断的已知限制',
    });
  });
});

describe('milestone remediation round events', () => {
  test('localizes milestone_fix_round and milestone_fix_round_voided labels and fallback summaries', () => {
    expect(translateEventKind('milestone_fix_round', 'en')).toBe('Milestone Fix Started');
    expect(translateEventKind('milestone_fix_round', 'zh')).toBe('开始里程碑修复');
    expect(formatLiveEventMessage('milestone_fix_round', '', 'en')).toEqual({
      summary: 'Started milestone remediation round',
    });
    expect(formatLiveEventMessage('milestone_fix_round', '', 'zh')).toEqual({
      summary: '已开始里程碑修复轮',
    });

    expect(translateEventKind('milestone_fix_round_voided', 'en')).toBe('Milestone Fix Voided');
    expect(translateEventKind('milestone_fix_round_voided', 'zh')).toBe('修复轮不计次');
    expect(formatLiveEventMessage('milestone_fix_round_voided', '', 'en')).toEqual({
      summary: 'Milestone remediation round was not counted',
    });
    expect(formatLiveEventMessage('milestone_fix_round_voided', '', 'zh')).toEqual({
      summary: '本次里程碑修复不计入轮次',
    });
  });

  test('localizes engine messages for milestone_fix_round and milestone_fix_round_voided with round numbers', () => {
    expect(
      formatLiveEventMessage('milestone_fix_round', 'Started milestone remediation round 2', 'en'),
    ).toEqual({ summary: 'Started milestone remediation round 2' });
    expect(
      formatLiveEventMessage('milestone_fix_round', 'Started milestone remediation round 2', 'zh'),
    ).toEqual({ summary: '开始第 2 轮里程碑修复' });

    expect(
      formatLiveEventMessage(
        'milestone_fix_round_voided',
        'Voided milestone fix round 1 after authentication expired',
        'en',
      ),
    ).toEqual({ summary: 'Voided milestone fix round 1 after authentication expired' });
    expect(
      formatLiveEventMessage(
        'milestone_fix_round_voided',
        'Voided milestone fix round 1 after authentication expired',
        'zh',
      ),
    ).toEqual({ summary: '登录失效，第 1 轮里程碑修复不计入轮次' });
    expect(
      formatLiveEventMessage(
        'milestone_fix_round_voided',
        'Voided milestone fix round 1 after a gate command could not start',
        'zh',
      ),
    ).toEqual({ summary: '门禁命令无法启动，第 1 轮里程碑修复不计入轮次' });
  });
});


describe('node model events', () => {
  test('node_model_updated has a label in both languages, and its English note stays readable in Chinese', () => {
    expect(translateEventKind('node_model_updated', 'en')).toBe('Models Changed');
    expect(translateEventKind('node_model_updated', 'zh')).toBe('模型已调整');
    expect(formatLiveEventMessage('node_model_updated', '', 'en')).toEqual({
      summary: 'Manually changed models for a task or milestone',
    });
    const message = 'M3-T1 execute model set to claude_sub:claude-opus-5-5@high';
    expect(formatLiveEventMessage('node_model_updated', message, 'en')).toEqual({ summary: message });
    expect(formatLiveEventMessage('node_model_updated', message, 'zh')).toEqual({
      summary: '已手动调整任务或里程碑的模型', rawDetail: message,
    });
    expect(formatLiveEventMessage('node_model_updated', 'M2 models reset to defaults', 'zh').summary).toBe('已手动调整任务或里程碑的模型');
  });
});

describe('repair contract events', () => {
  const payload = (event: RepairFixtureEvent) => JSON.parse(event.payload_json) as Record<string, unknown>;
  const format = (event: RepairFixtureEvent, locale: 'en' | 'zh') => (
    formatLiveEventMessage(event.kind, event.message, locale, event.payload_json)
  );
  const byId = new Map(V1_REPAIR_EVENTS.map((event) => [event.id, event]));
  const event = (id: number) => byId.get(id)!;
  const TARGET_MEDIUM = { role: 'bulk_worker', provider: 'codex_sub', model: 'gpt-6.2-sol', effort: 'medium', speed: '' };
  const TARGET_HIGH = { role: 'bulk_worker', provider: 'codex_sub', model: 'gpt-6.2-sol', effort: 'high', speed: '' };

  test.each([
    ['review_invalid', 'Review Output Invalid', '评审结果无效'],
    ['review_issues_updated', 'Review Issues Updated', '评审问题已更新'],
    ['repair_routing', 'Repair Routing', '修复路由'],
    ['repair_scope_checked', 'Repair Scope Checked', '修复范围已核对'],
    ['repair_stopped', 'Repair Stopped', '修复已停止'],
  ] as const)('labels %s in both languages', (kind, en, zh) => {
    expect(translateEventKind(kind, 'en')).toBe(en);
    expect(translateEventKind(kind, 'zh')).toBe(zh);
  });

  test('golden v1 events produce localized summaries in both languages without raw keys', () => {
    for (const item of V1_REPAIR_EVENTS) {
      const en = format(item, 'en');
      const zh = format(item, 'zh');
      expect(translateEventKind(item.kind, 'en'), item.kind).not.toMatch(CJK_REGEX);
      expect(translateEventKind(item.kind, 'zh'), item.kind).toMatch(CJK_REGEX);
      expect(en.summary, `${item.kind}: ${en.summary}`).not.toMatch(CJK_REGEX);
      expect(zh.summary, `${item.kind}: ${zh.summary}`).toMatch(CJK_REGEX);
      expect(en.summary).not.toContain(item.kind);
      expect(zh.summary).not.toContain(item.kind);
      expect(en.summary).not.toMatch(/\$0(?:\.00)?\b/);
      expect(zh.summary).not.toMatch(/\$0(?:\.00)?\b/);
    }
  });

  test('review_invalid explains the format error and states that no repair round was consumed', () => {
    const invalid = event(42);
    const en = format(invalid, 'en');
    const zh = format(invalid, 'zh');
    expect(en.summary).toContain('rv-t1-2');
    expect(en.summary).toContain('No repair round was consumed');
    expect(en.summary).toMatch(/re-reviewing/i);
    expect(en.rawDetail).toBeUndefined();
    expect(zh.summary).toContain('rv-t1-2');
    expect(zh.summary).toContain('未消耗修复轮次');
    expect(zh.summary).toMatch(/重新评审/);
    expect(zh.summary).toMatch(/补正/);

    const waiting = formatLiveEventMessage('review_invalid', '', 'en', {
      review_id: 'rv-9', action: 'wait', correction: 1, error: "Missing issue_checks: ['B002']",
    });
    const waitingZh = formatLiveEventMessage('review_invalid', '', 'zh', {
      review_id: 'rv-9', action: 'wait', correction: 1, error: "Missing issue_checks: ['B002']",
    });
    expect(waiting.summary).toContain('B002');
    expect(waiting.summary).toContain('waiting for human decision');
    expect(waiting.summary).toContain('No repair round was consumed');
    expect(waitingZh.summary).toContain('B002');
    expect(waitingZh.summary).toContain('等待人工处理');
    expect(waitingZh.summary).toContain('未消耗修复轮次');
  });

  test('review_issues_updated lists verdict and issue IDs for new, open, regression and resolved groups', () => {
    const created = format(event(22), 'en');
    expect(created.summary).toContain('rv-t1-1');
    expect(created.summary).toContain('rejected');
    expect(created.summary).toContain('1 new (B001)');
    expect(format(event(22), 'zh').summary).toBe('评审 rv-t1-1 打回 · 新增 1 项（B001）');

    const resolved = format(event(45), 'en');
    expect(resolved.summary).toContain('rv-t1-2');
    expect(resolved.summary).toContain('passed');
    expect(resolved.summary).toContain('1 resolved (B001)');
    expect(format(event(45), 'zh').summary).toBe('评审 rv-t1-2 通过 · 已解决 1 项（B001）');

    const persistent = format(event(59), 'zh');
    expect(persistent.summary).toBe('评审 rv-t2-2 打回 · 仍未解决 1 项（B001）');

    const mixed = formatLiveEventMessage('review_issues_updated', '', 'en', {
      review_id: 'rv-3', verdict: 'MAJOR_REWORK',
      new_finding: ['B004'], persistent: ['B001'], regression: ['B002'], resolved: ['B003'],
    });
    expect(mixed.summary).toContain('major rework');
    expect(mixed.summary).toContain('1 new (B004)');
    expect(mixed.summary).toContain('1 still open (B001)');
    expect(mixed.summary).toContain('1 regression (B002)');
    expect(mixed.summary).toContain('1 resolved (B003)');
  });

  test('repair_routing keeps planned targets distinct from actual calls and separates fallback from step-up', () => {
    const planEn = format(event(30), 'en').summary;
    const planZh = format(event(30), 'zh').summary;
    expect(planEn).toContain('Repair round 1 plan');
    expect(planEn).toContain('planned target');
    expect(planEn).toContain('gpt-6.2-sol@medium');
    expect(planEn).toContain('1 rejection');
    expect(planEn).toContain('repair rounds 0/2');
    expect(planEn).toContain('first rejection');
    expect(planEn).not.toMatch(/actual call/i);
    expect(planZh).toContain('修复第 1 轮计划');
    expect(planZh).toContain('计划目标');
    expect(planZh).toContain('gpt-6.2-sol@medium');
    expect(planZh).toContain('1 次打回');
    expect(planZh).toContain('修复轮次 0/2');
    expect(planZh).toContain('首次打回');
    expect(planZh).not.toContain('实际调用');

    const fallbackEn = format(event(35), 'en').summary;
    const fallbackZh = format(event(35), 'zh').summary;
    expect(fallbackEn).toContain('Repair round 1 actual call');
    expect(fallbackEn).toContain('OpenAI API/gpt-6.2-sol@high');
    expect(fallbackEn).toContain('availability fallback');
    expect(fallbackEn).not.toMatch(/step.?up/i);
    expect(fallbackEn).not.toMatch(/role takeover/i);
    expect(fallbackZh).toContain('修复第 1 轮实际调用');
    expect(fallbackZh).toContain('OpenAI API/gpt-6.2-sol@high');
    expect(fallbackZh).toContain('可用性回退');
    expect(fallbackZh).not.toContain('升档');
    expect(fallbackZh).not.toContain('角色接管');

    const stepPlanEn = format(event(60), 'en').summary;
    const stepPlanZh = format(event(60), 'zh').summary;
    expect(stepPlanEn).toContain('planned target');
    expect(stepPlanEn).toContain('@medium');
    expect(stepPlanEn).toContain('@high');
    expect(stepPlanEn).toContain('2 rejections');
    expect(stepPlanEn).not.toMatch(/actual call/i);
    expect(stepPlanZh).toContain('计划目标');
    expect(stepPlanZh).toContain('原目标');
    expect(stepPlanZh).toContain('@medium');
    expect(stepPlanZh).toContain('@high');
    expect(stepPlanZh).not.toContain('实际调用');

    const stepEn = format(event(63), 'en').summary;
    const stepZh = format(event(63), 'zh').summary;
    expect(stepEn).toContain('Repair round 2 actual call');
    expect(stepEn).toContain('OpenAI Codex/gpt-6.2-sol@high');
    expect(stepEn).toContain('capability step-up');
    expect(stepEn).toContain('second rejection');
    expect(stepZh).toContain('修复第 2 轮实际调用');
    expect(stepZh).toContain('OpenAI Codex/gpt-6.2-sol@high');
    expect(stepZh).toContain('能力升档');
    expect(stepZh).toContain('第二次打回');

    const takeover = formatLiveEventMessage('repair_routing', '', 'en', {
      phase: 'result', round: 1, status: 'ok', role_takeover: true,
      capability_upgrade: false, availability_fallback: false,
      actual_target: { ...TARGET_MEDIUM, role: 'critical_executor' },
    });
    expect(takeover.summary).toContain('role takeover');
    expect(takeover.summary).not.toMatch(/step.?up/i);
    expect(takeover.summary).not.toContain('availability fallback');
  });

  test('repair_routing reports stops, waits and restricted upgrades as plans without an actual call', () => {
    const stopped = formatLiveEventMessage('repair_routing', '', 'en', {
      phase: 'plan', round: 2, status: 'stop', reason: 'locked',
      valid_rejects: 2, repairs_used: 1, repair_limit: 2, planned_target: TARGET_HIGH,
    });
    const stoppedZh = formatLiveEventMessage('repair_routing', '', 'zh', {
      phase: 'plan', round: 2, status: 'stop', reason: 'locked',
      valid_rejects: 2, repairs_used: 1, repair_limit: 2, planned_target: TARGET_HIGH,
    });
    expect(stopped.summary).toContain('stopped before dispatch');
    expect(stopped.summary).toContain('no model was called');
    expect(stopped.summary).toContain('Upgrade restricted: automatic upgrade is locked');
    expect(stopped.summary).toContain('planned target');
    expect(stopped.summary).not.toMatch(/actual call/i);
    expect(stoppedZh.summary).toContain('派发前停止，未调用模型');
    expect(stoppedZh.summary).toContain('升档受限：自动升档已锁定');
    expect(stoppedZh.summary).toContain('计划目标');
    expect(stoppedZh.summary).not.toContain('实际调用');

    const waiting = formatLiveEventMessage('repair_routing', '', 'zh', {
      phase: 'plan', round: 1, status: 'wait', reason: 'cooldown', planned_target: TARGET_MEDIUM,
    });
    expect(waiting.summary).toContain('等待可用目标');
    expect(waiting.summary).toContain('计划目标');
    expect(waiting.summary).toContain('服务商冷却中');
    expect(waiting.summary).not.toContain('实际调用');

    const resultWithoutCall = formatLiveEventMessage('repair_routing', '', 'en', {
      phase: 'result', round: 1, status: 'error', reason: 'unavailable', planned_target: TARGET_MEDIUM,
    });
    expect(resultWithoutCall.summary).toContain('no model was called');
    expect(resultWithoutCall.summary).toContain('planned target');
    expect(resultWithoutCall.summary).toContain('Upgrade restricted: no target is available');
    expect(resultWithoutCall.summary).not.toMatch(/actual call/i);
  });

  test('repair_stopped reports budget, rejections, rounds, unresolved IDs and restricted upgrades', () => {
    const en = format(event(67), 'en');
    const zh = format(event(67), 'zh');
    expect(en.summary).toContain('Repair stopped');
    expect(en.summary).toContain('repair budget exhausted');
    expect(en.summary).toContain('3 rejections');
    expect(en.summary).toContain('repair rounds 2/2');
    expect(en.summary).toContain('unresolved B001');
    expect(zh.summary).toContain('修复已停止');
    expect(zh.summary).toContain('修复预算已用尽');
    expect(zh.summary).toContain('3 次打回');
    expect(zh.summary).toContain('修复轮次 2/2');
    expect(zh.summary).toContain('未解决 B001');

    const restricted = formatLiveEventMessage('repair_stopped', '', 'zh', {
      reason: 'locked', valid_rejects: 2, repairs_used: 1, repair_limit: 2, unresolved: ['B002'],
    });
    expect(restricted.summary).toContain('升档受限：自动升档已锁定');
    expect(restricted.summary).toContain('2 次打回');
    expect(restricted.summary).toContain('修复轮次 1/2');
    expect(restricted.summary).toContain('未解决 B002');

    expect(formatLiveEventMessage('repair_stopped', '', 'en', { reason: 'pending_task_decision' }).summary)
      .toContain('waiting for human decision');
    expect(formatLiveEventMessage('repair_stopped', '', 'zh', { reason: 'pending_task_decision' }).summary)
      .toContain('等待人工处理');
    expect(formatLiveEventMessage('repair_stopped', '', 'en', { reason: 'pending_milestone_review' }).summary)
      .toContain('waiting for milestone review');
  });

  test('repair_scope_checked shows review and human states with counts, IDs and no paths or evidence keys', () => {
    const scope = {
      result: 'pending_review', issue_ids: ['B001', 'B002'], file_count: 2, block_count: 3,
      repairs_used: 1, evidence_key: 'repair/secret-key', missing: [{ path: 'D:\\secret\\file.ts' }],
    };
    const en = formatLiveEventMessage('repair_scope_checked', '', 'en', scope);
    const zh = formatLiveEventMessage('repair_scope_checked', '', 'zh', JSON.stringify(scope));
    expect(en).toEqual({
      summary: 'Repair scope check: awaiting review · issues B001, B002 · 2 files, 3 blocks · repair rounds used 1',
    });
    expect(zh).toEqual({
      summary: '修复范围核对：等待评审 · 问题 B001、B002 · 2 个文件、3 个变更块 · 已用修复轮次 1',
    });
    for (const summary of [en.summary, zh.summary]) {
      expect(summary).not.toContain('secret');
      expect(summary).not.toContain('D:\\');
      expect(summary).not.toContain('repair/');
    }

    const auth = formatLiveEventMessage('repair_scope_checked', '', 'en', { result: 'authorization_required', file_count: 1 });
    expect(auth.summary).toBe('Repair scope check: waiting for human file approval · 1 file');
    expect(formatLiveEventMessage('repair_scope_checked', '', 'zh', { result: 'authorization_required', file_count: 1 }).summary)
      .toBe('修复范围核对：等待人工批准文件范围 · 1 个文件');
    const failed = formatLiveEventMessage('repair_scope_checked', '', 'en', {
      result: 'gate_failed', environment_error: true, file_count: 1, block_count: 1, violation: 'GitError',
    });
    expect(failed.summary).toContain('mechanical gate failed');
    expect(failed.summary).toContain('gate environment error');
    expect(failed.summary).toContain('Git check failed');
    expect(formatLiveEventMessage('repair_scope_checked', '', 'zh', { result: 'blocked' }).summary)
      .toContain('被写入方标记为阻塞');
  });

  test('role calls with purpose distinguish delegated review, same-model calls and format corrections', () => {
    const delegated = format(event(43), 'en');
    const delegatedZh = format(event(43), 'zh');
    expect(delegated.summary).toContain('Task Review');
    expect(delegated.summary).toContain('Format Correction 1');
    expect(delegated.summary).toContain('L1 Milestone Reviewer');
    expect(delegated.summary).toContain('OpenAI Codex/gpt-6.2-astra@xhigh');
    expect(delegated.summary).not.toMatch(/\bMilestone Review\b/);
    expect(delegatedZh.summary).toContain('任务评审');
    expect(delegatedZh.summary).toContain('格式补正 1');
    expect(delegatedZh.summary).toContain('L1 里程碑评审');
    expect(delegatedZh.summary).toContain('OpenAI Codex/gpt-6.2-astra@xhigh');
    expect(delegatedZh.summary).not.toMatch(/^里程碑评审/);

    const completed = format(event(44), 'en').summary;
    expect(completed).toContain('Task Review');
    expect(completed).toContain('Format Correction 1');
    expect(completed).toContain('Completed L1 Milestone Reviewer (OpenAI Codex/gpt-6.2-astra@xhigh) in 30.0s');
    expect(completed).toContain('30.0s');
    expect(format(event(44), 'zh').summary).toContain('完成 L1 里程碑评审（OpenAI Codex/gpt-6.2-astra@xhigh），用时 30.0 秒');

    const executor = format(event(10), 'en').summary;
    const reviewer = format(event(20), 'en').summary;
    expect(executor).toContain('Task Execution');
    expect(reviewer).toContain('Task Review');
    expect(executor).toContain('OpenAI Codex/gpt-6.2-sol@medium');
    expect(reviewer).toContain('OpenAI Codex/gpt-6.2-sol@high');
    expect(format(event(10), 'zh').summary).toContain('任务执行');
    expect(format(event(20), 'zh').summary).toContain('任务评审');

    const repairCall = format(event(55), 'en').summary;
    expect(repairCall).toContain('Task Repair');
    expect(repairCall).toContain('Round 1');
    expect(repairCall).toContain('gpt-6.2-sol@medium');
    expect(format(event(55), 'zh').summary).toContain('第 1 轮');
  });

  test('legacy role calls without purpose keep their existing wording', () => {
    for (const item of LEGACY_REPAIR_EVENTS) {
      if (item.kind !== 'role_invoked' && item.kind !== 'role_completed') continue;
      expect(format(item, 'en')).toEqual(formatLiveEventMessage(item.kind, item.message, 'en'));
      expect(format(item, 'zh')).toEqual(formatLiveEventMessage(item.kind, item.message, 'zh'));
    }
    expect(formatLiveEventMessage('role_invoked', 'Invoking bulk_worker (codex_sub/gpt-6.2-sol)', 'en', {
      artifact_key: 'T1_exec_1',
    })).toEqual({ summary: 'Invoking L3 Bulk Worker (codex_sub/gpt-6.2-sol)' });
    expect(formatLiveEventMessage('role_completed', 'Completed bulk_worker (codex_sub/gpt-6.2-sol) in 30.0s (ok)', 'en', {
      role: 'bulk_worker', provider: 'codex_sub', model: 'gpt-6.2-sol', duration_sec: 30, status: 'ok',
    })).toEqual({ summary: 'Completed L3 Bulk Worker (codex_sub/gpt-6.2-sol) in 30.0s · ok' });
  });

  test('new events ignore untrusted message text and only use allowlisted metadata', () => {
    const malicious = '[click](javascript:alert(1)) D:\\secret\\file.ts https://evil.example/x';
    const samples: [string, Record<string, unknown>][] = [
      ['review_invalid', payload(event(42))],
      ['review_issues_updated', payload(event(22))],
      ['repair_routing', payload(event(30))],
      ['repair_stopped', payload(event(67))],
      ['repair_scope_checked', { result: 'pending_review', issue_ids: ['B001'], file_count: 1, block_count: 2 }],
    ];
    for (const [kind, data] of samples) {
      for (const locale of ['en', 'zh'] as const) {
        const formatted = formatLiveEventMessage(kind, malicious, locale, data);
        expect(formatted.summary).not.toContain('javascript:');
        expect(formatted.summary).not.toContain('secret');
        expect(formatted.summary).not.toContain('D:\\');
        expect(formatted.summary).not.toContain('https://');
        expect(formatted.rawDetail).toBeUndefined();
      }
    }
    for (const locale of ['en', 'zh'] as const) {
      const withoutPayload = formatLiveEventMessage('repair_stopped', malicious, locale);
      expect(withoutPayload.summary).not.toContain('javascript:');
      expect(withoutPayload.summary).toBe(locale === 'en' ? 'Repair stopped' : '修复已停止');
      expect(withoutPayload.rawDetail).toBe(malicious);
      const badReason = formatLiveEventMessage('repair_stopped', '', locale, {
        reason: '[click](javascript:alert(1))', unresolved: ['[x](javascript:alert(1))', 'B001'],
      });
      expect(badReason.summary).not.toContain('javascript:');
      expect(badReason.summary).toContain('B001');
    }
  });
});

describe('translateCallPurpose', () => {
  test('names the seat of every repair-contract purpose in both locales and ignores older calls', () => {
    const purposes = ['task_execute', 'task_repair', 'task_review', 'task_scope_review',
      'milestone_repair', 'milestone_review', 'merge_conflict'] as const;
    for (const purpose of purposes) {
      const en = translateCallPurpose(purpose, 'en');
      const zh = translateCallPurpose(purpose, 'zh');
      expect(en).toMatch(/^[A-Z][A-Za-z ]+$/);
      expect(zh).toMatch(CJK_REGEX);
    }
    // A task review by the milestone reviewer is still the task's review seat.
    expect(translateCallPurpose('task_review', 'en')).toBe('Task Review');
    expect(translateCallPurpose('task_review', 'zh')).toBe('任务评审');
    for (const value of [undefined, null, '', 'milestone_reviewer', 'toString', '__proto__', 3]) {
      expect(translateCallPurpose(value, 'en')).toBeNull();
      expect(translateCallPurpose(value, 'zh')).toBeNull();
    }
  });
});

test.each(receiptCases)('%s live gate verdict preserves the original note', (_, receipts, state) => {
  const [en, zh] = state === 'passed' ? ['Passed', '通过'] : state === 'failed' ? ['Failed', '未通过'] : ['Unconfirmed', '未确认'];
  for (const locale of ['en', 'zh'] as const) {
    const result = formatLiveEventMessage('gate_receipt', 'original', locale, JSON.stringify(receipts[0]));
    expect(result.summary).toBe(locale === 'zh' ? '门禁回执 · ' + zh : 'Gate receipt · ' + en);
    expect(result.rawDetail).toBe('original');
  }
});

describe('liveEvents runtime guards', () => {
  test.each(['en', 'zh'] as const)('omits invalid clock suffix for out-of-range reset_at in %s', (locale) => {
    const payload = { provider: 'claude_sub', wait_sec: 120, reset_at: 1e16 };
    const waiting = formatLiveEventMessage('quota_waiting_until_reset', '', locale, payload);
    expect(waiting.summary).not.toContain('NaN');
    expect(waiting.summary).not.toMatch(/resets \d|预计 .* 重置/);

    const rateLimited = formatLiveEventMessage('quota_rate_limited', '', locale, payload);
    expect(rateLimited.summary).not.toContain('NaN');
    expect(rateLimited.summary).not.toMatch(/resets at|预计 .* 重置/);
    expect(rateLimited.summary).toContain('Claude Code');
  });

  test('guards Object.prototype keys against colliding with plain lookup maps', () => {
    for (const key of ['toString', 'constructor', 'valueOf']) {
      for (const locale of ['en', 'zh'] as const) {
        expect(translateEventKind(key, locale)).toBe(key);
        expect(translateTier(key, locale)).toBe(key);

        const emptyKind = formatLiveEventMessage(key, '', locale);
        expect(emptyKind.summary).toBe(locale === 'en' ? 'Event recorded' : '已记录事件');

        const modeEvent = formatLiveEventMessage('run_created', `Run created in ${key} mode`, locale);
        expect(modeEvent.summary).not.toContain('native code');
        expect(modeEvent.summary).toContain(key);

        const cliEvent = formatLiveEventMessage('task_exec_error', `CLI execution failed (${key})`, locale);
        expect(cliEvent.summary).not.toContain('native code');
        expect(cliEvent.summary).toContain(key);

        const repairStopped = formatLiveEventMessage('repair_stopped', '', locale, { reason: key });
        expect(repairStopped.summary).not.toContain('undefined');
        expect(repairStopped.summary).not.toContain('native code');

        const roleCall = formatLiveEventMessage('role_invoked', `Invoking bulk_worker (codex_sub/gpt-6.2-sol)`, locale, {
          purpose: key,
        });
        expect(roleCall.summary).not.toContain('undefined');
        expect(roleCall.summary).not.toContain('native code');
      }
    }
  });
});
