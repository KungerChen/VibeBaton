import { act, createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, assert, describe, expect, test, vi } from 'vitest';
import { BatonApiClient, type RunTaskDetail } from '../../api/client';
import { MESSAGES, type Locale } from '../../i18n/messages';
import { collectElements, mount, unmountAll, type TestElement, type TestNode } from '../../testSupport/reactDom';
import { SettingsCentre } from '../settings/SettingsCentre';
import { GuidedTourOverlay } from '../tour/GuidedTourOverlay';
import { TOUR_STEPS } from '../tour/tourSteps';
import { InspectorPanel } from '../ui/InspectorPanel';
import { Modal } from '../ui/Modal';
import { GlossaryDrawer } from './GlossaryDrawer';
import {
  NodeDetailDrawer,
  formatElapsed,
  summarizeDetail,
  taskCostReported,
  type NodeDetailDrawerProps,
  type NodeDetailFetcher,
} from './NodeDetailDrawer';

const RUN_ID = 'run-42';
const TASK_ID = 'M1/T1';

const detail: RunTaskDetail = {
  run_id: RUN_ID,
  task_id: TASK_ID,
  milestone_id: 'M1',
  title: 'Add task detail endpoint',
  tier: 'routine',
  status: 'PASSED',
  summary: 'The Plan DAG output is ready and the Unit Test suite passed.',
  attempts: 1,
  test_status: 'passed',
  provider: 'claude_sub',
  model: 'sonnet',
  elapsed_sec: 90,
  cost_usd: 0.04,
  changed_files: ['src/app.py', 'web/src/App.tsx'],
  review_verdict: 'PASS',
};

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((done, fail) => {
    resolve = done;
    reject = fail;
  });
  return { promise, resolve, reject };
}

const byAttr = (container: TestElement | undefined, name: string, value: string) =>
  container?.find('*', (node) => node.getAttribute(name) === value);

function field(container: TestElement, name: string): string | undefined {
  return byAttr(container, 'data-field', name)?.textContent;
}

afterEach(() => {
  unmountAll();
  vi.unstubAllGlobals();
});

async function renderDrawer(overrides: Partial<NodeDetailDrawerProps> = {}) {
  const props: NodeDetailDrawerProps = { runId: RUN_ID, taskId: TASK_ID, locale: 'en', ...overrides };
  return { ...await mount(createElement(NodeDetailDrawer, props)), props };
}

describe('formatElapsed', () => {
  test.each<[number, Locale, string]>([
    [12.5, 'en', '12.5s'],
    [12.5, 'zh', '12.5秒'],
    [90, 'en', '1m 30s'],
    [90, 'zh', '1分30秒'],
    [3661, 'en', '1h 1m'],
    [-4, 'zh', '0秒'],
  ])('formats %s seconds in %s as %s', (sec, locale, expected) => {
    expect(formatElapsed(sec, locale)).toBe(expected);
  });
});

describe('summarizeDetail', () => {
  test('formats the full task payload with a deterministic file order and two-decimal cost', () => {
    expect(summarizeDetail(detail, 'en')).toEqual({
      status: 'PASSED',
      summary: detail.summary,
      model: 'Claude Code / sonnet',
      elapsed: '1m 30s',
      cost: '$0.04',
      tests: 'passed',
      changedFiles: ['src/app.py', 'web/src/App.tsx'],
      verdict: 'PASS',
    });
    expect(summarizeDetail({ ...detail, provider: 'dsh_opencode', model: 'flash' }, 'en').model)
      .toBe('DeepSeek Harness · OpenCode Go / flash');
  });

  test('keeps two-decimal USD in both locales and renders readable fallbacks', () => {
    const sparse: RunTaskDetail = {
      ...detail,
      provider: null,
      model: null,
      test_status: 'not_run',
      cost_usd: 1234.5,
      changed_files: [],
      review_verdict: null,
    };

    expect(summarizeDetail(sparse, 'en')).toMatchObject({
      model: '—',
      cost: '$1,234.50',
      tests: 'not run',
      changedFiles: [],
      verdict: '—',
    });
    expect(summarizeDetail({ ...sparse, cost_usd: 0.04 }, 'zh')).toMatchObject({
      status: MESSAGES.zh.guided.nodeDetail.statuses.PASSED,
      tests: MESSAGES.zh.guided.nodeDetail.testStatuses.not_run,
      cost: '$0.04',
      verdict: '—',
    });
    expect(summarizeDetail(detail, 'zh')).toMatchObject({
      status: MESSAGES.zh.guided.nodeDetail.statuses.PASSED,
      tests: MESSAGES.zh.guided.nodeDetail.testStatuses.passed,
      verdict: MESSAGES.zh.guided.nodeDetail.verdicts.PASS,
    });
  });
});

