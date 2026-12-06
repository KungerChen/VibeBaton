import { afterEach, describe, expect, test, vi } from 'vitest';
import {
  APPROVAL_GATES,
  APPROVAL_PRESETS,
  KNOWN_DISABLED_PRESETS,
  derivePreset,
  gatesForPreset,
  isPolicyGateKind,
  normalizeGates,
} from './approvalPolicy';

const LEGACY_GATES = ['rfc_signoff', 'plan_amendment', 'final_merge'] as const;
const MIGRATED_GATES = ['task_scope_amendment', 'milestone_amendment', 'final_merge'] as const;
const PRESET_NAMES = ['step_by_step', 'smart_guard', 'final_gate_only'] as const;

afterEach(() => {
  vi.restoreAllMocks();
});

describe('approval gates', () => {
  test('legacy gates expand to custom with one deprecation warning', () => {
    const warning = vi.spyOn(console, 'warn').mockImplementation(() => undefined);

    const gates = normalizeGates([...LEGACY_GATES]);

    expect(gates).toEqual([...MIGRATED_GATES]);
    expect(derivePreset(gates)).toBe('custom');
    expect(warning).toHaveBeenCalledTimes(1);
    expect(String(warning.mock.calls[0]?.[0])).toContain('rfc_signoff');
    expect(String(warning.mock.calls[0]?.[0])).toContain('deprecated');
  });

  test('presets use canonical order and deduplicate gates', () => {
    expect(APPROVAL_GATES).toEqual([
      'task_scope_amendment', 'milestone_amendment', 'milestone_signoff', 'final_merge',
    ]);
    expect(APPROVAL_PRESETS).toEqual({
      step_by_step: ['task_scope_amendment', 'milestone_amendment', 'milestone_signoff', 'final_merge'],
      smart_guard: ['milestone_amendment', 'final_merge'],
      final_gate_only: ['final_merge'],
    });
    for (const name of PRESET_NAMES) {
      const gates = gatesForPreset(name);
      expect(gates).toEqual(APPROVAL_PRESETS[name]);
      expect(normalizeGates([...gates, ...gates].reverse())).toEqual(gates);
      expect(derivePreset(gates)).toBe(name);
      expect(derivePreset([...gates].reverse())).toBe(name);
    }
  });

  test('disabled and unknown preset names throw', () => {
    expect(KNOWN_DISABLED_PRESETS).toEqual(['full_auto']);
    expect(() => gatesForPreset('full_auto')).toThrow(/full_auto.*final_merge is mandatory this phase/);
    expect(() => gatesForPreset('custom')).toThrow(/Unknown approval preset.*custom/);
  });

  test('invalid gate values are rejected by the normalizer', () => {
    const cases: Array<[unknown, RegExp]> = [
      [['unknown_gate', 'final_merge'], /Unknown approval gates.*unknown_gate/],
      [['final_merge', 7], /list of strings/],
      [['milestone_amendment'], /final_merge is mandatory this phase/],
      [[], /final_merge is mandatory this phase/],
      ['smart_guard', /list of strings/],
      ['full_auto', /full_auto.*final_merge is mandatory this phase/],
      [null, /list of strings/],
    ];
    for (const [raw, error] of cases) {
      expect(() => normalizeGates(raw)).toThrow(error);
    }
  });

  test('valid gates do not emit the deprecation warning', () => {
    const warning = vi.spyOn(console, 'warn').mockImplementation(() => undefined);

    normalizeGates([...APPROVAL_PRESETS.smart_guard]);

    expect(warning).not.toHaveBeenCalled();
  });
});

describe('policy decision kinds', () => {
  test('only the three adjustable gates allow same-kind auto approval', () => {
    expect([
      'task_scope_amendment', 'milestone_amendment', 'milestone_signoff',
    ].map((kind) => isPolicyGateKind(kind))).toEqual([true, true, true]);
    expect([
      'final_merge', 'merge_conflict', 'general', 'unknown', '',
    ].map((kind) => isPolicyGateKind(kind))).toEqual([false, false, false, false, false]);
    expect(isPolicyGateKind(null)).toBe(false);
    expect(isPolicyGateKind(undefined)).toBe(false);
  });
});
