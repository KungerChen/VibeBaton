// 宽度调整与记忆、非模态不碰焦点和浮层、模态关闭与回焦，以及只由容器查询切换的窄屏形态。
import { act, createElement, useState } from 'react';
import { describe, expect, test, vi } from 'vitest';
import { hasActiveOverlay } from '../../lib/overlay';
import { dispatch, launchDom } from '../../testSupport/launch';
import { collectElements, propsOf, TestElement, type TestNode } from '../../testSupport/reactDom';
import type { InspectorPanelProps } from '../types';
import { INSPECTOR_WIDTH_KEY, InspectorPanel } from './InspectorPanel';
import source from './InspectorPanel.tsx?raw';

const { readFileSync } = await vi.importActual<{ readFileSync(path: URL, encoding: 'utf8'): string }>('node:fs');
const css = readFileSync(new URL('./ui.css', import.meta.url), 'utf8').replace(/\r\n/g, '\n');

function createPanel() {
  const { doc, render } = launchDom();
  const opener = doc.createElement('button');
  doc.body.appendChild(opener);
  opener.focus();
  const one = (match: (el: TestElement) => boolean) => collectElements(doc.body, match)[0];
  const handle = () => one(el => el.getAttribute('role') === 'separator');
  return {
    doc, opener, render, one, handle,
    show: (props: Partial<InspectorPanelProps> = {}) => render(createElement(InspectorPanel, {
      title: 'Task T1', children: createElement('p', null, 'body'), ...props,
    } as InspectorPanelProps)),
    panel: () => one(el => el.className === 'inspector-panel'),
    titleId: () => one(el => el.tagName === 'H2').getAttribute('id'),
    close: () => one(el => el.className.includes('sheet__close')),
    dialog: () => one(el => el.tagName === 'DIALOG'),
    width: () => handle().getAttribute('aria-valuenow'),
    fire: (name: string, event: object = {}) => act(async () => {
      (propsOf(handle())[name] as (event: object) => void)(event);
    }),
  };
}

const click = () => new Event('click', { bubbles: true, cancelable: true });
const escape = () => Object.assign(new Event('keydown', { bubbles: true, cancelable: true }), { key: 'Escape' });

describe('宽度', () => {
  test('默认 380px，拖拽夹取在 320–480px，结束或取消后不再响应移动', async () => {
    const ui = createPanel();
    await ui.show();
    expect(ui.width()).toBe('380');
    expect(ui.panel().style['--inspector-panel-width']).toBe('380px');

    const currentTarget = { setPointerCapture: vi.fn(), hasPointerCapture: () => true, releasePointerCapture: vi.fn() };
    const pointer = (clientX: number) => ({ button: 0, pointerId: 1, clientX, currentTarget });
    for (const end of ['onPointerUp', 'onPointerCancel']) {
      await ui.fire('onDoubleClick');
      await ui.fire('onPointerDown', pointer(500));
      await ui.fire('onPointerMove', pointer(459.6));
      expect(ui.width()).toBe('420');
      await ui.fire('onPointerMove', pointer(0));
      expect(ui.width()).toBe('480');
      await ui.fire('onPointerMove', pointer(900));
      expect(ui.width()).toBe('320');
      await ui.fire(end, pointer(900));
      await ui.fire('onPointerMove', pointer(500));
      expect(ui.width()).toBe('320');
    }
    expect(currentTarget.releasePointerCapture).toHaveBeenCalledTimes(2);
  });

  test('方向键可调并夹取，双击复位，重新挂载后保留', async () => {
    const ui = createPanel();
    await ui.show();
    const press = (key: string) => ui.fire('onKeyDown', { key, preventDefault: vi.fn() });
    await press('ArrowLeft');
    expect(ui.width()).toBe('396');
    await press('ArrowRight');
    expect(ui.width()).toBe('380');
    for (let i = 0; i < 10; i += 1) await press('ArrowRight');
    expect(ui.width()).toBe('320');
    for (let i = 0; i < 12; i += 1) await press('ArrowLeft');
    expect(ui.width()).toBe('480');

    await ui.render(null);
    await ui.show();
    expect(ui.width()).toBe('480');
    await ui.fire('onDoubleClick');
    expect(ui.width()).toBe('380');
    expect(window.localStorage.getItem(INSPECTOR_WIDTH_KEY)).toBe('380');
  });

  test.each([['abc', '380'], ['', '380'], [' ', '380'], ['Infinity', '380'], ['100', '320'], ['9999', '480']])(
    '存储值 %j 读取为 %s', async (saved, expected) => {
      const ui = createPanel();
      window.localStorage.setItem(INSPECTOR_WIDTH_KEY, saved);
      await ui.show();
      expect(ui.width()).toBe(expected);
    },
  );

  test('存储不可用时使用默认宽度且仍可调整', async () => {
    const ui = createPanel();
    Object.defineProperty(window, 'localStorage', { get() { throw new Error('blocked'); } });
    await ui.show();
    expect(ui.width()).toBe('380');
    await ui.fire('onKeyDown', { key: 'ArrowLeft', preventDefault: vi.fn() });
    expect(ui.width()).toBe('396');
  });
});