describe('task cost that may not have been reported', () => {
  test('the zero the server sends for a task without any cost reads "Not reported" unless events confirm it', () => {
    expect(summarizeDetail({ ...detail, cost_usd: 0 }, 'en').cost).toBe('Not reported');
    expect(summarizeDetail({ ...detail, cost_usd: 0 }, 'zh', false).cost).toBe('未上报');
    expect(summarizeDetail({ ...detail, cost_usd: 0 }, 'en', true).cost).toBe('$0.00');
    // Any amount above zero was reported.
    expect(summarizeDetail({ ...detail, cost_usd: 0.04 }, 'en', false).cost).toBe('$0.04');
  });

  test('a task reported a cost when one of its events carried a numeric cost_usd', () => {
    const events = [
      { kind: 'role_completed', task_id: 'M1/T1', payload_json: JSON.stringify({ prompt_tokens: 10 }) },
      { kind: 'role_completed', task_id: 'M1/T2', payload_json: JSON.stringify({ cost_usd: 0.2 }) },
      { kind: 'role_completed', task_id: 'M1/T3', payload: { cost_usd: 0 } },
      { kind: 'role_completed', task_id: 'M1/T4', payload_json: JSON.stringify({ cost_usd: true }) },
      { kind: 'note', task_id: 'M1/T5', payload_json: 'not json' },
    ];
    expect(taskCostReported(events, 'M1/T1')).toBe(false);
    expect(taskCostReported(events, 'M1/T2')).toBe(true);
    expect(taskCostReported(events, 'M1/T3')).toBe(true);
    expect(taskCostReported(events, 'M1/T4')).toBe(false);
    expect(taskCostReported(events, 'M1/T5')).toBe(false);
    expect(taskCostReported(events, 'M9')).toBe(false);
  });

  test('the drawer shows "Not reported" for a task whose calls reported no cost', async () => {
    const { container } = await renderDrawer({ fetcher: vi.fn(async () => ({ ...detail, cost_usd: 0 })), costReported: false });
    expect(field(container, 'cost')).toBe(MESSAGES.en.inspector.billingNotReported);
  });
});

