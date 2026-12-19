import { act, Children, createElement, isValidElement, type ReactElement, type ReactNode } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, assert, describe, expect, test, vi } from 'vitest';
import { ApiError } from '../../api/client';
import type {
  PostRunHandoffRequest, PostRunHandoffResult, RetryModelOption, RetryRunRequest, RunHandoffInfo, RunHandoffResponse,
} from '../../api/diagnosis';
import { MESSAGES } from '../../i18n/messages';
import { FailedRunDecisionPanel } from './ContextDrawer';
import { FailureDiagnosisSummary, type FailureDiagnosisClient } from './FailureDiagnosisSummary';
import { FailureRecoverySection, type FailureRecoverySectionProps } from './FailureRecoverySection';

const { readFileSync } = await vi.importActual<{ readFileSync(path: URL, encoding: 'utf8'): string }>('node:fs');
const css = readFileSync(new URL('./FailureDiagnosis.css', import.meta.url), 'utf8');
const RUN = 'run-abc123';
const EN = MESSAGES.en.guided.relay.failureRecovery;
const ZH = MESSAGES.zh.guided.relay.failureRecovery;

const MODELS: RetryModelOption[] = [
  { provider: 'dsh_opencode', model: 'first', label: 'First', family: 'DeepSeek', efforts: ['low', 'high'], default_effort: 'high' },
  { provider: 'codex_sub', model: 'second', label: 'Second', family: 'GPT', efforts: ['medium', 'max'], default_effort: 'medium' },
  { provider: 'gemini_sub', model: 'third', label: 'Third', family: 'Gemini', efforts: [], default_effort: '' },
];

function worktree(extra: Partial<RunHandoffInfo> = {}): RunHandoffInfo {
  return {
    milestone_id: 'M1', branch_name: 'baton/run-abc123/m1', worktree_path: 'D:/repo/worktree', worktree_exists: true,
    baseline_sha: 'base', head_sha: 'base', ahead_commits: 0, dirty: false, dirty_files: [], valid_base: true,
    can_return: false, failed_task_ids: ['M1-T1'], pending_task_ids: [], ...extra,
  };
}

function response(handoff: RunHandoffInfo | null = worktree(), extra: Partial<RunHandoffResponse> = {}): RunHandoffResponse {
  return { run_id: RUN, handoff, failed_models: ['dsh_opencode:first@low'], retry_models: MODELS, ...extra };
}

function fakeClient(data = response()) {
  return {
    getRunDiagnosis: vi.fn(async () => { throw new Error('Diagnosis is outside the recovery flow'); }),
    startRunDiagnosis: vi.fn(async () => ({ diagnosis_id: 'd1', status: 'running' as const })),
    sendDiagnosisChat: vi.fn(async () => ({ reply: '', turn: 1, responding_model: '', facts_at: 1 })),
    getL0Models: vi.fn(async () => ({ models: [], auto_selected: null })),
    retryRun: vi.fn(async (runId: string, _body?: RetryRunRequest) => ({ run_id: runId, status: 'RUNNING', retried_tasks: ['M1-T1'] })),
    getRunHandoff: vi.fn(async (runId: string) => ({ ...data, run_id: runId })),
    postRunHandoff: vi.fn(async (runId: string, body: PostRunHandoffRequest): Promise<PostRunHandoffResult> =>
      body.action === 'prepare' ? { run_id: runId, handoff: worktree() } : {
        run_id: runId, status: 'RUNNING', retried_tasks: [], milestone_id: 'M1', handoff_sha: 'head', daemon_pid: 42,
      }),
  } satisfies FailureDiagnosisClient;
}

type Tree = ReactElement<Record<string, unknown>>;

function elements(node: ReactNode): Tree[] {
  return Children.toArray(node).flatMap((child) => isValidElement<Record<string, unknown>>(child)
    ? [child, ...elements(child.props.children as ReactNode)] : []);
}

let root: Root | undefined;
afterEach(() => {
  act(() => root?.unmount());
  root = undefined;
  vi.unstubAllGlobals();
});

