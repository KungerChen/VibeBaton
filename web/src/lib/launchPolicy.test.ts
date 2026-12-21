import { describe, expect, test } from 'vitest';
import {
  isConfirmedSubscriptionProvider,
  METERED_PROVIDERS,
  SUBSCRIPTION_PROVIDERS,
  summarizeLaunchPolicy,
  type BillingKind,
  type LaunchLineupLike,
} from './launchPolicy';

const SUBSCRIPTION_IDS = ['claude_sub', 'codex_sub', 'agy_sub', 'gemini_sub', 'opencode_cli', 'dsh_opencode'];

describe('isConfirmedSubscriptionProvider', () => {
  test('the six subscription channels are confirmed subscription providers', () => {
    expect([...SUBSCRIPTION_PROVIDERS].sort()).toEqual([...SUBSCRIPTION_IDS].sort());
    for (const provider of SUBSCRIPTION_IDS) {
      expect(isConfirmedSubscriptionProvider(provider), provider).toBe(true);
    }
  });

  test.each([
    'openai_http',
    'gemini_http',
    'anthropic_http',
    'deepseek_http',
    'opencode_http',
    'custom_http',
  ])('%s is metered', (provider) => {
    expect(isConfirmedSubscriptionProvider(provider)).toBe(false);
  });

  test('dsh_deepseek is metered and listed in METERED_PROVIDERS', () => {
    expect(METERED_PROVIDERS.has('dsh_deepseek')).toBe(true);
    expect(isConfirmedSubscriptionProvider('dsh_deepseek')).toBe(false);
  });

  test.each(['unknown_provider', 'claude', 'codex_sub_v2', 'dsh_account', ''])(
    'unknown provider %j defaults to metered',
    (provider) => {
      expect(isConfirmedSubscriptionProvider(provider)).toBe(false);
    },
  );

  test('explicit billing kind overrides the name rule', () => {
    expect(isConfirmedSubscriptionProvider('openai_http', 'subscription')).toBe(true);
    expect(isConfirmedSubscriptionProvider('custom_provider', 'subscription')).toBe(true);
    expect(isConfirmedSubscriptionProvider('claude_sub', 'metered')).toBe(false);
    expect(isConfirmedSubscriptionProvider('dsh_deepseek', 'metered')).toBe(false);
  });

  test('null or missing billing kind falls back to the name rule', () => {
    expect(isConfirmedSubscriptionProvider('claude_sub', null)).toBe(true);
    expect(isConfirmedSubscriptionProvider('claude_sub', undefined)).toBe(true);
    expect(isConfirmedSubscriptionProvider('openai_http', null)).toBe(false);
    expect(isConfirmedSubscriptionProvider('openai_http', undefined)).toBe(false);
  });

  test('an unrecognized billing kind falls back to the name rule', () => {
    expect(isConfirmedSubscriptionProvider('claude_sub', 'invalid' as BillingKind)).toBe(true);
    expect(isConfirmedSubscriptionProvider('openai_http', 'invalid' as BillingKind)).toBe(false);
  });
});

