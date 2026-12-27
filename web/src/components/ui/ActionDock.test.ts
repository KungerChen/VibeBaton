// ActionDock 固定摘要、次级动作与唯一主操作；阻塞/冷却原因可展开收起，让位时移除主操作标记。
import { act, createElement, type ReactNode } from 'react';
import { expect, test, vi } from 'vitest';
import { hasActiveOverlay } from '../../lib/overlay';
import { dispatch, launchDom } from '../../testSupport/launch';
import { collectElements, propsOf, type TestElement } from '../../testSupport/reactDom';
import type { ActionDockProps } from '../types';
import { ActionDock } from './ActionDock';
import { Button } from './button';

type Primary = ActionDockProps['primary'];

function keydown(key: string, init: Record<string, unknown> = {}) {
  return Object.assign(new Event('keydown', { bubbles: true, cancelable: true }), { key, ...init });
}

function click(el: TestElement) {
  return act(async () => { el.dispatchEvent(new Event('click', { bubbles: true, cancelable: true })); });
}

function createDock() {
  const { doc, render: renderUI } = launchDom();
  const launch = vi.fn();
  const secondaryClick = vi.fn();
  const render = (props: Partial<ActionDockProps> = {}) => renderUI(createElement(ActionDock, {
    summary: createElement('span', null, '摘要内容'),
    secondaryActions: createElement(Button, { variant: 'secondary', size: 'sm', onClick: secondaryClick }, '次级动作'),
    primary: { label: '开始施工', onClick: launch }, ...props,
  }));
  const root = () => collectElements(doc.body, el => el.className.split(/\s+/).includes('action-dock'))[0];
  const summary = () => collectElements(doc.body, el => el.className.split(/\s+/).includes('action-dock__summary'))[0];
  const secondary = () => collectElements(doc.body, el => el.className.split(/\s+/).includes('action-dock__secondary'))[0];
  const primary = () => collectElements(doc.body, el => el.className.split(/\s+/).includes('action-dock__primary'))[0];
  const panels = () => collectElements(doc.body, el => el.getAttribute('role') === 'dialog');
  return { doc, launch, secondaryClick, render, root, summary, secondary, primary, panels };
}

test('摘要、次级动作与唯一主操作分层渲染，让位后移除 data-primary', async () => {
  const ui = createDock();
  await ui.render();

  expect(ui.root().className).toContain('action-dock');
  expect(ui.summary().textContent).toBe('摘要内容');
  expect(ui.secondary().textContent).toBe('次级动作');
  const secondaryButton = collectElements(ui.secondary(), el => el.tagName === 'BUTTON')[0];
  expect(secondaryButton.getAttribute('data-primary')).toBeNull();

  const primaries = () => collectElements(ui.root(), el => el.getAttribute('data-primary') === 'true');
  expect(primaries()).toHaveLength(1);
  expect(primaries()[0] === ui.primary()).toBe(true);
  expect(ui.primary().textContent).toBe('开始施工');
  expect(ui.primary().getAttribute('aria-disabled')).toBeNull();
  expect(ui.primary().getAttribute('aria-haspopup')).toBeNull();
  expect(ui.primary().getAttribute('aria-expanded')).toBeNull();
  expect(ui.panels()).toHaveLength(0);

  await click(secondaryButton);
  expect(ui.secondaryClick).toHaveBeenCalledOnce();
  expect(ui.launch).not.toHaveBeenCalled();

  await ui.render({ yieldPrimary: true });
  expect(primaries()).toHaveLength(0);
  expect(ui.primary().getAttribute('data-primary')).toBeNull();
  await click(ui.primary());
  expect(ui.launch).toHaveBeenCalledOnce();
});

const REASONS: Array<[string, NonNullable<ReactNode>, string]> = [
  ['阻塞', '缺少 Git 仓库', '缺少 Git 仓库'],
  ['冷却', createElement('span', null, '服务商冷却中：还需 60 秒'), '服务商冷却中：还需 60 秒'],
];