test('非模态保持焦点、不注册浮层，也不响应 Escape', async () => {
  const ui = createPanel();
  const onClose = vi.fn();
  await ui.show({ onClose, ariaLabel: 'Context', actions: createElement('button', { className: 'action' }, 'Open') });

  expect(ui.panel().tagName).toBe('ASIDE');
  expect(ui.panel().getAttribute('aria-label')).toBe('Context');
  expect(ui.one(el => el.className === 'action').parentNode).toBe(ui.close().parentNode);
  expect(ui.dialog()).toBeUndefined();
  expect(ui.doc.activeElement).toBe(ui.opener);
  expect(hasActiveOverlay()).toBe(false);
  await dispatch(ui.panel(), escape());
  expect(onClose).not.toHaveBeenCalled();
  await dispatch(ui.close(), click());
  expect(onClose).toHaveBeenCalledOnce();

  await ui.show();
  expect(ui.close()).toBeUndefined();
  expect(ui.panel().getAttribute('aria-labelledby')).toBe(ui.titleId());
  await ui.render(null);
  expect(ui.doc.activeElement).toBe(ui.opener);
});

describe('模态', () => {
  async function openModal(onClose = vi.fn<() => void | boolean>()) {
    const ui = createPanel();
    function Host() {
      const [open, setOpen] = useState(true);
      if (!open) return null;
      return createElement(InspectorPanel, {
        modal: true, title: 'Task T1', children: 'body',
        onClose: () => {
          if (onClose() === false) return false;
          setOpen(false);
        },
      });
    }
    // 焦点约束由原生 showModal 提供，测试 DOM 无法模拟 Tab，这里确认走的是模态 API。
    const showModal = vi.spyOn(TestElement.prototype, 'showModal');
    await ui.render(createElement(Host));
    expect(showModal).toHaveBeenCalledOnce();
    showModal.mockRestore();
    return { ...ui, onClose };
  }
  type ModalUi = Awaited<ReturnType<typeof openModal>>;

  test.each<[string, (ui: ModalUi) => TestNode, () => Event]>([
    ['Escape', ui => ui.close(), escape],
    ['遮罩', ui => ui.dialog(), click],
    ['关闭按钮', ui => ui.close(), click],
  ])('%s关闭一次并回焦', async (_name, target, event) => {
    const ui = await openModal();
    expect(ui.dialog().open).toBe(true);
    expect(ui.dialog().getAttribute('aria-labelledby')).toBe(ui.titleId());
    expect(hasActiveOverlay()).toBe(true);
    ui.close().focus();
    await dispatch(ui.panel(), click());
    expect(ui.onClose).not.toHaveBeenCalled();

    await dispatch(target(ui), event());
    expect(ui.onClose).toHaveBeenCalledOnce();
    expect(ui.dialog()).toBeUndefined();
    expect(hasActiveOverlay()).toBe(false);
    expect(ui.doc.activeElement).toBe(ui.opener);
  });

  test('onClose 返回 false 时保持打开', async () => {
    const ui = await openModal(vi.fn(() => false));
    await dispatch(ui.close(), escape());
    expect(ui.dialog().open).toBe(true);
    expect(hasActiveOverlay()).toBe(true);
  });

  test('手柄排在关闭按钮之后，不抢初始焦点', async () => {
    const ui = await openModal();
    expect(ui.close().compareDocumentPosition(ui.handle())).toBe(4);
  });
});

test('44px 头，窄屏只由 workbench 容器查询切换为底部形态', () => {
  expect(css).toMatch(/\.inspector-panel__header \{[^}]*\bheight: 44px;/);
  const narrow = /@container workbench \(max-width: 899\.98px\) \{\n([\s\S]*?)\n\}/.exec(css)?.[1] ?? '';
  expect(narrow).toMatch(/\.inspector-panel \{[^}]*width: 100%;[^}]*max-height: 40dvh;/);
  expect(narrow).toMatch(/\.inspector-panel > \.split-handle \{ display: none; \}/);
  expect(source).not.toMatch(/innerWidth|matchMedia|ResizeObserver|getBoundingClientRect|clientWidth|offsetWidth/);
});
