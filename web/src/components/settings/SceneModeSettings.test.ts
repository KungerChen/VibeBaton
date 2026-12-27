import { act, createElement, useState } from 'react';
import { afterEach, assert, describe, expect, test, vi } from 'vitest';
import { emptySceneTable, type SceneModeResponse, type SceneTable } from '../../api/client';
import { I18nProvider } from '../../i18n';
import type { ProviderQuotaEntry } from '../../types/graph';
import { collectElements, mount, propsOf, unmountAll, type TestElement } from '../../testSupport/reactDom';
import { SceneModeSettings, type SceneModeSettingsProps } from './SceneModeSettings';

afterEach(() => { unmountAll(); vi.unstubAllGlobals(); });

function baseResponse(overrides: Partial<SceneModeResponse> = {}): SceneModeResponse {
  const table = emptySceneTable();
  table.backend_core = {
    review: ['codex_sub:gpt-6.2-astra@xhigh'],
    execute: ['codex_sub:gpt-6.2-sol@high+fast', 'agy_sub:gpt-6.2-sol@high'],
  };
  table.frontend_core = { review: ['claude_sub:claude-fable-5-2@high'], execute: ['legacy_sub:legacy-model@medium'] };
  return {
    state: 'on', customized: false, eligible: true, usable_models: 5, families: 2, min_models: 4, min_families: 2,
    recommended: { table, sources: {}, ranking_as_of: null }, table, adjustments: [], options: [
      {
        provider: 'codex_sub', model: 'gpt-6.2-astra', label: 'GPT-6.2 Astra', family: 'gpt',
        efforts: ['medium', 'high', 'xhigh'], default_effort: 'xhigh',
      },
      {
        provider: 'codex_sub', model: 'gpt-6.2-sol', label: 'GPT-6.2 Sol', family: 'gpt',
        efforts: ['medium', 'high', 'max'], default_effort: 'high',
      },
      {
        provider: 'claude_sub', model: 'claude-fable-5-2', label: 'Claude Fable 5.2', family: 'claude',
        efforts: ['medium', 'high'], default_effort: 'high',
      },
      {
        provider: 'dsh_opencode', model: 'effortless-model', label: 'Effortless', family: 'dsh', efforts: [],
        default_effort: '',
      },
    ], ...overrides,
  };
}

async function mountSettings(
  initial: SceneModeResponse | Promise<SceneModeResponse> = baseResponse(),
  quotas: ProviderQuotaEntry[] = [],
) {
  let latest = initial instanceof Promise ? baseResponse() : initial;
  const getSceneMode = vi.fn(() => (initial instanceof Promise ? initial : Promise.resolve(latest)));
  const updateSceneMode = vi.fn(async (body: { state: 'on' | 'off'; table?: SceneTable | null }) => {
    latest = {
      ...latest, state: body.state, ...(body.table === null
        ? { customized: false, table: latest.recommended.table }
        : body.table !== undefined
          ? { customized: true, table: body.table }
          : {}),
    };
    return latest;
  });
  const onSaved = vi.fn();

  const { container } = await mount(
    createElement(
      I18nProvider,
      null,
      createElement(SceneModeSettings, {
        client: { getSceneMode, updateSceneMode, cachedQuotas: () => quotas }, onSaved, describedBy: 'scope-device',
      }),
    ),
    { locale: 'en' },
  );
  await act(async () => { await Promise.resolve(); });
  return { container, getSceneMode, updateSceneMode, onSaved };
}

async function click(el: TestElement) {
  await act(async () => { el.dispatchEvent(new Event('click', { bubbles: true, cancelable: true })); });
}

function modelTrigger(cell: TestElement): TestElement {
  const [trigger] = collectElements(cell, (el) =>
    el.tagName === 'BUTTON' && el.getAttribute('aria-haspopup') === 'listbox');
  assert(trigger, 'Missing model picker');
  return trigger;
}

async function openModelPicker(cell: TestElement): Promise<TestElement> {
  const trigger = modelTrigger(cell);
  await act(async () => { (propsOf(trigger).onClick as () => void)(); });
  return trigger;
}

function modelRows(container: TestElement, value: string): TestElement[] {
  return collectElements(container.ownerDocument.body, (el) => value === ''
    ? el.getAttribute('data-model-picker-row') === 'auto'
    : el.getAttribute('data-model-picker-option') === value);
}

