import { describe, expect, test } from 'vitest';
import { MESSAGES } from '../../i18n/messages';
import { teamRows } from './GuidedLaunchBar';
import {
  BUILTIN_MODEL_CATALOG, assignRoleModelSpec, formatRoleSpec, offersFastSpeed, parseRoleSpec,
} from './GuidedSetupStep';

describe('speed tier in a model spec', () => {
  test('parses and formats model@effort+speed', () => {
    expect(parseRoleSpec('codex_sub:gpt-6.2-sol@max+fast', 'x'))
      .toEqual({ provider: 'codex_sub', model: 'gpt-6.2-sol', effort: 'max', speed: 'fast' });
    expect(parseRoleSpec('codex_sub:gpt-6.2-sol@max', 'x').speed).toBe('');
    expect(formatRoleSpec('codex_sub', 'gpt-6.2-sol', 'max', 'fast')).toBe('codex_sub:gpt-6.2-sol@max+fast');
    // A speed needs an effort to attach to.
    expect(formatRoleSpec('codex_sub', 'gpt-6.2-sol', '', 'fast')).toBe('codex_sub:gpt-6.2-sol');
  });

  test('the switch follows what the catalog says the tool offers', () => {
    expect(offersFastSpeed({ provider_speeds: { codex_sub: ['fast'] } }, 'codex_sub')).toBe(true);
    expect(offersFastSpeed({ provider_speeds: { codex_sub: [] } }, 'codex_sub')).toBe(false);
    expect(offersFastSpeed({}, 'codex_sub')).toBe(false);
    expect(offersFastSpeed(undefined, 'codex_sub')).toBe(false);
  });

  test('a lineup row keeps the speed and the team summary names it', () => {
    const lineup = assignRoleModelSpec({ roles: { critical_executor: 'codex_sub' }, model_overrides: {}, notes: [] } as never,
      'critical_executor', 'codex_sub', 'gpt-6.2-sol', 'max', 'fast');
    expect(lineup.model_overrides?.critical_executor).toBe('codex_sub:gpt-6.2-sol@max+fast');
    const [row] = teamRows(lineup, BUILTIN_MODEL_CATALOG, 'zh', '默认');
    expect(row.effort).toContain(MESSAGES.zh.guided.setup.speedFast);
  });
});
