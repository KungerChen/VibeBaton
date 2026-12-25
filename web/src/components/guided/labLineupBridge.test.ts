import { describe, expect, test } from 'vitest';
import type { RecommendedLineup } from '../../api/client';
import { launchRequest } from './GuidedBrainstormStep';
import { BUILTIN_MODEL_CATALOG } from './GuidedSetupStep';
import { applyLabLineup } from './labLineupBridge';

const BASELINE: RecommendedLineup = {
  ready: true,
  roles: {
    brainstorm_and_final_gate: 'agy_sub',
    tactical_planner: 'claude_sub',
    critical_executor: 'codex_sub',
    bulk_worker: 'dsh_opencode',
  },
  model_overrides: {
    brainstorm_and_final_gate: 'agy_sub:gemini-4-carbon@medium',
    tactical_planner: 'claude_sub:claude-opus-5-5@medium',
    critical_executor: 'codex_sub:gpt-6.2-sol@max',
    bulk_worker: 'dsh_opencode:deepseek-v4.1-flash@max',
  },
  source: 'cli',
  notes_en: 'Ready',
  notes_zh: '就绪',
};

describe('applyLabLineup bridge', () => {
  test('normalizes unsupported effort levels to the closest allowed effort', () => {
    const applied = applyLabLineup(
      BASELINE,
      {
        mode: 'overnight',
        roles: {
          bulk_worker: 'dsh_opencode',
        },
        model_overrides: {
          bulk_worker: 'dsh_opencode:deepseek-v4.1-flash@medium',
        },
      },
      ['agy_sub', 'claude_sub', 'codex_sub', 'dsh_opencode'],
      BUILTIN_MODEL_CATALOG,
    );

    expect(applied.lineup.roles.bulk_worker).toBe('dsh_opencode');
    expect(applied.lineup.model_overrides?.bulk_worker).toBe('dsh_opencode:deepseek-v4.1-flash@low');
    expect(applied.kept).toEqual([]);
    expect(applied.lineup.ready).toBe(true);
  });

  test('falls back to baseline and reports kept roles when a handoff provider is unavailable', () => {
    // What the handoff does not replace keeps its text, also where an effort is missing or not offered.
    const own = { tactical_planner: 'claude_sub:claude-opus-5-5', bulk_worker: 'dsh_opencode:deepseek-v4.1-flash@medium+fast' };
    const baselineNotReady: RecommendedLineup = { ...BASELINE, model_overrides: { ...BASELINE.model_overrides, ...own }, ready: false };
    const applied = applyLabLineup(
      baselineNotReady,
      {
        mode: 'overnight',
        roles: {
          brainstorm_and_final_gate: 'host_native',
          tactical_planner: 'missing_cli',
          critical_executor: 'codex_sub',
        },
        model_overrides: {
          brainstorm_and_final_gate: 'host_native:gemini-4-neon-high',
          tactical_planner: 'missing_cli:some-model@high',
          critical_executor: 'codex_sub:gpt-6.2-sol@max+fast',
        },
      },
      ['agy_sub', 'claude_sub', 'codex_sub', 'dsh_opencode'],
      BUILTIN_MODEL_CATALOG,
    );

    expect(applied.lineup.roles.brainstorm_and_final_gate).toBe('agy_sub');
    expect(applied.lineup.model_overrides?.brainstorm_and_final_gate).toBe('agy_sub:gemini-4-carbon@medium');
    expect(applied.lineup.roles.tactical_planner).toBe('claude_sub');
    expect(applied.lineup.model_overrides).toMatchObject(own);
    expect(applied.lineup.roles.critical_executor).toBe('codex_sub');
    expect(applied.lineup.model_overrides?.critical_executor).toBe('codex_sub:gpt-6.2-sol@max+fast');
    expect(applied.kept).toEqual(['brainstorm_and_final_gate', 'tactical_planner']);
    expect(applied.lineup.ready).toBe(false);
  });

  test('produces a launchRequest with only lineup/preset/mode fields and zero graph topology', () => {
    const handoff = {
      mode: 'overnight' as const,
      roles: {
        critical_executor: 'codex_sub',
        bulk_worker: 'dsh_opencode',
      },
      model_overrides: {
        critical_executor: 'codex_sub:gpt-6.2-sol@max',
        bulk_worker: 'dsh_opencode:deepseek-v4.1-flash@medium',
      },
    };

    const applied = applyLabLineup(
      BASELINE,
      handoff,
      ['agy_sub', 'claude_sub', 'codex_sub', 'dsh_opencode'],
      BUILTIN_MODEL_CATALOG,
    );
    const chosen = {
      roles: applied.lineup.roles,
      model_overrides: applied.lineup.model_overrides ?? {},
    };
    const req = launchRequest('# RFC\n', chosen, handoff.mode, 'flagship_4tier', false, null);

    const allowedKeys = new Set([
      'rfc_markdown',
      'mode',
      'lineup',
      'preset',
      'lean_flow',
      'panelists',
      'criterion_bindings',
    ]);
    for (const key of Object.keys(req)) {
      expect(allowedKeys.has(key), `Unexpected launchRequest key: ${key}`).toBe(true);
    }
    expect(req.preset).toBe('flagship_4tier');
    expect(req.mode).toBe('overnight');
    expect(req.lineup).toEqual(chosen);

    const serialized = JSON.stringify(req);
    expect(serialized).not.toContain('"nodes"');
    expect(serialized).not.toContain('"edges"');
    expect(serialized).not.toContain('"position"');
  });
});
