import { assert, describe, expect, test } from 'vitest';
import type { CrossReviewSnapshot, PanelSpecialist, PanelTraceCrossReviewDiagnostic, PanelTraceMember } from '../../api/client';
import {
  buildSnapshot,
  canonicalModelKey,
  crossReviewConfirmationReducer,
  eligibility,
  initialCrossReviewConfirmation,
  plannedCalls,
  snapshotEquals,
} from './crossReview';
import { hasValidChallenge, orderProposalsForDrawer, unverifiedCodeDiagnostics, validPeerReviews } from './panelTrace';

const OPUS = { provider: 'claude_sub', model: 'opus@high' };
const OPUS_OTHER_CHANNEL = { provider: 'agy_sub', model: 'claude-opus-5-5@low' };
const NEON = { provider: 'gemini_http', model: 'gemini-4-neon-high' };
const SOL = { provider: 'codex_sub', model: 'gpt-6.2-sol@max' };
const DEEPSEEK = { provider: 'dsh_opencode', model: 'deepseek-v4-pro' };
const SYNTHESIZER = { provider: 'claude_sub', model: 'sonnet@high' };

function recommendation(...models: Pick<PanelSpecialist, 'provider' | 'model'>[]) {
  return {
    panelists: models.map((model, index) => ({ id: `seat_${index + 1}`, perspective: `Perspective ${index + 1}`, ...model })),
    panel_synthesizer: SYNTHESIZER,
  };
}

function snapshotFor(...models: Pick<PanelSpecialist, 'provider' | 'model'>[]): CrossReviewSnapshot {
  const snapshot = buildSnapshot(recommendation(...models));
  assert(snapshot);
  return snapshot;
}

describe('Cross-review planning', () => {
  test.each([
    { name: 'A/A/B', models: [OPUS, OPUS_OTHER_CHANNEL, NEON], distinctModels: 2, enabledCalls: 6 },
    { name: 'A/B/C', models: [OPUS, NEON, SOL], distinctModels: 3, enabledCalls: 7 },
  ])('$name computes 4 -> $enabledCalls from the specialist seats', ({ models, distinctModels, enabledCalls }) => {
    const plan = recommendation(...models);
    const count = new Set(plan.panelists.map(({ provider, model }) => canonicalModelKey(provider, model))).size;
    expect(count).toBe(distinctModels);
    expect(eligibility(plan.panelists)).toEqual({ eligible: true, reason: null });
    expect(plannedCalls(plan.panelists.length, count, false)).toBe(4);
    expect(plannedCalls(plan.panelists.length, count, true)).toBe(enabledCalls);
    expect(buildSnapshot(plan)?.planned_calls).toBe(enabledCalls);
  });

  test('uses the server model identity for qualified specs and legacy effort suffixes', () => {
    expect(canonicalModelKey('agy_sub', 'agy_sub:gemini-4-neon@xhigh')).toBe('gemini-4-neon');
    expect(canonicalModelKey('gemini_http', 'gemini-2.5-pro-high')).toBe('gemini-2.5-pro');
    expect(canonicalModelKey('custom_http', 'unlisted-max@high')).toBe('unlisted-max');
    expect(canonicalModelKey('custom_http', 'sonnet@high')).toBe('sonnet');
  });

  test('reports one canonical model across channels and effort settings as ineligible', () => {
    const plan = recommendation(OPUS, OPUS_OTHER_CHANNEL, { ...OPUS, model: 'opus@low' });
    expect(eligibility(plan.panelists)).toEqual({ eligible: false, reason: 'single_model' });
    expect(buildSnapshot(plan)).toBeNull();
  });

  test('requires a complete plan with two or three distinct models', () => {
    const plan = recommendation(OPUS, NEON, SOL, DEEPSEEK);
    expect(eligibility(plan.panelists)).toEqual({ eligible: false, reason: 'too_many_models' });
    expect(buildSnapshot(plan)).toBeNull();
    expect(buildSnapshot({ ...recommendation(OPUS, NEON), panel_synthesizer: null })).toBeNull();
    expect(buildSnapshot(recommendation(OPUS, NEON, { ...SOL, model: '' }))).toBeNull();
  });

  test('snapshots capture ordered seats, canonical IDs, effort, and the full synthesizer spec', () => {
    expect(buildSnapshot(recommendation(OPUS, NEON, DEEPSEEK))).toEqual({
      seats: [
        { id: 'seat_1', provider: 'claude_sub', model: 'claude-opus-5-5', effort: 'high' },
        { id: 'seat_2', provider: 'gemini_http', model: 'gemini-4-neon', effort: 'high' },
        { id: 'seat_3', provider: 'dsh_opencode', model: 'deepseek-v4-pro', effort: '' },
      ],
      synthesizer: { provider: 'claude_sub', model: 'sonnet@high' },
      planned_calls: 7,
    });
  });

  test('compares the full plan when the call count stays the same', () => {
    const before = snapshotFor(OPUS, NEON, SOL);
    const after = snapshotFor(OPUS, NEON, DEEPSEEK);
    expect(before.planned_calls).toBe(after.planned_calls);
    expect(snapshotEquals(before, after)).toBe(false);
    expect(snapshotEquals(before, snapshotFor(OPUS, NEON, SOL))).toBe(true);
    expect(snapshotEquals(before, snapshotFor(NEON, OPUS, SOL))).toBe(false);
    expect(snapshotEquals(before, snapshotFor(OPUS, NEON, { ...SOL, model: 'gpt-6.2-sol@high' }))).toBe(false);
    expect(snapshotEquals(before, { ...before, synthesizer: { ...SYNTHESIZER, model: 'sonnet@low' } })).toBe(false);
    expect(snapshotEquals(before, null)).toBe(false);
  });
});

