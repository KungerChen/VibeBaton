import { act, createElement } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, assert, describe, expect, test, vi } from 'vitest';
import { emptySceneTable, type SceneModeResponse, type SceneTable } from '../../api/client';
import { I18nProvider } from '../../i18n';
import { collectElements, propsOf, TestDocument, type TestElement } from '../../testSupport/reactDom';
import { SceneModeSettings } from './SceneModeSettings';

let root: Root | undefined;

afterEach(() => {
  act(() => root?.unmount());
  root = undefined;
  vi.unstubAllGlobals();
});

function baseResponse(overrides: Partial<SceneModeResponse> = {}): SceneModeResponse {
  const table = emptySceneTable();
  table.backend_core = {
    review: ['codex_sub:gpt-6.2-astra@xhigh'],
    execute: ['codex_sub:gpt-6.2-sol@high+fast', 'agy_sub:gpt-6.2-sol@high'],
  };
  table.frontend_core = {
    review: ['claude_sub:claude-fable-5-2@high'],
    execute: ['legacy_sub:legacy-model@medium'],
  };
  return {
    state: 'on',
    customized: false,
    eligible: true,
    usable_models: 5,
    families: 2,
    min_models: 4,
    min_families: 2,
    recommended: { table, sources: {}, ranking_as_of: null },
    table,
    adjustments: [],
    options: [
      {
        provider: 'codex_sub',
        model: 'gpt-6.2-astra',
        label: 'GPT-6.2 Astra',
        family: 'gpt',
        efforts: ['medium', 'high', 'xhigh'],
        default_effort: 'xhigh',
      },
      {
        provider: 'codex_sub',
        model: 'gpt-6.2-sol',
        label: 'GPT-6.2 Sol',
        family: 'gpt',
        efforts: ['medium', 'high', 'max'],
        default_effort: 'high',
      },
      {
        provider: 'claude_sub',
        model: 'claude-fable-5-2',
        label: 'Claude Fable 5.2',
        family: 'claude',
        efforts: ['medium', 'high'],
        default_effort: 'high',
      },
      {
        provider: 'dsh_opencode',
        model: 'effortless-model',
        label: 'Effortless',
        family: 'dsh',
        efforts: [],
        default_effort: '',
      },
    ],
    ...overrides,
  };
}

async function mountSettings(initial: SceneModeResponse | Promise<SceneModeResponse> = baseResponse()) {
  let latest = initial instanceof Promise ? baseResponse() : initial;
  const getSceneMode = vi.fn(() => (initial instanceof Promise ? initial : Promise.resolve(latest)));
  const updateSceneMode = vi.fn(async (body: { state: 'on' | 'off'; table?: SceneTable | null }) => {
    latest = {
      ...latest,
      state: body.state,
      ...(body.table === null
        ? { customized: false, table: latest.recommended.table }
        : body.table !== undefined
          ? { customized: true, table: body.table }
          : {}),
    };
    return latest;
  });
  const onSaved = vi.fn();

  const doc = new TestDocument();
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  vi.stubGlobal('document', doc);
  vi.stubGlobal('window', { ...doc.defaultView, localStorage: { getItem: () => 'en' } });
  const container = doc.createElement('div');
  doc.body.appendChild(container);
  const testRoot = createRoot(container as unknown as HTMLElement);
  root = testRoot;
  await act(async () => {
    testRoot.render(
      createElement(
        I18nProvider,
        null,
        createElement(SceneModeSettings, {
          client: { getSceneMode, updateSceneMode },
          onSaved,
          describedBy: 'scope-device',
        }),
      ),
    );
  });
  await act(async () => {
    await Promise.resolve();
  });
  return { container, getSceneMode, updateSceneMode, onSaved };
}

async function click(el: TestElement) {
  await act(async () => {
    el.dispatchEvent(new Event('click', { bubbles: true, cancelable: true }));
  });
}

async function changeSelect(select: TestElement, value: string) {
  select.value = value;
  const onChange = propsOf(select).onChange as ((event: { target: { value: string } }) => void) | undefined;
  assert(onChange, 'Missing onChange prop');
  await act(async () => {
    onChange({ target: { value } });
    await Promise.resolve();
  });
}

