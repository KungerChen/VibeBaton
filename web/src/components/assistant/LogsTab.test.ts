import { act, createElement } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, assert, describe, expect, test, vi } from 'vitest';
import { TestDocument, collectElements, propsOf, type TestElement } from '../../testSupport/reactDom';
import { LogsTab, type LogsTabClient } from './LogsTab';
import { ASSISTANT_STRINGS } from './strings';
import type { LogRecord, LogSession, WorkspaceIdentity } from './types';

const { readFileSync } = await vi.importActual<{ readFileSync(path: URL, encoding: 'utf8'): string }>('node:fs');
const LOGS_CSS = readFileSync(new URL('./LogsTab.css', import.meta.url), 'utf8');

const COPY = ASSISTANT_STRINGS.en.logs;
const ROOT_COPY = ASSISTANT_STRINGS.en;
const WORKSPACE: WorkspaceIdentity = { path: 'D:\\Projects\\demo', generation: 4 };

const OLDER: LogSession = {
  session_id: 'a'.repeat(32),
  started_at: '2026-03-01T09:00:00Z',
  updated_at: '2026-03-01T09:05:00Z',
  message_count: 2,
  preview: 'Older question',
};

const NEWER: LogSession = {
  session_id: 'b'.repeat(32),
  started_at: '2026-03-02T10:00:00Z',
  updated_at: '2026-03-02T10:30:00Z',
  message_count: 5,
  preview: 'Newer question',
};

// Deliberately unsorted; the tab owns the newest-first order.
const SESSIONS = [OLDER, NEWER];

const OTHER_WORKSPACE: WorkspaceIdentity = { path: 'D:\\Projects\\other', generation: 1 };

const OTHER_SESSION: LogSession = {
  session_id: 'c'.repeat(32),
  started_at: '2026-03-03T08:00:00Z',
  updated_at: '2026-03-03T08:10:00Z',
  message_count: 1,
  preview: 'Other project question',
};

const RECORDS: LogRecord[] = [
  { id: 'r-user', at: '2026-03-02T10:00:00Z', role: 'user', text: 'What changed?' },
  { id: 'r-assistant', at: '2026-03-02T10:01:00Z', role: 'assistant', text: 'The budget is balanced.' },
  {
    id: 'r-card',
    at: '2026-03-02T10:02:00Z',
    role: 'card',
    card: {
      card_id: 'c'.repeat(32),
      action: 'set_budget_profile',
      scope: 'project',
      status: 'executed',
      rows: [{ label: 'Budget profile', before: 'safe', after: 'balanced' }],
    },
  },
  { id: 'r-boundary', at: '2026-03-02T10:03:00Z', role: 'boundary', code: 'budget_blocked', route: '#/settings/budget' },
  { id: 'r-navigate', at: '2026-03-02T10:04:00Z', role: 'navigate', route: '#/settings/assistant' },
];

interface LogsFixtureOptions {
  sessions?: readonly LogSession[];
  records?: Readonly<Record<string, readonly LogRecord[]>>;
}

function createClient(options: LogsFixtureOptions = {}) {
  let sessions = [...(options.sessions ?? [])];
  const recordsBySession = Object.fromEntries(
    Object.entries(options.records ?? {}).map(([sessionId, records]) => [sessionId, [...records]]),
  );
  const fetchLogs = vi.fn(async (_workspace?: WorkspaceIdentity) => [...sessions]);
  const fetchLog = vi.fn(async (sessionId: string, _workspace?: WorkspaceIdentity) => [
    ...(recordsBySession[sessionId] ?? []),
  ]);
  const deleteLog = vi.fn(async (sessionId: string, _workspace?: WorkspaceIdentity) => {
    sessions = sessions.filter((session) => session.session_id !== sessionId);
    delete recordsBySession[sessionId];
    return { deleted: true };
  });
  const deleteLogRecord = vi.fn(async (sessionId: string, recordId: string, _workspace?: WorkspaceIdentity) => {
    const remaining = (recordsBySession[sessionId] ?? []).filter((record) => record.id !== recordId);
    if (remaining.length) {
      recordsBySession[sessionId] = remaining;
      sessions = sessions.map((session) => session.session_id === sessionId
        ? { ...session, message_count: remaining.length }
        : session);
    } else {
      delete recordsBySession[sessionId];
      sessions = sessions.filter((session) => session.session_id !== sessionId);
    }
    return { deleted: true };
  });
  const client: LogsTabClient = { fetchLogs, fetchLog, deleteLog, deleteLogRecord };
  return { client, fetchLogs, fetchLog, deleteLog, deleteLogRecord };
}