describe('NodeDetailDrawer', () => {
  test('keeps the original event message available inside the Chinese audit list', async () => {
    const original = 'Allocated a model for the selected task.\nProvider details follow.';
    const { container } = await renderDrawer({ onBack: vi.fn(), locale: 'zh', fetcher: vi.fn().mockResolvedValue(detail),
      audit: { task: null, events: [{ id: 7, kind: 'task_allocated', message: original }] } });
    const events = byAttr(container, 'data-field', 'task-events');
    expect(events?.textContent).toContain('已为任务分配模型');
    expect(events?.textContent).not.toContain('事件详情（英文原文）');
    const raw = events?.find('details', (node) => node.className === 'node-detail-drawer__raw');
    expect(raw?.find('summary')?.textContent).toBe(MESSAGES.zh.inspector.originalNote);
    expect(raw?.find('pre')?.textContent).toBe(original);
  });

  test('renders the loading state while the task is being fetched', () => {
    const html = renderToStaticMarkup(createElement(NodeDetailDrawer, {
      runId: RUN_ID,
      taskId: TASK_ID,
      locale: 'en',
      fetcher: vi.fn(),
    }));

    expect(html).toContain('role="status"');
    expect(html).toContain('aria-busy="true"');
    expect(html).toContain(MESSAGES.en.guided.nodeDetail.title);
    expect(html).not.toContain(MESSAGES.en.guided.nodeDetail.changedFiles);
  });

  test('renders nothing and never fetches when no task is selected', () => {
    const fetcher = vi.fn();
    const html = renderToStaticMarkup(createElement(NodeDetailDrawer, {
      runId: RUN_ID,
      taskId: null,
      locale: 'en',
      fetcher,
    }));

    expect(html).toBe('');
    expect(fetcher).not.toHaveBeenCalled();
  });

  test('loads a full RunTaskDetail through the injected fetcher', async () => {
    const pending = deferred<RunTaskDetail>();
    const fetcher = vi.fn(() => pending.promise);
    const { container } = await renderDrawer({ fetcher });

    expect(fetcher).toHaveBeenCalledOnce();
    expect(fetcher).toHaveBeenCalledWith(RUN_ID, TASK_ID);
    expect(container.find('div', (node) => node.getAttribute('role') === 'status')).toBeDefined();
    expect(field(container, 'cost')).toBeUndefined();

    await act(async () => {
      pending.resolve(detail);
    });

    expect(container.find('div', (node) => node.getAttribute('role') === 'status')).toBeUndefined();
    expect(container.find('div', (node) => node.getAttribute('role') === 'alert')).toBeUndefined();
    // Without a back action (Sign-Off) the facts are shown directly and the panel around them closes it.
    expect(container.find('button')).toBeUndefined();
    expect(container.textContent).toContain('Add task detail endpoint');
    expect(container.textContent).toContain(TASK_ID);
    expect(field(container, 'status')).toBe('PASSED');
    expect(field(container, 'model')).toBe('Claude Code / sonnet');
    expect(field(container, 'elapsed')).toBe('1m 30s');
    expect(field(container, 'cost')).toBe('$0.04');
    expect(field(container, 'tests')).toBe('passed');
    expect(field(container, 'verdict')).toBe('PASS');

    const files = byAttr(container, 'data-field', 'changed-files');
    expect(files?.findAll('li').map((node) => node.textContent))
      .toEqual(detail.changed_files);
    expect(container.textContent).toContain(detail.summary);

    const highlight = byAttr(container, 'data-term-id', 'plan-dag');
    expect(highlight?.textContent).toBe('Plan DAG');
    expect(highlight?.getAttribute('class')).toBe('term-mark');
  });

  test('inside the context drawer it is plain content: no dialog, no Escape handler, facts under the details', async () => {
    const addEventListener = vi.fn();
    vi.stubGlobal('document', { addEventListener, removeEventListener: vi.fn() });
    const { container } = await renderDrawer({ fetcher: vi.fn(async () => detail), onBack: vi.fn() });
    expect(addEventListener).not.toHaveBeenCalled();
    expect(byAttr(container, 'role', 'dialog')).toBeUndefined();
    expect(byAttr(container, 'aria-modal', 'true')).toBeUndefined();
    expect(container.textContent).toContain(detail.summary);
    expect(field(container, 'status')).toBe('PASSED');
    const details = byAttr(container, 'class', 'context-drawer__details-body');
    expect(byAttr(details, 'data-field', 'model')?.textContent).toBe('Claude Code / sonnet');
    expect(byAttr(details, 'data-field', 'cost')?.textContent).toBe('$0.04');
    expect(byAttr(details, 'data-field', 'changed-files')).toBeDefined();
    expect(details?.textContent).not.toContain(detail.summary);
    const back = byAttr(container, 'class', 'context-drawer__button');
    expect(back?.textContent).toBe(MESSAGES.en.guided.nodeDetail.backToOverview);
  });

  test('a back label replaces the run overview label; without one the button keeps its label', async () => {
    const back = (container: Awaited<ReturnType<typeof renderDrawer>>['container']) =>
      byAttr(container, 'class', 'context-drawer__button')?.textContent;
    const custom = await renderDrawer({ fetcher: vi.fn(async () => detail), onBack: vi.fn(),
      backLabel: MESSAGES.en.guided.decision.planSignoff.back });
    expect(back(custom.container)).toBe('Back to plan confirmation');
    unmountAll();
    const plain = await renderDrawer({ fetcher: vi.fn(async () => detail), onBack: vi.fn() });
    expect(back(plain.container)).toBe(MESSAGES.en.guided.nodeDetail.backToOverview);
  });

  test('reads the task again when its live status changes and keeps the old detail on screen meanwhile', async () => {
    const running = { ...detail, status: 'RUNNING' };
    const finished = deferred<RunTaskDetail>();
    const fetcher = vi.fn<NodeDetailFetcher>().mockResolvedValueOnce(running).mockReturnValueOnce(finished.promise);
    const audit = (status: string, updatedAt: number) => ({ task: { id: TASK_ID, status, updated_at: updatedAt }, events: [] });
    const { container, props, render } = await renderDrawer({ onBack: vi.fn(), fetcher, audit: audit('RUNNING', 1) });
    expect(field(container, 'status')).toBe(summarizeDetail(running, 'en').status);

    // A new snapshot of the same task with nothing changed reads nothing.
    await render(createElement(NodeDetailDrawer, { ...props, audit: audit('RUNNING', 1) }));
    expect(fetcher).toHaveBeenCalledOnce();

    await render(createElement(NodeDetailDrawer, { ...props, audit: audit('PASSED', 2) }));
    expect(fetcher).toHaveBeenCalledTimes(2);
    expect(container.find('div', (node) => node.getAttribute('role') === 'status')).toBeUndefined();
    expect(field(container, 'status')).toBe(summarizeDetail(running, 'en').status);

    await act(async () => { finished.resolve(detail); });
    expect(field(container, 'status')).toBe('PASSED');
  });

  test('shows a rejected fetch as an alert without any detail fields', async () => {
    const pending = deferred<RunTaskDetail>();
    const fetcher = vi.fn(() => pending.promise);
    const { container } = await renderDrawer({ fetcher });

    await act(async () => {
      pending.reject(new Error('detail endpoint unavailable'));
    });

    const alert = container.find('div', (node) => node.getAttribute('role') === 'alert');
    expect(alert?.textContent).toContain('detail endpoint unavailable');
    expect(alert?.textContent).toContain(MESSAGES.en.guided.nodeDetail.loadFailed);
    expect(alert?.textContent).not.toContain(MESSAGES.en.guided.nodeDetail.summary);
    expect(field(container, 'cost')).toBeUndefined();
    expect(byAttr(container, 'data-term-id', 'plan-dag')).toBeUndefined();
  });
});

