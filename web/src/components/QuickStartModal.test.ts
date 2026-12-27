import { act, createElement } from 'react';
import { afterEach, assert, describe, expect, test, vi } from 'vitest';
import { I18nProvider } from '../i18n';
import { MESSAGES } from '../i18n/messages';
import { collectElements, mount, propsOf, unmountAll, type MountOptions, type TestElement } from '../testSupport/reactDom';
import { QuickStartModal, type QuickStartStepId } from './QuickStartModal';
import { startsDrag } from './tutorial/TutorialPager';

const en = MESSAGES.en;

// The real carousel measures layout. This stand-in only turns pages and reports them.
const embla = vi.hoisted(() => {
  let view: TestElement;
  let page = 0;
  let loop = false;
  const listeners: Record<string, () => void> = {};
  const track = () => view.childNodes[0] as TestElement;
  const api: Record<string, unknown> & { scrollTo: ReturnType<typeof vi.fn> } = {
    on: (type: string, run: () => void) => { listeners[type] = run; return api; },
    off: () => api,
    scrollTo: vi.fn((next: number, _jump?: boolean) => { page = loop ? (next + 3) % 3 : Math.max(0, Math.min(2, next)); listeners.select(); }),
    scrollNext: (jump?: boolean) => api.scrollTo(page + 1, jump),
    scrollPrev: (jump?: boolean) => api.scrollTo(page - 1, jump),
    selectedScrollSnap: () => page,
    containerNode: track,
    slideNodes: () => track().childNodes,
  };
  const attach = (node: TestElement | null) => { if (node) { view = node; page = 0; } };
  return { api, attach, listeners, take: (options: { loop?: boolean }) => { loop = !!options.loop; } };
});
vi.mock('embla-carousel-react', () => ({
  default: (options: { loop?: boolean }) => {
    embla.take(options);
    return [embla.attach, typeof ResizeObserver === 'undefined' ? undefined : embla.api];
  },
}));

afterEach(() => {
  unmountAll();
  vi.unstubAllGlobals();
});

async function mountQuickStart(setup?: MountOptions['setup']) {
  const onStartTour = vi.fn();
  const { container, doc } = await mount(createElement(I18nProvider, null, createElement(QuickStartModal, {
    open: true,
    onClose: vi.fn(),
    completedSteps: new Set<QuickStartStepId>(),
    dontShowAgain: false,
    onDontShowAgainChange: vi.fn(),
    onTryStarter: vi.fn(),
    onWatchReplay: vi.fn(),
    onInspectWorker: vi.fn(),
    onStartTour,
  })), { locale: 'en', setup });
  const [dialog] = collectElements(container, (el) => el.tagName === 'DIALOG');
  assert(dialog);
  return { dialog, doc, onStartTour };
}

const tourButtons = (dialog: TestElement) =>
  collectElements(dialog, (el) => el.tagName === 'BUTTON' && el.textContent === en.tour.startTourButton);

const fire = (target: TestElement, type: string, init: object = {}) => act(async () => {
  target.dispatchEvent(Object.assign(new Event(type, { bubbles: true, cancelable: true }), init));
});