describe('summarizeLaunchPolicy', () => {
  const lineup = (): LaunchLineupLike => ({
    roles: {
      critical_executor: 'codex_sub',
      bulk_worker: 'dsh_opencode',
      tactical_planner: 'claude_sub',
    },
    model_overrides: {
      critical_executor: 'codex_sub:gpt-6.3-astra@medium',
      bulk_worker: 'dsh_opencode:deepseek-v4.1-flash@max',
      tactical_planner: 'claude_sub:opus@high',
    },
    fallbacks: {
      critical_executor: ['claude_sub:opus@high', 'openai_http:gpt-6.3-astra@medium'],
      bulk_worker: ['deepseek_http:deepseek-v4-pro@high', 'opencode_http:qwen@high'],
    },
  });

  test('lists each role primary and ordered fallback chain as provider:model', () => {
    const summary = summarizeLaunchPolicy(lineup(), false);
    expect(summary.roles).toEqual([
      {
        role: 'critical_executor',
        primary: 'codex_sub:gpt-6.3-astra@medium',
        fallback: ['claude_sub:opus@high', 'openai_http:gpt-6.3-astra@medium'],
      },
      {
        role: 'bulk_worker',
        primary: 'dsh_opencode:deepseek-v4.1-flash@max',
        fallback: ['deepseek_http:deepseek-v4-pro@high', 'opencode_http:qwen@high'],
      },
      {
        role: 'tactical_planner',
        primary: 'claude_sub:opus@high',
        fallback: [],
      },
    ]);
  });

  test('collects unique metered providers from primary and fallback channels in first-seen order', () => {
    const summary = summarizeLaunchPolicy({
      roles: {
        critical_executor: 'openai_http',
        bulk_worker: 'dsh_deepseek',
        tactical_planner: 'claude_sub',
      },
      model_overrides: {
        critical_executor: 'openai_http:gpt-6.3-astra@medium',
        tactical_planner: 'claude_sub:opus@high',
      },
      fallbacks: {
        tactical_planner: ['openai_http:gpt-6.3-astra@medium', 'openai_http:gpt-5', 'gemini_http:gemini-4-neon'],
        critical_executor: ['dsh_deepseek:deepseek-v4-pro@high'],
      },
    }, false);
    expect(summary.meteredProviders).toEqual(['openai_http', 'dsh_deepseek', 'gemini_http']);
  });

  test('blocked is true only when the lock is on and the lineup contains a metered provider', () => {
    const withMetered = summarizeLaunchPolicy(lineup(), true);
    expect(withMetered.blocked).toBe(true);
    expect(summarizeLaunchPolicy(lineup(), false).blocked).toBe(false);
  });

  test('a metered fallback channel blocks a subscription-only lineup', () => {
    const summary = summarizeLaunchPolicy({
      roles: { critical_executor: 'codex_sub' },
      model_overrides: { critical_executor: 'codex_sub:gpt-6.3-astra@medium' },
      fallbacks: { critical_executor: ['openai_http:gpt-6.3-astra@medium'] },
    }, true);
    expect(summary.blocked).toBe(true);
    expect(summary.meteredProviders).toEqual(['openai_http']);
  });

  test('a lineup with only subscription channels is not blocked', () => {
    const summary = summarizeLaunchPolicy({
      roles: {
        critical_executor: 'codex_sub',
        bulk_worker: 'dsh_opencode',
      },
      model_overrides: {
        critical_executor: 'codex_sub:gpt-6.3-astra@medium',
        bulk_worker: 'dsh_opencode:deepseek-v4.1-flash@max',
      },
      fallbacks: {
        critical_executor: ['claude_sub:opus@high'],
      },
    }, true);
    expect(summary.meteredProviders).toEqual([]);
    expect(summary.blocked).toBe(false);
  });

  test('accepts role-config style roles with their own model and fallback list', () => {
    const summary = summarizeLaunchPolicy({
      roles: {
        critical_executor: {
          provider: 'codex_sub',
          model: 'gpt-6.3-astra@medium',
          fallback: [
            { provider: 'claude_sub', model: 'opus@high' },
            { provider: 'openai_http', model: 'gpt-6.3-astra@medium' },
          ],
        },
        bulk_worker: { provider: 'dsh_opencode' },
      },
    }, true);
    expect(summary.roles).toEqual([
      {
        role: 'critical_executor',
        primary: 'codex_sub:gpt-6.3-astra@medium',
        fallback: ['claude_sub:opus@high', 'openai_http:gpt-6.3-astra@medium'],
      },
      { role: 'bulk_worker', primary: 'dsh_opencode', fallback: [] },
    ]);
    expect(summary.meteredProviders).toEqual(['openai_http']);
    expect(summary.blocked).toBe(true);
  });

  test('model_overrides supplied without a provider prefix inherit the role provider', () => {
    const summary = summarizeLaunchPolicy({
      roles: { tactical_planner: 'claude_sub' },
      model_overrides: { tactical_planner: 'opus@high' },
    }, false);
    expect(summary.roles).toEqual([
      { role: 'tactical_planner', primary: 'claude_sub:opus@high', fallback: [] },
    ]);
  });

  test('an empty lineup returns empty lists and is never blocked', () => {
    expect(summarizeLaunchPolicy({ roles: {} }, true)).toEqual({
      roles: [],
      meteredProviders: [],
      blocked: false,
    });
  });
});