async function setupDrawerOverlay() {
  let trigger!: TestElement;
  const { doc: document, render } = await mount(null, { innerWidth: 1000, innerHeight: 700, setup: ({ doc }) => {
    Object.assign(doc, { querySelector: (selector: string) => selector === 'dialog[open]'
      ? doc.body.find('dialog', (el) => el.open) ?? null : null });
    trigger = doc.createElement('button');
    doc.body.appendChild(trigger);
    trigger.focus();
  } });
  const onClose = vi.fn();
  const fetcher = vi.fn(async () => detail);
  // The Sign-Off call: a modal inspector panel around the details, unmounted by its caller on close.
  const drawer = (taskId: string | null) => taskId ? createElement(InspectorPanel, {
    key: 'drawer', modal: true, title: MESSAGES.en.guided.nodeDetail.title, onClose,
    children: createElement(NodeDetailDrawer, { runId: RUN_ID, taskId, locale: 'en', fetcher }),
  }) : null;
  return { document, render, trigger, drawer, onClose };
}

function pressEscape(target: TestNode) {
  const event = Object.assign(new Event('keydown', { bubbles: true, cancelable: true }), { key: 'Escape' });
  act(() => { target.dispatchEvent(event); });
  return event;
}

function pressTab(target: TestNode, shiftKey = false) {
  const event = Object.assign(new Event('keydown', { bubbles: true, cancelable: true }), { key: 'Tab', shiftKey });
  act(() => { target.dispatchEvent(event); });
  return event;
}

