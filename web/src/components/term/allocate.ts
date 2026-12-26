import { GLOSSARY_INDEX_BY_ID } from '../../data/glossary';

export interface Candidate {
  key: string;
  termId: string;
  order: number;
  explicit: boolean;
}

export function allocateMarks({ candidates, lensOn, knownTermIds, stageTerms = [], cap = 8 }: {
  candidates: readonly Candidate[];
  lensOn: boolean;
  knownTermIds: readonly string[];
  stageTerms?: readonly string[];
  cap?: number;
}): ReadonlySet<string> {
  if (!lensOn) return new Set();
  const known = new Set(knownTermIds);
  const stage = new Set(stageTerms);
  const first = new Map<string, Candidate>();
  for (const candidate of candidates) {
    const { termId, order } = candidate;
    if (GLOSSARY_INDEX_BY_ID[termId]?.id !== termId || known.has(termId)) continue;
    const previous = first.get(termId);
    if (!previous || order < previous.order) first.set(termId, candidate);
  }
  const ranked = [...first.values()].sort((a, b) =>
    Number(stage.has(b.termId)) - Number(stage.has(a.termId)) ||
    Number(b.explicit) - Number(a.explicit) || a.order - b.order);
  return new Set(ranked.slice(0, Math.max(0, cap)).map(({ key }) => key));
}
