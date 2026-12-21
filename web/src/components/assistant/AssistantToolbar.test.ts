// 工具栏弹层走 ui/Menu、ui/Popover：portal 出面板，但面板内保留 [data-assistant-popup] 标记；位置夹取在视口内，Escape 先关弹层再关助手。
import { act, createElement } from 'react';
import { createRoot } from 'react-dom/client';
import { afterEach, expect, test, vi } from 'vitest';
import { closeAllOverlays, hasActiveOverlay, useOverlay } from '../../lib/overlay';
import { collectElements, stubTestDom, type TestElement } from '../../testSupport/reactDom';
import { resolveAssistantConnection } from './AssistantRoot';
import { createAssistantStore } from './assistantStore';
import { AssistantToolbar, assistantChoices } from './AssistantToolbar';
import type { AssistantConfig, AssistantModelsResponse } from './types';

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
// 与 ComposerGhostInput 的 POPUP 选择器同义：测试 DOM 不支持 :not()，按属性逐项判断。
const isOpenPopup = (el: TestElement) => el.hasAttribute('data-assistant-popup')
  && el.getAttribute('aria-hidden') !== 'true' && !el.hasAttribute('hidden');

afterEach(() => {
  closeAllOverlays();
  vi.unstubAllGlobals();
});

async function mount() {
  const { doc, root } = stubTestDom(createRoot, { stubGlobal: vi.stubGlobal, innerWidth: 1024, innerHeight: 768 });
  const store = createAssistantStore({ startChat: vi.fn() });
  const connection = resolveAssistantConnection(CONFIG, MODELS);
  store.setConnection(connection);
  const controls = { choices: assistantChoices(CONFIG, MODELS, connection), select: vi.fn(async () => {}) };
  const assistantClose = vi.fn(() => true);
  function Assistant() {
    useOverlay('assistant-test', true, assistantClose, 'assistant', null);
    return createElement('aside', { className: 'assistant-panel' },
      createElement(AssistantToolbar, { store, controls, locale: 'en', disabled: false }));
  }
  await act(async () => root.render(createElement(Assistant)));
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
  return { doc, root, panel, control, surfaces, press, click, assistantClose };
}

test('menus portal through ui/Menu, keep the panel marker, clamp to the viewport and close before the assistant', async () => {
  const { doc, root, panel, control, surfaces, press, click, assistantClose } = await mount();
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
    await act(async () => root.unmount());
  }
});

test('quota opens a focused ui/Popover dialog that closes on outside pointerdown but not inside', async () => {
  const { doc, root, panel, control, surfaces, click } = await mount();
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
    await act(async () => root.unmount());
  }
});
