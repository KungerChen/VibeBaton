import { expect, test } from 'vitest';
import { PRESET_REGISTRY } from './presets';
import starterPreset from '../../../presets/starter_2tier.baton.json';
import { loadPreset } from './presets/loadPreset';

const EXPECTED_PRESET_IDS = [
  'claude_only_3tier',
  'codex_only_3tier',
  'deepseek_bulk_factory',
  'flagship_4tier',
  'review_only_audit',
  'solo_coder_3tier',
  'specialist_panel',
  'starter_2tier',
];

test('注册表包含全部八个内置预设', () => {
  expect(PRESET_REGISTRY.map(graph => graph.id).sort()).toStrictEqual(EXPECTED_PRESET_IDS);
});

test.each([
  { id: 'wrong' },
  { schema_version: '2.0' },
  { category: 'unknown' },
  { cost_tier: 'unknown' },
  { edges: [{ id: 'broken', source: 'plan', target: 'missing' }] },
])('加载时拒绝无效预设 %j', change => {
  expect(() => loadPreset('starter_2tier', { ...starterPreset, ...change })).toThrow(/starter_2tier/);
});
