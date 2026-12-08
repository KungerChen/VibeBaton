import { act, createElement } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, assert, describe, expect, test, vi } from 'vitest';
import { I18nProvider } from '../i18n';
import { MESSAGES } from '../i18n/messages';
import { collectElements, TestDocument, type TestElement } from '../testSupport/reactDom';
import { QuickStartModal, type QuickStartStepId } from './QuickStartModal';

const en = MESSAGES.en;
let root: Root | undefined;

afterEach(() => {
  act(() => root?.unmount());
  root = undefined;
  vi.unstubAllGlobals();
});

async function mount() {
  const onStartTour = vi.fn();
  const doc = new TestDocument();
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  vi.stubGlobal('document', doc);
  vi.stubGlobal('window', { ...doc.defaultView, localStorage: { getItem: () => 'en' } });
  const container = doc.createElement('div');
  doc.body.appendChild(container);
  const testRoot = createRoot(container as unknown as HTMLElement);
  root = testRoot;
  await act(async () => {
    testRoot.render(createElement(I18nProvider, null, createElement(QuickStartModal, {
      open: true,
      onClose: vi.fn(),
      completedSteps: new Set<QuickStartStepId>(),
      dontShowAgain: false,
      onDontShowAgainChange: vi.fn(),
      onTryStarter: vi.fn(),
      onWatchReplay: vi.fn(),
      onInspectWorker: vi.fn(),
      onStartTour,
    })));
  });
  const [dialog] = collectElements(container, (el) => el.tagName === 'DIALOG');
  assert(dialog);
  return { dialog, onStartTour };
}

const tourButtons = (dialog: TestElement) =>
  collectElements(dialog, (el) => el.tagName === 'BUTTON' && el.textContent === en.tour.startTourButton);

describe('QuickStartModal', () => {
  test('shows the subtitle before the tour banner', async () => {
    const { dialog } = await mount();
    const text = dialog.textContent;
    expect(text.indexOf(en.quickStart.subtitle)).toBeGreaterThanOrEqual(0);
    expect(text.indexOf(en.quickStart.subtitle)).toBeLessThan(text.indexOf(en.tour.startTourBanner));
  });

  test('the replay card shows only its own description', async () => {
    const { dialog } = await mount();
    const [replayCard] = collectElements(dialog, (el) =>
      el.tagName === 'BUTTON' && el.textContent.includes(en.quickStart.steps.watchReplayTitle));
    assert(replayCard);
    expect(replayCard.textContent).toBe(`2${en.quickStart.steps.watchReplayTitle}${en.quickStart.steps.watchReplayDesc}`);
  });

  test('offers a single tour button on every tab', async () => {
    const { dialog, onStartTour } = await mount();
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
