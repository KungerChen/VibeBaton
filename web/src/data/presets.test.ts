import { expect, test } from 'vitest';
import { PRESET_REGISTRY } from './presets';
import starterPreset from '../../../presets/starter_2tier.baton.json';
import { loadPreset } from './presets/loadPreset';

const FROZEN_PRESET_DIGESTS: Record<string, string> = {
  claude_only_3tier: '8d678d786a805e1c',
  codex_only_3tier: 'ffcbb7053633eefe',
  deepseek_bulk_factory: '8c3dd713f46a49c6',
  flagship_4tier: 'cd70b4c49fb2822a',
  review_only_audit: '4949d1e530b55d35',
  solo_coder_3tier: 'f26359e11a987bd8',
  specialist_panel: '3317ffd080aedb3d',
  starter_2tier: '1ff945bc4c162ada',
};

function canonicalize(value: unknown): unknown {
  if (Array.isArray(value)) return value.map(canonicalize);
  if (value && typeof value === 'object') {
    const entries = Object.entries(value as Record<string, unknown>).sort(([a], [b]) => a.localeCompare(b));
    return Object.fromEntries(entries.map(([k, v]) => [k, canonicalize(v)]));
  }
  return value;
}

async function shortSha256(text: string): Promise<string> {
  const bytes = new TextEncoder().encode(text);
  const digest = await globalThis.crypto.subtle.digest('SHA-256', bytes);
  return Array.from(new Uint8Array(digest), b => b.toString(16).padStart(2, '0')).join('').slice(0, 16);
}

test('注册表包含全部八个内置预设且内容摘要与冻结基线一致', async () => {
  expect(PRESET_REGISTRY.map(graph => graph.id).sort()).toStrictEqual(Object.keys(FROZEN_PRESET_DIGESTS).sort());
  const pairs = await Promise.all(
    PRESET_REGISTRY.map(async graph => [graph.id, await shortSha256(JSON.stringify(canonicalize(graph)))] as const),
  );
  expect(Object.fromEntries(pairs)).toStrictEqual(FROZEN_PRESET_DIGESTS);
});

test('预设的列距放得下卡片（272px）和连线标签', () => {
  for (const graph of PRESET_REGISTRY) {
    const columns = [...new Set(graph.nodes.map(node => node.position!.x))].sort((a, b) => a - b);
    columns.slice(1).forEach((x, index) => expect(x - columns[index], graph.id).toBeGreaterThanOrEqual(340));
  }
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