async function mountRecovery(client = fakeClient(), initial: Partial<FailureRecoverySectionProps> = {}) {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  if (typeof window === 'undefined') vi.stubGlobal('window', { HTMLIFrameElement: class HTMLIFrameElement {} });
  const diagnosis = { client, refreshKey: 1, onRetried: vi.fn() };
  let props: FailureRecoverySectionProps = { runId: RUN, locale: 'en', blocked: false, diagnosis, ...initial };
  let view: ReactNode = null;
  function Probe() { view = FailureRecoverySection(props); return null; }
  const container = { nodeType: 1, tagName: 'DIV', ownerDocument: null, addEventListener() {} };
  root = createRoot(container as unknown as HTMLElement);
  const render = async (next: Partial<FailureRecoverySectionProps> = {}) => {
    props = { ...props, ...next };
    await act(async () => { root!.render(createElement(Probe, { key: props.runId })); });
  };
  await render();

  const find = (attribute: string, value: string) => elements(view).find((node) => node.props[attribute] === value);
  const get = (attribute: string, value: string) => {
    const node = find(attribute, value);
    assert(node, `Missing ${attribute}="${value}"`);
    return node;
  };
  const call = async (node: Tree, handler: string, currentTarget?: object) => {
    const callback = node.props[handler];
    assert(typeof callback === 'function', `Missing ${handler} handler`);
    await act(async () => { callback({ currentTarget }); });
  };
  return {
    diagnosis, render, find, get, call,
    html: () => renderToStaticMarkup(view),
    action: (value: string) => get('data-action', value),
    click: (action: string) => call(get('data-action', action), 'onClick'),
    field: (value: string) => get('data-field', value),
    change: (field: string, value: string) => call(get('data-field', field), 'onChange', { value }),
    takeover: () => get('data-takeover', 'true'),
    textarea: (label: string) => {
      const node = elements(view).find((item) => item.type === 'label' && Children.toArray(item.props.children as ReactNode).includes(label));
      const input = elements(node?.props.children as ReactNode).find((item) => item.type === 'textarea');
      assert(input, `Missing textarea for ${label}`);
      return input;
    },
    buttons: (label: string) => elements(view).filter((item) => item.type === 'button' && item.props.children === label),
  };
}

