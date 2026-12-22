import { act, createElement } from 'react';
import { afterEach, assert, describe, expect, test, vi } from 'vitest';
import { I18nProvider } from '../i18n';
import { MESSAGES } from '../i18n/messages';
import { collectElements, mount, unmountAll, type TestElement } from '../testSupport/reactDom';
import { QuickStartModal, type QuickStartStepId } from './QuickStartModal';

const en = MESSAGES.en;

afterEach(() => {
  unmountAll();
  vi.unstubAllGlobals();
});

async function mountQuickStart() {
  const onStartTour = vi.fn();
  const { container } = await mount(createElement(I18nProvider, null, createElement(QuickStartModal, {
    open: true,
    onClose: vi.fn(),
    completedSteps: new Set<QuickStartStepId>(),
    dontShowAgain: false,
    onDontShowAgainChange: vi.fn(),
    onTryStarter: vi.fn(),
    onWatchReplay: vi.fn(),
    onInspectWorker: vi.fn(),
    onStartTour,
  })), { locale: 'en' });
  const [dialog] = collectElements(container, (el) => el.tagName === 'DIALOG');
  assert(dialog);
  return { dialog, onStartTour };
}

const tourButtons = (dialog: TestElement) =>
  collectElements(dialog, (el) => el.tagName === 'BUTTON' && el.textContent === en.tour.startTourButton);

describe('QuickStartModal', () => {
  test('shows the subtitle before the tour banner', async () => {
    const { dialog } = await mountQuickStart();
    const text = dialog.textContent;
    expect(text.indexOf(en.quickStart.subtitle)).toBeGreaterThanOrEqual(0);
    expect(text.indexOf(en.quickStart.subtitle)).toBeLessThan(text.indexOf(en.tour.startTourBanner));
  });

  test('the replay card shows only its own description', async () => {
    const { dialog } = await mountQuickStart();
    const [replayCard] = collectElements(dialog, (el) =>
      el.tagName === 'BUTTON' && el.textContent.includes(en.quickStart.steps.watchReplayTitle));
    assert(replayCard);
    expect(replayCard.textContent).toBe(`2${en.quickStart.steps.watchReplayTitle}${en.quickStart.steps.watchReplayDesc}`);
  });

  test('offers a single tour button on every tab', async () => {
    const { dialog, onStartTour } = await mountQuickStart();
    expect(tourButtons(dialog)).toHaveLength(1);
    const [tutorialTab] = collectElements(dialog, (el) =>
      el.getAttribute('role') === 'tab' && el.textContent === en.quickStart.tabTutorial);
    assert(tutorialTab);
    await act(async () => { tutorialTab.dispatchEvent(new Event('click', { bubbles: true, cancelable: true })); });
    expect(tutorialTab.getAttribute('aria-selected')).toBe('true');
    const buttons = tourButtons(dialog);
    expect(buttons).toHaveLength(1);
    await act(async () => { buttons[0]!.dispatchEvent(new Event('click', { bubbles: true, cancelable: true })); });
    expect(onStartTour).toHaveBeenCalledTimes(1);
  });
});
