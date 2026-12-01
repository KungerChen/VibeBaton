import { expect, test } from 'vitest';
import { findPreset, PRESET_REGISTRY } from '../data/presets';
import { detectScenarioSupport } from './scenarioSupport';

const expected = [
  ['flagship_4tier', true, true],
  ['solo_coder_3tier', true, true],
  ['starter_2tier', true, false],
  ['review_only_audit', false, false],
  ['claude_only_3tier', true, true],
  ['codex_only_3tier', true, true],
  ['deepseek_bulk_factory', true, false],
  ['specialist_panel', true, true],
] as const;

test('covers the entire built-in preset registry', () => {
  expect(new Set(PRESET_REGISTRY.map(({ id }) => id))).toEqual(new Set(expected.map(([id]) => id)));
});

test.each(expected)('%s supports only scripts with the matching node and outgoing branch', (id, retry, escalation) => {
  const support = detectScenarioSupport(findPreset(id)!);
  expect(support.happy_path).toEqual({ supported: true });
  expect(support.gate_retry).toEqual(retry ? { supported: true } : { supported: false, recommendedPresetId: 'flagship_4tier' });
  expect(support.escalate).toEqual(escalation ? { supported: true } : { supported: false, recommendedPresetId: 'flagship_4tier' });
});

test('an escalation handle on a worker is not a reviewer escalation', () => {
  const graph = structuredClone(findPreset('starter_2tier')!);
  graph.edges.push({ id: 'worker-escalation', source: 'worker', target: 'gate', sourceHandle: 'escalate' });
  expect(detectScenarioSupport(graph).escalate.supported).toBe(false);
});