describe('SceneModeSettings', () => {
  test('does not render table when state is unset or off, and toggling switch sends PUT and calls onSaved', async () => {
    const { container, updateSceneMode, onSaved } = await mountSettings(baseResponse({ state: 'unset' }));
    expect(collectElements(container, (el) => el.tagName === 'TABLE')).toEqual([]);

    const [toggle] = collectElements(container, (el) => el.attributes['data-scene-mode-switch'] === 'true');
    assert(toggle);
    await click(toggle);
    expect(updateSceneMode).toHaveBeenCalledWith({ state: 'on' });
    expect(onSaved).toHaveBeenCalledTimes(1);
    expect(collectElements(container, (el) => el.tagName === 'TABLE').length).toBe(1);
    const headers = collectElements(container, (el) => el.tagName === 'TH').map((el) => el.textContent);
    expect(headers).toEqual(['Task type', 'Build', 'Review']);
    const [firstRow] = collectElements(container, (el) => el.attributes['data-scene-row'] === 'backend_core');
    assert(firstRow);
    const cellSlots = collectElements(firstRow, (el) => Boolean(el.attributes['data-scene-cell'])).map(
      (el) => el.attributes['data-scene-cell'],
    );
    expect(cellSlots).toEqual(['backend_core.execute', 'backend_core.review']);
  });

  test('changing a cell sends single-element list while preserving other cells, choosing lineup sends [] and disables effort, and displays non-option values', async () => {
    const initial = baseResponse();
    const { container, updateSceneMode, onSaved } = await mountSettings(initial);

    // Non-option value legacy_sub:legacy-model is still displayed
    const [feExecCell] = collectElements(container, (el) => el.attributes['data-scene-cell'] === 'frontend_core.execute');
    assert(feExecCell);
    const [feModelSelect] = collectElements(feExecCell, (el) => el.tagName === 'SELECT');
    assert(feModelSelect);
    expect(propsOf(feModelSelect).value).toBe('legacy_sub:legacy-model');
    expect(feModelSelect.options.some((o) => o.attributes.value === 'legacy_sub:legacy-model')).toBe(true);

    // Changing backend_core.execute drops backups/+fast and preserves other cells
    const [beExecCell] = collectElements(container, (el) => el.attributes['data-scene-cell'] === 'backend_core.execute');
    assert(beExecCell);
    const [beModelSelect] = collectElements(beExecCell, (el) => el.tagName === 'SELECT');
    assert(beModelSelect);
    await changeSelect(beModelSelect, 'claude_sub:claude-fable-5-2');

    expect(updateSceneMode).toHaveBeenLastCalledWith({
      state: 'on',
      table: {
        ...initial.table,
        backend_core: {
          review: ['codex_sub:gpt-6.2-astra@xhigh'],
          execute: ['claude_sub:claude-fable-5-2@high'],
        },
      },
    });
    expect(onSaved).toHaveBeenCalledTimes(1);

    // Choosing Lineup default sends [] and disables the effort select
    await changeSelect(beModelSelect, '');
    const sentAfterClear = updateSceneMode.mock.calls.at(-1)?.[0];
    expect(sentAfterClear?.table?.backend_core.execute).toEqual([]);
    const [, beEffortSelect] = collectElements(
      collectElements(container, (el) => el.attributes['data-scene-cell'] === 'backend_core.execute')[0],
      (el) => el.tagName === 'SELECT',
    );
    assert(beEffortSelect);
    expect(Boolean(propsOf(beEffortSelect).disabled || beEffortSelect.hasAttribute('disabled'))).toBe(true);
  });

  test('restore button is enabled only when customized, sends {state: "on", table: null}, and renders both adjustment wordings', async () => {
    const { container, updateSceneMode } = await mountSettings(
      baseResponse({
        customized: false,
        adjustments: [
          { scene: 'backend_core', slot: 'review', before: 'old_sub:m1@high', after: '', reason: 'provider_not_ready' },
          { scene: 'frontend_core', slot: 'execute', before: 'claude_sub:opus@xhigh', after: 'claude_sub:opus@high', reason: 'effort_adjusted' },
        ],
      }),
    );

    const [adjList] = collectElements(container, (el) => el.attributes['data-scene-adjustments'] === 'true');
    assert(adjList);
    expect(adjList.textContent).toContain('old_sub:m1@high is unavailable; using lineup.');
    expect(adjList.textContent).toContain('claude_sub:opus@xhigh changed to claude_sub:opus@high');

    const [restoreBefore] = collectElements(container, (el) => el.attributes['data-action'] === 'scene-restore');
    assert(restoreBefore);
    expect(Boolean(propsOf(restoreBefore).disabled || restoreBefore.hasAttribute('disabled'))).toBe(true);

    act(() => root?.unmount());
    root = undefined;

    const customMount = await mountSettings(baseResponse({ customized: true }));
    const [restoreAfter] = collectElements(customMount.container, (el) => el.attributes['data-action'] === 'scene-restore');
    assert(restoreAfter);
    expect(Boolean(propsOf(restoreAfter).disabled || restoreAfter.hasAttribute('disabled'))).toBe(false);
    await click(restoreAfter);
    expect(customMount.updateSceneMode).toHaveBeenCalledWith({ state: 'on', table: null });
    expect(customMount.onSaved).toHaveBeenCalledTimes(1);
  });

  test('shows alert when initial load fails', async () => {
    const failing = Promise.reject<SceneModeResponse>(new Error('unavailable'));
    failing.catch(() => {});
    const { container } = await mountSettings(failing);
    const [alert] = collectElements(container, (el) => el.attributes.role === 'alert');
    assert(alert);
    expect(alert.textContent.length).toBeGreaterThan(0);
  });
});
