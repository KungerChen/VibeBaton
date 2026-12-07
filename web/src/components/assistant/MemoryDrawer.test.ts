import { act, createElement } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, assert, describe, expect, test, vi } from 'vitest';
import { TestDocument, collectElements, propsOf, type TestElement } from '../../testSupport/reactDom';
import { AssistantApiClient } from './api';
import { MemoryDrawer } from './MemoryDrawer';
import { ASSISTANT_STRINGS } from './strings';
import type { LogSession, MemoryOverview, WorkspaceIdentity } from './types';

const ALPHA = { path: 'D:\\Projects\\alpha', generation: 7 };
const BETA = { path: 'D:\\Projects\\beta', generation: 8 };
const AT = '2026-12-07T10:00:00Z';
const COPY = ASSISTANT_STRINGS.en;

function memoryOverview(workspace: WorkspaceIdentity, project: string): MemoryOverview {
  const content = `Memory from ${project}`;
  return {
    items: [{
      id: `memory-${project}`, content, created_at: AT, updated_at: AT, tags: [], source_session_id: null,
    }],
    workspace, used_chars: content.length, limit_chars: 3000, skipped_count: 0,
  };
}

function logSession(project: string): LogSession {
  return {
    session_id: `session-${project}`, preview: `Conversation in ${project}`,
    started_at: AT, updated_at: AT, message_count: 1,
  };
}

let root: Root | undefined;

class DrawerDocument extends TestDocument {
  getElementById(id: string) {
    return collectElements(this.body, (element) => element.getAttribute('id') === id)[0] ?? null;
  }
}

function mount() {
  const document = new DrawerDocument();
  vi.stubGlobal('document', document);
  vi.stubGlobal('window', document.defaultView);
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  const container = document.createElement('div');
  document.body.appendChild(container);
  const app = root = createRoot(container as unknown as HTMLElement);
  const onClose = vi.fn();
  const client = new AssistantApiClient(async (path) => { throw new Error(`Unexpected request to ${path}`); });
  const fetchMemory = vi.spyOn(client, 'fetchMemory').mockImplementation(async (workspace) => {
    assert(workspace);
    return memoryOverview(workspace, workspace.path === ALPHA.path ? 'alpha' : 'beta');
  });
  const fetchLogs = vi.spyOn(client, 'fetchLogs').mockImplementation(async (workspace) => [
    logSession(workspace?.path === ALPHA.path ? 'alpha' : 'beta'),
  ]);
  const exportData = vi.spyOn(client, 'exportAssistantData').mockResolvedValue({
    filename: 'project-memory.json', content: '{}',
  });
  const render = (workspace: WorkspaceIdentity | null = ALPHA, open = true) => act(async () => {
    app.render(createElement(MemoryDrawer, { open, onClose, locale: 'en', workspace, client }));
  });

  const dialog = () => collectElements(document.body, (element) => element.tagName === 'DIALOG')[0];
  function find(predicate: (element: TestElement) => boolean) {
    const node = collectElements(dialog(), predicate)[0];
    assert(node, 'Missing drawer control');
    return node;
  }
  const button = (text: string) => find((element) => element.tagName === 'BUTTON' && element.textContent === text);
  const selects = () => collectElements(dialog(), (element) => element.tagName === 'SELECT');
  const tab = (key: 'memory' | 'logs') => button(COPY.memoryDrawer.tabs[key]);
  const checkbox = (label: string) => find((element) => element.getAttribute('aria-label')?.startsWith(label) === true);
  const visiblePrimary = () => collectElements(dialog(), (element) =>
    element.hasAttribute('data-primary') && element.closest('[hidden]') === null);
  return { document, render, dialog, find, button, selects, tab, checkbox, visiblePrimary, fetchMemory, fetchLogs, exportData };
}

async function click(node: TestElement) {
  expect(node.hasAttribute('disabled')).toBe(false);
  await act(async () => { await (propsOf(node).onClick as () => void | Promise<void>)(); });
}

async function change(node: TestElement, currentTarget: { value: string } | { checked: boolean }) {
  await act(async () => {
    (propsOf(node).onChange as (event: { currentTarget: typeof currentTarget }) => void)({ currentTarget });
  });
}