test.each(REASONS)('%s原因弹层支持点击、键盘与重复收起，并保持 aria 关联', async (_kind, reason, text) => {
  const ui = createDock();
  await ui.render({ primary: { label: '开始施工', reason } });

  expect(ui.primary().getAttribute('aria-disabled')).toBe('true');
  expect(ui.primary().getAttribute('aria-haspopup')).toBe('dialog');
  expect(ui.primary().getAttribute('aria-expanded')).toBe('false');
  expect(ui.primary().getAttribute('aria-controls')).toBeNull();
  expect(ui.primary().getAttribute('aria-describedby')).toBeNull();
  expect(ui.panels()).toHaveLength(0);

  await click(ui.primary());
  const panel = ui.panels()[0];
  expect(panel).toBeTruthy();
  expect(panel.parentNode).toBe(ui.doc.body);
  expect(panel.className).toContain('action-dock__reason');
  expect(panel.getAttribute('id')).toBeTruthy();
  expect(panel.getAttribute('aria-label')).toBe('开始施工');
  expect(panel.textContent).toBe(text);
  const panelId = panel.getAttribute('id');
  expect(ui.primary().getAttribute('aria-expanded')).toBe('true');
  expect(ui.primary().getAttribute('aria-controls')).toBe(panelId);
  expect(ui.primary().getAttribute('aria-describedby')).toBe(panelId);
  expect(hasActiveOverlay()).toBe(true);

  await click(ui.primary());
  expect(ui.panels()).toHaveLength(0);
  expect(ui.primary().getAttribute('aria-expanded')).toBe('false');
  expect(ui.primary().getAttribute('aria-controls')).toBeNull();
  expect(ui.primary().getAttribute('aria-describedby')).toBeNull();
  expect(hasActiveOverlay()).toBe(false);

  for (const key of ['Enter', ' ']) {
    const composing = keydown(key, { isComposing: true });
    await act(async () => { ui.primary().dispatchEvent(composing); });
    expect(composing.defaultPrevented).toBe(false);
    expect(ui.panels()).toHaveLength(0);
  }

  const enter = keydown('Enter');
  await act(async () => { ui.primary().dispatchEvent(enter); });
  expect(enter.defaultPrevented).toBe(true);
  expect(ui.panels()).toHaveLength(1);
  expect(ui.primary().getAttribute('aria-expanded')).toBe('true');

  const other = ui.doc.createElement('button');
  ui.doc.body.appendChild(other);
  other.focus();
  const escape = keydown('Escape');
  await dispatch(ui.primary(), escape);
  expect(escape.defaultPrevented).toBe(true);
  expect(ui.panels()).toHaveLength(0);
  expect(ui.primary().getAttribute('aria-expanded')).toBe('false');
  expect(hasActiveOverlay()).toBe(false);
  expect(ui.doc.activeElement).toBe(ui.primary());

  const space = keydown(' ');
  await act(async () => { ui.primary().dispatchEvent(space); });
  expect(space.defaultPrevented).toBe(true);
  expect(ui.panels()).toHaveLength(1);
  expect(ui.primary().getAttribute('aria-expanded')).toBe('true');

  const escapeAgain = keydown('Escape');
  await dispatch(ui.primary(), escapeAgain);
  expect(ui.panels()).toHaveLength(0);
});

test('阻塞、冷却、忙碌下真实开始施工回调零调用，就绪时一次操作只触发一次', async () => {
  const ui = createDock();
  const launch = vi.fn();
  const withReason = (reason: ReactNode) => ({ label: '开始施工', reason, onClick: launch }) as unknown as Primary;

  await ui.render({ primary: { label: '开始施工', onClick: launch, disabled: true } });
  expect(ui.primary().hasAttribute('disabled')).toBe(true);
  expect(ui.primary().getAttribute('aria-busy')).toBe('true');
  await click(ui.primary());
  await act(async () => { (propsOf(ui.primary()).onClick as () => void)(); });
  expect(launch).not.toHaveBeenCalled();
  expect(ui.panels()).toHaveLength(0);

  await ui.render({ primary: withReason('缺少 Git 仓库') });
  await click(ui.primary());
  expect(ui.panels()).toHaveLength(1);
  expect(launch).not.toHaveBeenCalled();
  const enter = keydown('Enter');
  await act(async () => { ui.primary().dispatchEvent(enter); });
  expect(ui.panels()).toHaveLength(0);
  expect(launch).not.toHaveBeenCalled();
  await click(ui.primary());
  expect(ui.panels()).toHaveLength(1);
  await click(ui.primary());
  expect(ui.panels()).toHaveLength(0);
  expect(launch).not.toHaveBeenCalled();

  await ui.render({ primary: withReason('服务商冷却中，还需 60 秒') });
  await click(ui.primary());
  expect(ui.panels()[0].textContent).toContain('服务商冷却中');
  expect(launch).not.toHaveBeenCalled();
  await click(ui.primary());
  expect(ui.panels()).toHaveLength(0);
  expect(launch).not.toHaveBeenCalled();

  await ui.render({ primary: { label: '开始施工', onClick: launch } });
  expect(ui.primary().getAttribute('aria-disabled')).toBeNull();
  await click(ui.primary());
  expect(launch).toHaveBeenCalledOnce();
});