describe('failed run recovery', () => {
  test('mounts directly after the diagnosis and is inert without the handoff reader', async () => {
    const panelProps = { runId: RUN, detail: null, locale: 'en' as const, busy: false, onRetry: vi.fn(), onLater: vi.fn() };
    const panel = elements(FailedRunDecisionPanel(panelProps));
    const index = panel.findIndex((node) => node.type === FailureDiagnosisSummary);
    expect(index).toBeGreaterThan(-1);
    expect(panel[index + 1].type).toBe(FailureRecoverySection);
    const html = renderToStaticMarkup(createElement(FailedRunDecisionPanel, panelProps));
    expect(html.match(/data-primary="true"/g)).toHaveLength(1);
    expect(html).not.toContain('failure-recovery');

    const client = fakeClient();
    const view = await mountRecovery(client, {
      diagnosis: { client: { ...client, getRunHandoff: undefined }, refreshKey: 1, onRetried: vi.fn() },
    });
    expect(view.html()).toBe('');
    expect(client.getRunHandoff).not.toHaveBeenCalled();
  });

  test('marks failed models and links the default, options and disabled state of the effort select', async () => {
    const view = await mountRecovery(fakeClient(response(null)));
    await view.click('open_retry_with_model');
    expect(view.html()).toContain('data-confirm-open="retry_with_model"');
    expect(view.html()).toContain(`DeepSeek Harness · OpenCode Go / First${EN.failedSuffix}`);
    expect(view.html()).toContain('OpenAI Codex / Second');
    expect(view.html()).not.toContain('data-primary');
    expect(view.field('retry-model-select').props.value).toBe('codex_sub:second');
    expect(view.field('retry-effort-select').props.value).toBe('medium');

    await view.change('retry-model-select', 'dsh_opencode:first');
    const effort = view.field('retry-effort-select');
    expect(effort.props.value).toBe('high');
    expect(elements(effort.props.children as ReactNode).map((option) => option.props.value)).toEqual(['low', 'high']);
    await view.change('retry-model-select', 'gemini_sub:third');
    expect(view.field('retry-effort-select').props.disabled).toBe(true);
    expect(view.html()).toContain('<option value="" selected="">-</option>');
  });

  test('retains the retry key after a rejected submission and starts a new confirmation after cancel', async () => {
    const client = fakeClient(response(null, { failed_models: MODELS.map((model) => `${model.provider}:${model.model}`) }));
    client.retryRun.mockRejectedValueOnce(new ApiError(400, 'Model is unavailable', { code: 'PROVIDER_NOT_READY' }));
    client.retryRun.mockRejectedValueOnce(new ApiError(409, 'Run changed', { code: 'RUN_NOT_FAILED' }));
    const view = await mountRecovery(client, { locale: 'zh', blocked: true });
    expect(view.action('open_retry_with_model').props.disabled).toBe(true);
    await view.render({ blocked: false });
    await view.click('open_retry_with_model');
    expect(view.field('retry-model-select').props.value).toBe('dsh_opencode:first');
    await view.change('retry-effort-select', 'low');
    await view.call(view.textarea(ZH.modelNoteLabel), 'onChange', { value: '  Review the boundary.  ' });
    await view.click('submit_retry_with_model');
    const first = client.retryRun.mock.calls[0][1];
    expect(first).toEqual({
      retry_model: 'dsh_opencode:first@low', note: 'Review the boundary.', note_source: 'human', idempotency_key: expect.any(String),
    });
    expect(view.get('role', 'alert').props.children).toBe(ZH.errors.PROVIDER_NOT_READY);
    await view.click('submit_retry_with_model');
    expect(client.retryRun).toHaveBeenNthCalledWith(2, RUN, first);
    expect(view.get('role', 'alert').props.children).toBe(ZH.errors.RUN_NOT_FAILED);
    expect(view.diagnosis.onRetried).not.toHaveBeenCalled();

    await view.call(view.buttons(ZH.cancel)[0], 'onClick');
    await view.click('open_retry_with_model');
    await view.change('retry-model-select', 'gemini_sub:third');
    await view.click('submit_retry_with_model');
    expect(client.retryRun).toHaveBeenNthCalledWith(3, RUN, { retry_model: 'gemini_sub:third', idempotency_key: expect.any(String) });
    expect(client.retryRun.mock.calls[2][1]?.idempotency_key).not.toBe(first?.idempotency_key);
    expect(view.diagnosis.onRetried).toHaveBeenCalledOnce();
    expect(view.find('data-confirm-open', 'retry_with_model')).toBeUndefined();
  });

  test.each([
    { state: 'clean', handoff: worktree(), open: false, status: EN.status.awaitingCommit },
    { state: 'dirty', handoff: worktree({ dirty: true, dirty_files: ['a', 'b'], ahead_commits: 1 }), open: true, status: EN.status.dirty(2) },
    { state: 'ahead', handoff: worktree({ ahead_commits: 1, can_return: true }), open: true, status: EN.status.ahead(1) },
    { state: 'invalid base', handoff: worktree({ valid_base: false, dirty: true, ahead_commits: 1 }), open: true, status: EN.status.invalidBase },
  ])('shows the $state status with the corresponding initial details state', async ({ handoff, open, status }) => {
    const view = await mountRecovery(fakeClient(response(handoff, { retry_models: [] })));
    expect(view.takeover().props.open).toBe(open);
    expect(view.field('handoff-status').props.children).toBe(status);
    expect(view.action('handoff_return').props.disabled).toBe(!handoff.can_return);
    expect(view.html()).toContain('<summary>Manual takeover</summary>');
    expect(view.html()).not.toContain('data-primary');
  });

  test('prepares a missing worktree and renders the returned status', async () => {
    const missing = worktree({ worktree_exists: false });
    const client = fakeClient(response(missing));
    let resolvePrepare!: (result: PostRunHandoffResult) => void;
    const prepared = new Promise<PostRunHandoffResult>((resolve) => { resolvePrepare = resolve; });
    client.postRunHandoff.mockReturnValueOnce(prepared);
    const view = await mountRecovery(client);
    expect(view.takeover().props.open).toBe(true);
    expect(view.field('handoff-branch').props.children).toBe(missing.branch_name);
    expect(view.find('data-action', 'handoff_return')).toBeUndefined();
    await view.click('handoff_prepare');
    expect(client.postRunHandoff).toHaveBeenCalledWith(RUN, { action: 'prepare' });
    expect(view.action('handoff_prepare').props).toMatchObject({ disabled: true, children: EN.preparing });
    await act(async () => { resolvePrepare({ run_id: RUN, handoff: worktree() }); });
    expect(view.field('handoff-path').props.children).toBe(worktree().worktree_path);
    expect(view.action('handoff_return').props.disabled).toBe(true);
  });

  test('copies the path and branch independently and hands back with the review note', async () => {
    const client = fakeClient(response(worktree({ ahead_commits: 2, can_return: true })));
    const writeText = vi.fn(async (_text: string) => {});
    vi.stubGlobal('navigator', { clipboard: { writeText } });
    const view = await mountRecovery(client, { blocked: true });
    expect(view.action('handoff_return').props.disabled).toBe(true);
    await view.render({ blocked: false });
    await view.call(view.buttons(EN.copy)[0], 'onClick');
    expect(view.buttons(EN.copied)).toHaveLength(1);
    await view.call(view.buttons(EN.copy)[0], 'onClick');
    expect(view.buttons(EN.copied)).toHaveLength(2);
    expect(writeText.mock.calls).toEqual([[worktree().worktree_path], [worktree().branch_name]]);

    await view.call(view.textarea(EN.reviewNoteLabel), 'onChange', { value: '  Please review this change.  ' });
    await view.click('handoff_return');
    expect(client.postRunHandoff).toHaveBeenCalledWith(RUN, {
      action: 'return', note: 'Please review this change.', idempotency_key: expect.any(String),
    });
    expect(view.diagnosis.onRetried).toHaveBeenCalledOnce();
  });

  test.each(['WORKTREE_DIRTY', 'NO_HANDOFF_COMMIT', 'INVALID_HANDOFF_BASE', 'RUN_NOT_FAILED', 'RUN_BUSY'] as const)(
    'localizes %s and refreshes the handoff after rejection', async (code) => {
      const client = fakeClient(response(worktree({ ahead_commits: 1, can_return: true })));
      const view = await mountRecovery(client, { locale: 'zh' });
      client.postRunHandoff.mockRejectedValueOnce(new ApiError(409, 'Handoff rejected', { code }));
      client.getRunHandoff.mockResolvedValueOnce(code === 'RUN_NOT_FAILED' ? response(null, { retry_models: [] }) : response());
      await view.click('handoff_return');
      expect(view.get('role', 'alert').props.children).toBe(ZH.errors[code]);
      expect(client.getRunHandoff).toHaveBeenCalledTimes(2);
      if (code === 'RUN_NOT_FAILED') expect(view.find('data-action', 'handoff_return')).toBeUndefined();
      else expect(view.action('handoff_return').props.disabled).toBe(true);
      expect(view.diagnosis.onRetried).not.toHaveBeenCalled();
    },
  );

  test('reads on refresh-key and run changes with a window stub lacking listener methods', async () => {
    const client = fakeClient();
    const view = await mountRecovery(client);
    await view.render({ diagnosis: { ...view.diagnosis, refreshKey: 2 } });
    await view.render({ runId: 'another-run' });
    expect(client.getRunHandoff.mock.calls).toEqual([[RUN], [RUN], ['another-run']]);
  });

  test('focus refresh is silent, respects manual toggles, and opens for new local work', async () => {
    const target = new EventTarget();
    const addEventListener = vi.fn(target.addEventListener.bind(target));
    const removeEventListener = vi.fn(target.removeEventListener.bind(target));
    vi.stubGlobal('window', { HTMLIFrameElement: class HTMLIFrameElement {}, addEventListener, removeEventListener });
    const focus = async () => { await act(async () => { target.dispatchEvent(new Event('focus')); }); };
    const client = fakeClient();
    const view = await mountRecovery(client);
    const toggle = (open: boolean) => view.call(view.takeover(), 'onToggle', { open });
    expect(addEventListener).toHaveBeenCalledWith('focus', expect.any(Function));

    await toggle(true);
    await focus();
    expect(view.takeover().props.open).toBe(true);
    await toggle(false);
    const dirty = response(worktree({ dirty: true, dirty_files: ['a'] }));
    client.getRunHandoff.mockResolvedValueOnce(dirty);
    await focus();
    expect(view.takeover().props.open).toBe(true);
    await toggle(false);
    client.getRunHandoff.mockResolvedValueOnce(dirty);
    await view.click('handoff_refresh');
    expect(view.takeover().props.open).toBe(false);
    client.getRunHandoff.mockResolvedValueOnce(response(worktree({ ahead_commits: 1, can_return: true })));
    await focus();
    expect(view.takeover().props.open).toBe(true);
    expect(view.action('handoff_return').props.disabled).toBe(false);
    client.getRunHandoff.mockRejectedValueOnce(new Error('Temporary read failure'));
    await focus();
    expect(view.field('handoff-status').props.children).toBe(EN.status.ahead(1));
    expect(view.find('role', 'alert')).toBeUndefined();
    await toggle(false);
    const missing = response(worktree({ worktree_exists: false, ahead_commits: 0, can_return: false }));
    client.getRunHandoff.mockResolvedValueOnce(missing);
    await focus();
    expect(view.takeover().props.open).toBe(true);
    await toggle(false);
    client.getRunHandoff.mockResolvedValueOnce(missing);
    await focus();
    expect(view.takeover().props.open).toBe(false);
    expect(client.getRunHandoff).toHaveBeenCalledTimes(8);

    act(() => root?.unmount());
    root = undefined;
    expect(removeEventListener).toHaveBeenCalledWith('focus', addEventListener.mock.calls[0][1]);
  });

  test('maps 400 validation errors on handoff return distinctly from handoff unavailability', async () => {
    const client = fakeClient(response(worktree({ ahead_commits: 1, can_return: true })));
    const view = await mountRecovery(client, { locale: 'zh' });
    client.postRunHandoff.mockRejectedValueOnce(new ApiError(400, 'note exceeds 4000 characters'));
    await view.click('handoff_return');
    expect(view.get('role', 'alert').props.children).toBe(ZH.errors.INVALID_INPUT);
  });

  test('maps 400 validation errors on retry with model distinctly from provider readiness', async () => {
    const client = fakeClient(response(null));
    const view = await mountRecovery(client, { locale: 'zh' });
    await view.click('open_retry_with_model');
    client.retryRun.mockRejectedValueOnce(new ApiError(400, 'invalid retry_model'));
    await view.click('submit_retry_with_model');
    expect(view.get('role', 'alert').props.children).toBe(ZH.errors.INVALID_INPUT);
  });
});