async function openTutorial(motion = 'full') {
  const { dialog, doc } = await mountQuickStart((dom) => {
    dom.doc.documentElement.dataset.motion = motion;
    Object.assign(dom.doc, { querySelector: () => null });
  });
  await fire(dialog.querySelectorAll('[role=tab]')[2], 'click');
  const cards = dialog.querySelectorAll('.quick-start__tutorial-card');
  return {
    doc, dialog, cards,
    shown: () => cards.filter((card) => !card.hasAttribute('inert')).map((card) => cards.indexOf(card) + 1),
    button: (label: string) => dialog.find('button', (el) => el.getAttribute('aria-label') === label)!,
  };
}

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

  test('supports roving tabindex, ARIA panel wiring, and Arrow/Home/End keyboard navigation', async () => {
    const { dialog, doc } = await mountQuickStart();
    const tabs = dialog.querySelectorAll('[role=tab]');
    expect(tabs).toHaveLength(3);

    const expectActiveTab = (activeIndex: number) => {
      tabs.forEach((tabEl, idx) => {
        expect(tabEl.getAttribute('aria-selected')).toBe(idx === activeIndex ? 'true' : 'false');
        expect(tabEl.getAttribute('tabindex')).toBe(idx === activeIndex ? '0' : '-1');
        expect(tabEl.getAttribute('id')).toBeTruthy();
        expect(tabEl.getAttribute('aria-controls')).toBeTruthy();
      });
      const activeTab = tabs[activeIndex]!;
      const [panel] = dialog.querySelectorAll('[role=tabpanel]');
      assert(panel);
      expect(panel.getAttribute('id')).toBe(activeTab.getAttribute('aria-controls'));
      expect(panel.getAttribute('aria-labelledby')).toBe(activeTab.getAttribute('id'));
    };

    expectActiveTab(0);
    tabs[0]!.focus();

    await fire(tabs[0]!, 'keydown', { key: 'ArrowRight' });
    expectActiveTab(1);
    expect(doc.activeElement).toBe(tabs[1]);

    await fire(tabs[1]!, 'keydown', { key: 'End' });
    expectActiveTab(2);
    expect(doc.activeElement).toBe(tabs[2]);

    await fire(tabs[2]!, 'keydown', { key: 'ArrowRight' });
    expectActiveTab(0);
    expect(doc.activeElement).toBe(tabs[0]);

    await fire(tabs[0]!, 'keydown', { key: 'ArrowLeft' });
    expectActiveTab(2);
    expect(doc.activeElement).toBe(tabs[2]);

    await fire(tabs[2]!, 'keydown', { key: 'Home' });
    expectActiveTab(0);
    expect(doc.activeElement).toBe(tabs[0]);
  });

  test('stacks every tutorial card where sizes cannot be measured', async () => {
    const { dialog, shown } = await openTutorial();
    expect(shown()).toEqual([1, 2, 3]);
    expect(dialog.querySelectorAll('.tutorial-pager')).toHaveLength(0);
  });

  test('shows one tutorial card at a time and says which one', async () => {
    vi.stubGlobal('ResizeObserver', class {});
    const { doc, dialog, cards, shown, button } = await openTutorial();
    const [first, second, third] = en.quickStart.tutorialChapters.map(({ title }) => title);
    const [status] = dialog.querySelectorAll('[role=status]');
    const previous = button('Previous card');
    const next = button('Next card');
    expect([shown(), status.textContent]).toEqual([[1], `Card 1 of 3, ${first}`]);
    await fire(next, 'click');
    expect([shown(), status.textContent]).toEqual([[2], `Card 2 of 3, ${second}`]);
    await fire(button(third), 'click');
    expect(shown()).toEqual([3]);
    expect(button(third).getAttribute('aria-current')).toBe('true');
    // The cards go round in both directions.
    await fire(next, 'click');
    expect(shown()).toEqual([1]);
    await fire(previous, 'click');
    expect(shown()).toEqual([3]);

    cards[2].focus();
    await fire(cards[2], 'keydown', { key: 'ArrowLeft' });
    expect(shown()).toEqual([2]);
    expect(doc.activeElement).toBe(cards[1]);
    for (const held of ['altKey', 'ctrlKey', 'metaKey', 'shiftKey']) await fire(cards[1], 'keydown', { key: 'ArrowLeft', [held]: true });
    expect(shown()).toEqual([2]);
  });

  test.each([['reduced', true], ['full', false]])('with %s motion a page turn jumps: %s', async (motion, jumps) => {
    vi.stubGlobal('ResizeObserver', class {});
    const { button } = await openTutorial(motion);
    embla.api.scrollTo.mockClear();
    await fire(button('Next card'), 'click');
    await act(async () => { embla.listeners.pointerUp(); });
    expect(embla.api.scrollTo.mock.calls).toEqual(jumps ? [[1, true], [1, true]] : [[1, false]]);
  });

  test('a card gives way to the next one when its time on the dot is up, unless that is stopped', async () => {
    vi.stubGlobal('ResizeObserver', class {});
    const { doc, dialog, shown, button } = await openTutorial();
    const [pager] = dialog.querySelectorAll('.tutorial-pager');
    const [nav] = dialog.querySelectorAll('.tutorial-pager__nav');
    const [status] = collectElements(pager, (el) => el.getAttribute('role') === 'status');
    const end = (animationName: string) => act(async () => { (propsOf(nav).onAnimationEnd as (event: object) => void)({ animationName }); });
    expect(pager.hasAttribute('data-auto')).toBe(true);
    // A screen reader is not interrupted by pages nobody asked for.
    expect(status.getAttribute('aria-live')).toBe('off');
    await end('another');
    expect(shown()).toEqual([1]);
    for (const page of [2, 3, 1]) {
      await end('tutorial-dwell');
      expect(shown()).toEqual([page]);
    }
    await fire(button('Stop turning automatically'), 'click');
    expect(pager.hasAttribute('data-auto')).toBe(false);
    expect(status.getAttribute('aria-live')).toBe('polite');
    await fire(button('Turn automatically'), 'click');
    expect(pager.hasAttribute('data-auto')).toBe(true);
    // The button itself is no reason to wait or to speak, unlike the others.
    for (const [label, live] of [['Next card', 'polite'], ['Stop turning automatically', 'off']] as const) {
      await fire(button(label), 'focusin');
      expect(status.getAttribute('aria-live')).toBe(live);
    }
    // Only a mouse that moves on the card holds it: opening the tutorial often puts the card under one that rests.
    const [view] = dialog.querySelectorAll('.tutorial-pager__view');
    for (const [type, held] of [['pointerover', false], ['pointermove', true], ['pointerout', false], ['wheel', true], ['pointerout', false]] as const) {
      await fire(view, type, { pointerType: 'mouse' });
      expect(pager.hasAttribute('data-held')).toBe(held);
    }
    // The dot would go on filling in a hidden tab, and the card turn on return.
    for (const hidden of [true, false]) {
      await act(async () => {
        Object.assign(doc, { hidden });
        doc.dispatchEvent(new Event('visibilitychange'));
      });
      expect(pager.hasAttribute('data-auto')).toBe(!hidden);
    }
    // A finger cannot hover, so touching a card is what holds it.
    await fire(view, 'pointerdown', { pointerType: 'touch' });
    expect(pager.hasAttribute('data-auto')).toBe(false);
    // Stopped stays stopped while another tab was looked at.
    for (const tab of [0, 2]) await fire(dialog.querySelectorAll('[role=tab]')[tab], 'click');
    expect(dialog.querySelectorAll('.tutorial-pager')[0].hasAttribute('data-auto')).toBe(false);
  });

  test('what holds the dot outweighs what fills it, which sets the play state too', async () => {
    const { readFileSync } = await vi.importActual<{ readFileSync(path: URL, encoding: 'utf8'): string }>('node:fs');
    const styles = readFileSync(new URL('./QuickStartModal.css', import.meta.url), 'utf8');
    const weight = (selector: string) => selector.replace(/::before|:(?:has|not)(?=\()/g, '').match(/[.[:]/g)!.length;
    const rules = [...styles.replace(/\/\*[^]*?\*\//g, '').matchAll(/([^{}]+)\{([^{}]*)\}/g)].map(([, selector, body]) => ({ selector, body }));
    const [fills] = rules.filter(({ body }) => body.includes('tutorial-dwell'));
    const holds = rules.filter(({ body }) => body.includes('paused'));
    expect(holds).toHaveLength(1);
    for (const selector of holds[0].selector.split(',')) expect(weight(selector)).toBeGreaterThanOrEqual(weight(fills.selector));
  });

  test('with reduced motion no card turns by itself', async () => {
    vi.stubGlobal('ResizeObserver', class {});
    const { dialog, button } = await openTutorial('reduced');
    expect(dialog.querySelectorAll('.tutorial-pager')[0].hasAttribute('data-auto')).toBe(false);
    expect(button('Stop turning automatically')).toBeUndefined();
  });

  test('a drag keeps the pointer, so letting go outside the dialog is no click on its backdrop', async () => {
    vi.stubGlobal('ResizeObserver', class {});
    vi.stubGlobal('getSelection', () => null);
    const { dialog, cards } = await openTutorial();
    const setPointerCapture = vi.fn();
    Object.assign(dialog.querySelectorAll('.tutorial-pager__view')[0], { setPointerCapture });
    const press = (target: TestElement) => fire(
      Object.assign(target, { matches: () => target === cards[0], clientWidth: 900 }),
      'pointerdown', { pointerType: 'mouse', pointerId: 7, offsetX: 40 },
    );
    await press(cards[0].find('p')!);
    expect(setPointerCapture).not.toHaveBeenCalled();
    await press(cards[0]);
    expect(setPointerCapture).toHaveBeenCalledWith(7);
  });

  test('a mouse press on text selects it, a press elsewhere drags', () => {
    const press = ({ mouseX, text = false, card = false, diagram = 0 }: { mouseX?: number; text?: boolean; card?: boolean; diagram?: number }) => startsDrag({
      ...(mouseX === undefined ? {} : { offsetX: mouseX }),
      target: {
        clientWidth: 900,
        matches: () => card,
        closest: (selector: string) => (selector === 'figure > div' ? diagram && { scrollWidth: diagram, clientWidth: 720 } : text),
      },
    } as unknown as MouseEvent);
    expect(press({ mouseX: 40, text: true })).toBe(false);
    expect(press({ text: true })).toBe(true);
    expect(press({ mouseX: 40, diagram: 720 })).toBe(true);
    // The card itself is the target both for its empty space and for its scrollbar.
    expect(press({ mouseX: 40, card: true })).toBe(true);
    expect(press({ mouseX: 905, card: true })).toBe(false);
    // A diagram wider than its card scrolls by itself.
    expect(press({ mouseX: 40, diagram: 900 })).toBe(false);
    expect(press({ diagram: 900 })).toBe(false);
  });
});
