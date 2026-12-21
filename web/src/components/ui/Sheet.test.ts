// Sheet 以原生模态挂载；Escape 走浮层栈，组合态与重复按键忽略，拒绝关闭留层，关闭后隐藏并回焦。
import { act, createElement } from 'react';
import { expect, test, vi } from 'vitest';
import { hasActiveOverlay } from '../../lib/overlay';
import { launchDom } from '../../testSupport/launch';
import { collectElements, resolveControlLabelText } from '../../testSupport/reactDom';
import type { SheetProps } from '../types';
import { Sheet } from './Sheet';

function keydown(key: string, init: Record<string, unknown> = {}) {
  return Object.assign(new Event('keydown', { bubbles: true, cancelable: true }), { key, ...init });
}

function createSheet() {
  const { doc, render: renderUI } = launchDom();
  const onClose = vi.fn();
  const render = (props: Partial<SheetProps> = {}) => renderUI(createElement(Sheet, {
    open: true, onClose, title: '工作区设置',
    children: createElement('p', { className: 'sheet-child' }, '隐藏内容'),
    ...props,
  }));
  const dialog = () => collectElements(doc.body, el => el.tagName === 'DIALOG')[0];
  const closeButton = () => collectElements(dialog(), el => el.tagName === 'BUTTON')[0];
  return { doc, onClose, render, dialog, closeButton };
}

test('打开时展示模态结构与可访问名称，关闭后隐藏并惰性化内容', async () => {
  const ui = createSheet();
  const trigger = ui.doc.createElement('button');
  ui.doc.body.appendChild(trigger);
  trigger.focus();
  const triggerRef = { current: trigger as unknown as HTMLElement };

  await ui.render({ triggerRef });
  const dialog = ui.dialog();
  expect(dialog.open).toBe(true);
  expect(dialog.className).toContain('sheet');
  expect(dialog.getAttribute('data-term-host')).toBe('true');
  expect(dialog.hasAttribute('hidden')).toBe(false);
  expect(dialog.hasAttribute('inert')).toBe(false);

  const title = collectElements(dialog, el => el.tagName === 'H2')[0];
  expect(title.textContent).toBe('工作区设置');
  expect(title.getAttribute('id')).toBeTruthy();
  expect(dialog.getAttribute('aria-labelledby')).toBe(title.getAttribute('id'));

  const close = ui.closeButton();
  expect(close.className).toContain('sheet__close');
  expect(resolveControlLabelText(close, dialog)).not.toBe('');
  expect(collectElements(dialog, el => el.className.split(/\s+/).includes('sheet__body'))[0].textContent)
    .toBe('隐藏内容');
  expect(hasActiveOverlay()).toBe(true);

  const child = collectElements(dialog, el => el.className === 'sheet-child')[0];
  await act(async () => { child.dispatchEvent(new Event('click', { bubbles: true, cancelable: true })); });
  expect(ui.onClose).not.toHaveBeenCalled();

  await act(async () => { close.dispatchEvent(new Event('click', { bubbles: true, cancelable: true })); });
  expect(ui.onClose).toHaveBeenCalledOnce();

  ui.onClose.mockClear();
  await act(async () => { dialog.dispatchEvent(new Event('click', { bubbles: true, cancelable: true })); });
  expect(ui.onClose).toHaveBeenCalledOnce();

  ui.onClose.mockClear();
  await ui.render({ open: false, triggerRef });
  const closed = ui.dialog();
  expect(closed.open).toBe(false);
  expect(closed.hasAttribute('hidden')).toBe(true);
  expect(closed.hasAttribute('inert')).toBe(true);
  expect(hasActiveOverlay()).toBe(false);

  const escape = keydown('Escape');
  await act(async () => {
    ui.doc.body.dispatchEvent(escape);
    await Promise.resolve();
  });
  expect(escape.defaultPrevented).toBe(false);
  expect(ui.onClose).not.toHaveBeenCalled();
  expect(ui.doc.activeElement).toBe(trigger);
});

