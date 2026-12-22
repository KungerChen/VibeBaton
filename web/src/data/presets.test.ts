import { expect, test } from 'vitest';
import { PRESET_REGISTRY } from './presets';
import starterPreset from '../../../presets/starter_2tier.baton.json';
import { loadPreset } from './presets/loadPreset';

const FROZEN_PRESET_DIGESTS: Record<string, string> = {
  claude_only_3tier: 'da5303d2c0d86dc3',
  codex_only_3tier: 'f8eed255d6a665f5',
  deepseek_bulk_factory: 'cc00bb21e6f89876',
  flagship_4tier: '6284fc14e7ff89be',
  review_only_audit: '8f95f7a1bd181276',
  solo_coder_3tier: '37847d430e5a3c9d',
  specialist_panel: '68ee659b8b03cdb2',
  starter_2tier: '8900ed63f3f8d7ec',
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

test.each([
  { id: 'wrong' },
  { schema_version: '2.0' },
  { category: 'unknown' },
  { cost_tier: 'unknown' },
  { edges: [{ id: 'broken', source: 'plan', target: 'missing' }] },
])('加载时拒绝无效预设 %j', change => {
  expect(() => loadPreset('starter_2tier', { ...starterPreset, ...change })).toThrow(/starter_2tier/);
});
