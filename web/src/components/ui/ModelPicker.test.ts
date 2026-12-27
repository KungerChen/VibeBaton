// 统一模型选择器：搜索跨渠道过滤、渠道隔离的上下文窗口、徽标、禁用原因、自动与自定义、键盘导航与 Escape 回焦。
import { act, createElement } from 'react';
import { expect, test, vi } from 'vitest';
import { launchDom } from '../../testSupport/launch';
import { collectElements, propsOf, type TestElement } from '../../testSupport/reactDom';
import { hasActiveModelPicker, ModelPicker, type ModelPickerOption, type ModelPickerProps } from './ModelPicker';

const OPTIONS: ModelPickerOption[] = [
  { id: 'claude_sub:opus', label: 'Opus', provider: 'claude_sub', model: 'claude-opus', effort: 'high',
    provider_context_windows: { claude_sub: 200_000, dsh_account: 1_000_000 } },
  { id: 'dsh_account:opus', label: 'Opus', provider: 'dsh_account', model: 'claude-opus', speed: 'fast',
    provider_context_windows: { claude_sub: 200_000, dsh_account: 1_000_000 }, warning: 'Compacts early' },
  { id: 'codex_sub:gpt', label: 'GPT', provider: 'codex_sub', model: 'gpt-6', contextWindow: 400_000 },
];

async function mount(props: Partial<ModelPickerProps> = {}) {
  const { doc, render: renderUI } = launchDom();
  const onChange = vi.fn();
  const render = (next: Partial<ModelPickerProps>) => renderUI(createElement(ModelPicker, {
    options: OPTIONS, value: '', onChange, locale: 'en', ariaLabel: 'Model', ...props, ...next,
  }));
  await render({});
  const trigger = collectElements(doc.body, el => el.getAttribute('aria-haspopup') === 'listbox')[0];
  const search = () => collectElements(doc.body, el => el.getAttribute('role') === 'combobox')[0];
  const rows = () => collectElements(doc.body, el => el.getAttribute('role') === 'option');
  const active = () => rows().find(row => row.getAttribute('data-active') === 'true');
  const open = () => act(async () => (propsOf(trigger).onClick as () => void)());
  const key = (name: string) => act(async () => (propsOf(search()).onKeyDown as (e: unknown) => void)(
    { key: name, preventDefault() {} }));
  const type = (text: string) => act(async () => (propsOf(search()).onChange as (e: unknown) => void)(
    { target: { value: text } }));
  const click = (row: TestElement) => act(async () => (propsOf(row).onClick as () => void)());
  return { doc, trigger, search, rows, active, open, key, type, click, onChange, render };
}

test('按就绪状态排序后保留搜索、分组和渠道窗口，取消排序恢复原顺序', async () => {
  const ui = await mount({ sortContext: {
    readyProviders: ['codex_sub'], cooldownProviders: new Set(['claude_sub']), subscriptionOnly: true,
  } });
  await ui.open();
  const ids = () => ui.rows().map(row => row.getAttribute('data-model-picker-option'));
  expect(ids()).toEqual(['codex_sub:gpt', 'claude_sub:opus', 'dsh_account:opus']);
  expect(ui.rows()[1].textContent).toContain('Cooling down');
  expect(ui.rows()[2].textContent).toContain('Metered billing locked');
  await ui.type('OPUS');
  expect(ids()).toEqual(['claude_sub:opus', 'dsh_account:opus']);
  expect(collectElements(ui.doc.body, el => el.getAttribute('role') === 'presentation')).toHaveLength(2);
  expect(ui.rows().map(row => row.querySelectorAll('[data-model-picker-window]')[0].textContent))
    .toEqual(['200K', '1M']);
  await ui.type('');
  await ui.render({ sortContext: undefined });
  expect(ids()).toEqual(OPTIONS.map(option => option.id));
  expect(ui.doc.body.textContent).not.toContain('Cooling down');
});

