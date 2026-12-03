import { createRevealOverlay, supportsSvgClipPath, topModalDialog } from './domSnapshot';
import { computeLiquidFrame } from './liquidGeometry';
import type {
  LiquidAudioAdapter,
  LiquidDirection,
  LiquidFrame,
  LiquidOrigin,
  LiquidRevealOptions,
  LiquidStage,
  LiquidTheme,
  LiquidThemeController,
} from './types';

import { deviceReducesMotion } from '../lib/motion';

const DEFAULT_DURATION_MS = 1150;

let nextInstanceSeq = 0;

function prefersReducedMotion(): boolean {
  if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return false;
  try {
    return window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  } catch {
    return false;
  }
}

function resolveOriginCoords(origin: LiquidOrigin, width: number, height: number): { x: number; y: number } {
  const fallback = { x: Math.max(0, width - 140), y: 26 };
  if (!origin) return fallback;

  if (typeof origin === 'function') {
    const coords = origin();
    return coords ?? fallback;
  }

  if (typeof HTMLElement !== 'undefined' && origin instanceof HTMLElement) {
    const rect = origin.getBoundingClientRect();
    if (rect.width === 0 && rect.height === 0) return fallback;
    return {
      x: rect.left + rect.width / 2,
      y: Math.min(height - 2, rect.bottom - 2),
    };
  }

  if (typeof origin === 'object' && 'x' in origin && 'y' in origin) {
    return { x: origin.x, y: origin.y };
  }

  return fallback;
}

export function supportsViewTransition(): boolean {
  return typeof globalThis.document?.startViewTransition === 'function'
    && globalThis.CSS?.supports?.('clip-path', 'path("M 0 0 Z")') === true;
}

interface Reveal {
  theme: LiquidTheme;
  direction: LiquidDirection;
  committed: boolean;
  completed: boolean;
  destroy(): void;
}

/** The audio engine exposes this reset hook; the adapter interface keeps it optional. */
type StageResetAudio = LiquidAudioAdapter & { beginTransition?(): void };

