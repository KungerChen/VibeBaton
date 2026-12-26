import { act, createElement, StrictMode } from 'react';
import { describe, expect, test, vi } from 'vitest';
import { readStoredTheme, THEME_STORAGE_KEY, ThemeProvider, useTheme } from './index';
import { mount, unmountAll } from '../testSupport/reactDom';
import { MOTION_STORAGE_KEY, readMotionPreference, trustSystemAnimations, type MotionPreference } from '../lib/motion';

describe('theme preferences', () => {
  test('defaults to dark theme safely in non-browser/default contexts', () => {
    expect(THEME_STORAGE_KEY).toBe('vibebaton.theme');
    expect(readStoredTheme()).toBe('dark');
  });

  test('survives React StrictMode cleanup and remount across multiple toggles', async () => {
    let dataset: Record<string, string> = {};
    const flowClasses = new Set<string>(['react-flow', 'dark']);
    const flowEl = {
      classList: {
        remove: (...names: string[]) => names.forEach((n) => flowClasses.delete(n)),
        add: (...names: string[]) => names.forEach((n) => flowClasses.add(n)),
      },
    };
    let toggle!: () => void;
    let setMotion!: (next: MotionPreference) => void;
    let currentTheme = '';
    function Probe() {
      const ctx = useTheme();
      toggle = () => ctx.toggleTheme();
      setMotion = (next) => ctx.setMotionPreference(next);
      currentTheme = ctx.theme;
      return null;
    }

    try {
      await mount(createElement(StrictMode, null, createElement(ThemeProvider, null, createElement(Probe))), { setup: ({ doc, win }) => {
        ({ dataset } = doc.documentElement);
        Object.assign(doc, {
          visibilityState: 'visible', getElementById: () => null,
          querySelectorAll: (sel: string) => (sel === '.react-flow' ? [flowEl] : []),
        });
        Object.assign(win, { location: { search: '' }, matchMedia: () => ({ matches: true }) });
      } });
      expect(currentTheme).toBe('dark');
      expect(dataset.theme).toBe('dark');

      await act(async () => toggle());
      expect(currentTheme).toBe('light');
      expect(dataset.theme).toBe('light');
      expect(window.localStorage.getItem(THEME_STORAGE_KEY)).toBe('light');
      expect(flowClasses.has('light')).toBe(true);

      await act(async () => toggle());
      expect(currentTheme).toBe('dark');
      expect(dataset.theme).toBe('dark');
      expect(window.localStorage.getItem(THEME_STORAGE_KEY)).toBe('dark');
      expect(flowClasses.has('dark')).toBe(true);

      await act(async () => setMotion('full'));
      expect(window.localStorage.getItem(MOTION_STORAGE_KEY)).toBe('full');
      expect(dataset.motion).toBe('full');
      expect(readMotionPreference()).toBe('full');

      // Windows shows animations, so following the system means them, also when it is chosen again.
      await act(async () => trustSystemAnimations());
      for (const [choice, followed] of [['reduced', 'reduced'], ['system', 'full']] as const) {
        await act(async () => setMotion(choice));
        expect(dataset.motion).toBe(followed);
      }
    } finally {
      unmountAll();
      vi.unstubAllGlobals();
    }
  });
});
