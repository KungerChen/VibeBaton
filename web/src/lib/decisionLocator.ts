import type { Route, RunRoute } from './hashRoute';

export type DecisionLocator = {
  workspaceKey: string;
  generation?: number;
  runId: string;
  decisionId: string;
  policyVersion?: number;
};
export type StaleReason = 'handled' | 'policy_changed' | 'workspace_changed';
export type DecisionContext<T> = Omit<DecisionLocator, 'decisionId'> & { decisions: readonly T[] };

export function decisionLocatorToRoute({ workspaceKey, runId, decisionId, policyVersion }: DecisionLocator): RunRoute {
  return { view: 'run', stage: 'build', workspaceKey, runId, decisionId, policyVersion };
}

export function routeToDecisionLocator(route: Route): DecisionLocator | null {
  if (route.view !== 'run' || route.invalidParams || !route.workspaceKey || !route.decisionId
    || typeof route.policyVersion === 'string') return null;
  const { workspaceKey, runId, decisionId, policyVersion } = route;
  return { workspaceKey, runId, decisionId, policyVersion };
}

export function resolveDecisionLocator<T extends { decision_id: string }>(
  locator: DecisionLocator, context: DecisionContext<T>,
): { status: 'ok'; decision: T } | { status: 'stale'; reason: StaleReason } {
  if (locator.workspaceKey !== context.workspaceKey
    || (locator.generation !== undefined && locator.generation !== context.generation))
    return { status: 'stale', reason: 'workspace_changed' };
  const decision = locator.runId === context.runId && context.decisions.find(d => d.decision_id === locator.decisionId);
  if (!decision) return { status: 'stale', reason: 'handled' };
  // The server numbers a run without a recorded policy 0.
  if (locator.policyVersion !== undefined && locator.policyVersion !== (context.policyVersion ?? 0))
    return { status: 'stale', reason: 'policy_changed' };
  return { status: 'ok', decision };
}