describe('Cross-review confirmation', () => {
  const snapshot = snapshotFor(OPUS, OPUS_OTHER_CHANNEL, NEON);

  test('enables only after confirming the offered snapshot and clears on cancel', () => {
    const off = initialCrossReviewConfirmation;
    expect(off).toEqual({ status: 'off', enabled: false, snapshot: null });
    expect(crossReviewConfirmationReducer(off, { type: 'confirm', snapshot })).toBe(off);

    const opened = crossReviewConfirmationReducer(off, { type: 'open', snapshot });
    expect(opened).toEqual({ status: 'confirming', enabled: false, snapshot, planChanged: false });
    expect(crossReviewConfirmationReducer(opened, { type: 'cancel' })).toBe(off);

    const confirmed = crossReviewConfirmationReducer(opened, { type: 'confirm', snapshot });
    expect(confirmed).toEqual({ status: 'confirmed', enabled: true, snapshot });
    expect(confirmed.snapshot).toBe(snapshot);
    expect(crossReviewConfirmationReducer(confirmed, { type: 'cancel' })).toBe(off);
  });

  test.each(['lineupChanged', 'modeChanged'] as const)('%s clears the offer and any prior consent', (type) => {
    const opened = crossReviewConfirmationReducer(initialCrossReviewConfirmation, { type: 'open', snapshot });
    const confirmed = crossReviewConfirmationReducer(opened, { type: 'confirm', snapshot });
    for (const state of [opened, confirmed]) {
      const reset = crossReviewConfirmationReducer(state, { type });
      expect(reset).toBe(initialCrossReviewConfirmation);
      expect(crossReviewConfirmationReducer(reset, { type: 'confirm', snapshot })).toBe(reset);
    }
  });

  test.each([
    { name: '6 to 7 calls', prior: snapshot, updated: snapshotFor(OPUS, NEON, SOL) },
    { name: '7 to 7 calls', prior: snapshotFor(OPUS, NEON, SOL), updated: snapshotFor(OPUS, NEON, DEEPSEEK) },
  ])('a server offer with $name requires confirmation of the new snapshot', ({ prior, updated }) => {
    const opened = crossReviewConfirmationReducer(initialCrossReviewConfirmation, { type: 'open', snapshot: prior });
    const confirmed = crossReviewConfirmationReducer(opened, { type: 'confirm', snapshot: prior });
    const changed = crossReviewConfirmationReducer(confirmed, { type: 'serverPlanChanged', snapshot: updated });
    expect(changed).toEqual({ status: 'confirming', enabled: false, snapshot: updated, planChanged: true });
    expect(crossReviewConfirmationReducer(changed, { type: 'confirm', snapshot: prior })).toBe(changed);
    expect(crossReviewConfirmationReducer(changed, { type: 'confirm', snapshot: updated })).toEqual({
      status: 'confirmed', enabled: true, snapshot: updated,
    });
  });

  test('an ineligible plan clears consent and retains the reason', () => {
    const opened = crossReviewConfirmationReducer(initialCrossReviewConfirmation, { type: 'open', snapshot });
    const confirmed = crossReviewConfirmationReducer(opened, { type: 'confirm', snapshot });
    const rejected = crossReviewConfirmationReducer(confirmed, { type: 'ineligible', reason: 'single_model' });
    expect(rejected).toEqual({ status: 'ineligible', enabled: false, snapshot: null, reason: 'single_model' });
    expect(crossReviewConfirmationReducer(rejected, { type: 'confirm', snapshot })).toBe(rejected);
  });
});

test('the drawer prioritizes validated challenges with or without a path-only diagnostic', () => {
  const member: PanelTraceMember = {
    member_id: 'safety', perspective: 'Source & Safety', provider: 'claude_sub', model: 'opus@high',
    ok: true, error: '', structured: true, report_file: 'safety.md',
    proposals: [
      { id: 'safety-F1', kind: 'finding', text: 'Add a file-backed preference.', citations: [] },
      {
        id: 'safety-R1', kind: 'recommendation', text: 'Require a cloud account.', citations: [],
        peer_reviews: [{
          reviewer_member_id: 'scope', reviewer_model: 'gpt-6.2-sol', proposal_id: 'safety-R1',
          verdict: 'challenge', reason: 'A cloud account conflicts with the offline scope.',
          evidence: [{ source: 'rfc', quote: 'All workflows run offline.' }],
        }],
      },
      { id: 'safety-Q1', kind: 'risk', text: 'Check startup time.', citations: [] },
    ],
  };
  const [finding, challenged, risk] = member.proposals;
  const diagnostic: PanelTraceCrossReviewDiagnostic = {
    reviewer_member_id: 'scope', reviewer_model: 'gpt-6.2-sol', proposal_id: finding.id,
    code: 'code_content_unverified', text: 'Path-only claim about src/preferences.ts',
  };
  const findingWithDiagnostic = { ...finding, cross_review_diagnostics: [diagnostic] };
  expect(unverifiedCodeDiagnostics(findingWithDiagnostic)).toEqual([diagnostic]);
  expect(validPeerReviews(findingWithDiagnostic)).toEqual([]);
  expect(hasValidChallenge(findingWithDiagnostic)).toBe(false);
  expect(orderProposalsForDrawer(member)).toEqual([challenged, finding, risk]);
  expect(orderProposalsForDrawer({ ...member, proposals: [findingWithDiagnostic, challenged, risk] }))
    .toEqual([challenged, findingWithDiagnostic, risk]);
  expect(member.proposals).toEqual([finding, challenged, risk]);
});