test('禁用原因覆盖排序提示，提示本身不禁用选项', async () => {
  const ui = await mount({
    locale: 'zh', sortContext: { readyProviders: [], subscriptionOnly: true, cooldownProviders: ['claude_sub'] },
    getOptionDisabledReason: option => option.provider === 'dsh_account' ? '未登录' : null,
  });
  await ui.open();
  const [unknown, cooling, locked] = ui.rows();
  expect(unknown.textContent).toContain('就绪状态未知');
  expect(cooling.textContent).toContain('冷却中');
  expect(locked.textContent).toContain('未登录');
  expect(locked.textContent).not.toContain('已锁定按量计费');
  expect(locked.getAttribute('aria-disabled')).toBe('true');
  await ui.click(locked);
  await ui.key('End');
  await ui.key('Enter');
  expect(ui.onChange).not.toHaveBeenCalled();
  await ui.click(cooling);
  expect(ui.onChange).toHaveBeenCalledWith(OPTIONS[0].id, OPTIONS[0]);
});

test('助手标记只在显式传入时出现在弹层根节点', async () => {
  const ui = await mount();
  await ui.open();
  const markers = () => collectElements(ui.doc.body, el => el.hasAttribute('data-assistant-popup'));
  expect(markers()).toHaveLength(0);
  await ui.render({ 'data-assistant-popup': 'model' });
  expect(markers()).toHaveLength(1);
  const panel = ui.search().closest('.ui-popover');
  expect(markers()[0] === panel).toBe(true);
  expect(panel?.getAttribute('role')).toBe('dialog');
  expect(panel?.getAttribute('data-assistant-popup')).toBe('model');
});

test('opens a searchable popover grouped by channel with channel-isolated windows and badges', async () => {
  const ui = await mount();
  expect(ui.trigger.textContent).toContain('Choose a model');
  expect(ui.trigger.getAttribute('aria-expanded')).toBe('false');
  await ui.open();
  expect(ui.trigger.getAttribute('aria-expanded')).toBe('true');
  expect(ui.doc.activeElement === ui.search(), 'ui.doc.activeElement').toBe(true);
  expect(ui.rows()).toHaveLength(3);
  const [claude, dsh, codex] = ui.rows();
  expect(claude.querySelectorAll('[data-model-picker-window]')[0].textContent).toBe('200K');
  expect(dsh.querySelectorAll('[data-model-picker-window]')[0].textContent).toBe('1M');
  expect(codex.querySelectorAll('[data-model-picker-window]')[0].textContent).toBe('400K');
  expect(claude.textContent).toContain('high');
  expect(dsh.querySelectorAll('[data-model-picker-fast]')[0].textContent).toBe('+fast');
  expect(claude.querySelectorAll('[data-model-picker-fast]')).toHaveLength(0);
  expect(dsh.querySelectorAll('[data-model-picker-warning]')[0].textContent).toBe('Compacts early');

  await ui.type('claude-opus');
  expect(ui.rows().map(row => row.getAttribute('data-model-picker-option'))).toEqual(['claude_sub:opus', 'dsh_account:opus']);
  await ui.type('codex');
  expect(ui.rows().map(row => row.getAttribute('data-model-picker-option'))).toEqual(['codex_sub:gpt']);
  await ui.type('HIGH');
  expect(ui.rows().map(row => row.getAttribute('data-model-picker-option'))).toEqual(['claude_sub:opus']);
  await ui.type('nothing-here');
  expect(ui.rows()).toHaveLength(0);
  expect(ui.doc.body.textContent).toContain('No matching models');

  await ui.type('');
  await ui.click(ui.rows()[2]);
  expect(ui.onChange).toHaveBeenCalledWith('codex_sub:gpt', OPTIONS[2]);
  expect(ui.rows()).toHaveLength(0);
  expect(ui.doc.activeElement === ui.trigger, 'ui.doc.activeElement').toBe(true);
  await ui.render({ value: 'codex_sub:gpt' });
  expect(ui.trigger.textContent).toContain('GPT');
});