test('recovery styles use tokens and the 4px spacing grid', () => {
  expect(css).not.toMatch(/--status-passed|green|emerald|lime|success|animation|@keyframes|gradient|\p{Extended_Pictographic}/iu);
  const rules = [...css.matchAll(/^\.failure-recovery[^{]*\{([^}]*)\}/gm)];
  expect(rules.length).toBeGreaterThan(0);
  for (const [rule, declarations] of rules) {
    expect(rule).not.toMatch(/--fs-badge|#[\da-f]{3,8}\b|font-size\s*:\s*\d*\.?\d+px/i);
    for (const [, value] of declarations.matchAll(/^\s*(?:(?:[\w-]+-)?gap|(?:[\w-]+-)?margin[\w-]*|padding[\w-]*|inset[\w-]*|(?:min-|max-)?height):\s*([^;]+);/gm)) {
      for (const length of value.trim().split(/\s+/)) {
        if (length === '0') continue;
        const unit = /^(-?\d*\.?\d+)(px|rem)$/.exec(length);
        assert(unit, `Invalid spacing value ${length}`);
        const gridSteps = Number(unit[1]) / (unit[2] === 'px' ? 4 : 0.25);
        expect(Number.isInteger(gridSteps), length).toBe(true);
      }
    }
  }
});
