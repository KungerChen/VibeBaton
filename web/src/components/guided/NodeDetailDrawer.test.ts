import { act, createElement } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, assert, beforeEach, describe, expect, test, vi } from 'vitest';
import { BatonApiClient, type RunTaskDetail } from '../../api/client';
import { MESSAGES, type Locale } from '../../i18n/messages';
import { collectElements, TestDocument, type TestNode as DomNode } from '../../testSupport/reactDom';
import { SettingsCentre } from '../settings/SettingsCentre';
import { GuidedTourOverlay } from '../tour/GuidedTourOverlay';
import { TOUR_STEPS } from '../tour/tourSteps';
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
import { OvernightBriefingDialog } from './OvernightBriefingDialog';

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

const documentObj = {
  createElement: (tag: string) => new TestNode(tag),
  createElementNS: (_namespace: string, tag: string) => new TestNode(tag),
  createTextNode: (text: string) => new TestNode('#text', text),
  addEventListener() {},
};

class TestNode {
  readonly nodeType: number;
  readonly ownerDocument = documentObj;
  readonly children: TestNode[] = [];
  readonly style: Record<string, string | number> = {};
  readonly attrs = new Map<string, string>();
  parentNode: TestNode | null = null;
  private classValue = '';

  constructor(readonly tagName: string, public textContent = '') {
    this.nodeType = tagName === '#text' ? 3 : 1;
  }

  get className() {
    return this.classValue;
  }

  set className(value: string) {
    this.classValue = value;
    this.attrs.set('class', value);
  }

  get nodeValue() {
    return this.textContent;
  }

  set nodeValue(value: string) {
    this.textContent = value;
  }

  addEventListener() {}

  removeEventListener() {}

  setAttribute(name: string, value: string) {
    this.attrs.set(name, String(value));
    if (name === 'class') this.classValue = String(value);
  }

  removeAttribute(name: string) {
    this.attrs.delete(name);
    if (name === 'class') this.classValue = '';
  }

  getAttribute(name: string): string | null {
    return this.attrs.get(name) ?? null;
  }

  appendChild(child: TestNode) {
    this.insertBefore(child, null);
  }

  insertBefore(child: TestNode, sibling: TestNode | null) {
    const index = sibling ? this.children.indexOf(sibling) : this.children.length;
    this.children.splice(index, 0, child);
    child.parentNode = this;
  }

  removeChild(child: TestNode) {
    this.children.splice(this.children.indexOf(child), 1);
    child.parentNode = null;
  }

  remove() {
    this.parentNode?.removeChild(this);
  }

  get text(): string {
    return this.textContent + this.children.map((child) => child.text).join('');
  }

  find(tag: string, predicate?: (node: TestNode) => boolean): TestNode | undefined {
    if (this.tagName === tag && (!predicate || predicate(this))) return this;
    for (const child of this.children) {
      const match = child.find(tag, predicate);
      if (match) return match;
    }
    return undefined;
  }

  findByAttr(name: string, value: string): TestNode | undefined {
    if (this.attrs.get(name) === value) return this;
    for (const child of this.children) {
      const match = child.findByAttr(name, value);
      if (match) return match;
    }
    return undefined;
  }
}

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((done, fail) => {
    resolve = done;
    reject = fail;
  });
  return { promise, resolve, reject };
}

function field(container: TestNode, name: string): string | undefined {
  return container.findByAttr('data-field', name)?.text;
}

let root: Root | undefined;

beforeEach(() => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  vi.stubGlobal('window', {
    HTMLIFrameElement: class HTMLIFrameElement {},
    localStorage: { getItem: () => 'en' },
  });
});

afterEach(() => {
  try {
    act(() => root?.unmount());
  } finally {
    root = undefined;
    vi.unstubAllGlobals();
  }
});

