import { expect, test } from 'vitest';
import { PRESET_REGISTRY } from './presets';
import snapshot from './presets/__tests__/before-migration.json';
import { loadPreset } from './presets/loadPreset';

test('注册表包含迁移前的全部八个预设', () => {
  expect(PRESET_REGISTRY.map(graph => graph.id).sort()).toStrictEqual(Object.keys(snapshot).sort());
});

test.each([
  { id: 'wrong' },
  { schema_version: '2.0' },
  { category: 'unknown' },
  { cost_tier: 'unknown' },
  { edges: [{ id: 'broken', source: 'plan', target: 'missing' }] },
])('加载时拒绝无效预设 %j', change => {
  expect(() => loadPreset('starter_2tier', { ...snapshot.starter_2tier, ...change })).toThrow(/starter_2tier/);
});
