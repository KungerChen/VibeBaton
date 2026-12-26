import { expect, test } from 'vitest';
import { LAUNCH_NOW_SEC, launchInput } from '../../testSupport/launch';
import { launchReadiness, type LaunchReadinessResult } from './launchReadiness';

function expectConsistent(result: LaunchReadinessResult) {
  expect(result.pendingCount).toBe(result.items.length);
  return result;
}

const quota = { provider: 'codex_sub', cooldown_until: LAUNCH_NOW_SEC + 60 };
const partial = launchInput({
  readiness: { state: 'partial', reasons: [
    { code: 'tools_unavailable', providers: ['a'] },
    { code: 'tools_unavailable', providers: ['a', 'b'] },
  ] },
});

test('部分就绪合并工具原因，当前阵容冷却优先，检查中保留原因但不增加计数', () => {
  const tools = { code: 'tools_unavailable', providers: ['a', 'b'] };
  expect(launchReadiness(partial)).toEqual({ state: 'partial', pendingCount: 1, items: [tools] });
  const input = { ...partial, quotas: [quota, quota] };
  const items = [
    { code: 'cooldown', quota: expect.objectContaining({ provider: quota.provider, remainingSec: 60 }) },
    tools,
  ];
  expect(launchReadiness(input)).toEqual({ state: 'cooldown', pendingCount: 2, items });
  expect(launchReadiness({ ...input, checking: true })).toEqual({ state: 'checking', pendingCount: 2, items });
  expect(launchReadiness(launchInput({ readiness: null }))).toEqual({ state: 'checking', pendingCount: 0, items: [] });
});

test('开始施工与工作区硬阻塞优先于检查和冷却，同一原因只计一次', () => {
  const input = launchInput({
    checking: true, quotas: [quota], blockingReasons: [' busy ', 'busy', ' '],
    readiness: { state: 'blocked', reasons: [{ code: 'no_git' }, { code: 'no_git' }, { code: 'no_team' }] },
  });
  const before = structuredClone(input);
  const result = launchReadiness(input);
  expect(result.state).toBe('blocked');
  expect(result.items.map(item => item.code)).toEqual(['launch_blocked', 'no_git', 'no_team', 'cooldown']);
  expect(result.pendingCount).toBe(result.items.length);
  expect(launchReadiness(input)).toEqual(result);
  expect(input).toEqual(before);
  expect(launchReadiness(launchInput({ blockingReasons: ['busy'] })).state).toBe('blocked');
  expect(launchReadiness(launchInput({ readiness: input.readiness })).state).toBe('blocked');
});

test('检查失败覆盖上次就绪结论，重新检查中仍阻塞', () => {
  expect(launchReadiness(launchInput({ failed: true, checking: true }))).toEqual({
    state: 'blocked', pendingCount: 1, items: [{ code: 'check_failed' }],
  });
});

test('到期和无关渠道不留冷却提示，重置窗口按显式秒数判断', () => {
  const input = launchInput({ quotas: [quota, { provider: 'other', reset_at: LAUNCH_NOW_SEC + 120 }] });
  expect(launchReadiness({ ...input, nowSec: quota.cooldown_until })).toEqual({
    state: 'ready', pendingCount: 0, items: [],
  });
  expect(launchReadiness({ ...input, requiredProviders: ['other'] })).toMatchObject({
    state: 'cooldown', pendingCount: 1, items: [{ code: 'cooldown', quota: { kind: 'reset_window', remainingSec: 120 } }],
  });
});

test('检查失败时旧工作区结论失效，独立开始施工限制与冷却仍生效并保持计数一致', () => {
  const old = {
    state: 'blocked' as const,
    reasons: [
      { code: 'no_git' as const },
      { code: 'tools_unavailable' as const, providers: ['legacy'] },
    ],
  };
  const input = launchInput({
    failed: true, checking: true, readiness: old,
    blockingReasons: ['busy', ' busy ', ''], quotas: [quota, quota],
  });
  const result = expectConsistent(launchReadiness(input));
  expect(result.state).toBe('blocked');
  expect(result.items).toEqual([
    { code: 'check_failed' },
    { code: 'launch_blocked', message: 'busy' },
    { code: 'cooldown', quota: expect.objectContaining({ provider: 'codex_sub', kind: 'cooldown', remainingSec: 60 }) },
  ]);
  expect(result.items.some(item => item.code === 'no_git' || item.code === 'tools_unavailable')).toBe(false);

  const withOldConclusion = expectConsistent(launchReadiness({ ...input, failed: false, checking: false }));
  expect(withOldConclusion.state).toBe('blocked');
  expect(withOldConclusion.items.map(item => item.code)).toEqual([
    'launch_blocked', 'no_git', 'cooldown', 'tools_unavailable',
  ]);
  expect(withOldConclusion.items.find(item => item.code === 'tools_unavailable')).toEqual({
    code: 'tools_unavailable', providers: ['legacy'],
  });
});

