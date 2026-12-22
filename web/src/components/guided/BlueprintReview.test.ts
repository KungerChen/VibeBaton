import { act, createElement } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, assert, beforeEach, expect, test, vi } from 'vitest';
import type { RunSnapshot } from '../../api/client';
import { MESSAGES } from '../../i18n/messages';
import { collectElements, stubTestDom, type TestElement } from '../../testSupport/reactDom';
import { BlueprintReview, blueprintTeam } from './BlueprintReview';

const copy = MESSAGES.en.guided.workbench.lookBack;
const snapshot = {
  run: { id: 'r1', status: 'RUNNING' }, milestones: [], tasks: [], events: [], quotas: [],
  telemetry: { models: [{ role: 'tactical_planner', provider: 'claude_sub', model: 'claude-opus-5-6@high' }] },
} as unknown as RunSnapshot;
let container: TestElement;
let root: Root;

beforeEach(() => {
  const mounted = stubTestDom(createRoot, { stubGlobal: vi.stubGlobal });
  container = mounted.container;
  root = mounted.root as unknown as Root;
});
afterEach(() => {
  act(() => root.unmount());
  vi.unstubAllGlobals();
});

test('the team is the launched lineup when the session has it, otherwise the roles called so far', () => {
  expect(blueprintTeam({ roles: { tactical_planner: 'claude_sub' }, model_overrides: { tactical_planner: 'claude_sub:opus' } }, snapshot))
    .toEqual({ rows: [{ role: 'tactical_planner', model: 'Claude Code / opus' }], soFar: false });
  expect(blueprintTeam({ roles: {}, model_overrides: {} }, snapshot))
    .toEqual({ rows: [{ role: 'tactical_planner', model: 'Claude Code / claude-opus-5-6@high' }], soFar: true });
  expect(blueprintTeam(null, null)).toEqual({ rows: [], soFar: true });
});

test('a failed read can be retried, and nothing on the page edits the blueprint', async () => {
  const getRunRfc = vi.fn().mockRejectedValueOnce(new Error('offline'))
    .mockResolvedValue({ run_id: 'r1', rfc: { text: '# Invoice export', truncated: true, bytes: 16 } });
  await act(async () => { root.render(createElement(BlueprintReview, { runId: 'r1', client: { getRunRfc }, lineup: null, snapshot, locale: 'en' })); });
  expect(container.textContent).toContain(copy.rfcFailed);
  const [retry] = collectElements(container, (el) => el.tagName === 'BUTTON');
  assert(retry);
  await act(async () => { retry.dispatchEvent(new Event('click', { bubbles: true })); });
  expect(container.textContent).toContain('Invoice export');
  expect(container.textContent).toContain(copy.rfcTruncated);
  expect(container.textContent).toContain(copy.teamSoFar);
  expect(collectElements(container, (el) => ['INPUT', 'TEXTAREA', 'SELECT'].includes(el.tagName))).toEqual([]);
});
