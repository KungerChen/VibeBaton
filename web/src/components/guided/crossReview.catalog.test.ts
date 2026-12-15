import { assert, describe, expect, test, vi } from 'vitest';
import type { CrossReviewSnapshot, PanelSpecialist } from '../../api/client';
import { BUILTIN_MODEL_CATALOG } from './GuidedSetupStep';
import {
  buildSnapshot,
  canonicalModelKey,
  eligibility,
  modelAndEffort,
  type CrossReviewCatalogEntry,
} from './crossReview';

interface CrossReviewVector {
  provider: string;
  model: string;
  bundled: [string, string];
  extended: [string, string];
}

interface SyncedModelRow {
  id: string;
  providers: string[];
}

interface ModelLinesSample {
  synced: SyncedModelRow[];
  cross_review: CrossReviewVector[];
}

// The frontend dependencies omit @types/node, so type only the Node APIs used here.
const { readFileSync } = await vi.importActual<{ readFileSync(path: URL, encoding: 'utf8'): string }>('node:fs');
const sample = JSON.parse(readFileSync(
  new URL('../../../../tests/model_lines_catalog.json', import.meta.url), 'utf8',
)) as ModelLinesSample;

const BUNDLED_MODELS: readonly CrossReviewCatalogEntry[] = BUILTIN_MODEL_CATALOG.models;
const EXTENDED_MODELS: readonly CrossReviewCatalogEntry[] = [
  ...BUNDLED_MODELS,
  ...sample.synced.map(({ id, providers }) => ({ id, providers })),
];
const CATALOGS = { bundled: BUNDLED_MODELS, extended: EXTENDED_MODELS } as const;

const SYNTHESIZER = { provider: 'claude_sub', model: 'sonnet@high' };
const FILLER = { provider: 'dsh_opencode', model: 'deepseek-v4-pro' };

function panelists(...models: Pick<PanelSpecialist, 'provider' | 'model'>[]) {
  return models.map(({ provider, model }, index) => ({
    id: `seat_${index + 1}`, perspective: `Perspective ${index + 1}`, provider, model,
  }));
}

function snapshotFor(
  models: readonly CrossReviewCatalogEntry[] | undefined,
  ...modelsToReview: Pick<PanelSpecialist, 'provider' | 'model'>[]
): CrossReviewSnapshot | null {
  return buildSnapshot({ panelists: panelists(...modelsToReview), panel_synthesizer: SYNTHESIZER }, models);
}

describe('Cross-review identity across catalogs', () => {
  test.each(['bundled', 'extended'] as const)('matches the shared cross-review vectors with the %s catalog', (name) => {
    for (const vector of sample.cross_review) {
      const expected = vector[name];
      expect(modelAndEffort(vector.provider, vector.model, CATALOGS[name]), `${vector.provider}:${vector.model}`)
        .toEqual({ model: expected[0], effort: expected[1] });
      expect(canonicalModelKey(vector.provider, vector.model, CATALOGS[name])).toBe(expected[0]);
    }
  });

  test('keeps the offline default aligned with the bundled catalog', () => {
    for (const vector of sample.cross_review) {
      const target = { provider: vector.provider, model: vector.model };
      const snapshot = snapshotFor(undefined, target, FILLER);
      assert(snapshot, `${vector.provider}:${vector.model}`);
      expect([snapshot.seats[0].model, snapshot.seats[0].effort]).toEqual(vector.bundled);
      expect(snapshot).toEqual(snapshotFor(CATALOGS.bundled, target, FILLER));
    }
  });

  test('prefers full catalog IDs only for providers that list them', () => {
    expect(modelAndEffort('agy_sub', 'gemini-4-neon-high', CATALOGS.extended))
      .toEqual({ model: 'gemini-4-neon-high', effort: '' });
    expect(modelAndEffort('agy_sub', 'gemini-4-neon-high@low', CATALOGS.extended))
      .toEqual({ model: 'gemini-4-neon-high', effort: 'low' });
    expect(modelAndEffort('gemini_http', 'gemini-4-neon-high', CATALOGS.extended))
      .toEqual({ model: 'gemini-4-neon', effort: 'high' });
    expect(modelAndEffort('agy_sub', 'gemini-4-neon-high', CATALOGS.bundled))
      .toEqual({ model: 'gemini-4-neon', effort: 'high' });
    expect(modelAndEffort('gemini_http', 'agy_sub:gemini-4-neon-high', CATALOGS.extended))
      .toEqual({ model: 'gemini-4-neon-high', effort: '' });
  });

  test('collapses duplicate seats and cross-provider aliases like the backend sample', () => {
    const cases = sample.cross_review.filter(({ provider }) => provider === 'agy_sub' || provider === 'claude_sub');
    const specs = cases.map(({ provider, model }) => ({ provider, model }));
    for (const name of ['bundled', 'extended'] as const) {
      const models = CATALOGS[name];
      expect(eligibility(panelists(...specs), models)).toEqual({ eligible: true, reason: null });
      const snapshot = snapshotFor(models, ...specs);
      assert(snapshot);
      expect(snapshot.seats.map(({ model, effort }) => [model, effort]))
        .toEqual(cases.map((vector) => vector[name]));
      const distinct = new Set(snapshot.seats.map(({ model }) => model)).size;
      expect(distinct).toBe(name === 'bundled' ? 2 : 3);
      expect(snapshot.planned_calls).toBe(specs.length + 1 + distinct);
    }
  });

  test('uses the catalog when deciding whether the full shared lineup is eligible', () => {
    const specs = sample.cross_review.map(({ provider, model }) => ({ provider, model }));
    expect(eligibility(panelists(...specs), CATALOGS.bundled)).toEqual({ eligible: true, reason: null });
    expect(eligibility(panelists(...specs), CATALOGS.extended)).toEqual({ eligible: false, reason: 'too_many_models' });
    expect(snapshotFor(CATALOGS.extended, ...specs)).toBeNull();
  });
});
