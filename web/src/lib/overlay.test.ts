// 互斥槽保留原语义。子层按打开逆序关闭，返回 false 的层继续持有栈顶。
import { afterEach, expect, test, vi } from 'vitest';
import { TestDocument } from '../testSupport/reactDom';
import { clickedBackdrop, hasActiveOverlay, pressedAbove, openChildOverlay, closeActiveOverlay, closeAllOverlays, openExclusiveOverlay } from './overlay';

afterEach(closeAllOverlays);

test('each new overlay closes its predecessor once, and run history dismisses the last one', () => {
  const glossary = vi.fn(), settings = vi.fn(), term = vi.fn(), report = vi.fn();
  openExclusiveOverlay('glossary', glossary);
  openExclusiveOverlay('settings', settings);
  closeActiveOverlay('settings');
  expect(glossary).toHaveBeenCalledOnce();
  expect(settings).not.toHaveBeenCalled();
  openExclusiveOverlay('term', term);
  openExclusiveOverlay('report', report);
  closeAllOverlays();
  closeAllOverlays();
  for (const close of [glossary, settings, term, report]) expect(close).toHaveBeenCalledOnce();
});

test('refreshing the close callback for the same owner does not close it', () => {
  const first = vi.fn(), next = vi.fn();
  openExclusiveOverlay('settings', first);
  openExclusiveOverlay('settings', next);
  closeAllOverlays();
  expect(next).toHaveBeenCalledOnce();
  expect(first).not.toHaveBeenCalled();
});

afterEach(() => vi.unstubAllGlobals());

function setup() {
  const doc = new TestDocument();
  const win = Object.assign(new EventTarget(), { location: { hash: '#/run/a?location=report' } });
  vi.stubGlobal('document', doc);
  vi.stubGlobal('window', win);
  function escape(init = {}) {
    const event = Object.assign(new Event('keydown', { bubbles: true, cancelable: true }), { key: 'Escape', ...init });
    doc.body.dispatchEvent(event);
  }
  return { doc, win, escape };
}

test('从弹窗里按下、拖到外面松手不算点了遮罩', () => {
  const { doc } = setup();
  openExclusiveOverlay('host', vi.fn());
  const [dialog, text] = ['dialog', 'p'].map((tag) => doc.createElement(tag));
  doc.body.appendChild(dialog);
  dialog.appendChild(text);
  const clicked = (target: EventTarget) => clickedBackdrop({ target, currentTarget: dialog });
  for (const [pressed, closes] of [[text, false], [dialog, true]] as const) {
    pressed.dispatchEvent(new Event('pointerdown', { bubbles: true }));
    expect([clicked(dialog), clicked(text)]).toEqual([closes, false]);
  }
  // 提示浮在遮罩上、又不接鼠标时。
  pressedAbove();
  expect(clicked(dialog)).toBe(false);
});

test('点遮罩关闭的窗口都用 clickedBackdrop 判断', () => {
  const sources = import.meta.glob<string>(['../**/*.tsx', '!../**/*.test.tsx'], { query: '?raw', import: 'default', eager: true });
  const closing = Object.entries(sources).filter(([, source]) => /clickedBackdrop\(event\)|\.target === \w+\.currentTarget\) \w*[cC]lose\(/.test(source));
  expect(closing).toHaveLength(8);
  for (const [path, source] of closing) expect(source, path).toContain('clickedBackdrop(event)');
});

test('Escape 只关栈顶，忽略组合态、长按、控件消费与同次 cancel', async () => {
  const { doc, escape } = setup();
  const parent = vi.fn(), first = vi.fn(), last = vi.fn();
  openExclusiveOverlay('host', parent);
  openChildOverlay('menu', first);
  openChildOverlay('popover', last);
  for (const init of [{ isComposing: true }, { keyCode: 229 }, { repeat: true }]) escape(init);
  const consume = (event: Event) => event.preventDefault();
  doc.body.addEventListener('keydown', consume);
  escape();
  doc.body.removeEventListener('keydown', consume);
  expect(last).not.toHaveBeenCalled();
  escape();
  doc.body.dispatchEvent(new Event('cancel', { cancelable: true }));
  expect(last).toHaveBeenCalledOnce();
  expect(first).not.toHaveBeenCalled();
  await Promise.resolve();
  escape();
  expect(first).toHaveBeenCalledOnce();
  expect(parent).not.toHaveBeenCalled();
});

test('拒绝关闭期间原层仍在栈顶，互斥替换失败', () => {
  let locked = true;
  const close = vi.fn(() => {
    expect(hasActiveOverlay()).toBe(true);
    return !locked;
  });
  openExclusiveOverlay('gate', close);
  expect(openExclusiveOverlay('other', vi.fn())).toBe(false);
  expect(hasActiveOverlay()).toBe(true);
  locked = false;
  closeActiveOverlay();
  expect(close).toHaveBeenCalledTimes(2);
  expect(hasActiveOverlay()).toBe(false);
});

