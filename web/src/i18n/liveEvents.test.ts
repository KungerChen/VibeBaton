import { describe, expect, test } from 'vitest';
import { formatLiveEventMessage, localizeFinalGateSummary, translateEventKind, translateTier } from './liveEvents';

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
    ['quota_rate_limited', '供应方触发限流，等待冷却'],
    ['milestone_fix_applied', '已应用里程碑修复'],
    ['criterion_binding_confirmed', '验收条件绑定已确认'],
    ['run_paused', '运行已暂停'],
    ['run_resumed', '运行已恢复'],
    ['executor_recovered', '后台进程意外中断，已暂停并保留进度'],
    ['human_resolved', '已处理人工裁决'],
    ['human_decision', '已记录人工决定'],
    ['gate_receipt', '已记录门禁回执'],
    ['plan_flow_selected', '已选择执行流程'],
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
    ['milestone_signoff_recorded', 'Milestone sign-off recorded', '已登记里程碑签字'],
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
    ['waiting_human', 'Human decision · Human decision required', '人工裁决 · 等待人工裁决'],
    ['ready_for_final_gate', 'Final gate · Ready for final gate', '终审 · 待终审合入'],
    ['failed', 'Failed · Run failed', '失败 · 运行失败'],
    ['paused', 'Paused · Run paused', '暂停 · 运行已暂停'],
    ['long_cooldown', 'Quota cooldown · Provider quota cooldown', '配额冷却 · 供应方配额冷却中'],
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
  const noGateZh = "全部 2 个里程碑已通过 AI 审校并合入 'dev'（未执行机械门禁），等待 L0 终审合入 'main'";
  const withGates = "All 2 milestone(s) passed mechanical gates and AI reviews and are merged into 'dev'. "
    + "Ready for L0 final gate review before merging to 'main'.";

  test('localizes the no-mechanical-gate summary in both languages', () => {
    expect(localizeFinalGateSummary(noGate, 'en')).toBe(noGate);
    expect(localizeFinalGateSummary(noGate, 'zh')).toBe(noGateZh);
  });

  test('still recognizes the older wording that says the gates passed', () => {
    expect(localizeFinalGateSummary(withGates, 'en')).toBe(withGates);
    expect(localizeFinalGateSummary(withGates, 'zh'))
      .toBe("全部 2 个里程碑已通过机械门禁与 AI 审校并合入 'dev'，等待 L0 终审合入 'main'");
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
      zhLabel: '逐任务审核转交评审',
      enSummary: 'Per-task review was inconclusive; deferred to milestone review',
      zhSummary: '逐任务审核未得出结论，已转交里程碑评审把关',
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