async function chooseModel(container: TestElement, cell: TestElement, value: string) {
  await openModelPicker(cell);
  const [row] = modelRows(container, value);
  assert(row, `Missing model option ${value || 'auto'}`);
  await act(async () => { (propsOf(row).onClick as () => void)(); await Promise.resolve(); });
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
    expect(modelTrigger(feExecCell).textContent).toContain('legacy_sub:legacy-model');

    // Changing backend_core.execute drops backups/+fast and preserves other cells
    const [beExecCell] = collectElements(container, (el) => el.attributes['data-scene-cell'] === 'backend_core.execute');
    assert(beExecCell);
    await openModelPicker(beExecCell);
    const autoRow = modelRows(container, '')[0];
    assert(autoRow);
    expect(autoRow.textContent).toContain('Lineup default');
    const [solRow] = collectElements(container.ownerDocument.body, (el) =>
      el.getAttribute('data-model-picker-option') === 'codex_sub:gpt-6.2-sol');
    assert(solRow);
    expect(solRow.querySelectorAll('[data-model-picker-fast]')[0]?.textContent).toBe('+fast');
    const [nextRow] = collectElements(container.ownerDocument.body, (el) =>
      el.getAttribute('data-model-picker-option') === 'claude_sub:claude-fable-5-2');
    assert(nextRow);
    await act(async () => { (propsOf(nextRow).onClick as () => void)(); await Promise.resolve(); });

    expect(updateSceneMode).toHaveBeenLastCalledWith({
      state: 'on', table: {
        ...initial.table, backend_core: {
          review: ['codex_sub:gpt-6.2-astra@xhigh'], execute: ['claude_sub:claude-fable-5-2@high'],
        },
      },
    });
    expect(onSaved).toHaveBeenCalledTimes(1);

    // Choosing Lineup default sends [] and disables the effort select
    const currentCell = collectElements(container, (el) => el.attributes['data-scene-cell'] === 'backend_core.execute')[0];
    assert(currentCell);
    await chooseModel(container, currentCell, '');
    const sentAfterClear = updateSceneMode.mock.calls.at(-1)?.[0];
    expect(sentAfterClear?.table?.backend_core.execute).toEqual([]);
    const [beEffortSelect] = collectElements(
      collectElements(container, (el) => el.attributes['data-scene-cell'] === 'backend_core.execute')[0],
      (el) => el.tagName === 'SELECT',
    );
    assert(beEffortSelect);
    expect(Boolean(propsOf(beEffortSelect).disabled || beEffortSelect.hasAttribute('disabled'))).toBe(true);
  });

  test('groups model picker options by display name and keeps raw provider and model IDs when saving', async () => {
    const initial = baseResponse({
      options: [
        {
          provider: 'codex_sub', model: 'gpt-6.2-sol', label: 'GPT-6.2 Sol', family: 'gpt', efforts: ['high'],
          default_effort: 'high',
        },
        {
          provider: 'legacy_sub', model: 'legacy-model', label: 'Legacy Model', family: 'legacy', efforts: ['medium'],
          default_effort: 'medium',
        },
        {
          provider: 'dsh_opencode', model: 'effortless-model', label: 'Effortless', family: 'dsh', efforts: [],
          default_effort: '',
        },
      ],
    });
    const { container, updateSceneMode } = await mountSettings(initial);
    const [beExecCell] = collectElements(container, (el) => el.attributes['data-scene-cell'] === 'backend_core.execute');
    assert(beExecCell);
    await openModelPicker(beExecCell);
    const groups = collectElements(container.ownerDocument.body, (el) =>
      (el.getAttribute('class') ?? '').split(/\s+/).includes('model-picker__group'));
    expect(groups.map((el) => el.textContent)).toEqual([ 'OpenAI Codex', 'legacy_sub', 'DeepSeek Harness · OpenCode Go', ]);
    const [row] = collectElements(container.ownerDocument.body, (el) =>
      el.getAttribute('data-model-picker-option') === 'legacy_sub:legacy-model');
    assert(row);
    await act(async () => { (propsOf(row).onClick as () => void)(); await Promise.resolve(); });
    expect(updateSceneMode).toHaveBeenLastCalledWith({
      state: 'on', table: {
        ...initial.table, backend_core: {
          review: [...initial.table.backend_core.review], execute: ['legacy_sub:legacy-model@medium'],
        },
      },
    });
  });

  test('restore button is enabled only when customized, sends {state: "on", table: null}, and renders both adjustment wordings', async () => {
    const { container, updateSceneMode } = await mountSettings(
      baseResponse({
        customized: false, adjustments: [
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

    unmountAll();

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

  test('cached channel cooldowns sort that provider after the others', async () => {
    const quotas: ProviderQuotaEntry[] = [{
      provider: 'claude_sub', cooldown_until: Date.now() / 1000 + 600, consecutive_429s: 1,
      reset_at: null, quota_kind: 'window_cooldown', rate_limit_summary: '',
    }];
    const { container } = await mountSettings(baseResponse(), quotas);
    const [beExecCell] = collectElements(container, (el) => el.attributes['data-scene-cell'] === 'backend_core.execute');
    assert(beExecCell);
    await openModelPicker(beExecCell);
    const rows = collectElements(container.ownerDocument.body, (el) =>
      el.hasAttribute('data-model-picker-option'));
    expect(rows.map((el) => el.getAttribute('data-model-picker-option'))).toEqual([
      'codex_sub:gpt-6.2-astra', 'codex_sub:gpt-6.2-sol', 'dsh_opencode:effortless-model', 'claude_sub:claude-fable-5-2',
    ]);
    expect(rows.at(-1)?.textContent).toContain('Cooling down');
    expect(rows[0].textContent).not.toContain('Cooling down');
  });

  test('switching client clears previous workspace table immediately and ignores stale in-flight save', async () => {
    let resolveSaveA!: (res: SceneModeResponse) => void;
    let rejectLoadB!: (err: Error) => void;
    const clientA: SceneModeSettingsProps['client'] = {
      getSceneMode: vi.fn(async () => baseResponse({ state: 'on' })),
      updateSceneMode: vi.fn(() => new Promise<SceneModeResponse>((resolve) => { resolveSaveA = resolve; })),
    };
    const clientB: SceneModeSettingsProps['client'] = {
      getSceneMode: vi.fn(() => new Promise<SceneModeResponse>((_, reject) => { rejectLoadB = reject; })),
      updateSceneMode: vi.fn(async () => baseResponse({ state: 'off' })),
    };
    const onSaved = vi.fn();
    let setClient!: (next: SceneModeSettingsProps['client']) => void;
    function Harness() {
      const [client, updateClient] = useState<SceneModeSettingsProps['client']>(clientA);
      setClient = updateClient;
      return createElement(SceneModeSettings, { client, onSaved, describedBy: 'scope-device' });
    }
    const { container } = await mount(createElement(I18nProvider, null, createElement(Harness)), { locale: 'en' });
    await act(async () => { await Promise.resolve(); });

    // Workspace A table is rendered.
    expect(collectElements(container, (el) => el.tagName === 'TABLE')).toHaveLength(1);

    // Start an in-flight save on Workspace A.
    const [toggle] = collectElements(container, (el) => el.attributes['data-scene-mode-switch'] === 'true');
    assert(toggle);
    await click(toggle);

    // Switch to Workspace B while Workspace B is still loading.
    await act(async () => { setClient(clientB); });
    expect(collectElements(container, (el) => el.tagName === 'TABLE')).toHaveLength(0);

    // Workspace B load fails -> must show load error state, never Workspace A's table.
    await act(async () => {
      rejectLoadB(new Error('ws-b failed'));
      await Promise.resolve();
    });
    expect(collectElements(container, (el) => el.tagName === 'TABLE')).toHaveLength(0);
    expect(collectElements(container, (el) => el.attributes.role === 'alert').length).toBeGreaterThan(0);

    // Stale Workspace A save resolves -> must not restore table or call onSaved.
    await act(async () => {
      resolveSaveA(baseResponse({ state: 'on' }));
      await Promise.resolve();
    });
    expect(collectElements(container, (el) => el.tagName === 'TABLE')).toHaveLength(0);
    expect(onSaved).not.toHaveBeenCalled();
  });
});
