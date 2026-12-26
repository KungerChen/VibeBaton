import { act, createElement as h, Fragment, useRef, useState } from 'react';
import { expect, test, vi } from 'vitest';
import { hasActiveOverlay } from '../../lib/overlay';
import { launchDom, launchInput } from '../../testSupport/launch';
import { collectElements, type TestElement } from '../../testSupport/reactDom';
import { launchReadiness } from '../guided/launchReadiness';
import { ActionDock } from './ActionDock';
import { Sheet } from './Sheet';

test('原因弹层让位给配置抽屉，Escape 回焦后可按最新就绪结果开始施工', async () => {
  const { doc, render } = launchDom();
  const launch = vi.fn();
  function Surface({ blockingReasons }: { blockingReasons: string[] }) {
    const [open, setOpen] = useState(false);
    const triggerRef = useRef<HTMLButtonElement>(null);
    const { state, pendingCount, items } = launchReadiness(launchInput({ blockingReasons }));
    return h(Fragment, null,
      h(ActionDock, {
        summary: state + '/' + pendingCount,
        secondaryActions: h('button', { ref: triggerRef, onClick: () => setOpen(true) }, '配置'),
        primary: state === 'blocked'
          ? { label: '开始施工', reason: items.map(item => item.code === 'launch_blocked' ? item.message : item.code).join() }
          : { label: '开始施工', onClick: launch },
      }),
      h(Sheet, { open, triggerRef, onClose: () => setOpen(false), title: '配置', children: '工作区' }));
  }
  const find = (name: string) => collectElements(doc.body, el => el.className.split(' ').includes(name))[0];
  const send = (el: TestElement, key?: string) => act(async () => {
    el.focus();
    el.dispatchEvent(Object.assign(new Event(key ? 'keydown' : 'click', { bubbles: true, cancelable: true }), { key }));
  });
  await render(h(Surface, { blockingReasons: ['缺少配置'] }));
  const primary = find('action-dock__primary');
  const trigger = collectElements(find('action-dock__secondary'), el => el.tagName === 'BUTTON')[0];
  expect(find('action-dock__summary').textContent).toBe('blocked/1');
  await send(primary, 'Enter');
  expect(find('action-dock__reason').textContent).toBe('缺少配置');
  expect(hasActiveOverlay()).toBe(true);
  await send(trigger);
  expect(find('action-dock__reason')).toBeUndefined();
  expect(primary.getAttribute('aria-expanded')).toBe('false');
  expect(find('sheet').open).toBe(true);
  await send(find('sheet__close'), 'Escape');
  expect(find('sheet').open).toBe(false);
  expect(doc.activeElement).toBe(trigger);
  expect(hasActiveOverlay()).toBe(false);
  expect(launch).not.toHaveBeenCalled();
  await render(h(Surface, { blockingReasons: [] }));
  expect(find('action-dock__summary').textContent).toBe('ready/0');
  expect(primary.getAttribute('aria-disabled')).toBeNull();
  await send(primary);
  expect(launch).toHaveBeenCalledOnce();
});

test('实际样式保留窄容器底部退化、固定坞高和主操作宽度', async () => {
  const fs = await vi.importActual<{ readFileSync(path: URL, encoding: 'utf8'): string }>('node:fs');
  const css = fs.readFileSync(new URL('./ui.css', import.meta.url), 'utf8');
  expect(css).toMatch(/\.sheet__panel\s*\{[^}]*width: var\(--sheet-width, 380px\)/);
  expect(css).toMatch(/@container \(max-width: 600px\)\s*\{\s*\.sheet__panel\s*\{[^}]*translateY\(100%\)/);
  expect(css).toMatch(/\.action-dock\s*\{[^}]*height: 52px/);
  expect(css).toMatch(/\.action-dock__primary\s*\{[^}]*flex: none/);
  expect(css).toMatch(/\.ui-popover\.action-dock__reason\s*\{[^}]*100vw - 16px/);
  expect(css).not.toMatch(/\.(?:sheet|action-dock)[^{]*\{[^}]*backdrop-filter/);
});