test('主操作让位时收起原因弹层且不再争取主操作', async () => {
  const ui = createDock();
  const launch = vi.fn();
  const reason = '等待确认层确认';
  await ui.render({ primary: { label: '开始施工', reason, onClick: launch } as unknown as Primary });
  await click(ui.primary());
  expect(ui.panels()).toHaveLength(1);
  expect(ui.primary().getAttribute('aria-expanded')).toBe('true');

  await ui.render({ primary: { label: '开始施工', reason, onClick: launch } as unknown as Primary, yieldPrimary: true, });
  expect(ui.panels()).toHaveLength(0);
  expect(ui.primary().getAttribute('data-primary')).toBeNull();
  expect(collectElements(ui.root(), el => el.getAttribute('data-primary') === 'true')).toHaveLength(0);
  expect(ui.primary().getAttribute('aria-expanded')).toBe('false');
  expect(hasActiveOverlay()).toBe(false);

  await click(ui.primary());
  await act(async () => { (propsOf(ui.primary()).onClick as () => void)(); });
  expect(ui.panels()).toHaveLength(0);
  expect(launch).not.toHaveBeenCalled();

  const readyLaunch = vi.fn();
  await ui.render({ primary: { label: '开始施工', onClick: readyLaunch }, yieldPrimary: true });
  expect(ui.primary().getAttribute('data-primary')).toBeNull();
  expect(ui.primary().getAttribute('aria-disabled')).toBeNull();
  expect(ui.primary().getAttribute('aria-expanded')).toBeNull();
  await click(ui.primary());
  expect(readyLaunch).toHaveBeenCalledOnce();
});

test('点击外部区域时关闭原因弹层以保持浮层互斥', async () => {
  const ui = createDock();
  await ui.render({ primary: { label: '开始施工', reason: '服务商冷却中' } });
  await click(ui.primary());
  expect(ui.panels()).toHaveLength(1);
  await act(async () => {
    document.body.dispatchEvent(new Event('pointerdown', { bubbles: true }));
  });
  expect(ui.panels()).toHaveLength(0);
  expect(ui.primary().getAttribute('aria-expanded')).toBe('false');
});

test('阻塞主按钮的 Enter 与 Space 对称切换原因弹层开闭', async () => {
  const ui = createDock();
  await ui.render({ primary: { label: '开始施工', reason: '缺少 Git 仓库' } });

  for (const key of ['Enter', ' ']) {
    const openEvent = keydown(key);
    await act(async () => { ui.primary().dispatchEvent(openEvent); });
    expect(openEvent.defaultPrevented).toBe(true);
    expect(ui.panels()).toHaveLength(1);
    expect(ui.primary().getAttribute('aria-expanded')).toBe('true');
    expect(hasActiveOverlay()).toBe(true);

    const closeEvent = keydown(key);
    await act(async () => { ui.primary().dispatchEvent(closeEvent); });
    expect(closeEvent.defaultPrevented).toBe(true);
    expect(ui.panels()).toHaveLength(0);
    expect(ui.primary().getAttribute('aria-expanded')).toBe('false');
    expect(ui.primary().getAttribute('aria-controls')).toBeNull();
    expect(ui.primary().getAttribute('aria-describedby')).toBeNull();
    expect(hasActiveOverlay()).toBe(false);
  }
});