type LogsFixture = ReturnType<typeof createClient>;

/** A client whose log list depends on the workspace, for switch-isolation tests. */
function createWorkspaceClient() {
  const fetchLogs = vi.fn(async (workspace?: WorkspaceIdentity) =>
    workspace?.path === OTHER_WORKSPACE.path ? [OTHER_SESSION] : [...SESSIONS]);
  const fetchLog = vi.fn(async (_sessionId: string, _workspace?: WorkspaceIdentity): Promise<LogRecord[]> => []);
  const deleteLog = vi.fn(async (_sessionId: string, _workspace?: WorkspaceIdentity) => ({ deleted: true }));
  const deleteLogRecord = vi.fn(async (
    _sessionId: string,
    _recordId: string,
    _workspace?: WorkspaceIdentity,
  ) => ({ deleted: true }));
  const client: LogsTabClient = { fetchLogs, fetchLog, deleteLog, deleteLogRecord };
  return { client, fetchLogs, fetchLog, deleteLog, deleteLogRecord };
}

function deferred<T>() {
  let resolve!: (value: T | PromiseLike<T>) => void;
  const promise = new Promise<T>((settlePromise) => { resolve = settlePromise; });
  return { promise, resolve };
}

let root: Root | undefined;

afterEach(() => {
  if (root) act(() => root!.unmount());
  root = undefined;
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

async function settle() {
  await act(async () => {
    await new Promise((resolve) => { setTimeout(resolve, 0); });
  });
}

async function renderLogsTab(
  container: TestElement,
  fixture: LogsFixture,
  workspace: WorkspaceIdentity,
  options: { locale?: 'en' | 'zh'; onSelectionChange?(sessionIds: readonly string[]): void },
) {
  await act(async () => {
    root!.render(createElement(LogsTab, {
      locale: options.locale ?? 'en',
      client: fixture.client,
      expectedWorkspace: workspace,
      onSelectionChange: options.onSelectionChange,
    }));
  });
  await settle();
}

async function mountLogsTab(
  fixture: LogsFixture,
  options: { locale?: 'en' | 'zh'; onSelectionChange?(sessionIds: readonly string[]): void } = {},
) {
  const document = new TestDocument();
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  vi.stubGlobal('document', document);
  vi.stubGlobal('window', {
    document,
    HTMLIFrameElement: class HTMLIFrameElement {},
    matchMedia: () => ({ matches: false }),
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
  });
  const container = document.createElement('div');
  root = createRoot(container as unknown as HTMLElement);
  await renderLogsTab(container, fixture, WORKSPACE, options);
  return {
    container,
    rerender: (workspace: WorkspaceIdentity) => renderLogsTab(container, fixture, workspace, options),
  };
}

async function click(control: TestElement | undefined) {
  assert(control, 'Expected the control to be rendered');
  await act(async () => {
    (propsOf(control).onClick as (() => void) | undefined)?.();
    await new Promise((resolve) => { setTimeout(resolve, 0); });
  });
  await settle();
}

async function toggle(control: TestElement, checked: boolean) {
  await act(async () => {
    (propsOf(control).onChange as (event: { currentTarget: { checked: boolean } }) => void)({
      currentTarget: { checked },
    });
  });
  await settle();
}

function openButton(container: TestElement, sessionId: string): TestElement | undefined {
  return collectElements(container, (element) =>
    element.tagName === 'BUTTON' && element.attributes['data-session-id'] === sessionId)[0];
}

function deleteSessionButton(container: TestElement, sessionId: string): TestElement | undefined {
  return collectElements(container, (element) => element.attributes['data-delete-session'] === sessionId)[0];
}

function checkbox(container: TestElement, sessionId: string): TestElement | undefined {
  return collectElements(container, (element) =>
    element.tagName === 'INPUT' && element.attributes['data-session-id'] === sessionId)[0];
}

function buttonByText(container: TestElement, text: string): TestElement | undefined {
  return collectElements(container, (element) => element.tagName === 'BUTTON' && element.textContent === text)[0];
}

function primaryCount(container: TestElement): number {
  return collectElements(container, (element) => element.attributes['data-primary'] === 'true').length;
}

function controlName(control: TestElement): string {
  if (control.tagName === 'INPUT') return control.attributes['aria-label'] ?? '';
  return control.attributes['aria-label'] ?? control.textContent;
}

describe('LogsTab', () => {
  test('lists conversations newest first with their time, message count and preview', async () => {
    const fixture = createClient({ sessions: SESSIONS });
    const { container } = await mountLogsTab(fixture);

    expect(fixture.fetchLogs).toHaveBeenCalledWith(WORKSPACE);
    const order = collectElements(container, (element) =>
      element.tagName === 'BUTTON' && element.attributes['data-session-id'] !== undefined)
      .map((element) => element.attributes['data-session-id']);
    expect(order).toEqual([NEWER.session_id, OLDER.session_id]);

    const times = collectElements(container, (element) => element.tagName === 'TIME');
    expect(times.map((element) => propsOf(element).dateTime)).toEqual([NEWER.updated_at, OLDER.updated_at]);
    expect(times.every((element) => element.textContent.length > 0)).toBe(true);

    expect(container.textContent).toContain(COPY.count.replace('{count}', '5'));
    expect(container.textContent).toContain(COPY.count.replace('{count}', '2'));
    expect(container.textContent).toContain(NEWER.preview);
    expect(container.textContent).toContain(OLDER.preview);
    expect(container.textContent.indexOf(NEWER.preview)).toBeLessThan(container.textContent.indexOf(OLDER.preview));
    expect(container.textContent).not.toContain(COPY.empty);
  });

  test('shows the empty state when the project has no conversations', async () => {
    const fixture = createClient({ sessions: [] });
    const { container } = await mountLogsTab(fixture);

    expect(container.textContent).toContain(COPY.empty);
    expect(collectElements(container, (element) => element.tagName === 'TIME')).toHaveLength(0);
  });

  test('opens a conversation and renders all five record kinds with their own style', async () => {
    const fixture = createClient({ sessions: SESSIONS, records: { [NEWER.session_id]: RECORDS } });
    const { container } = await mountLogsTab(fixture);

    await click(openButton(container, NEWER.session_id));

    expect(fixture.fetchLog).toHaveBeenCalledWith(NEWER.session_id, WORKSPACE);
    const rendered = collectElements(container, (element) => element.attributes['data-role'] !== undefined);
    expect(rendered.map((element) => element.attributes['data-role']))
      .toEqual(['user', 'assistant', 'card', 'boundary', 'navigate']);
    for (const [index, role] of ['user', 'assistant', 'card', 'boundary', 'navigate'].entries()) {
      expect(rendered[index].className).toContain(`assistant-logs__record--${role}`);
    }

    expect(container.textContent).toContain('What changed?');
    expect(container.textContent).toContain('The budget is balanced.');
    expect(container.textContent).toContain(ROOT_COPY.actionLabels.set_budget_profile);
    expect(container.textContent).toContain('safe');
    expect(container.textContent).toContain('balanced');
    expect(container.textContent).toContain('budget_blocked');
    expect(container.textContent).toContain('#/settings/budget');
    expect(container.textContent).toContain('#/settings/assistant');
    expect(container.textContent).toContain(COPY.back);
    expect(container.textContent).toContain(COPY.count.replace('{count}', '5'));
  });

  test('says the project data failed to load when the list or a conversation cannot be read', async () => {
    const fixture = createClient({ sessions: SESSIONS, records: { [NEWER.session_id]: RECORDS } });
    fixture.fetchLogs.mockRejectedValueOnce(new Error('offline'));
    const { container } = await mountLogsTab(fixture);

    expect(container.textContent).toContain(ROOT_COPY.memoryDrawer.loadFailed);
    expect(container.textContent).not.toContain(ROOT_COPY.requestFailed);

    await click(buttonByText(container, ROOT_COPY.memoryDrawer.retry));
    fixture.fetchLog.mockRejectedValueOnce(new Error('offline'));
    await click(openButton(container, NEWER.session_id));

    expect(container.textContent).toContain(ROOT_COPY.memoryDrawer.loadFailed);
    expect(container.textContent).not.toContain(ROOT_COPY.requestFailed);
  });

  test('shows the empty-session message when an opened conversation has no records', async () => {
    const fixture = createClient({ sessions: SESSIONS, records: { [NEWER.session_id]: [] } });
    const { container } = await mountLogsTab(fixture);

    await click(openButton(container, NEWER.session_id));

    expect(container.textContent).toContain(COPY.emptySession);
    expect(collectElements(container, (element) => element.attributes['data-role'] !== undefined)).toHaveLength(0);
  });

  test('deletes a whole conversation only after the inline confirmation', async () => {
    const fixture = createClient({ sessions: SESSIONS });
    const onSelectionChange = vi.fn();
    const { container } = await mountLogsTab(fixture, { onSelectionChange });
    await toggle(checkbox(container, NEWER.session_id)!, true);
    expect(onSelectionChange).toHaveBeenLastCalledWith([NEWER.session_id]);

    await click(deleteSessionButton(container, NEWER.session_id));
    expect(fixture.deleteLog).not.toHaveBeenCalled();
    expect(container.textContent).toContain(COPY.confirmDeleteSession);

    await click(buttonByText(container, ROOT_COPY.cancel));
    expect(fixture.deleteLog).not.toHaveBeenCalled();
    expect(container.textContent).not.toContain(COPY.confirmDeleteSession);

    await click(deleteSessionButton(container, NEWER.session_id));
    await click(collectElements(container, (element) =>
      element.attributes['data-confirm-delete'] === 'true')[0]);

    expect(fixture.deleteLog).toHaveBeenCalledWith(NEWER.session_id, WORKSPACE);
    expect(fixture.fetchLogs).toHaveBeenCalledTimes(2);
    expect(container.textContent).not.toContain(NEWER.preview);
    expect(container.textContent).toContain(OLDER.preview);
    expect(onSelectionChange).toHaveBeenLastCalledWith([]);
  });

  test('deletes a single message immediately and refreshes the open conversation', async () => {
    const fixture = createClient({ sessions: SESSIONS, records: { [NEWER.session_id]: RECORDS } });
    const { container } = await mountLogsTab(fixture);
    await click(openButton(container, NEWER.session_id));
    expect(container.textContent).toContain('What changed?');
    const callsBefore = fixture.fetchLog.mock.calls.length;

    const deleteMessage = collectElements(container, (element) =>
      element.attributes['data-record-id'] === 'r-user')[0];
    await click(deleteMessage);

    expect(fixture.deleteLogRecord).toHaveBeenCalledWith(NEWER.session_id, 'r-user', WORKSPACE);
    expect(fixture.fetchLog.mock.calls.length).toBe(callsBefore + 1);
    expect(container.textContent).not.toContain('What changed?');
    expect(container.textContent).toContain('The budget is balanced.');
    expect(container.textContent).not.toContain(COPY.confirmDeleteSession);
  });

  test('removes a conversation from the export selection when its last message is deleted', async () => {
    const fixture = createClient({ sessions: SESSIONS, records: { [NEWER.session_id]: [RECORDS[0]] } });
    const onSelectionChange = vi.fn();
    const { container } = await mountLogsTab(fixture, { onSelectionChange });
    await toggle(checkbox(container, NEWER.session_id)!, true);
    await toggle(checkbox(container, OLDER.session_id)!, true);
    await click(openButton(container, NEWER.session_id));

    await click(collectElements(container, (element) =>
      element.attributes['data-record-id'] === 'r-user')[0]);

    expect(fixture.fetchLogs).toHaveBeenCalledTimes(2);
    expect(onSelectionChange).toHaveBeenLastCalledWith([OLDER.session_id]);

    await click(buttonByText(container, COPY.back));
    expect(checkbox(container, NEWER.session_id)).toBeUndefined();
    const older = checkbox(container, OLDER.session_id);
    assert(older, 'Expected the surviving conversation checkbox');
    expect(propsOf(older).checked).toBe(true);
  });

  test('removes only the deleted conversation from the latest export selection', async () => {
    const fixture = createClient({ sessions: SESSIONS });
    const pendingDelete = deferred<void>();
    const deleteLog = fixture.deleteLog;
    fixture.client.deleteLog = vi.fn(async (sessionId, workspace) => {
      await pendingDelete.promise;
      return deleteLog(sessionId, workspace);
    });
    const onSelectionChange = vi.fn();
    const { container } = await mountLogsTab(fixture, { onSelectionChange });

    await toggle(checkbox(container, NEWER.session_id)!, true);
    await click(deleteSessionButton(container, NEWER.session_id));
    await click(collectElements(container, (element) =>
      element.attributes['data-confirm-delete'] === 'true')[0]);
    expect(fixture.client.deleteLog).toHaveBeenCalledWith(NEWER.session_id, WORKSPACE);

    await toggle(checkbox(container, OLDER.session_id)!, true);
    expect(onSelectionChange).toHaveBeenLastCalledWith([NEWER.session_id, OLDER.session_id]);

    await act(async () => {
      pendingDelete.resolve(undefined);
      await new Promise((resolve) => { setTimeout(resolve, 0); });
    });
    await settle();

    expect(onSelectionChange).toHaveBeenLastCalledWith([OLDER.session_id]);
    expect(checkbox(container, NEWER.session_id)).toBeUndefined();
    const older = checkbox(container, OLDER.session_id);
    assert(older, 'Expected the surviving conversation checkbox');
    expect(propsOf(older).checked).toBe(true);
  });

  test('switches the list, details and export selection with the workspace', async () => {
    const fixture = createWorkspaceClient();
    const onSelectionChange = vi.fn();
    const { container, rerender } = await mountLogsTab(fixture, { onSelectionChange });
    await toggle(checkbox(container, NEWER.session_id)!, true);
    await click(openButton(container, NEWER.session_id));
    expect(fixture.fetchLog).toHaveBeenCalledWith(NEWER.session_id, WORKSPACE);
    const detailCalls = fixture.fetchLog.mock.calls.length;

    await rerender(OTHER_WORKSPACE);

    expect(fixture.fetchLogs).toHaveBeenLastCalledWith(OTHER_WORKSPACE);
    expect(container.textContent).toContain(OTHER_SESSION.preview);
    expect(container.textContent).not.toContain(NEWER.preview);
    expect(container.textContent).not.toContain(COPY.back);
    expect(fixture.fetchLog).toHaveBeenCalledTimes(detailCalls);
    const other = checkbox(container, OTHER_SESSION.session_id);
    assert(other, 'Expected the switched workspace checkbox');
    expect(propsOf(other).checked).toBe(false);
    expect(onSelectionChange).toHaveBeenLastCalledWith([]);
  });

  test('ignores a delete that finishes after the workspace switched', async () => {
    const fixture = createWorkspaceClient();
    const pendingDelete = deferred<void>();
    fixture.client.deleteLog = vi.fn(async () => {
      await pendingDelete.promise;
      return { deleted: true };
    });
    const onSelectionChange = vi.fn();
    const { container, rerender } = await mountLogsTab(fixture, { onSelectionChange });
    await toggle(checkbox(container, NEWER.session_id)!, true);
    await click(deleteSessionButton(container, NEWER.session_id));
    await click(collectElements(container, (element) =>
      element.attributes['data-confirm-delete'] === 'true')[0]);

    await rerender(OTHER_WORKSPACE);
    expect(onSelectionChange).toHaveBeenLastCalledWith([]);
    const callsAfterSwitch = onSelectionChange.mock.calls.length;

    await act(async () => {
      pendingDelete.resolve(undefined);
      await new Promise((resolve) => { setTimeout(resolve, 0); });
    });
    await settle();

    expect(onSelectionChange.mock.calls.length).toBe(callsAfterSwitch);
    expect(container.textContent).toContain(OTHER_SESSION.preview);
    expect(container.textContent).not.toContain(NEWER.preview);
  });

  test('reports ticked conversations for export', async () => {
    const fixture = createClient({ sessions: SESSIONS });
    const onSelectionChange = vi.fn();
    const { container } = await mountLogsTab(fixture, { onSelectionChange });
    const newer = checkbox(container, NEWER.session_id);
    assert(newer, 'Expected the newer conversation checkbox');

    expect(propsOf(newer).checked).toBe(false);
    await toggle(newer, true);
    expect(propsOf(newer).checked).toBe(true);
    expect(onSelectionChange).toHaveBeenLastCalledWith([NEWER.session_id]);

    await toggle(newer, false);
    expect(propsOf(newer).checked).toBe(false);
    expect(onSelectionChange).toHaveBeenLastCalledWith([]);
  });

  test('keeps every action on native keyboard-reachable controls', async () => {
    const fixture = createClient({ sessions: SESSIONS, records: { [NEWER.session_id]: RECORDS } });
    const { container } = await mountLogsTab(fixture);

    const assertControlsNamed = () => {
      const controls = collectElements(container, (element) =>
        element.tagName === 'BUTTON' || element.tagName === 'INPUT');
      expect(controls.length).toBeGreaterThan(0);
      for (const control of controls) {
        expect(controlName(control).trim().length).toBeGreaterThan(0);
      }
    };

    assertControlsNamed();
    await click(openButton(container, NEWER.session_id));
    assertControlsNamed();
    await click(deleteSessionButton(container, NEWER.session_id));
    expect(collectElements(container, (element) =>
      element.attributes['data-confirm-delete'] === 'true')[0]?.tagName).toBe('BUTTON');
    assertControlsNamed();
  });

  test('never renders more than one data-primary action', async () => {
    const fixture = createClient({ sessions: SESSIONS, records: { [NEWER.session_id]: RECORDS } });
    const { container } = await mountLogsTab(fixture);

    expect(primaryCount(container)).toBeLessThanOrEqual(1);
    await click(openButton(container, NEWER.session_id));
    expect(primaryCount(container)).toBeLessThanOrEqual(1);
    await click(deleteSessionButton(container, NEWER.session_id));
    expect(primaryCount(container)).toBeLessThanOrEqual(1);
  });

  test('styles LogsTab with design tokens and no color literals', () => {
    expect(LOGS_CSS).not.toMatch(/#[0-9a-f]{3,8}\b|\brgba?\(/i);
  });
});
