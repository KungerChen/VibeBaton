import { expect, test } from 'vitest';
import sharedCases from '../../../../tests/fixtures/assistant_tier_cases.json';
import { resolveAssistantConnection } from './AssistantRoot';
import { ASSISTANT_STRINGS } from './strings';
import {
  tierFromDecision,
  type AssistantConfig,
  type AssistantModelsResponse,
  type Tier,
  type TierDecision,
} from './types';

const API_BASE_URL = 'https://assistant.example.test/v1';
const API_MODEL = 'fixture-model';
const CLI_PROVIDER = 'fixture-cli';
const CLI_MODEL = 'fixture-cli-model';

interface TierCase {
  id: string;
  probe: { plain: boolean; sse_text: boolean; tools: boolean; stream_tools: boolean } | null;
  mode: AssistantConfig['mode'];
  cli_ready: boolean;
  tier: TierDecision;
  display: { tier: Tier; en: string; zh: string };
}

type ModelOptions = Pick<AssistantModelsResponse, 'providers' | 'clis'>;

const cases = sharedCases as TierCase[];

function configFor(testCase: TierCase): AssistantConfig {
  return {
    mode: testCase.mode,
    cli: { provider: CLI_PROVIDER, model: CLI_MODEL, effort: null },
    api: { source: 'custom', base_url: API_BASE_URL, model: API_MODEL, effort: null, headers: {} },
    probes: testCase.probe
      ? { [API_BASE_URL]: { [API_MODEL]: { ...testCase.probe, timestamp: '2026-12-06T12:00:00Z', reason: '' } } }
      : {},
    advanced: {
      context_window_tokens: 128_000, compact_ratio: 0.8, tool_call_cap: 50,
      max_message_chars: 100_000, session_idle_hours: 24,
    },
    api_key_masked: '',
  };
}

function optionsFor(testCase: TierCase): ModelOptions {
  return {
    providers: [],
    clis: testCase.cli_ready
      ? [{ name: CLI_PROVIDER, tool: 'Fixture CLI', args: [], models: [{ id: CLI_MODEL, label: 'Fixture CLI', efforts: [] }] }]
      : [],
  };
}

test.each(cases)('$id resolves the shared tier and shows its labels', (testCase) => {
  // Resolve through the same probe-driven path the panel uses, so a frontend that
  // ignores stream_tools cannot agree with the Python cases by construction.
  // The Python test asserts this same JSON tier against assistant_probe.decide_tier.
  const connection = resolveAssistantConnection(configFor(testCase), optionsFor(testCase));
  const decision = connection?.tierDecision ?? 'offline';

  expect(decision, testCase.id).toBe(testCase.tier);
  const tier = tierFromDecision(decision);
  expect(tier, testCase.id).toBe(testCase.display.tier);
  expect(ASSISTANT_STRINGS.en.tierLabels[tier], `${testCase.id} (en)`).toBe(testCase.display.en);
  expect(ASSISTANT_STRINGS.zh.tierLabels[tier], `${testCase.id} (zh)`).toBe(testCase.display.zh);
});

test.each(['page_only', 'page_only_stream', 'cli_page_only'] as const)(
  '%s displays the page and run list label',
  (decision) => {
    const tier = tierFromDecision(decision);
    expect(ASSISTANT_STRINGS.en.tierLabels[tier]).toBe('Based on the current page and run list');
    expect(ASSISTANT_STRINGS.zh.tierLabels[tier]).toBe('依据当前页面与运行列表');
  },
);