async function renderDrawer(overrides: Partial<NodeDetailDrawerProps> = {}) {
  const container = new TestNode('DIV');
  const renderer = createRoot(container as unknown as HTMLElement);
  root = renderer;
  const props: NodeDetailDrawerProps = {
    runId: RUN_ID,
    taskId: TASK_ID,
    onClose: vi.fn(),
    locale: 'en',
    ...overrides,
  };
  await act(async () => {
    renderer.render(createElement(NodeDetailDrawer, props));
  });
  return { container, props };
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
    const { container } = await renderDrawer({ inline: true, locale: 'zh', fetcher: vi.fn().mockResolvedValue(detail),
      audit: { task: null, events: [{ id: 7, kind: 'task_allocated', message: original }] } });
    const events = container.findByAttr('data-field', 'task-events');
    expect(events?.text).toContain('已为任务分配模型');
    expect(events?.text).not.toContain('事件详情（英文原文）');
    const raw = events?.find('details', (node) => node.className === 'node-detail-drawer__raw');
    expect(raw?.find('summary')?.text).toBe(MESSAGES.zh.inspector.originalNote);
    expect(raw?.find('pre')?.text).toBe(original);
  });

  test('renders the loading state while the task is being fetched', () => {
    const html = renderToStaticMarkup(createElement(NodeDetailDrawer, {
      runId: RUN_ID,
      taskId: TASK_ID,
      onClose: () => {},
      locale: 'en',
      fetcher: vi.fn(),
    }));

    expect(html).toContain('role="status"');
    expect(html).toContain('aria-busy="true"');
    expect(html).toContain(MESSAGES.en.guided.nodeDetail.title);
    expect(html).toContain(MESSAGES.en.guided.nodeDetail.close);
    expect(html).not.toContain(MESSAGES.en.guided.nodeDetail.changedFiles);
  });

  test('renders nothing and never fetches when no task is selected', () => {
    const fetcher = vi.fn();
    const html = renderToStaticMarkup(createElement(NodeDetailDrawer, {
      runId: RUN_ID,
      taskId: null,
      onClose: () => {},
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
    expect(container.find('div', (node) => node.attrs.get('role') === 'status')).toBeDefined();
    expect(field(container, 'cost')).toBeUndefined();

    await act(async () => {
      pending.resolve(detail);
    });

    expect(container.find('div', (node) => node.attrs.get('role') === 'status')).toBeUndefined();
    expect(container.find('div', (node) => node.attrs.get('role') === 'alert')).toBeUndefined();
    expect(container.text).toContain('Add task detail endpoint');
    expect(container.text).toContain(TASK_ID);
    expect(field(container, 'status')).toBe('PASSED');
    expect(field(container, 'model')).toBe('Claude Code / sonnet');
    expect(field(container, 'elapsed')).toBe('1m 30s');
    expect(field(container, 'cost')).toBe('$0.04');
    expect(field(container, 'tests')).toBe('passed');
    expect(field(container, 'verdict')).toBe('PASS');

    const files = container.findByAttr('data-field', 'changed-files');
    expect(files?.children.filter((node) => node.tagName === 'li').map((node) => node.text))
      .toEqual(detail.changed_files);
    expect(container.text).toContain(detail.summary);

    const highlight = container.findByAttr('data-term-id', 'plan-dag');
    expect(highlight?.text).toBe('Plan DAG');
    expect(highlight?.attrs.get('class')).toBe('term-mark');
  });

  test('inside the context drawer it is a plain panel: no scrim, no dialog, no Escape handler, facts under the details', async () => {
    const addEventListener = vi.fn();
    vi.stubGlobal('document', { addEventListener, removeEventListener: vi.fn() });
    const { container } = await renderDrawer({ fetcher: vi.fn(async () => detail), inline: true });
    expect(addEventListener).not.toHaveBeenCalled();
    expect(container.findByAttr('role', 'dialog')).toBeUndefined();
    expect(container.findByAttr('aria-modal', 'true')).toBeUndefined();
    expect(container.findByAttr('class', 'node-detail-drawer__scrim')).toBeUndefined();
    expect(container.text).toContain(detail.summary);
    expect(field(container, 'status')).toBe('PASSED');
    const details = container.findByAttr('class', 'context-drawer__details-body');
    expect(details?.findByAttr('data-field', 'model')?.text).toBe('Claude Code / sonnet');
    expect(details?.findByAttr('data-field', 'cost')?.text).toBe('$0.04');
    expect(details?.findByAttr('data-field', 'changed-files')).toBeDefined();
    expect(details?.text).not.toContain(detail.summary);
    const back = container.findByAttr('class', 'node-detail-drawer__close');
    expect(back?.text).toBe(MESSAGES.en.guided.nodeDetail.backToOverview);
  });

  test('inline, a back label replaces the run overview label; without one the button keeps its label', async () => {
    const back = (container: Awaited<ReturnType<typeof renderDrawer>>['container']) =>
      container.findByAttr('class', 'node-detail-drawer__close')?.text;
    const custom = await renderDrawer({ fetcher: vi.fn(async () => detail), inline: true,
      backLabel: MESSAGES.en.guided.decision.planSignoff.back });
    expect(back(custom.container)).toBe('Back to plan confirmation');
    act(() => root?.unmount());
    const plain = await renderDrawer({ fetcher: vi.fn(async () => detail), inline: true });
    expect(back(plain.container)).toBe(MESSAGES.en.guided.nodeDetail.backToOverview);
  });

  test('reads the task again when its live status changes and keeps the old detail on screen meanwhile', async () => {
    const running = { ...detail, status: 'RUNNING' };
    const finished = deferred<RunTaskDetail>();
    const fetcher = vi.fn<NodeDetailFetcher>().mockResolvedValueOnce(running).mockReturnValueOnce(finished.promise);
    const audit = (status: string, updatedAt: number) => ({ task: { id: TASK_ID, status, updated_at: updatedAt }, events: [] });
    const { container, props } = await renderDrawer({ inline: true, fetcher, audit: audit('RUNNING', 1) });
    expect(field(container, 'status')).toBe(summarizeDetail(running, 'en').status);

    // A new snapshot of the same task with nothing changed reads nothing.
    await act(async () => { root!.render(createElement(NodeDetailDrawer, { ...props, audit: audit('RUNNING', 1) })); });
    expect(fetcher).toHaveBeenCalledOnce();

    await act(async () => { root!.render(createElement(NodeDetailDrawer, { ...props, audit: audit('PASSED', 2) })); });
    expect(fetcher).toHaveBeenCalledTimes(2);
    expect(container.find('div', (node) => node.attrs.get('role') === 'status')).toBeUndefined();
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

    const alert = container.find('div', (node) => node.attrs.get('role') === 'alert');
    expect(alert?.text).toContain('detail endpoint unavailable');
    expect(alert?.text).toContain(MESSAGES.en.guided.nodeDetail.loadFailed);
    expect(alert?.text).not.toContain(MESSAGES.en.guided.nodeDetail.summary);
    expect(field(container, 'cost')).toBeUndefined();
    expect(container.findByAttr('data-term-id', 'plan-dag')).toBeUndefined();
    expect(container.text).toContain(MESSAGES.en.guided.nodeDetail.close);
  });
});

function setupDrawerOverlay() {
  const doc = new TestDocument();
  const document = Object.assign(doc, {
    querySelector: (selector: string) => selector === 'dialog[open]'
      ? collectElements(doc, (el) => el.tagName === 'DIALOG' && el.open)[0] ?? null
      : null,
  });
  vi.stubGlobal('document', document);
  Object.assign(window, { innerWidth: 1000, innerHeight: 700, addEventListener() {}, removeEventListener() {} });
  const container = document.createElement('div');
  const trigger = document.createElement('button');
  document.body.appendChild(trigger);
  document.body.appendChild(container);
  trigger.focus();
  const renderer = createRoot(container as unknown as HTMLElement);
  root = renderer;
  const onClose = vi.fn();
  const fetcher = vi.fn(async () => detail);
  const drawer = (taskId: string | null) => createElement(NodeDetailDrawer, {
    key: 'drawer', runId: RUN_ID, taskId, onClose, locale: 'en', fetcher,
  });
  return { document, renderer, trigger, drawer, onClose };
}

function pressEscape(target: DomNode) {
  const event = Object.assign(new Event('keydown', { bubbles: true, cancelable: true }), { key: 'Escape' });
  act(() => { target.dispatchEvent(event); });
  return event;
}

function pressTab(target: DomNode, shiftKey = false) {
  const event = Object.assign(new Event('keydown', { bubbles: true, cancelable: true }), { key: 'Tab', shiftKey });
  act(() => { target.dispatchEvent(event); });
  return event;
}

function expectTabWrapsInside(panel: DomNode, document: { activeElement: DomNode | null }) {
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
  test('focuses the drawer when it opens and restores the trigger after switching tasks and closing', async () => {
    const { document, renderer, trigger, drawer } = setupDrawerOverlay();
    await act(async () => { renderer.render(drawer(TASK_ID)); });
    const panel = collectElements(document, (el) => el.getAttribute('role') === 'dialog')[0];
    assert(panel);
    expect(panel.contains(document.activeElement)).toBe(true);

    const closeButton = collectElements(panel, (el) => el.tagName === 'BUTTON')[0];
    closeButton.focus();
    await act(async () => { renderer.render(drawer('M1/T2')); });
    expect(document.activeElement).toBe(closeButton);

    await act(async () => { renderer.render(drawer(null)); });
    expect(document.activeElement).toBe(trigger);
  });

  test('keeps Tab and Shift+Tab inside the modal drawer', async () => {
    const { document, renderer, drawer } = setupDrawerOverlay();
    await act(async () => { renderer.render(drawer(TASK_ID)); });
    const panel = collectElements(document, (el) => el.getAttribute('role') === 'dialog')[0];
    assert(panel);
    expectTabWrapsInside(panel, document);
  });

  test('keeps Tab and Shift+Tab inside the guided tour popover', async () => {
    const { document, renderer } = setupDrawerOverlay();
    await act(async () => {
      renderer.render(createElement(GuidedTourOverlay, {
        steps: [TOUR_STEPS[6], TOUR_STEPS[7]], stepIndex: 0, onStepChange: vi.fn(), onClose: vi.fn(),
      }));
    });
    const popover = collectElements(document, (el) => el.className === 'guided-tour__popover')[0];
    assert(popover);
    expectTabWrapsInside(popover, document);
  });

  test('ignores document Escape while a native dialog is open and handles it once that dialog closes', async () => {
    const { document, renderer, drawer, onClose } = setupDrawerOverlay();
    await act(async () => { renderer.render(drawer(TASK_ID)); });
    const dialog = document.createElement('dialog');
    document.body.appendChild(dialog);
    dialog.showModal();
    pressEscape(dialog);
    expect(onClose).not.toHaveBeenCalled();

    dialog.close();
    pressEscape(document);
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
    ['Overnight briefing', (onClose: () => void) => createElement(OvernightBriefingDialog, {
      key: 'top', open: true, locale: 'en', briefing: null, onClose,
      onOpenRun: vi.fn(), onOpenItem: vi.fn(), onMarkRead: vi.fn(),
    })],
    ['Guided tour', (onClose: () => void) => createElement(GuidedTourOverlay, {
      key: 'top', steps: [TOUR_STEPS[6]], stepIndex: 0, onStepChange: vi.fn(), onClose,
    })],
  ] as const)('consumes Escape inside %s before it reaches document listeners', async (_label, topOverlay) => {
    const { document, renderer, drawer, onClose } = setupDrawerOverlay();
    await act(async () => { renderer.render(drawer(TASK_ID)); });
    const closeTop = vi.fn();
    await act(async () => { renderer.render([drawer(TASK_ID), topOverlay(closeTop)]); });

    const top = collectElements(document, (el) => (el.tagName === 'DIALOG' && el.open)
      || el.className === 'guided-tour__popover')[0];
    assert(top);
    const control = collectElements(top, (el) => el.tagName === 'BUTTON')[0];
    assert(control);
    const onDocumentKey = vi.fn();
    document.addEventListener('keydown', onDocumentKey);

    expect(pressEscape(control).defaultPrevented).toBe(true);
    expect(closeTop).toHaveBeenCalledOnce();
    expect(onClose).not.toHaveBeenCalled();
    expect(onDocumentKey).not.toHaveBeenCalled();
  });
});
