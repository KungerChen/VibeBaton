// 工具栏弹层走 ui/Menu、ui/Popover：portal 出面板，但面板内保留 [data-assistant-popup] 标记；位置夹取在视口内，Escape 先关弹层再关助手。
import { act, createElement } from 'react';
import { afterEach, expect, test, vi } from 'vitest';
import { closeAllOverlays, hasActiveOverlay, useOverlay } from '../../lib/overlay';
import { collectElements, mount, unmountAll, type TestElement } from '../../testSupport/reactDom';
import { resolveAssistantConnection } from './AssistantRoot';
import { createAssistantStore, type AssistantState, type AssistantStore } from './assistantStore';
import { AssistantToolbar, assistantChoices, type AssistantControls } from './AssistantToolbar';
import type { AssistantConfig, AssistantModelOption, AssistantModelsResponse } from './types';

const CONFIG: AssistantConfig = {
  mode: 'cli', cli: { provider: 'codex_sub', model: 'gpt-6', effort: 'low' },
  api: { source: 'custom', base_url: '', model: '', effort: null, headers: {} },
  probes: {}, api_key_masked: '',
  advanced: { context_window_tokens: 128_000, compact_ratio: 0.8, tool_call_cap: 50, max_message_chars: 100_000, session_idle_hours: 24 },
};
const MODELS: AssistantModelsResponse = {
  source: 'custom', providers: [], models: [], allow_manual: true, readiness: [],
  clis: [{ name: 'codex_sub', tool: 'Codex', args: [], models: [{ id: 'gpt-6', label: 'GPT-6', efforts: ['low', 'high'] }] }],
};
function windowedModel(
  id: string, label: string,
  extra: { context_window?: number; provider_context_windows?: Record<string, number> } = {},
): AssistantModelOption {
  return { id, label, efforts: ['low'], ...extra } as AssistantModelOption;
}

const PROBE_OK = {
  plain: true, sse_text: false, tools: false, stream_tools: false, timestamp: '2026-12-06T00:00:00Z', reason: '',
};

// 与 ComposerGhostInput 的 POPUP 选择器同义：测试 DOM 不支持 :not()，按属性逐项判断。
const isOpenPopup = (el: TestElement) => el.hasAttribute('data-assistant-popup')
  && el.getAttribute('aria-hidden') !== 'true' && !el.hasAttribute('hidden');

