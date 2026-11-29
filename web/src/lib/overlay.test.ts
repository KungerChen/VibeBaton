import { afterEach, expect, test, vi } from 'vitest';
import { closeActiveOverlay, closeAllOverlays, openExclusiveOverlay } from './overlay';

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