test('重复原因、重复工作区项与重复渠道各只计一次，pendingCount 等于结构化项数', () => {
  const input = launchInput({
    blockingReasons: [' busy ', 'busy', 'no key', ' no key ', '\t'],
    readiness: {
      state: 'blocked',
      reasons: [
        { code: 'no_git' },
        { code: 'no_git' },
        { code: 'no_commits' },
        { code: 'tools_unavailable', providers: ['a', 'a', 'b'] },
        { code: 'tools_unavailable', providers: ['b', 'c'] },
      ],
    },
    quotas: [quota, quota, { provider: 'other', reset_at: LAUNCH_NOW_SEC + 90 }],
  });
  const result = expectConsistent(launchReadiness(input));
  expect(result.state).toBe('blocked');
  expect(result.items).toEqual([
    { code: 'launch_blocked', message: 'busy' },
    { code: 'launch_blocked', message: 'no key' },
    { code: 'no_git' },
    { code: 'no_commits' },
    { code: 'cooldown', quota: expect.objectContaining({ provider: 'codex_sub', remainingSec: 60 }) },
    { code: 'tools_unavailable', providers: ['a', 'b', 'c'] },
  ]);
  const keys = result.items.map(item => item.code === 'launch_blocked'
    ? `launch_blocked:${item.message}`
    : item.code === 'cooldown' ? `cooldown:${item.quota.provider}` : item.code);
  expect(new Set(keys).size).toBe(result.items.length);
  expect(result.items.filter(item => item.code === 'cooldown')).toHaveLength(1);
});

test('冷却到期边界按严格大于 nowSec 判断，重置窗口同样在到点解除', () => {
  const cooldownInput = launchInput({
    quotas: [{ provider: 'codex_sub', cooldown_until: LAUNCH_NOW_SEC + 1 }],
  });
  const active = expectConsistent(launchReadiness(cooldownInput));
  expect(active.state).toBe('cooldown');
  expect(active.items).toEqual([{
    code: 'cooldown',
    quota: expect.objectContaining({
      provider: 'codex_sub', kind: 'cooldown', targetSec: LAUNCH_NOW_SEC + 1, remainingSec: 1,
    }),
  }]);
  expect(launchReadiness({ ...cooldownInput, nowSec: LAUNCH_NOW_SEC + 1 })).toEqual({
    state: 'ready', pendingCount: 0, items: [],
  });
  expect(launchReadiness({ ...cooldownInput, nowSec: LAUNCH_NOW_SEC + 2 })).toEqual({
    state: 'ready', pendingCount: 0, items: [],
  });

  const resetInput = launchInput({
    requiredProviders: ['other'],
    quotas: [{ provider: 'other', reset_at: LAUNCH_NOW_SEC + 30 }],
  });
  const reset = expectConsistent(launchReadiness(resetInput));
  expect(reset.state).toBe('cooldown');
  expect(reset.items).toEqual([{
    code: 'cooldown',
    quota: expect.objectContaining({
      provider: 'other', kind: 'reset_window', targetSec: LAUNCH_NOW_SEC + 30, remainingSec: 30,
    }),
  }]);
  expect(launchReadiness({ ...resetInput, nowSec: LAUNCH_NOW_SEC + 30 })).toEqual({
    state: 'ready', pendingCount: 0, items: [],
  });
});

test('无关渠道与空阵容不因冷却阻塞，多个必用渠道各计一项', () => {
  const other = { provider: 'other', cooldown_until: LAUNCH_NOW_SEC + 120 };
  const unrelated = expectConsistent(launchReadiness(launchInput({ quotas: [other] })));
  expect(unrelated).toEqual({ state: 'ready', pendingCount: 0, items: [] });
  const empty = expectConsistent(launchReadiness(launchInput({ requiredProviders: [], quotas: [quota, other] })));
  expect(empty).toEqual({ state: 'ready', pendingCount: 0, items: [] });

  const both = expectConsistent(launchReadiness(launchInput({
    requiredProviders: ['other', 'codex_sub'],
    quotas: [quota, other, quota],
  })));
  expect(both.state).toBe('cooldown');
  expect(both.pendingCount).toBe(2);
  const providers = both.items.flatMap(item => item.code === 'cooldown' ? [item.quota.provider] : []);
  expect(providers.sort()).toEqual(['codex_sub', 'other']);
});

test('检查中保留冷却项但不增加计数，缺失工作区按检查中处理', () => {
  const checkingReady = expectConsistent(launchReadiness(launchInput({ checking: true })));
  expect(checkingReady).toEqual({ state: 'checking', pendingCount: 0, items: [] });

  const waiting = expectConsistent(launchReadiness(launchInput({ readiness: null, quotas: [quota] })));
  expect(waiting.state).toBe('checking');
  expect(waiting.pendingCount).toBe(1);
  expect(waiting.items).toEqual([
    { code: 'cooldown', quota: expect.objectContaining({ provider: 'codex_sub', remainingSec: 60 }) },
  ]);

  const checkingWithQuota = expectConsistent(launchReadiness(launchInput({ checking: true, quotas: [quota] })));
  expect(checkingWithQuota.state).toBe('checking');
  expect(checkingWithQuota.pendingCount).toBe(1);
  expect(checkingWithQuota.items).toEqual(waiting.items);
});

test('部分就绪由缺失工具或显式部分状态产生，合并后的结构化原因与计数一致', () => {
  const missing = expectConsistent(launchReadiness(launchInput({
    readiness: {
      state: 'ready',
      reasons: [
        { code: 'tools_unavailable', providers: ['b', 'a', 'b'] },
        { code: 'tools_unavailable', providers: ['c', 'a'] },
      ],
    },
  })));
  expect(missing.state).toBe('partial');
  expect(missing.pendingCount).toBe(1);
  expect(missing.items).toEqual([{ code: 'tools_unavailable', providers: ['b', 'a', 'c'] }]);

  const partialNoReasons = expectConsistent(launchReadiness(launchInput({
    readiness: { state: 'partial', reasons: [] },
  })));
  expect(partialNoReasons).toEqual({ state: 'partial', pendingCount: 0, items: [] });
});
