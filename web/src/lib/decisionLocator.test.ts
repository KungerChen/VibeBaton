import { expect, test } from 'vitest';
import { decisionLocatorToRoute, resolveDecisionLocator, routeToDecisionLocator } from './decisionLocator';
import { formatRoute, parseHash } from './hashRoute';
import { dispatchLanding, registerLanding, resolveDecisionLanding, setLandingNotifier } from './locationLanding';

const a = { decision_id: 'A' }, b = { decision_id: 'B' };
const locator = { workspaceKey: 'abc', runId: 'r', decisionId: 'B', policyVersion: 0 };
const context = { ...locator, generation: 3, decisions: [a, b] };

test('round trips only persistent identity and resolves B exactly', () => {
  const route = parseHash(formatRoute(decisionLocatorToRoute(context)));
  expect(routeToDecisionLocator(route)).toEqual(locator);
  expect(resolveDecisionLanding(route, context)).toEqual({ status: 'ok', decision: b });
});

test.each([
  ['handled', { decisions: [a] }], ['handled', { runId: 'other' }],
  ['policy_changed', { policyVersion: 1 }], ['workspace_changed', { workspaceKey: 'xyz' }],
  ['workspace_changed', { generation: 4 }],
] as const)('returns only stale reason %s', (reason, change) => {
  expect(resolveDecisionLocator(context, { ...context, ...change })).toStrictEqual({ status: 'stale', reason });
});

test('a run without a recorded policy counts as version 0', () => {
  expect(resolveDecisionLocator(locator, { ...context, policyVersion: undefined })).toEqual({ status: 'ok', decision: b });
});

test('reports stale B without redirecting to A', () => {
  const route = decisionLocatorToRoute(locator);
  const reasons: string[] = [];
  setLandingNotifier(note => reasons.push(note.reason));
  const unregister = registerLanding('run.build.decision', ctx => {
    const result = resolveDecisionLanding(ctx.route, { ...context, decisions: [a] });
    if (result?.status === 'stale') ctx.reason(result.reason);
    return 'unavailable';
  });
  try {
    dispatchLanding(route, { local: true, onLab: false });
    expect(reasons).toEqual(['handled']);
  } finally { unregister(); setLandingNotifier(); }
});