test('Escape 只关闭一次，忽略重复按键与输入法组合态，关闭后回焦触发器', async () => {
  const ui = createSheet();
  const trigger = ui.doc.createElement('button');
  ui.doc.body.appendChild(trigger);
  trigger.focus();
  await ui.render({ triggerRef: { current: trigger as unknown as HTMLElement } });
  const close = ui.closeButton();
  close.focus();
  expect(ui.doc.activeElement).toBe(close);

  for (const init of [{ repeat: true }, { isComposing: true }, { keyCode: 229 }]) {
    const event = keydown('Escape', init);
    await act(async () => {
      close.dispatchEvent(event);
      await Promise.resolve();
    });
    expect(event.defaultPrevented).toBe(true);
    expect(ui.onClose).not.toHaveBeenCalled();
    expect(hasActiveOverlay()).toBe(true);
    expect(ui.dialog().open).toBe(true);
  }

  const prevented = keydown('Escape');
  prevented.preventDefault();
  await act(async () => {
    close.dispatchEvent(prevented);
    await Promise.resolve();
  });
  expect(ui.onClose).not.toHaveBeenCalled();
  expect(hasActiveOverlay()).toBe(true);

  const escape = keydown('Escape');
  await act(async () => {
    close.dispatchEvent(escape);
    await Promise.resolve();
  });
  expect(escape.defaultPrevented).toBe(true);
  expect(ui.onClose).toHaveBeenCalledOnce();
  expect(hasActiveOverlay()).toBe(false);
  expect(ui.doc.activeElement).toBe(trigger);

  const again = keydown('Escape');
  await act(async () => {
    ui.doc.body.dispatchEvent(again);
    await Promise.resolve();
  });
  expect(ui.onClose).toHaveBeenCalledOnce();
});

test('拒绝关闭保留浮层与原生框，允许后移除浮层并回焦', async () => {
  const ui = createSheet();
  const trigger = ui.doc.createElement('button');
  const other = ui.doc.createElement('button');
  ui.doc.body.appendChild(trigger);
  ui.doc.body.appendChild(other);
  trigger.focus();
  const onClose = vi.fn(() => false);
  await ui.render({ onClose, triggerRef: { current: trigger as unknown as HTMLElement } });

  other.focus();
  const escape = keydown('Escape');
  await act(async () => {
    ui.dialog().dispatchEvent(escape);
    await Promise.resolve();
  });
  expect(escape.defaultPrevented).toBe(true);
  expect(onClose).toHaveBeenCalledOnce();
  expect(hasActiveOverlay()).toBe(true);
  expect(ui.dialog().open).toBe(true);
  expect(ui.doc.activeElement).toBe(other);

  await act(async () => {
    ui.dialog().dispatchEvent(new Event('click', { bubbles: true, cancelable: true }));
  });
  expect(onClose).toHaveBeenCalledTimes(2);
  expect(hasActiveOverlay()).toBe(true);

  ui.dialog().close();
  await act(async () => {
    ui.dialog().dispatchEvent(new Event('close'));
    await Promise.resolve();
  });
  expect(onClose).toHaveBeenCalledTimes(3);
  expect(hasActiveOverlay()).toBe(true);
  expect(ui.dialog().open).toBe(true);
  expect(ui.doc.activeElement).toBe(other);

  onClose.mockReturnValue(true);
  ui.dialog().close();
  await act(async () => {
    ui.dialog().dispatchEvent(new Event('close'));
    await Promise.resolve();
  });
  expect(onClose).toHaveBeenCalledTimes(4);
  expect(hasActiveOverlay()).toBe(false);
  expect(ui.dialog().open).toBe(false);
  expect(ui.doc.activeElement).toBe(trigger);
});

test('省略 triggerRef 时关闭回到打开前的焦点', async () => {
  const ui = createSheet();
  const opener = ui.doc.createElement('button');
  ui.doc.body.appendChild(opener);
  opener.focus();
  await ui.render();

  const close = ui.closeButton();
  close.focus();
  const escape = keydown('Escape');
  await act(async () => {
    close.dispatchEvent(escape);
    await Promise.resolve();
  });
  expect(escape.defaultPrevented).toBe(true);
  expect(ui.onClose).toHaveBeenCalledOnce();
  expect(hasActiveOverlay()).toBe(false);
  expect(ui.doc.activeElement).toBe(opener);
});
