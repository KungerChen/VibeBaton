import { afterEach, describe, expect, test, vi } from 'vitest';
import { createLiquidThemeController } from './LiquidThemeEngine';
import { FakeHTMLDialogElement, makeAudioSpy, restoreMockDom, setupMockDom } from '../testSupport/liquidDom';


afterEach(restoreMockDom);

describe('createLiquidThemeController', () => {
  test('respects prefers-reduced-motion by committing immediately without rAF or overlay', () => {
    const env = setupMockDom({ reducedMotion: true, svgClipSupported: true });
    const audio = makeAudioSpy();
    const committed: string[] = [];

    const controller = createLiquidThemeController({
      durationMs: 1000,
      audio,
      onCommitTheme: (next) => committed.push(next),
    });

    controller.trigger('dark', 'light', { x: 1100, y: 24 });

    expect(committed).toEqual(['light']);
    expect(controller.isAnimating()).toBe(false);
    expect(env.rafQueue.size).toBe(0);
    expect(env.body.children).toHaveLength(1);
    expect(audio.reducedCueCount).toBe(1);
    expect(audio.completeCount).toBe(0);
  });

  test('signals a fresh transition to the audio adapter on every standalone trigger', () => {
    setupMockDom({ reducedMotion: true, svgClipSupported: true });
    const beginTransition = vi.fn();
    const audio = { ...makeAudioSpy(), beginTransition };
    const controller = createLiquidThemeController({
      durationMs: 1000,
      audio,
      onCommitTheme: () => {},
    });

    controller.trigger('dark', 'light', { x: 1100, y: 24 });
    expect(beginTransition).toHaveBeenCalledTimes(1);

    // A no-op trigger must not reset the stages of a transition that is already running.
    controller.trigger('light', 'light');
    expect(beginTransition).toHaveBeenCalledTimes(1);

    controller.trigger('light', 'dark', { x: 1100, y: 24 });
    expect(beginTransition).toHaveBeenCalledTimes(2);
    controller.dispose();
  });

  test('allows explicit opt-out via respectReducedMotion: false for previewing', () => {
    const env = setupMockDom({ reducedMotion: true, svgClipSupported: true });
    const audio = makeAudioSpy();
    const committed: string[] = [];

    const controller = createLiquidThemeController({
      durationMs: 1000,
      respectReducedMotion: false,
      audio,
      onCommitTheme: (next) => committed.push(next),
    });

    controller.trigger('dark', 'light', { x: 1100, y: 24 });

    expect(controller.isAnimating()).toBe(true);
    expect(committed).toEqual([]);
    expect(env.body.children).toHaveLength(3);
    expect(audio.reducedCueCount).toBe(0);
    controller.dispose();
  });

  test('falls back cleanly when SVG clipPath is unsupported', () => {
    const env = setupMockDom({ reducedMotion: false, svgClipSupported: false });
    const audio = makeAudioSpy();
    const committed: string[] = [];

    const controller = createLiquidThemeController({
      durationMs: 1000,
      audio,
      onCommitTheme: (next) => committed.push(next),
    });

    controller.trigger('dark', 'light');

    expect(committed).toEqual(['light']);
    expect(controller.isAnimating()).toBe(false);
    expect(env.rafQueue.size).toBe(0);
    expect(env.body.children).toHaveLength(1);
  });

  test('runs full 4-stage SVG clipPath animation lifecycle and cleans up overlay', () => {
    const env = setupMockDom({ reducedMotion: false, svgClipSupported: true });
    const audio = makeAudioSpy();
    const committed: string[] = [];

    const controller = createLiquidThemeController({
      durationMs: 1000,
      respectReducedMotion: false,
      audio,
      onCommitTheme: (next) => committed.push(next),
    });

    controller.trigger('dark', 'light', { x: 1120, y: 28 });

    expect(controller.isAnimating()).toBe(true);
    expect(env.body.children).toHaveLength(3); // root + overlay + svg

    const overlay = env.body.children[1];
    const svg = env.body.children[2];
    expect(overlay.dataset.liquidRevealOverlay).toBe('true');
    expect(overlay.dataset.theme).toBe('light');
    expect(overlay.getAttribute('aria-hidden')).toBe('true');
    expect(overlay.inert).toBe(true);
    expect(overlay.tabIndex).toBe(-1);

    const cloneFrame = overlay.children[0];
    const cloneRoot = cloneFrame.children[0];
    expect(cloneRoot.style.width).toBe('100%');
    expect(cloneRoot.style.height).toBe('100%');
    expect(cloneRoot.getAttribute('id')).not.toBe('root');
    expect(cloneRoot.children[0].scrollTop).toBe(120);
    expect(cloneRoot.children[1].getAttribute('for')).toBe(cloneRoot.children[0].getAttribute('id'));
    expect(cloneRoot.children[0].getAttribute('clip-path')).toBe(
      `url(#${cloneRoot.children[0].getAttribute('id')})`,
    );

    const defs = svg.children[0];
    const clipPath = defs.children[0];
    const clipPathEl = clipPath.children[0];
    expect(svg.dataset.liquidRevealSvg).toBe('true');
    expect(clipPath.getAttribute('clipPathUnits')).toBe('userSpaceOnUse');

    const initialD = clipPathEl.getAttribute('d');
    expect(initialD?.startsWith('M ')).toBe(true);

    // Step across pour -> splash -> rise -> complete timestamps.
    env.flushFrame(1000); // startTimestamp = 1000, progress = 0 (pour stage enters)
    env.flushFrame(1100); // progress = 0.10 (active pour column)
    const pourD = clipPathEl.getAttribute('d');
    expect(pourD?.startsWith('M ')).toBe(true);
    expect(pourD).not.toBe(initialD);

    env.flushFrame(1270); // progress = 0.27 (splash)
    env.flushFrame(1600); // progress = 0.60 (rise)
    const midD = clipPathEl.getAttribute('d');
    expect(midD?.startsWith('M')).toBe(true);
    expect(midD).not.toBe(pourD);
    expect(committed).toEqual([]);

    env.flushFrame(2000); // progress = 1.00 (complete + commit, keeps overlay 1 frame)
    expect(audio.stages).toEqual(['pour', 'splash', 'rise', 'complete']);
    expect(audio.progressCalls).toBe(1);
    expect(audio.completeCount).toBe(1);
    expect(audio.interruptCount).toBe(0);
    expect(committed).toEqual(['light']);
    expect(env.rafQueue.size).toBe(1); // postCommit cleanup rAF #1

    env.flushFrame(2016); // frame #1: overlay remains mounted covering React commit
    expect(controller.isAnimating()).toBe(true);
    expect(env.rafQueue.size).toBe(1); // postCommit cleanup rAF #2

    env.flushFrame(2032); // frame #2: post-commit paint settled -> overlay removed
    expect(controller.isAnimating()).toBe(false);
    expect(env.body.children).toHaveLength(1);
  });

  test('mounts inside an open modal dialog and pins its clone above a redrawn backdrop', () => {
    const env = setupMockDom({ reducedMotion: false, svgClipSupported: true });
    const dialog = env.openModal();
    const controller = createLiquidThemeController({
      durationMs: 1000,
      respectReducedMotion: false,
      onCommitTheme: () => {},
    });

    controller.trigger('dark', 'light', { x: 400, y: 200 });

    // The top layer would hide anything mounted on body, so the overlay and the svg go inside the dialog.
    expect(env.body.children).toHaveLength(1);
    const [overlay, svg] = dialog.children;
    expect(overlay.dataset.liquidRevealOverlay).toBe('true');
    expect(svg.dataset.liquidRevealSvg).toBe('true');
    expect(svg.style.cssText).toContain('background: transparent');

    const [, backdrop, clonedDialog] = overlay.children;
    expect(clonedDialog).toBeInstanceOf(FakeHTMLDialogElement);
    expect(backdrop.style.cssText).toContain('background: var(--backdrop)');
    expect(clonedDialog.style.cssText).toContain('position: fixed');
    expect(clonedDialog.style.cssText).toContain('width: 1280px');
    controller.dispose();
  });

  test('interrupts cleanly on visibility hide without firing false completion audio', () => {
    const env = setupMockDom({ reducedMotion: false, svgClipSupported: true });
    const audio = makeAudioSpy();
    const committed: string[] = [];

    const controller = createLiquidThemeController({
      durationMs: 1000,
      audio,
      onCommitTheme: (next) => committed.push(next),
    });

    controller.trigger('light', 'dark', { x: 1080, y: 24 });
    env.flushFrame(100); // pour
    env.flushFrame(600); // rise

    expect(controller.isAnimating()).toBe(true);
    env.emitVisibilityHidden();

    expect(controller.isAnimating()).toBe(false);
    expect(env.rafQueue.size).toBe(0);
    expect(env.body.children).toHaveLength(1);
    expect(audio.interruptCount).toBe(1);
    expect(audio.completeCount).toBe(0);
    expect(committed).toEqual(['dark']);

    controller.dispose();
    expect(audio.dispose).toHaveBeenCalledTimes(1);
  });

  test('cancels in-flight transition without completion chime on interrupt(false) or rapid re-trigger', () => {
    const env = setupMockDom({ reducedMotion: false, svgClipSupported: true });
    const audio = makeAudioSpy();
    const committed: string[] = [];

    const controller = createLiquidThemeController({
      durationMs: 1000,
      audio,
      onCommitTheme: (next) => committed.push(next),
    });

    controller.trigger('dark', 'light', { x: 1080, y: 24 });
    env.flushFrame(100);
    env.flushFrame(500);

    // Rapid re-trigger mid-flight cancels prior transition without false completion sound.
    controller.trigger('light', 'dark', { x: 1080, y: 24 });
    expect(audio.interruptCount).toBe(1);
    expect(audio.completeCount).toBe(0);
    expect(committed).toEqual([]);
    expect(env.body.children).toHaveLength(3);

    controller.interrupt(false);
    expect(controller.isAnimating()).toBe(false);
    expect(env.rafQueue.size).toBe(0);
    expect(env.body.children).toHaveLength(1);
    expect(audio.interruptCount).toBe(2);
    expect(audio.completeCount).toBe(0);
  });
});
