import { afterEach, expect, test, vi } from 'vitest';
import { FakeHTMLDialogElement, makeAudioSpy, restoreMockDom, setupMockDom } from '../testSupport/liquidDom';
import { createLiquidThemeController } from './LiquidThemeEngine';

afterEach(restoreMockDom);

test('keeps the old viewport visible and clips only the new native snapshot', async () => {
  const { readFileSync } = await vi.importActual<{ readFileSync(path: URL, encoding: 'utf8'): string }>('node:fs');
  const css = readFileSync(new URL('../index.css', import.meta.url), 'utf8');
  const selector = "html\\[data-liquid-vt='true'\\]::view-transition-";
  expect(css).toMatch(new RegExp(selector + 'old\\(root\\)\\s*\\{[^}]*z-index:\\s*1'));
  expect(css).toMatch(new RegExp(selector + 'new\\(root\\)\\s*\\{[^}]*z-index:\\s*2;[^}]*clip-path:\\s*var\\(--liquid-clip-path'));
  expect(css).toMatch(new RegExp(selector + 'group\\(root\\)\\s*\\{[^}]*animation-duration:\\s*0s'));
  expect(css).toMatch(new RegExp(selector + 'image-pair\\(root\\)\\s*\\{[^}]*isolation:\\s*auto'));
  expect(css).toMatch(new RegExp(selector + 'old\\(root\\),\\s*' + selector
    + 'new\\(root\\)\\s*\\{[^}]*mix-blend-mode:\\s*normal'));
  expect(css).toMatch(/animation:\s*liquid-vt-hold[^;]*\+\s*2000ms/);
});