test('disabled reasons render, set aria-disabled, and block click and Enter', async () => {
  const ui = await mount({ getOptionDisabledReason: option => option.provider === 'codex_sub' ? 'Not signed in' : null });
  await ui.open();
  const codex = ui.rows()[2];
  expect(codex.getAttribute('aria-disabled')).toBe('true');
  expect(codex.textContent).toContain('Not signed in');
  expect(ui.rows()[0].getAttribute('aria-disabled')).toBeNull();
  await ui.click(codex);
  await ui.key('End');
  expect(ui.active() === ui.rows()[2], 'ui.active()').toBe(true);
  await ui.key('Enter');
  expect(ui.onChange).not.toHaveBeenCalled();
  expect(ui.rows()).toHaveLength(3);
  await ui.key('Home');
  await ui.key('Enter');
  expect(ui.onChange).toHaveBeenCalledWith('claude_sub:opus', OPTIONS[0]);
});

test('option.disabledReason alone also disables the row', async () => {
  const ui = await mount({ options: [{ ...OPTIONS[2], disabledReason: 'Quota exhausted' }] });
  await ui.open();
  expect(ui.rows()[0].getAttribute('aria-disabled')).toBe('true');
  expect(ui.rows()[0].textContent).toContain('Quota exhausted');
  await ui.key('Enter');
  expect(ui.onChange).not.toHaveBeenCalled();
});

test('auto row and custom model entry', async () => {
  const ui = await mount({ allowAuto: true, allowCustom: true, autoLabel: 'Pick for me', value: 'claude_sub:opus' });
  await ui.open();
  expect(ui.rows()[0].textContent).toBe('Pick for me');
  expect(ui.active()?.getAttribute('data-model-picker-option')).toBe('claude_sub:opus');
  await ui.click(ui.rows()[0]);
  expect(ui.onChange).toHaveBeenLastCalledWith('');

  await ui.open();
  await ui.type('gpt-6');
  expect(ui.rows().some(row => row.getAttribute('data-model-picker-row') === 'custom')).toBe(false);
  await ui.type('my-local-model');
  const custom = ui.rows().find(row => row.getAttribute('data-model-picker-row') === 'custom')!;
  expect(custom.textContent).toBe('Use custom model: my-local-model');
  await ui.key('Enter');
  expect(ui.onChange).toHaveBeenLastCalledWith('my-local-model');
  await ui.render({ value: 'my-local-model' });
  expect(ui.trigger.textContent).toContain('my-local-model');
});

test('arrow keys move the active option, Enter selects, Escape closes and refocuses the trigger', async () => {
  const ui = await mount();
  await ui.open();
  const ids = () => ui.active()?.getAttribute('data-model-picker-option');
  expect(ids()).toBe('claude_sub:opus');
  expect(ui.search().getAttribute('aria-activedescendant')).toBe(ui.active()?.getAttribute('id'));
  await ui.key('ArrowDown');
  expect(ids()).toBe('dsh_account:opus');
  await ui.key('ArrowUp');
  await ui.key('ArrowUp');
  expect(ids()).toBe('codex_sub:gpt');
  await ui.key('ArrowDown');
  await ui.key('ArrowDown');
  await ui.key('Enter');
  expect(ui.onChange).toHaveBeenCalledWith('dsh_account:opus', OPTIONS[1]);

  await ui.open();
  const escape = Object.assign(new Event('keydown', { bubbles: true, cancelable: true }), { key: 'Escape' });
  await act(async () => {
    ui.doc.body.dispatchEvent(escape);
    await Promise.resolve();
  });
  expect(ui.rows()).toHaveLength(0);
  expect(ui.trigger.getAttribute('aria-expanded')).toBe('false');
  expect(ui.doc.activeElement === ui.trigger, 'ui.doc.activeElement').toBe(true);
});