test('子层回焦触发器，触发器卸载则回焦原区域', async () => {
  const { doc, escape } = setup();
  const section = doc.createElement('section'), button = doc.createElement('button');
  doc.body.appendChild(section);
  section.appendChild(button);
  for (const removed of [false, true]) {
    button.focus();
    openChildOverlay('menu', vi.fn());
    doc.body.focus();
    if (removed) section.removeChild(button);
    escape();
    await Promise.resolve();
    const expected = removed ? section : button;
    expect(doc.activeElement).toBe(expected);
    expect(expected.isConnected).toBe(true);
    expect(expected.hasAttribute('hidden')).toBe(false);
  }
});

test('落点清除查询参数保留弹窗，切换路径仅关闭一次', () => {
  const { win } = setup();
  const close = vi.fn();
  openExclusiveOverlay('report', close);
  win.location.hash = '#/run/a';
  win.dispatchEvent(new Event('hashchange'));
  expect(close).not.toHaveBeenCalled();
  win.location.hash = '#/run/b';
  win.dispatchEvent(new Event('popstate'));
  win.dispatchEvent(new Event('hashchange'));
  expect(close).toHaveBeenCalledOnce();
});

test('互斥浮层先关闭子层栈，子层拒绝关闭时新互斥层不登记', () => {
  setup();
  let locked = true;
  const child = vi.fn(() => !locked);
  const settings = vi.fn();
  openChildOverlay('menu', child);
  expect(openExclusiveOverlay('settings', settings)).toBe(false);
  expect(child).toHaveBeenCalledOnce();
  expect(hasActiveOverlay()).toBe(true);
  locked = false;
  expect(openExclusiveOverlay('settings', settings)).toBe(true);
  expect(child).toHaveBeenCalledTimes(2);
  closeActiveOverlay();
  expect(settings).toHaveBeenCalledOnce();
  expect(hasActiveOverlay()).toBe(false);
});

test('closeAllOverlays 逆序关闭子层与互斥层，遇到拒绝时保留剩余栈', () => {
  setup();
  const closed: string[] = [];
  let locked = true;
  openExclusiveOverlay('host', () => { closed.push('host'); return true; });
  openChildOverlay('first', () => { closed.push('first'); return true; });
  openChildOverlay('last', () => { closed.push('last'); return !locked; });
  closeAllOverlays();
  expect(closed).toEqual(['last']);
  expect(hasActiveOverlay()).toBe(true);
  locked = false;
  closed.length = 0;
  closeAllOverlays();
  expect(closed).toEqual(['last', 'first', 'host']);
  expect(hasActiveOverlay()).toBe(false);
});

test('子层卸载只注销自身并回焦触发器，触发器隐藏时回焦原区域', async () => {
  const { doc, escape } = setup();
  const first = openChildOverlay('menu', vi.fn());
  const second = openChildOverlay('menu', vi.fn());
  first();
  expect(hasActiveOverlay()).toBe(true);
  second();
  expect(hasActiveOverlay()).toBe(false);
  await Promise.resolve();

  const section = doc.createElement('section');
  const button = doc.createElement('button');
  doc.body.appendChild(section);
  section.appendChild(button);
  button.focus();
  const stop = openChildOverlay('menu', vi.fn());
  doc.body.focus();
  stop();
  await Promise.resolve();
  expect(doc.activeElement).toBe(button);

  button.focus();
  openChildOverlay('menu', vi.fn());
  doc.body.focus();
  button.setAttribute('hidden', '');
  escape();
  await Promise.resolve();
  expect(doc.activeElement).toBe(section);
  expect(section.isConnected).toBe(true);
  expect(section.hasAttribute('hidden')).toBe(false);
  expect(hasActiveOverlay()).toBe(false);
});

test('路由切换关闭子层与互斥层，查询参数变化不关闭', () => {
  const { win } = setup();
  const report = vi.fn();
  const menu = vi.fn();
  openExclusiveOverlay('report', report);
  openChildOverlay('menu', menu);
  win.location.hash = '#/run/a?location=other';
  win.dispatchEvent(new Event('hashchange'));
  expect(menu).not.toHaveBeenCalled();
  expect(report).not.toHaveBeenCalled();
  win.location.hash = '#/run/b?location=report';
  win.dispatchEvent(new Event('popstate'));
  win.dispatchEvent(new Event('hashchange'));
  expect(menu).toHaveBeenCalledOnce();
  expect(report).toHaveBeenCalledOnce();
  expect(hasActiveOverlay()).toBe(false);
});

test('新互斥浮层替换带子层的互斥浮层时，被关闭的子层不回焦原触发器', async () => {
  const { doc } = setup();
  const childTrigger = doc.createElement('button');
  doc.body.appendChild(childTrigger);
  childTrigger.focus();
  const focusSpy = vi.spyOn(childTrigger, 'focus');

  const firstExclusive = vi.fn();
  const child = vi.fn();
  const nextExclusive = vi.fn();

  openExclusiveOverlay('first', firstExclusive);
  openChildOverlay('child', child);
  doc.body.focus();

  expect(openExclusiveOverlay('next', nextExclusive)).toBe(true);
  expect(child).toHaveBeenCalledOnce();
  expect(firstExclusive).toHaveBeenCalledOnce();

  await Promise.resolve();
  expect(focusSpy).not.toHaveBeenCalled();
  expect(doc.activeElement).toBe(doc.body);
});