test.each([false, true])('animates the native snapshot in both directions, with modal open %s', async (modalOpen) => {
  const env = setupMockDom({ reducedMotion: false, svgClipSupported: false });
  if (modalOpen) env.openModal();
  globalThis.CSS.supports = vi.fn(() => true);
  let update!: () => void;
  const skip = vi.fn();
  const start = vi.fn((callback: () => void) => {
    update = callback;
    return { ready: Promise.resolve(), finished: new Promise<void>(() => {}), skipTransition: skip,
      updateCallbackDone: Promise.resolve(), types: new Set<string>() };
  });
  env.mockDocument.startViewTransition = start;
  const audio = makeAudioSpy();
  const commit = vi.fn();
  const controller = createLiquidThemeController({ durationMs: 1000, preferViewTransition: true, onCommitTheme: commit, audio });
  const clip = () => env.html.style.getPropertyValue('--liquid-clip-path');

  for (const [current, next] of [['light', 'dark'], ['dark', 'light']] as const) {
    commit.mockClear();
    controller.trigger(current, next, { x: 400, y: 200 });
    expect(env.html.dataset.liquidVt).toBe('true');
    expect(env.html.style.getPropertyValue('--liquid-duration')).toBe('1000ms');
    expect(clip()).toMatch(/^path\("/);
    const initial = clip();
    expect(commit).not.toHaveBeenCalled();
    update();
    expect(commit).toHaveBeenCalledExactlyOnceWith(next);
    await Promise.resolve();
    env.flushFrame(1000);
    env.flushFrame(1450);
    expect(clip()).not.toBe(initial);
    expect(env.body.querySelectorAll('*').some((node) => node.dataset.liquidRevealOverlay)).toBe(false);
    env.flushFrame(2000);
    expect(clip()).toBe('none');
    expect(audio.onComplete).toHaveBeenLastCalledWith(next === 'dark' ? 'to-dark' : 'to-light');
    env.flushFrame(2016);
    expect(controller.isAnimating()).toBe(false);
    expect(env.html.dataset.liquidVt).toBeUndefined();
    expect(clip()).toBe('');
    expect(env.html.style.getPropertyValue('--liquid-duration')).toBe('');
    expect(env.body.querySelectorAll('*').some((node) => node.dataset.liquidRevealSvg)).toBe(false);
  }
  expect(start).toHaveBeenCalledTimes(2);
  expect(skip).toHaveBeenCalledTimes(2);
});

test('interruption drops native styles and prevents a queued theme callback from overwriting the next request', async () => {
  const env = setupMockDom({ reducedMotion: false, svgClipSupported: true });
  const updates: (() => void)[] = [];
  const skips = vi.fn();
  const advance: (() => void)[] = [];
  env.mockDocument.startViewTransition = (update) => {
    updates.push(update);
    return { ready: new Promise<void>((resolve) => advance.push(resolve)), finished: Promise.resolve(),
      skipTransition: skips, updateCallbackDone: Promise.resolve(), types: new Set<string>() };
  };
  const commit = vi.fn();
  const audio = makeAudioSpy();
  const controller = createLiquidThemeController({ onCommitTheme: commit, audio });
  controller.trigger('light', 'dark');
  controller.interrupt(false);
  updates[0]?.();
  advance[0]?.();
  await Promise.resolve();
  expect(skips).toHaveBeenCalledOnce();
  expect(commit).not.toHaveBeenCalled();
  expect(audio.onInterrupt).toHaveBeenCalledOnce();
  expect(env.html.dataset.liquidVt).toBeUndefined();
  expect(env.html.style.getPropertyValue('--liquid-duration')).toBe('');
  expect(env.html.style.getPropertyValue('--liquid-clip-path')).toBe('');
  expect(env.rafQueue.size).toBe(0);
});

test('fallback places a nested modal and backdrop above the entire cloned workbench, at viewport coordinates', () => {
  const env = setupMockDom({ reducedMotion: false, svgClipSupported: true });
  const dialog = env.openModal();
  const topbar = env.mockDocument.createElement('header');
  topbar.style.cssText = 'position: fixed; z-index: 999';
  const inner = env.mockDocument.createElement('section');
  env.root.append(topbar, inner);
  inner.append(dialog);
  dialog.getBoundingClientRect = () => ({ left: 120, top: 85, right: 800, bottom: 635, width: 680, height: 550 });
  const controller = createLiquidThemeController({ preferViewTransition: false, onCommitTheme: vi.fn(), durationMs: 1000 });
  controller.trigger('light', 'dark');

  const overlay = dialog.children[0];
  const [viewport, backdrop, clone] = overlay.children;
  expect(viewport.querySelectorAll('*').map((node) => node.tagName)).toContain('header');
  expect(viewport.querySelectorAll('*').map((node) => node.tagName)).not.toContain('dialog');
  expect(backdrop.parentNode).toBe(overlay);
  expect(clone.parentNode).toBe(overlay);
  expect(overlay.style.cssText).not.toContain('contain:');
  expect(overlay.style.cssText).toContain('transform: translateZ(0)');
  expect(clone).toBeInstanceOf(FakeHTMLDialogElement);
  expect(backdrop.style.cssText).toMatch(/z-index:\s*2147483638/);
  expect(clone.style.cssText).toMatch(/z-index:\s*2147483639/);
  for (const rule of ['left: 120px', 'top: 85px', 'width: 680px', 'height: 550px', 'transform: none']) {
    expect(clone.style.cssText).toContain(rule);
  }

  for (const time of [0, 450, 1000, 1016, 1032]) env.flushFrame(time);
  expect(dialog.children).toHaveLength(0);
  expect(controller.isAnimating()).toBe(false);
});

test('data-motion="full" runs the liquid transition even when the browser reports prefers-reduced-motion: reduce', () => {
  const env = setupMockDom({ reducedMotion: true, svgClipSupported: true });
  const commit = vi.fn();
  const audio = makeAudioSpy();
  const controller = createLiquidThemeController({ respectReducedMotion: true, onCommitTheme: commit, audio, durationMs: 1000 });

  env.html.dataset.motion = 'full';
  controller.trigger('dark', 'light', { x: 400, y: 200 });
  expect(controller.isAnimating()).toBe(true);
  expect(commit).not.toHaveBeenCalled();
  expect(env.body.querySelectorAll('*').some((node) => node.dataset.liquidRevealOverlay === 'true')).toBe(true);

  for (const time of [0, 450, 1000, 1016, 1032]) env.flushFrame(time);
  expect(commit).toHaveBeenCalledExactlyOnceWith('light');
  expect(controller.isAnimating()).toBe(false);

  commit.mockClear();
  env.html.dataset.motion = 'reduced';
  controller.trigger('light', 'dark', { x: 400, y: 200 });
  expect(controller.isAnimating()).toBe(false);
  expect(commit).toHaveBeenCalledExactlyOnceWith('dark');
});
