import { expect, test } from 'vitest';
import { classifyOption, sortModelPickerOptions, type ModelPickerSortContext } from './modelPickerSort';

const ctx: ModelPickerSortContext = {
  readyProviders: new Set(['codex_sub', 'claude_sub', 'agy_sub', 'test_http']),
  cooldownProviders: ['claude_sub', 'test_http'],
  subscriptionOnly: true,
};

test('费用锁优先于冷却，冷却优先于就绪，未知渠道沿用费用锁规则', () => {
  const classify = (provider: string) => classifyOption({ provider }, ctx);
  expect(classify('codex_sub')).toEqual({ rank: 0, hint: null });
  expect(classify('gemini_sub')).toEqual({ rank: 1, hint: 'not_ready' });
  expect(classify('claude_sub')).toEqual({ rank: 2, hint: 'cooldown' });
  expect(classify('test_http')).toEqual({ rank: 3, hint: 'metered_locked' });
  expect(classify('unknown')).toEqual({ rank: 3, hint: 'metered_locked' });
  expect(classifyOption({ provider: 'test_http' }, { readyProviders: [] })).toEqual({ rank: 1, hint: 'not_ready' });
  expect(classifyOption({ provider: 'test_http' }, {})).toEqual({ rank: 0, hint: null });
});

test('缺省返回原数组，排序保留同级顺序与选项引用', () => {
  const options = Object.freeze([
    'test_http', 'claude_sub', 'codex_sub', 'gemini_sub', 'agy_sub', 'claude_sub', 'dsh_deepseek',
  ].map((provider, id) => ({ provider, id })));
  expect(sortModelPickerOptions(options)).toBe(options);
  const sorted = sortModelPickerOptions(options, ctx);
  expect(sorted.map(option => option.id)).toEqual([2, 4, 3, 1, 5, 0, 6]);
  for (const option of sorted) expect(option).toBe(options[option.id]);
});
