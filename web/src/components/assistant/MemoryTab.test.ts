import { act, createElement } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, describe, expect, test, vi } from 'vitest';
import { ApiError } from '../../api/client';
import type { Locale } from '../../i18n/messages';
import { TestDocument, collectElements, propsOf, type TestElement } from '../../testSupport/reactDom';
import { MEMORY_CONTENT_LIMIT, MemoryTab, type MemoryTabProps } from './MemoryTab';
import { ASSISTANT_STRINGS } from './strings';
import type {
  AddMemoryRequest, MemoryItem, MemoryOverview, PatchMemoryRequest, WorkspaceIdentity,
} from './types';

const WORKSPACE: WorkspaceIdentity = { path: 'D:\\Projects\\fixture', generation: 5 };
const OTHER_WORKSPACE: WorkspaceIdentity = { path: 'D:\\Projects\\other', generation: 9 };
const EN = ASSISTANT_STRINGS.en;
const ZH = ASSISTANT_STRINGS.zh;

type MemoryClient = NonNullable<MemoryTabProps['client']>;

let root: Root | undefined;

afterEach(() => {
  if (root) act(() => root!.unmount());
  root = undefined;
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

function memoryItem(id: string, content: string, updatedAt = '2026-12-07T00:00:00.000001Z'): MemoryItem {
  return { id, created_at: updatedAt, updated_at: updatedAt, content, tags: [], source_session_id: null };
}

function overview(
  items: MemoryItem[], limit = 3000, skipped = 0, workspace: WorkspaceIdentity = WORKSPACE,
): MemoryOverview {
  return {
    items: items.map((item) => ({ ...item })),
    used_chars: items.reduce((sum, item) => sum + Array.from(item.content).length, 0),
    limit_chars: limit,
    skipped_count: skipped,
    workspace,
  };
}

function fakeClient(initial: MemoryOverview) {
  let items = initial.items.map((item) => ({ ...item }));
  let used = initial.used_chars;
  let skipped = initial.skipped_count;
  let nextId = 1;

  function current(): MemoryOverview {
    return {
      ...initial,
      items: items.map((item) => ({ ...item })),
      used_chars: used,
      skipped_count: skipped,
    };
  }

  const fetchMemory = vi.fn(async (_workspace?: WorkspaceIdentity) => current());
  const addMemory = vi.fn(async (input: AddMemoryRequest, _workspace?: WorkspaceIdentity) => {
    const item = memoryItem(String(nextId++).padStart(32, '0'), input.content, '2026-12-07T00:00:01.000001Z');
    items = [...items, item];
    used += Array.from(item.content).length;
    return { item };
  });
  const patchMemory = vi.fn(async (
    itemId: string, patch: PatchMemoryRequest, _workspace?: WorkspaceIdentity,
  ) => {
    const previous = items.find((item) => item.id === itemId);
    if (!previous) throw new Error('Missing memory fixture');
    const next: MemoryItem = {
      ...previous,
      content: patch.content ?? previous.content,
      updated_at: '2026-12-07T00:00:02.000001Z',
    };
    used += Array.from(next.content).length - Array.from(previous.content).length;
    items = items.map((item) => (item.id === itemId ? next : item));
    return { item: next };
  });
  const deleteMemory = vi.fn(async (itemId: string, _workspace?: WorkspaceIdentity) => {
    const previous = items.find((item) => item.id === itemId);
    if (!previous) return { deleted: 0 };
    used -= Array.from(previous.content).length;
    items = items.filter((item) => item.id !== itemId);
    return { deleted: 1 };
  });
  const deleteMemories = vi.fn(async (ids: readonly string[], _workspace?: WorkspaceIdentity) => {
    let deleted = 0;
    for (const itemId of ids) {
      const previous = items.find((item) => item.id === itemId);
      if (!previous) continue;
      used -= Array.from(previous.content).length;
      deleted += 1;
    }
    items = items.filter((item) => !ids.includes(item.id));
    return { deleted };
  });
  const clearMemory = vi.fn(async (_workspace?: WorkspaceIdentity) => {
    const deleted = items.length;
    items = [];
    used = 0;
    skipped = 0;
    return { deleted };
  });

  const client: MemoryClient = {
    fetchMemory, addMemory, patchMemory, deleteMemory, deleteMemories, clearMemory,
  };
  return { client, fetchMemory, addMemory, patchMemory, deleteMemory, deleteMemories, clearMemory };
}

async function settle() {
  await act(async () => {
    await new Promise<void>((resolve) => { setTimeout(resolve, 0); });
  });
}

function memoryProps(
  client: MemoryClient, locale: Locale, workspace: WorkspaceIdentity | null,
): MemoryTabProps {
  return { locale, client, ...(workspace ? { workspace } : {}) };
}

async function mount(
  client: MemoryClient, locale: Locale = 'en', workspace: WorkspaceIdentity | null = WORKSPACE,
) {
  const document = new TestDocument();
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  vi.stubGlobal('document', document);
  vi.stubGlobal('window', {
    document,
    HTMLIFrameElement: class HTMLIFrameElement {},
    localStorage: {
      getItem: () => null,
      setItem: () => undefined,
      removeItem: () => undefined,
    },
    matchMedia: () => ({ matches: false }),
    addEventListener: () => undefined,
    removeEventListener: () => undefined,
  });
  const container = document.createElement('div');
  root = createRoot(container as unknown as HTMLElement);
  await act(async () => {
    root!.render(createElement(MemoryTab, memoryProps(client, locale, workspace)));
  });
  await settle();
  return { container, document };
}

async function rerender(
  client: MemoryClient, locale: Locale, workspace: WorkspaceIdentity | null,
) {
  await act(async () => {
    root!.render(createElement(MemoryTab, memoryProps(client, locale, workspace)));
  });
  await settle();
}

function elements(container: TestElement, tagName: string): TestElement[] {
  return collectElements(container, (element) => element.tagName === tagName);
}

function button(container: TestElement, label: string): TestElement {
  const found = elements(container, 'BUTTON').filter((element) => element.textContent.trim() === label);
  expect(found, `button "${label}"`).toHaveLength(1);
  return found[0];
}

function row(container: TestElement, item: MemoryItem): TestElement {
  const found = collectElements(container, (element) => element.attributes['data-memory-id'] === item.id);
  expect(found, `row ${item.id}`).toHaveLength(1);
  return found[0];
}

function checkbox(container: TestElement, item: MemoryItem): TestElement {
  const found = collectElements(
    row(container, item),
    (element) => element.tagName === 'INPUT' && propsOf(element).type === 'checkbox',
  );
  expect(found, `checkbox ${item.id}`).toHaveLength(1);
  return found[0];
}

function findTextarea(container: TestElement, suffix: string): TestElement | undefined {
  return collectElements(container, (element) =>
    element.tagName === 'TEXTAREA' && (element.attributes.id ?? '').includes(suffix))[0];
}

function textarea(container: TestElement, suffix: string): TestElement {
  const found = findTextarea(container, suffix);
  expect(found, `textarea ${suffix}`).toBeDefined();
  return found!;
}

function primaryLabels(container: TestElement): string[] {
  return collectElements(container, (element) => element.attributes['data-primary'] === 'true')
    .map((element) => element.textContent.trim());
}

async function click(element: TestElement) {
  await act(async () => {
    (propsOf(element).onClick as ((event: unknown) => void) | undefined)?.({ preventDefault() {}, stopPropagation() {} });
    // Let the click handler's promise chain (mutation plus reload) settle inside this act scope.
    await new Promise<void>((resolve) => { setTimeout(resolve, 0); });
  });
  await settle();
}

async function change(element: TestElement, value: string) {
  await act(async () => {
    (propsOf(element).onChange as (event: unknown) => void)({ currentTarget: { value, checked: false } });
  });
  await settle();
}

async function toggle(element: TestElement, checked: boolean) {
  await act(async () => {
    (propsOf(element).onChange as (event: unknown) => void)({ currentTarget: { checked, value: '' } });
  });
  await settle();
}

describe('MemoryTab usage bar', () => {
  test('shows stored characters, the injection limit and the skipped count in the meter', async () => {
    const item = memoryItem('1'.repeat(32), 'Remember this.');
    const fixture = fakeClient(overview([item], 40, 2));
    const { container } = await mount(fixture.client);
    const used = Array.from(item.content).length;

    expect(container.textContent).toContain(`Memory characters (${used} stored / 40 for injection)`);
    expect(container.textContent).toContain('Over the injection limit and not given to the assistant: 2 memories');
    expect(container.textContent).not.toContain(EN.memory.injectionOff);
    const meter = collectElements(container, (element) => element.attributes.role === 'progressbar');
    expect(meter).toHaveLength(1);
    expect(meter[0].attributes['aria-valuemin']).toBe('0');
    expect(meter[0].attributes['aria-valuemax']).toBe('40');
    expect(meter[0].attributes['aria-valuenow']).toBe(String(used));
    expect(meter[0].attributes['aria-valuetext']).toBe(`Memory characters (${used} stored / 40 for injection)`);
    expect(fixture.fetchMemory).toHaveBeenCalledExactlyOnceWith(WORKSPACE);
  });

  test('treats a disabled injection limit as a full meter', async () => {
    const item = memoryItem('2'.repeat(32), 'Still stored');
    const fixture = fakeClient(overview([item], 0, 1));
    const { container } = await mount(fixture.client);
    const meter = collectElements(container, (element) => element.attributes.role === 'progressbar')[0];

    expect(container.textContent).toContain('Memory characters (12 stored / 0 for injection)');
    expect(meter.attributes['aria-valuemax']).toBe('12');
    expect(meter.attributes['aria-valuenow']).toBe('12');
    expect(container.textContent).toContain(EN.memory.injectionOff);
    expect(container.textContent).not.toContain('Over the injection limit');
  });

  test('omits the skipped line when every memory fits or there is nothing to inject', async () => {
    const fits = await mount(fakeClient(overview([memoryItem('3'.repeat(32), 'Fits')], 40, 0)).client);
    expect(collectElements(fits.container, (element) => element.attributes.class === 'assistant-memory__skipped'))
      .toHaveLength(0);
    act(() => root!.unmount());
    root = undefined;

    const empty = await mount(fakeClient(overview([], 0, 0)).client);
    expect(collectElements(empty.container, (element) => element.attributes.class === 'assistant-memory__skipped'))
      .toHaveLength(0);
  });

  test('says the project data failed to load instead of blaming the assistant', async () => {
    const fixture = fakeClient(overview([]));
    fixture.fetchMemory.mockRejectedValueOnce(new Error('offline'));
    const { container } = await mount(fixture.client);

    expect(container.textContent).toContain(EN.memoryDrawer.loadFailed);
    expect(container.textContent).not.toContain(EN.requestFailed);
  });
});

describe('MemoryTab adding and counting', () => {
  test('counts astral characters as code points, enforces 1-2000 and adds the accepted content', async () => {
    const fixture = fakeClient(overview([]));
    const { container } = await mount(fixture.client);
    const input = textarea(container, '-memory-content');
    const emoji = '😀'.repeat(MEMORY_CONTENT_LIMIT);

    await change(input, emoji);
    expect(container.textContent).toContain(`Characters (${MEMORY_CONTENT_LIMIT} / ${MEMORY_CONTENT_LIMIT})`);
    expect(button(container, EN.memory.add).hasAttribute('disabled')).toBe(false);
    expect(primaryLabels(container)).toEqual([EN.memory.add]);

    await change(input, '😀'.repeat(MEMORY_CONTENT_LIMIT + 1));
    expect(container.textContent).toContain(`Characters (${MEMORY_CONTENT_LIMIT + 1} / ${MEMORY_CONTENT_LIMIT})`);
    expect(button(container, EN.memory.add).hasAttribute('disabled')).toBe(true);
    expect(container.textContent).toContain(EN.memory.invalidContent);
    expect(primaryLabels(container)).toEqual([]);

    const accepted = 'Use English for commits.';
    await change(input, accepted);
    await click(button(container, EN.memory.add));
    expect(fixture.addMemory).toHaveBeenCalledExactlyOnceWith({ content: accepted }, WORKSPACE);
    expect(fixture.fetchMemory).toHaveBeenCalledTimes(2);
    expect(container.textContent).toContain(accepted);
    expect(container.textContent).toContain(
      `Memory characters (${Array.from(accepted).length} stored / 3000 for injection)`,
    );
    expect(primaryLabels(container)).toEqual([]);
  });

  test.each([
    ['SECRET_DETECTED', 'Secret detected'],
    ['MEMORY_FULL', 'Memory full'],
  ] as const)('shows the %s copy without refreshing when adding fails', async (code, content) => {
    const fixture = fakeClient(overview([]));
    const { container } = await mount(fixture.client);
    fixture.addMemory.mockRejectedValueOnce(new ApiError(400, content, { code }));
    const input = textarea(container, '-memory-content');

    await change(input, 'A memory to reject');
    await click(button(container, EN.memory.add));

    expect(container.textContent).toContain(EN.errors[code]);
    expect(fixture.fetchMemory).toHaveBeenCalledTimes(1);
    expect(button(container, EN.memory.add).hasAttribute('disabled')).toBe(false);
  });

  test('shows the requested locale for the empty state and error copy', async () => {
    const fixture = fakeClient(overview([]));
    const { container } = await mount(fixture.client, 'zh');
    fixture.addMemory.mockRejectedValueOnce(new ApiError(400, 'rejected', { code: 'SECRET_DETECTED' }));

    expect(container.textContent).toContain(ZH.memory.empty);
    expect(container.textContent).toContain(ZH.memory.usage.replace('{used}', '0').replace('{limit}', '3000'));

    await change(textarea(container, '-memory-content'), '一条记忆');
    await click(button(container, ZH.memory.add));
    expect(container.textContent).toContain(ZH.errors.SECRET_DETECTED);
  });
});

describe('MemoryTab editing', () => {
  test('updates one row with the exact expected_updated_at token and refreshes the list', async () => {
    const item = memoryItem('a'.repeat(32), 'Old content');
    const fixture = fakeClient(overview([item]));
    const { container } = await mount(fixture.client);

    await click(button(row(container, item), EN.memory.edit));
    const editor = textarea(container, `-edit-${item.id}`);
    expect(propsOf(editor).value).toBe('Old content');

    await change(editor, 'New content');
    await click(button(row(container, item), EN.memory.save));

    expect(fixture.patchMemory).toHaveBeenCalledExactlyOnceWith(item.id, {
      content: 'New content',
      expected_updated_at: item.updated_at,
    }, WORKSPACE);
    expect(fixture.fetchMemory).toHaveBeenCalledTimes(2);
    expect(container.textContent).toContain('New content');
    expect(container.textContent).not.toContain('Old content');
    expect(findTextarea(container, `-edit-${item.id}`)).toBeUndefined();
  });

  test('shows MEMORY_CHANGED and reloads the latest row after a conflicted edit', async () => {
    const item = memoryItem('b'.repeat(32), 'Old content');
    const fixture = fakeClient(overview([item]));
    const { container } = await mount(fixture.client);
    fixture.patchMemory.mockRejectedValueOnce(
      new ApiError(409, 'The item was edited', { code: 'MEMORY_CHANGED' }),
    );

    await click(button(row(container, item), EN.memory.edit));
    await change(textarea(container, `-edit-${item.id}`), 'Conflicting content');
    await click(button(row(container, item), EN.memory.save));

    expect(container.textContent).toContain(EN.errors.MEMORY_CHANGED);
    expect(fixture.fetchMemory).toHaveBeenCalledTimes(2);
    expect(findTextarea(container, `-edit-${item.id}`)).toBeUndefined();
    expect(container.textContent).toContain('Old content');
  });

  test('validates the edited content and keeps one primary action while editing', async () => {
    const item = memoryItem('c'.repeat(32), 'Old content');
    const fixture = fakeClient(overview([item]));
    const { container } = await mount(fixture.client);

    await click(button(row(container, item), EN.memory.edit));
    const editor = textarea(container, `-edit-${item.id}`);
    await change(editor, '');
    expect(container.textContent).toContain(`Characters (0 / ${MEMORY_CONTENT_LIMIT})`);
    expect(button(row(container, item), EN.memory.save).hasAttribute('disabled')).toBe(true);
    expect(primaryLabels(container)).toEqual([]);

    await change(editor, 'Changed');
    expect(button(row(container, item), EN.memory.save).hasAttribute('disabled')).toBe(false);
    expect(primaryLabels(container)).toEqual([EN.memory.save]);
  });
});

describe('MemoryTab deletion and clear', () => {
  test('deletes a single memory and refreshes the list', async () => {
    const item = memoryItem('d'.repeat(32), 'Remove me');
    const fixture = fakeClient(overview([item]));
    const { container } = await mount(fixture.client);

    await click(button(row(container, item), EN.memory.delete));

    expect(fixture.deleteMemory).toHaveBeenCalledExactlyOnceWith(item.id, WORKSPACE);
    expect(fixture.fetchMemory).toHaveBeenCalledTimes(2);
    expect(container.textContent).not.toContain('Remove me');
    expect(container.textContent).toContain(EN.memory.empty);
  });

  test('deletes every checked memory in one request', async () => {
    const first = memoryItem('e'.repeat(32), 'First memory');
    const second = memoryItem('f'.repeat(32), 'Second memory');
    const fixture = fakeClient(overview([first, second]));
    const { container } = await mount(fixture.client);

    expect(button(container, EN.memory.deleteSelected).hasAttribute('disabled')).toBe(true);
    await toggle(checkbox(container, first), true);
    await toggle(checkbox(container, second), true);
    expect(button(container, EN.memory.deleteSelected).hasAttribute('disabled')).toBe(false);
    await click(button(container, EN.memory.deleteSelected));

    expect(fixture.deleteMemories).toHaveBeenCalledExactlyOnceWith([first.id, second.id], WORKSPACE);
    expect(fixture.fetchMemory).toHaveBeenCalledTimes(2);
    expect(container.textContent).toContain(EN.memory.empty);
  });

  test('requires a second confirmation before clearing all memories', async () => {
    const fixture = fakeClient(overview([memoryItem('g'.repeat(32), 'Keep or clear')]));
    const { container } = await mount(fixture.client);

    await click(button(container, EN.memory.clear));
    expect(fixture.clearMemory).not.toHaveBeenCalled();
    expect(container.textContent).toContain(EN.memory.confirmClear);
    expect(fixture.fetchMemory).toHaveBeenCalledTimes(1);

    await click(button(container, EN.cancel));
    expect(fixture.clearMemory).not.toHaveBeenCalled();
    expect(container.textContent).not.toContain(EN.memory.confirmClear);

    await click(button(container, EN.memory.clear));
    await click(button(container, EN.confirm));
    expect(fixture.clearMemory).toHaveBeenCalledExactlyOnceWith(WORKSPACE);
    expect(fixture.fetchMemory).toHaveBeenCalledTimes(2);
    expect(container.textContent).toContain(EN.memory.empty);
    expect(container.textContent).toContain('Memory characters (0 stored / 3000 for injection)');
  });

  test('drops an open clear confirmation when the workspace switches and never clears the new project early', async () => {
    const first = memoryItem('j'.repeat(32), 'Memory from project A');
    const fixture = fakeClient(overview([first]));
    const { container } = await mount(fixture.client);

    await click(button(container, EN.memory.clear));
    expect(container.textContent).toContain(EN.memory.confirmClear);

    let releaseOther: ((value: MemoryOverview) => void) | undefined;
    fixture.fetchMemory.mockImplementationOnce(() => new Promise<MemoryOverview>((resolve) => {
      releaseOther = resolve;
    }));
    await rerender(fixture.client, 'en', OTHER_WORKSPACE);

    // Project B's list is still in flight, so the old confirmation must not act on it.
    expect(container.textContent).not.toContain(EN.memory.confirmClear);
    expect(button(container, EN.memory.clear).hasAttribute('disabled')).toBe(true);
    expect(fixture.clearMemory).not.toHaveBeenCalled();

    const second = memoryItem('k'.repeat(32), 'Memory from project B');
    await act(async () => {
      releaseOther?.(overview([second], 3000, 0, OTHER_WORKSPACE));
      await new Promise<void>((resolve) => { setTimeout(resolve, 0); });
    });
    await settle();

    expect(container.textContent).toContain('Memory from project B');
    expect(container.textContent).not.toContain(EN.memory.confirmClear);
    expect(button(container, EN.memory.clear).hasAttribute('disabled')).toBe(false);

    // A fresh confirmation belongs to the project whose list the user now sees.
    await click(button(container, EN.memory.clear));
    await click(button(container, EN.confirm));
    expect(fixture.clearMemory).toHaveBeenCalledExactlyOnceWith(OTHER_WORKSPACE);
  });

  test('sends the displayed list workspace identity when the workspace prop is omitted', async () => {
    const fixture = fakeClient(overview([memoryItem('l'.repeat(32), 'Keep or clear')]));
    const { container } = await mount(fixture.client, 'en', null);

    expect(fixture.fetchMemory).toHaveBeenCalledExactlyOnceWith(undefined);
    await click(button(container, EN.memory.clear));
    await click(button(container, EN.confirm));

    expect(fixture.clearMemory).toHaveBeenCalledExactlyOnceWith(WORKSPACE);
  });
});

describe('MemoryTab keyboard and style constraints', () => {
  test('renders only native, labelled controls and a single data-primary action per state', async () => {
    const item = memoryItem('h'.repeat(32), 'Keyboard fixture');
    const fixture = fakeClient(overview([item]));
    const { container, document } = await mount(fixture.client);

    expect(checkbox(container, item).attributes['aria-label']).toBe(EN.memory.select);
    expect(primaryLabels(container)).toEqual([]);
    await click(button(row(container, item), EN.memory.edit));
    expect(primaryLabels(container)).toEqual([EN.memory.save]);

    const controls = collectElements(container, (element) =>
      ['BUTTON', 'INPUT', 'TEXTAREA', 'SELECT', 'A'].includes(element.tagName));
    expect(controls.length).toBeGreaterThan(0);
    for (const control of controls) {
      expect(control.attributes.tabindex, control.tagName).not.toBe('-1');
      if (control.tagName === 'BUTTON') {
        expect((control.textContent || control.attributes['aria-label'] || '').trim()).not.toBe('');
      }
    }

    const labels = elements(container, 'LABEL').map((label) =>
      String(propsOf(label).htmlFor ?? label.attributes.for ?? ''));
    for (const editor of elements(container, 'TEXTAREA')) {
      expect(labels).toContain(editor.attributes.id);
    }

    const editor = textarea(container, `-edit-${item.id}`);
    editor.focus();
    expect(document.activeElement).toBe(editor);
  });

  test('keeps clear confirmation and editing from producing two primary actions', async () => {
    const item = memoryItem('i'.repeat(32), 'Primary fixture');
    const fixture = fakeClient(overview([item]));
    const { container } = await mount(fixture.client);

    await click(button(row(container, item), EN.memory.edit));
    await change(textarea(container, `-edit-${item.id}`), 'Edited content');
    await click(button(container, EN.memory.clear));

    const confirmation = collectElements(container, (element) =>
      element.attributes.role === 'group' && element.attributes['aria-label'] === EN.memory.confirmClear)[0];
    expect(confirmation).toBeDefined();
    expect(primaryLabels(container)).toEqual([EN.confirm]);
    expect(primaryLabels(confirmation)).toEqual([EN.confirm]);

    await click(button(confirmation, EN.cancel));
    expect(primaryLabels(container)).toEqual([EN.memory.save]);
    expect(collectElements(container, (element) =>
      element.attributes.role === 'group' && element.attributes['aria-label'] === EN.memory.confirmClear)).toHaveLength(0);

    await click(button(row(container, item), EN.cancel));
    expect(primaryLabels(container)).toEqual([]);
  });

  test('uses only colour tokens in the component stylesheet and markup', async () => {
    const { readFileSync } = await vi.importActual<{ readFileSync(path: URL, encoding: 'utf8'): string }>('node:fs');
    const css = readFileSync(new URL('./MemoryTab.css', import.meta.url), 'utf8');
    const source = readFileSync(new URL('./MemoryTab.tsx', import.meta.url), 'utf8');

    for (const text of [css, source]) {
      expect(text).not.toMatch(/#[0-9a-f]{3,8}\b|\brgba?\(|\bhsla?\(/i);
    }
    for (const [, property, value] of css.matchAll(/([a-z-]+)\s*:\s*([^;{}]+);/g)) {
      if (!/^(?:color|background(?:-color)?|border(?:-[a-z-]+)?-color|outline-color|fill|stroke|accent-color)$/.test(property)) {
        continue;
      }
      expect(value.trim(), `${property}: ${value}`).toMatch(/^(?:var\(--[\w-]+\)|transparent|none|inherit|currentColor)$/);
    }
  });
});
