import { describe, expect, test, vi } from 'vitest';
import { decisionLocatorToRoute, resolveDecisionLocator, routeToDecisionLocator } from '../../lib/decisionLocator';
import { formatRoute, parseHash } from '../../lib/hashRoute';
import { buildPaletteCommands, type PaletteHandlers } from '../palette/registry';

describe('#05 decision locator across entry points and stale handling', () => {
  const wk = 'wk-1';
  const runId = 'run-dual';
  const decisionA = { decision_id: 'dec-A', decision_kind: 'general' as const };
  const decisionB = { decision_id: 'dec-B', decision_kind: 'general' as const };

  test('all four entry shapes locate decision B directly, never falling back to A', () => {
    const route = decisionLocatorToRoute({ workspaceKey: wk, runId, decisionId: 'dec-B', policyVersion: 2 });
    const hash = formatRoute(route);
    expect(hash).not.toContain('/repo');
    const parsed = parseHash(hash);
    const locator = routeToDecisionLocator(parsed);
    expect(locator).toEqual({ workspaceKey: wk, runId, decisionId: 'dec-B', policyVersion: 2 });
    expect(resolveDecisionLocator(locator!, { workspaceKey: wk, runId, policyVersion: 2, decisions: [decisionA, decisionB] }))
      .toEqual({ status: 'ok', decision: decisionB });

    const nav = vi.fn();
    const handlers = { navigate: nav } as unknown as PaletteHandlers;
    const cmds = buildPaletteCommands({
      locale: 'en', mode: 'local', inLab: false, serverConnected: true, dockMounted: false,
      prefs: { termLens: true, theme: 'light', locale: 'en', sound: false, motion: 'system', typewriter: false },
      inboxItems: [{
        id: 'i-b', run_id: runId, kind: 'waiting_human', target: { stage: 'build' },
        decision_id: 'dec-B', policy_version: 2, workspaceKey: wk,
      }],
    }, handlers);
    cmds.find((c) => c.id === 'inbox.i-b')?.run();
    expect(nav).toHaveBeenCalledWith(route);
  });

  test.each([
    ['handled', { workspaceKey: wk, runId, policyVersion: 2, decisions: [decisionA] }],
    ['policy_changed', { workspaceKey: wk, runId, policyVersion: 3, decisions: [decisionA, decisionB] }],
    ['workspace_changed', { workspaceKey: 'wk-2', runId, policyVersion: 2, decisions: [decisionA, decisionB] }],
  ] as const)('reports stale (%s) and never substitutes decision A', (reason, ctx) => {
    const locator = { workspaceKey: wk, runId, decisionId: 'dec-B', policyVersion: 2 };
    expect(resolveDecisionLocator(locator, ctx)).toEqual({ status: 'stale', reason });
  });
});