afterEach(() => {
  unmountAll();
  closeAllOverlays();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

interface MountOptions {
  config?: AssistantConfig;
  models?: AssistantModelsResponse;
  telemetry?: NonNullable<ReturnType<AssistantStore['getSnapshot']>['telemetry']>;
  quotas?: AssistantState['quotas'];
}

async function mountToolbar(options: MountOptions = {}) {
  const config = options.config ?? CONFIG;
  const models = options.models ?? MODELS;
  const baseStore = createAssistantStore({ startChat: vi.fn() });
  const connection = resolveAssistantConnection(config, models);
  baseStore.setConnection(connection);
  type Choice = AssistantControls['choices'][number];
  const select = vi.fn(async (_choice: Choice, _effort: string | null) => {});
  const controls: AssistantControls = { choices: assistantChoices(config, models, connection), select };
  const baseSnapshot = baseStore.getSnapshot();
  const snapshot = options.telemetry || options.quotas
    ? {
      ...baseSnapshot,
      ...(options.telemetry ? { telemetry: options.telemetry } : {}),
      ...(options.quotas ? { quotas: options.quotas } : {}),
    }
    : null;
  const store = snapshot
    ? Object.assign(Object.create(baseStore), { getSnapshot: () => snapshot }) as AssistantStore
    : baseStore;
  const assistantClose = vi.fn(() => true);
  function Assistant() {
    useOverlay('assistant-test', true, assistantClose, 'assistant', null);
    return createElement('aside', { className: 'assistant-panel' },
      createElement(AssistantToolbar, { store, controls, locale: 'en', disabled: false }));
  }
  const { doc, unmount } = await mount(createElement(Assistant));
  const panel = collectElements(doc.body, el => el.className === 'assistant-panel')[0];
  const control = (name: string) => collectElements(panel, el => el.getAttribute('data-assistant-control') === name)[0];
  const surfaces = () => collectElements(doc.body, el => el.className.split(' ').includes('assistant-tools__popup'));
  async function press(key: string) {
    const event = Object.assign(new Event('keydown', { bubbles: true, cancelable: true }), { key });
    await act(async () => {
      (doc.activeElement ?? doc.body).dispatchEvent(event);
      await Promise.resolve();
    });
  }
  async function click(target: TestElement) {
    await act(async () => {
      target.dispatchEvent(new Event('pointerdown', { bubbles: true, cancelable: true }));
      target.focus();
      target.dispatchEvent(new Event('click', { bubbles: true, cancelable: true }));
    });
  }
  return { doc, unmount, panel, control, surfaces, press, click, assistantClose, store, controls, select, connection };
}

test('assistantChoices reads provider_context_windows by channel and keeps the fallbacks', () => {
  const windows = {
    alpha_http: 400_000,
    beta_http: 750_000,
    codex_sub: 300_000,
    claude_sub: 600_000,
  };
  const urls = {
    alpha_http: 'https://alpha.example/v1',
    beta_http: 'https://beta.example/v1',
    fallback_http: 'https://fallback.example/v1',
    missing_http: 'https://missing.example/v1',
    plain_http: 'https://plain.example/v1',
  };
  const models: AssistantModelsResponse = {
    ...structuredClone(MODELS),
    providers: [
      {
        name: 'alpha_http', base_url: urls.alpha_http,
        models: [windowedModel('shared', 'Shared', {
          context_window: 128_000, provider_context_windows: windows,
        })],
      },
      {
        name: 'beta_http', base_url: urls.beta_http,
        models: [windowedModel('shared', 'Shared', {
          context_window: 128_000, provider_context_windows: windows,
        })],
      },
      {
        name: 'fallback_http', base_url: urls.fallback_http,
        models: [windowedModel('shared', 'Shared', { context_window: 256_000 })],
      },
      {
        name: 'missing_http', base_url: urls.missing_http,
        models: [windowedModel('shared', 'Shared', {
          context_window: 220_000, provider_context_windows: { other_http: 999_000 },
        })],
      },
      {
        name: 'plain_http', base_url: urls.plain_http,
        models: [{ id: 'plain', label: 'Plain', efforts: ['low'] }],
      },
    ],
    clis: [
      {
        name: 'codex_sub', tool: 'codex', args: [],
        models: [windowedModel('shared-cli', 'Shared CLI', {
          context_window: 128_000, provider_context_windows: windows,
        })],
      },
      {
        name: 'claude_sub', tool: 'claude', args: [],
        models: [windowedModel('shared-cli', 'Shared CLI', {
          context_window: 128_000, provider_context_windows: windows,
        })],
      },
    ],
  };
  const config: AssistantConfig = {
    ...structuredClone(CONFIG),
    probes: Object.fromEntries(Object.values(urls).map((url) => [url, { shared: PROBE_OK, plain: PROBE_OK }])),
  };

  const choices = assistantChoices(config, models, null);
  const windowOf = (channel: 'api' | 'cli', provider: string) => choices
    .find((choice) => choice.channel === channel && choice.provider === provider)?.window;

  expect(windowOf('api', 'alpha_http')).toBe(400_000);
  expect(windowOf('api', 'beta_http')).toBe(750_000);
  expect(windowOf('api', 'fallback_http')).toBe(256_000);
  expect(windowOf('api', 'missing_http')).toBe(220_000);
  expect(windowOf('api', 'plain_http')).toBe(128_000);
  expect(windowOf('cli', 'codex_sub')).toBe(300_000);
  expect(windowOf('cli', 'claude_sub')).toBe(600_000);

  const capped = assistantChoices({
    ...config,
    advanced: { ...config.advanced, context_window_tokens: 300_000 },
  }, models, null);
  const cappedWindowOf = (channel: 'api' | 'cli', provider: string) => capped
    .find((choice) => choice.channel === channel && choice.provider === provider)?.window;
  expect(cappedWindowOf('api', 'alpha_http')).toBe(300_000);
  expect(cappedWindowOf('api', 'beta_http')).toBe(300_000);
  expect(cappedWindowOf('api', 'fallback_http')).toBe(256_000);
  expect(cappedWindowOf('api', 'plain_http')).toBe(300_000);
  expect(cappedWindowOf('cli', 'claude_sub')).toBe(300_000);
});

test('the model picker shows channel windows and keeps the effort only when the new model offers it', async () => {
  const config: AssistantConfig = { ...structuredClone(CONFIG), cli: { ...CONFIG.cli, effort: 'low' } };
  const models: AssistantModelsResponse = {
    ...structuredClone(MODELS),
    clis: [{
      name: 'codex_sub', tool: 'Codex', args: [], models: [
        windowedModel('gpt-6', 'GPT-6', {
          context_window: 128_000,
          provider_context_windows: { codex_sub: 300_000, claude_sub: 200_000 },
        }),
        { ...windowedModel('gpt-7', 'GPT-7', {
          context_window: 100_000,
          provider_context_windows: { codex_sub: 128_000, claude_sub: 200_000 },
        }), efforts: ['low', 'high'] },
        { id: 'gpt-8', label: 'GPT-8', efforts: [] },
      ],
    }],
  };
  models.clis![0].models[0].efforts = ['low', 'high'];
  const { doc, unmount, panel, click, select, store, connection } = await mountToolbar({ config, models });
  select.mockImplementation(async (choice, effort) => {
    store.setConnection({ ...connection!, channel: choice.channel, provider: choice.provider, model: choice.id,
      effort, window_tokens: choice.window });
  });
  try {
    expect(connection?.effort).toBe('low');
    const trigger = collectElements(panel, el => el.getAttribute('aria-haspopup') === 'listbox')[0];
    expect(trigger.textContent).toContain('GPT-6');
    await click(trigger);
    const rows = () => collectElements(doc.body, el => el.getAttribute('role') === 'option');
    const row = (text: string) => rows().find(el => el.textContent.includes(text))!;
    expect(row('GPT-6').textContent).toContain('300K');
    expect(row('GPT-7').textContent).toContain('128K');

    await click(row('GPT-7'));
    await act(async () => { await Promise.resolve(); });
    expect(select).toHaveBeenCalledOnce();
    expect(select.mock.calls[0][0]).toMatchObject({ provider: 'codex_sub', id: 'gpt-7' });
    expect(select.mock.calls[0][1]).toBe('low');

    await click(trigger);
    await click(row('GPT-8'));
    await act(async () => { await Promise.resolve(); });
    expect(select).toHaveBeenCalledTimes(2);
    expect(select.mock.calls[1][0]).toMatchObject({ provider: 'codex_sub', id: 'gpt-8' });
    expect(select.mock.calls[1][1]).toBeNull();
  } finally {
    unmount();
  }
});

test('the model picker shows each channel window and the compaction warning', async () => {
  const config: AssistantConfig = { ...structuredClone(CONFIG), cli: { ...CONFIG.cli, effort: 'low' } };
  const models: AssistantModelsResponse = {
    ...structuredClone(MODELS),
    clis: [{
      name: 'codex_sub', tool: 'Codex', args: [], models: [
        windowedModel('gpt-6', 'GPT-6', {
          context_window: 128_000,
          provider_context_windows: { codex_sub: 300_000, claude_sub: 200_000 },
        }),
        windowedModel('gpt-7', 'GPT-7', {
          context_window: 100_000,
          provider_context_windows: { codex_sub: 128_000, claude_sub: 200_000 },
        }),
      ],
    }],
  };
  const { doc, unmount, panel, click } = await mountToolbar({
    config, models, telemetry: { context_prompt_tokens: 110_000, window_tokens: 128_000 },
  });
  try {
    const trigger = collectElements(panel, el => el.getAttribute('aria-haspopup') === 'listbox')[0];
    await click(trigger);
    const rows = () => collectElements(doc.body, el => el.getAttribute('role') === 'option');
    const row = (text: string) => rows().find(el => el.textContent.includes(text))!;
    expect(row('GPT-6').textContent).toContain('300K');
    expect(row('GPT-6').textContent).toContain('37%');
    expect(row('GPT-7').textContent).toContain('128K');
    expect(row('GPT-7').textContent).toContain('≈86% · Will compact');
    expect(row('GPT-7').querySelectorAll('[data-model-picker-warning]')[0].textContent).toContain('Will compact');
  } finally {
    unmount();
  }
});

test('menus portal through ui/Menu, keep the panel marker, clamp to the viewport and close before the assistant', async () => {
  const { doc, unmount, panel, control, surfaces, press, click, assistantClose } = await mountToolbar();
  try {
    const trigger = control('effort');
    trigger.rect = { top: 740, left: 1000, right: 1020, bottom: 760, width: 20, height: 20 };
    await click(trigger);

    const [menu] = surfaces();
    expect(menu.getAttribute('role')).toBe('menu');
    expect(menu.className).toContain('ui-menu');
    expect(menu.className).toContain('ui-popover');
    expect(menu.getAttribute('data-assistant-popup')).toBe('effort');
    expect(menu.getAttribute('id')).toBe(trigger.getAttribute('aria-controls'));
    expect(panel.contains(menu)).toBe(false);
    // Viewport clamp: flips above the anchor and stays 8px inside the right edge (node rect is 60×20).
    expect(menu.style.left).toBe('956px');
    expect(menu.style.top).toBe('716px');
    expect(hasActiveOverlay()).toBe(true);

    // AssistantRoot / AssistantPanel / ComposerGhostInput query the panel; the marker answers them.
    const markers = collectElements(panel, isOpenPopup);
    expect(markers.map(el => el.getAttribute('data-assistant-popup'))).toEqual(['effort']);
    const rows = collectElements(menu, el => el.getAttribute('role') === 'menuitemradio');
    expect(rows).toHaveLength(3);
    expect(doc.activeElement).toBe(rows[1]);
    // AssistantPanel's composer mousedown guard uses closest() from the event target.
    expect(rows[0].closest('[data-assistant-popup]')).toBe(menu);

    await press('Escape');
    expect(surfaces()).toHaveLength(0);
    expect(collectElements(panel, isOpenPopup)).toHaveLength(0);
    expect(doc.activeElement).toBe(trigger);
    expect(assistantClose).not.toHaveBeenCalled();

    await press('Escape');
    expect(assistantClose).toHaveBeenCalledOnce();
  } finally {
    unmount();
  }
});

test('quota opens a focused ui/Popover dialog that closes on outside pointerdown but not inside', async () => {
  const { doc, unmount, panel, control, surfaces, click } = await mountToolbar();
  try {
    await click(control('quota'));
    const [dialog] = surfaces();
    expect(dialog.getAttribute('role')).toBe('dialog');
    expect(dialog.className).toContain('ui-popover');
    expect(dialog.getAttribute('data-assistant-popup')).toBe('quota');
    expect(doc.activeElement).toBe(dialog);
    expect(collectElements(panel, isOpenPopup).map(el => el.getAttribute('data-assistant-popup'))).toEqual(['quota']);

    await act(async () => { dialog.dispatchEvent(new Event('pointerdown', { bubbles: true })); });
    expect(surfaces()).toHaveLength(1);

    await act(async () => { doc.body.dispatchEvent(new Event('pointerdown', { bubbles: true })); });
    expect(surfaces()).toHaveLength(0);
    expect(collectElements(panel, isOpenPopup)).toHaveLength(0);
    expect(hasActiveOverlay()).toBe(true); // only the assistant layer remains
  } finally {
    unmount();
  }
});

test('the model picker portal is marked, ignores inside interaction and closes before the assistant', async () => {
  const models: AssistantModelsResponse = {
    ...structuredClone(MODELS),
    clis: [{
      name: 'codex_sub', tool: 'Codex', args: [], models: [
        { id: 'gpt-6', label: 'GPT-6', efforts: ['low', 'high'] },
        { id: 'gpt-7', label: 'GPT-7', efforts: ['low'] },
      ],
    }],
  };
  const { doc, unmount, panel, click, assistantClose, select } = await mountToolbar({ models });
  const modelPopup = () => collectElements(doc.body, el => el.getAttribute('data-assistant-popup') === 'model')[0];
  const escape = () => act(async () => {
    doc.body.dispatchEvent(Object.assign(new Event('keydown', { bubbles: true, cancelable: true }), { key: 'Escape' }));
    await Promise.resolve();
  });
  try {
    const trigger = collectElements(panel, el => el.getAttribute('aria-haspopup') === 'listbox')[0];
    expect(collectElements(doc.body, isOpenPopup)).toHaveLength(0);
    await click(trigger);
    const popup = modelPopup();
    expect(popup).toBeTruthy();
    expect(popup.getAttribute('role')).toBe('dialog');
    expect(popup.className).toContain('ui-popover');
    expect(popup.className).toContain('model-picker__popover');
    expect(panel.contains(popup)).toBe(false);
    expect(doc.body.contains(popup)).toBe(true);
    expect(collectElements(doc.body, isOpenPopup).map(el => el.getAttribute('data-assistant-popup'))).toEqual(['model']);
    const search = collectElements(popup, el => el.getAttribute('role') === 'combobox')[0];
    const row = collectElements(popup, el => el.getAttribute('role') === 'option'
      && el.textContent.includes('GPT-7'))[0];
    // Composer and toolbar guards treat targets with closest('[data-assistant-popup]') as inside the portal.
    expect(search.closest('[data-assistant-popup]')).toBe(popup);
    expect(row.closest('[data-assistant-popup]')).toBe(popup);
    expect(doc.activeElement).toBe(search);

    // Choosing an option closes only the picker and returns focus to the model trigger.
    await click(row);
    await act(async () => { await Promise.resolve(); });
    expect(select).toHaveBeenCalledOnce();
    expect(select.mock.calls[0][0]).toMatchObject({ id: 'gpt-7', provider: 'codex_sub' });
    expect(modelPopup()).toBeUndefined();
    expect(doc.activeElement).toBe(trigger);
    expect(assistantClose).not.toHaveBeenCalled();
    expect(hasActiveOverlay()).toBe(true);

    // Outside pointerdown closes only the picker before the assistant.
    await click(trigger);
    expect(modelPopup()).toBeTruthy();
    await act(async () => {
      doc.body.dispatchEvent(new Event('pointerdown', { bubbles: true }));
      await Promise.resolve();
    });
    expect(modelPopup()).toBeUndefined();
    expect(assistantClose).not.toHaveBeenCalled();
    expect(doc.activeElement).toBe(trigger);
    expect(hasActiveOverlay()).toBe(true);

    // Escape closes the popup child layer first, then a second Escape reaches the assistant.
    await click(trigger);
    expect(modelPopup()).toBeTruthy();
    expect(doc.activeElement).toBe(collectElements(doc.body, el => el.getAttribute('role') === 'combobox')[0]);
    await escape();
    expect(modelPopup()).toBeUndefined();
    expect(doc.activeElement).toBe(trigger);
    expect(assistantClose).not.toHaveBeenCalled();
    expect(hasActiveOverlay()).toBe(true);
    await escape();
    expect(assistantClose).toHaveBeenCalledOnce();
  } finally {
    unmount();
  }
});

test('cached channel cooldowns sort that provider last in the model picker', async () => {
  const models: AssistantModelsResponse = {
    ...structuredClone(MODELS),
    clis: [
      {
        name: 'claude_sub', tool: 'Claude', args: [], models: [
          { id: 'claude-1', label: 'Claude 1', efforts: ['high'] },
        ],
      },
      {
        name: 'codex_sub', tool: 'Codex', args: [], models: [
          { id: 'gpt-6', label: 'GPT-6', efforts: ['low', 'high'] },
          { id: 'gpt-7', label: 'GPT-7', efforts: ['low'] },
        ],
      },
    ],
  };
  const quotas: AssistantState['quotas'] = {
    claude_sub: {
      quota: {
        provider: 'claude_sub', remaining_percent: null, reset_at: null,
        cooldown_until: Date.now() / 1000 + 600, requests: null, monthly_cost_usd: null, unlimited: false,
      },
      loading: false, error: false,
    },
  };
  const { doc, unmount, panel, click } = await mountToolbar({ models, quotas });
  try {
    const trigger = collectElements(panel, el => el.getAttribute('aria-haspopup') === 'listbox')[0];
    await click(trigger);
    const rows = () => collectElements(doc.body, el => el.getAttribute('role') === 'option');
    expect(rows().map(el => el.getAttribute('data-model-picker-option'))).toEqual([
      JSON.stringify(['cli', 'codex_sub', 'gpt-6']),
      JSON.stringify(['cli', 'codex_sub', 'gpt-7']),
      JSON.stringify(['cli', 'claude_sub', 'claude-1']),
    ]);
    expect(rows().at(-1)?.textContent).toContain('Cooling down');
    expect(rows()[0].textContent).not.toContain('Cooling down');
  } finally {
    unmount();
  }
});

test('a non-current provider cooldown restores the original order when it expires', async () => {
  vi.useFakeTimers({ toFake: ['Date', 'setInterval', 'clearInterval'] });
  const start = 1_800_000_000;
  vi.setSystemTime(start * 1000);
  const models: AssistantModelsResponse = {
    ...structuredClone(MODELS),
    clis: [
      {
        name: 'claude_sub', tool: 'Claude', args: [], models: [
          { id: 'claude-1', label: 'Claude 1', efforts: ['high'] },
        ],
      },
      {
        name: 'codex_sub', tool: 'Codex', args: [], models: [
          { id: 'gpt-6', label: 'GPT-6', efforts: ['low', 'high'] },
          { id: 'gpt-7', label: 'GPT-7', efforts: ['low'] },
        ],
      },
    ],
  };
  const quotas: AssistantState['quotas'] = {
    claude_sub: {
      quota: {
        provider: 'claude_sub', remaining_percent: null, reset_at: null,
        cooldown_until: start + 3, requests: null, monthly_cost_usd: null, unlimited: false,
      },
      loading: false, error: false,
    },
  };
  const { doc, unmount, panel, click } = await mountToolbar({ models, quotas });
  try {
    const trigger = collectElements(panel, el => el.getAttribute('aria-haspopup') === 'listbox')[0];
    await click(trigger);
    const rows = () => collectElements(doc.body, el => el.getAttribute('role') === 'option');
    const ids = () => rows().map(el => el.getAttribute('data-model-picker-option'));
    expect(ids()).toEqual([
      JSON.stringify(['cli', 'codex_sub', 'gpt-6']),
      JSON.stringify(['cli', 'codex_sub', 'gpt-7']),
      JSON.stringify(['cli', 'claude_sub', 'claude-1']),
    ]);
    expect(rows().at(-1)?.textContent).toContain('Cooling down');
    await act(async () => { vi.advanceTimersByTime(4000); });
    expect(ids()).toEqual([
      JSON.stringify(['cli', 'claude_sub', 'claude-1']),
      JSON.stringify(['cli', 'codex_sub', 'gpt-6']),
      JSON.stringify(['cli', 'codex_sub', 'gpt-7']),
    ]);
    expect(rows().some(el => el.textContent.includes('Cooling down'))).toBe(false);
  } finally {
    unmount();
  }
});

test('does not re-bind the document keydown listener across re-renders while keeping the latest handler', async () => {
  const { doc, unmount, store, select } = await mountToolbar();
  try {
    const addSpy = vi.spyOn(doc, 'addEventListener');
    const removeSpy = vi.spyOn(doc, 'removeEventListener');

    await act(async () => { store.setDraft('first'); });
    await act(async () => { store.setDraft('second'); });
    await act(async () => { store.setDraft('third'); });

    const keydownAdds = addSpy.mock.calls.filter(([type]) => type === 'keydown');
    const keydownRemoves = removeSpy.mock.calls.filter(([type]) => type === 'keydown');
    expect(keydownAdds).toHaveLength(0);
    expect(keydownRemoves).toHaveLength(0);

    const shortcut = Object.assign(new Event('keydown', { bubbles: true, cancelable: true }), {
      ctrlKey: true, shiftKey: true, code: 'Period', repeat: false, isComposing: false,
    });
    await act(async () => {
      doc.dispatchEvent(shortcut);
      await Promise.resolve();
    });
    expect(select).toHaveBeenCalledTimes(1);
    expect(select.mock.calls[0]?.[1]).toBe('high');
  } finally {
    unmount();
  }
});