afterEach(async () => {
  await act(async () => root?.unmount());
  root = undefined;
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe('Memory and logs drawer', () => {
  test('binds both tabs and a redacted selection export to the displayed project', async () => {
    const fixture = mount();
    await fixture.render(ALPHA, false);
    expect(fixture.dialog()).toBeUndefined();
    expect(fixture.fetchMemory).not.toHaveBeenCalled();
    expect(fixture.fetchLogs).not.toHaveBeenCalled();

    await fixture.render();
    const { document, dialog, button, tab, checkbox, find, selects, visiblePrimary } = fixture;
    expect(dialog().open).toBe(true);
    expect(dialog().textContent).toContain('Project alpha');
    expect(fixture.fetchMemory).toHaveBeenCalledExactlyOnceWith(ALPHA);
    expect(fixture.fetchLogs).toHaveBeenCalledExactlyOnceWith(ALPHA);
    expect(document.activeElement?.getAttribute('aria-label')).toBe(COPY.memoryDrawer.close);
    await change(selects()[0], { value: 'selected' });
    expect(button(COPY.export.download).hasAttribute('disabled')).toBe(true);
    await change(checkbox(COPY.memory.select), { checked: true });
    await change(find((element) => element.tagName === 'TEXTAREA'), { value: 'Use concise commit messages' });
    expect(visiblePrimary().map((element) => element.textContent)).toEqual([COPY.memory.add]);

    const panel = document.getElementById(tab('logs').getAttribute('aria-controls')!);
    assert(panel);
    expect(panel.hasAttribute('hidden')).toBe(true);
    const preventDefault = vi.fn();
    await act(async () => {
      (propsOf(tab('memory')).onKeyDown as (event: object) => void)({
        key: 'ArrowRight', currentTarget: tab('memory'), preventDefault,
      });
    });
    expect(preventDefault).toHaveBeenCalledOnce();
    expect(document.activeElement).toBe(tab('logs'));
    expect(tab('logs').getAttribute('aria-selected')).toBe('true');
    expect(panel.hasAttribute('hidden')).toBe(false);
    expect(visiblePrimary()).toHaveLength(0);
    await change(checkbox(COPY.logs.select), { checked: true });
    await change(selects()[1], { value: 'json' });

    const clickDownload = vi.fn();
    const anchor = Object.assign(document.createElement('a'), {
      click: clickDownload, remove: () => document.body.removeChild(anchor),
    });
    const create = document.createElement.bind(document);
    vi.spyOn(document, 'createElement').mockImplementation((tag) => tag === 'a' ? anchor : create(tag));
    await click(button(COPY.export.download));
    expect(fixture.exportData).toHaveBeenCalledExactlyOnceWith({
      scope: 'selected', format: 'json', redacted: true,
      memory_ids: ['memory-alpha'], session_ids: ['session-alpha'],
    }, ALPHA);
    expect(clickDownload).toHaveBeenCalledOnce();
  });

  test('switching projects drops old lists, draft and selection before the new data arrives', async () => {
    const { render, dialog, button, tab, checkbox, find, selects, fetchMemory, fetchLogs } = mount();
    await render();
    await change(checkbox(COPY.memory.select), { checked: true });
    await change(find((element) => element.tagName === 'TEXTAREA'), { value: 'Unsaved alpha draft' });
    await click(button(COPY.memory.clear));
    expect(dialog().textContent).toContain(COPY.memory.confirmClear);
    await click(tab('logs'));
    await change(checkbox(COPY.logs.select), { checked: true });

    let release!: (value: MemoryOverview) => void;
    fetchMemory.mockImplementationOnce(() => new Promise<MemoryOverview>((resolve) => { release = resolve; }));
    await render(BETA);
    expect(dialog().textContent).toContain('Project beta');
    expect(dialog().textContent).toContain('Conversation in beta');
    expect(dialog().textContent).not.toContain('Memory from alpha');
    expect(dialog().textContent).not.toContain('Conversation in alpha');
    expect(tab('logs').getAttribute('aria-selected')).toBe('true');
    await change(selects()[0], { value: 'selected' });
    expect(button(COPY.export.download).hasAttribute('disabled')).toBe(true);

    await act(async () => { release(memoryOverview(BETA, 'beta')); });
    await click(tab('memory'));
    expect(dialog().textContent).toContain('Memory from beta');
    expect(dialog().textContent).not.toContain(COPY.memory.confirmClear);
    expect(propsOf(find((element) => element.tagName === 'TEXTAREA')).value).toBe('');
    const returned = { ...ALPHA, generation: 9 };
    await render(returned);
    expect(dialog().textContent).toContain('Memory from alpha');
    expect(fetchMemory.mock.calls).toEqual([[ALPHA], [BETA], [returned]]);
    expect(fetchLogs.mock.calls).toEqual([[ALPHA], [BETA], [returned]]);
  });

  test('keeps project controls idle until there is a current project', async () => {
    const { render, dialog, fetchMemory, fetchLogs, selects } = mount();
    await render(null);
    expect(dialog().textContent).toContain(COPY.memoryDrawer.noProject);
    expect(fetchMemory).not.toHaveBeenCalled();
    expect(fetchLogs).not.toHaveBeenCalled();
    expect(selects()).toHaveLength(0);
  });
});