export function createLiquidThemeController(options: LiquidRevealOptions): LiquidThemeController {
  const durationMs = Math.max(200, options.durationMs ?? DEFAULT_DURATION_MS);
  let active: Reveal | null = null;
  let rafId: number | null = null;
  let disposed = false;

  function cleanup() {
    const current = active;
    if (!current) return;
    active = null;
    if (rafId !== null) {
      cancelAnimationFrame(rafId);
      rafId = null;
    }
    window.removeEventListener('resize', commitAndInterrupt);
    document.removeEventListener('visibilitychange', handleVisibilityChange);
    current.destroy();
  }

  function commit(reveal: Reveal) {
    if (reveal.committed) return;
    reveal.committed = true;
    options.onCommitTheme(reveal.theme);
  }

  function interrupt(commitTarget = false) {
    const reveal = active;
    if (!reveal) return;
    cleanup();
    if (!reveal.completed) options.audio?.onInterrupt();
    if (commitTarget) commit(reveal);
  }

  function commitAndInterrupt() {
    interrupt(true);
  }

  function handleVisibilityChange() {
    if (document.visibilityState === 'hidden') commitAndInterrupt();
  }

  function trigger(currentTheme: LiquidTheme, nextTheme: LiquidTheme, origin?: LiquidOrigin) {
    if (disposed || currentTheme === nextTheme) return;
    interrupt();
    // A standalone trigger starts a fresh transition, so earlier stage cues may play again.
    (options.audio as StageResetAudio | null | undefined)?.beginTransition?.();

    const direction: LiquidDirection = nextTheme === 'dark' ? 'to-dark' : 'to-light';
    if (deviceReducesMotion() || (options.respectReducedMotion !== false && prefersReducedMotion())) {
      void options.audio?.unlock();
      options.onCommitTheme(nextTheme);
      options.audio?.playReducedMotionCue(direction);
      return;
    }
    if (typeof document === 'undefined' || typeof requestAnimationFrame !== 'function') {
      options.onCommitTheme(nextTheme);
      return;
    }

    const width = window.innerWidth || document.documentElement.clientWidth || 1280;
    const height = window.innerHeight || document.documentElement.clientHeight || 720;
    const { x, y } = resolveOriginCoords(origin, width, height);
    const initialFrame = computeLiquidFrame(x, y, width, height, 0);
    const reveal: Reveal = { theme: nextTheme, direction, committed: false, completed: false, destroy() {} };

    function activate() {
      active = reveal;
      void options.audio?.unlock();
      window.addEventListener('resize', commitAndInterrupt, { passive: true });
      document.addEventListener('visibilitychange', handleVisibilityChange);
    }

    function animate(paint: (frame: LiquidFrame) => void, native: boolean) {
      let start: number | undefined;
      let lastStage: LiquidStage | undefined;
      const step = (now: number) => {
        if (active !== reveal) return;
        start ??= now;
        const progress = Math.min(1, Math.max(0, (now - start) / durationMs));
        const frame = computeLiquidFrame(x, y, width, height, progress);
        paint(frame);

        if (frame.stage !== lastStage) {
          lastStage = frame.stage;
          options.audio?.onStage(frame.stage, reveal.direction, progress);
        }
        if (frame.stage === 'rise') options.audio?.onProgress(progress, reveal.direction);
        if (progress < 1) {
          rafId = requestAnimationFrame(step);
          return;
        }

        reveal.completed = true;
        options.audio?.onComplete(reveal.direction);
        commit(reveal);
        if (active !== reveal) return;
        // Keep the fully revealed view through a paint. The DOM clone also covers React's commit.
        rafId = native ? requestAnimationFrame(cleanup) : requestAnimationFrame(() => {
          rafId = requestAnimationFrame(cleanup);
        });
      };
      rafId = requestAnimationFrame(step);
    }

    if (options.preferViewTransition !== false && supportsViewTransition()) {
      const root = document.documentElement;
      const paint = (frame: LiquidFrame) => root.style.setProperty(
        '--liquid-clip-path', frame.progress >= 1 ? 'none' : `path("${frame.clipPathD}")`,
      );
      root.dataset.liquidVt = 'true';
      root.style.setProperty('--liquid-duration', `${durationMs}ms`);
      paint(initialFrame);

      let transition: ViewTransition | undefined;
      reveal.destroy = () => {
        transition?.skipTransition?.();
        delete root.dataset.liquidVt;
        root.style.removeProperty('--liquid-clip-path');
        root.style.removeProperty('--liquid-duration');
      };
      activate();
      try {
        transition = document.startViewTransition(() => {
          if (active === reveal) commit(reveal);
        });
      } catch {
        commitAndInterrupt();
        return;
      }
      void transition.updateCallbackDone.catch(() => {});
      void transition.finished.catch(() => {});
      void transition.ready.then(() => {
        if (active === reveal) animate(paint, true);
      }, () => {
        if (active === reveal) commitAndInterrupt();
      });
      return;
    }

    const sourceRoot = options.getSourceRoot?.() ?? document.getElementById('root') ?? document.body;
    const mountTarget = options.getMountTarget?.() ?? topModalDialog() ?? document.body;
    if (!sourceRoot || !mountTarget || !supportsSvgClipPath()) {
      options.onCommitTheme(nextTheme);
      return;
    }

    const clipId = `vibebaton-liquid-clip-${++nextInstanceSeq}`;
    const overlay = createRevealOverlay(sourceRoot, mountTarget, nextTheme, clipId, options.prepareClone);
    const paint = (frame: LiquidFrame) => {
      overlay.clipPathEl.setAttribute('d', frame.clipPathD);
      overlay.rimPathEl.setAttribute('d', frame.rimPathD);
    };
    reveal.destroy = overlay.destroy;
    paint(initialFrame);
    activate();
    animate(paint, false);
  }

  return {
    trigger,
    interrupt,
    isAnimating: () => active !== null,
    dispose: () => {
      disposed = true;
      interrupt();
      options.audio?.dispose();
    },
  };
}