function expectTabWrapsInside(panel: TestNode, document: { activeElement: TestNode | null }) {
  // Buttons and keyboard-reachable term marks (tabindex="0").
  const controls = collectElements(panel, (el) => (el.tagName === 'BUTTON' && !el.hasAttribute('disabled'))
    || el.getAttribute('tabindex') === '0');
  const first = controls[0];
  const last = controls[controls.length - 1];
  assert(first && last && first !== last);
  last.focus();
  expect(pressTab(last).defaultPrevented).toBe(true);
  expect(document.activeElement).toBe(first);
  expect(pressTab(first, true).defaultPrevented).toBe(true);
  expect(document.activeElement).toBe(last);
}

describe('NodeDetailDrawer overlay keyboard and focus behavior', () => {
  test('keeps focus while tasks switch and restores the trigger on close', async () => {
    const { document, render, trigger, drawer } = await setupDrawerOverlay();
    await render(drawer(TASK_ID));
    const panel = collectElements(document, (el) => el.tagName === 'DIALOG')[0];
    assert(panel);
    expect(panel.open).toBe(true);

    const closeButton = collectElements(panel, (el) => el.tagName === 'BUTTON')[0];
    closeButton.focus();
    await render(drawer('M1/T2'));
    expect(collectElements(document, (el) => el.tagName === 'DIALOG')).toEqual([panel]);
    expect(document.activeElement).toBe(closeButton);

    await render(drawer(null));
    expect(document.activeElement).toBe(trigger);
  });

  test('keeps Tab and Shift+Tab inside the guided tour popover', async () => {
    const { document, render } = await setupDrawerOverlay();
    await render(createElement(GuidedTourOverlay, {
      steps: [TOUR_STEPS[6], TOUR_STEPS[7]], stepIndex: 0, onStepChange: vi.fn(), onClose: vi.fn(),
    }));
    const popover = collectElements(document, (el) => el.className === 'guided-tour__popover')[0];
    assert(popover);
    expectTabWrapsInside(popover, document);
  });

  test('Escape inside the drawer closes it once', async () => {
    const { document, render, drawer, onClose } = await setupDrawerOverlay();
    await render(drawer(TASK_ID));
    const closeButton = collectElements(document, (el) => el.className.includes('sheet__close'))[0];
    assert(closeButton);
    expect(pressEscape(closeButton).defaultPrevented).toBe(true);
    expect(onClose).toHaveBeenCalledOnce();
  });

  test.each([
    ['Settings', (onClose: () => void) => createElement(SettingsCentre, {
      key: 'top', section: 'providers', onNavigate: vi.fn(), onClose, client: new BatonApiClient(),
      mode: 'demo', permission: 'unsupported', requestPermission: vi.fn(), onToast: vi.fn(),
      lineup: null, pricingWrite: { current: null },
    })],
    ['Glossary', (onClose: () => void) => createElement(GlossaryDrawer, { key: 'top', open: true, locale: 'en', onClose })],
    ['Modal', (onClose: () => void) => createElement(Modal, { key: 'top', open: true, title: 'Confirm', onClose, children: null })],
  ] as const)('%s replaces the open drawer and consumes its own Escape before it reaches document listeners', async (_label, topOverlay) => {
    const { document, render, drawer, onClose } = await setupDrawerOverlay();
    await render(drawer(TASK_ID));
    const closeTop = vi.fn();
    await render([drawer(TASK_ID), topOverlay(closeTop)]);
    expect(onClose).toHaveBeenCalledOnce();
    await render([topOverlay(closeTop)]);

    const top = collectElements(document, (el) => el.tagName === 'DIALOG' && el.open)[0];
    assert(top);
    const control = collectElements(top, (el) => el.tagName === 'BUTTON')[0];
    assert(control);
    const onDocumentKey = vi.fn();
    document.addEventListener('keydown', onDocumentKey);

    expect(pressEscape(control).defaultPrevented).toBe(true);
    expect(closeTop).toHaveBeenCalledOnce();
    expect(onClose).toHaveBeenCalledOnce();
    expect(onDocumentKey).not.toHaveBeenCalled();
  });
});