test('outside pointerdown closes picker and opening a second picker closes the first', async () => {
  const ui = await mount();
  await ui.open();
  expect(ui.trigger.getAttribute('aria-expanded')).toBe('true');
  const outside = ui.doc.createElement('button');
  ui.doc.body.appendChild(outside);
  await act(async () => {
    outside.dispatchEvent(new Event('pointerdown', { bubbles: true }));
    await Promise.resolve();
  });
  expect(ui.trigger.getAttribute('aria-expanded')).toBe('false');

  await ui.open();
  const secondHost = ui.doc.createElement('div');
  ui.doc.body.appendChild(secondHost);
  const { createRoot } = await import('react-dom/client');
  const secondRoot = createRoot(secondHost as unknown as HTMLElement);
  try {
    await act(async () => { secondRoot.render(createElement(ModelPicker, { options: OPTIONS, value: '', onChange: vi.fn(), locale: 'en' })); });
    const triggers = ui.doc.body.querySelectorAll('button[aria-haspopup="listbox"]');
    await act(async () => { (propsOf(triggers[triggers.length - 1]).onClick as () => void)(); });
    expect(ui.trigger.getAttribute('aria-expanded')).toBe('false');
    expect(triggers[triggers.length - 1].getAttribute('aria-expanded')).toBe('true');
  } finally {
    await act(async () => { secondRoot.unmount(); });
  }
});

test('ignores Enter and navigation keys in the search input during IME composition', async () => {
  const ui = await mount();
  await ui.open();
  const onKeyDown = propsOf(ui.search()).onKeyDown as (e: unknown) => void;
  const preventDefault = vi.fn();

  await act(async () => {
    onKeyDown({ key: 'ArrowDown', nativeEvent: { isComposing: true }, preventDefault });
    onKeyDown({ key: 'Enter', nativeEvent: { isComposing: true }, preventDefault });
    onKeyDown({ key: 'ArrowDown', keyCode: 229, nativeEvent: { isComposing: false }, preventDefault });
    onKeyDown({ key: 'Enter', keyCode: 229, nativeEvent: { isComposing: false }, preventDefault });
  });
  expect(preventDefault).not.toHaveBeenCalled();
  expect(ui.onChange).not.toHaveBeenCalled();
  expect(ui.active()?.getAttribute('data-model-picker-option')).toBe('claude_sub:opus');
  expect(ui.trigger.getAttribute('aria-expanded')).toBe('true');

  await act(async () => {
    onKeyDown({ key: 'Enter', keyCode: 13, nativeEvent: { isComposing: false }, preventDefault });
  });
  expect(preventDefault).toHaveBeenCalledOnce();
  expect(ui.onChange).toHaveBeenCalledWith('claude_sub:opus', OPTIONS[0]);
});

test('clears module-level activeDismiss on close after rerender and on unmount', async () => {
  const ui = await mount();
  expect(hasActiveModelPicker()).toBe(false);

  // Open, trigger rerenders via search typing, then close via trigger click
  await ui.open();
  expect(hasActiveModelPicker()).toBe(true);
  await ui.type('opus');
  expect(hasActiveModelPicker()).toBe(true);
  await ui.open(); // trigger click while open calls close() -> dismiss()
  expect(ui.trigger.getAttribute('aria-expanded')).toBe('false');
  expect(hasActiveModelPicker()).toBe(false);

  // Open, rerender, then unmount while open -> effect cleanup must clear activeDismiss
  const host = ui.doc.createElement('div');
  ui.doc.body.appendChild(host);
  const { createRoot } = await import('react-dom/client');
  const tempRoot = createRoot(host as unknown as HTMLElement);
  await act(async () => {
    tempRoot.render(createElement(ModelPicker, { options: OPTIONS, value: '', onChange: vi.fn(), locale: 'en' }));
  });
  const tempTrigger = host.querySelectorAll('button[aria-haspopup="listbox"]')[0];
  await act(async () => { (propsOf(tempTrigger).onClick as () => void)(); });
  expect(hasActiveModelPicker()).toBe(true);
  await act(async () => { tempRoot.unmount(); });
  expect(hasActiveModelPicker()).toBe(false);
});
