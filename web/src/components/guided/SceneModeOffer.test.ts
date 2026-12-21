import { act, createElement, useState } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, assert, describe, expect, test, vi } from 'vitest';
import { emptySceneTable, type SceneModeResponse } from '../../api/client';
import { I18nProvider } from '../../i18n';
import type { Locale } from '../../i18n/messages';
import { collectElements, propsOf, stubTestDom, type TestElement } from '../../testSupport/reactDom';
import { SceneModeOffer } from './SceneModeOffer';

const { readFileSync } = await vi.importActual<{ readFileSync(path: URL, encoding: string): string }>('node:fs');

let root: Root | undefined;

afterEach(() => {
  act(() => root?.unmount());
  root = undefined;
  vi.unstubAllGlobals();
});

async function dispatch(target: TestElement, event: Event) {
  await act(async () => { target.dispatchEvent(event); });
}

async function dispatchFocus(target: TestElement, type: 'focusin' | 'focusout', relatedTarget: TestElement | null) {
  const event = new Event(type, { bubbles: true });
  Object.defineProperty(event, 'relatedTarget', { value: relatedTarget, configurable: true });
  await dispatch(target, event);
}

function click(target: TestElement) {
  return dispatch(target, new Event('click', { bubbles: true, cancelable: true }));
}

async function flush() {
  for (let i = 0; i < 3; i++) {
    await act(async () => { await Promise.resolve(); });
  }
}

function isDisabled(target: TestElement) {
  return Boolean(propsOf(target).disabled || target.hasAttribute('disabled'));
}

function makeSceneMode(rankingAsOf: string | null = null): SceneModeResponse {
  const table = emptySceneTable();
  table.backend_core = {
    review: ['codex_sub:gpt-6.2-astra@xhigh'],
    execute: ['codex_sub:gpt-6.2-sol@high+fast'],
  };
  table.frontend_core = {
    review: ['claude_sub:claude-fable-5-2@high'],
    execute: ['claude_sub:claude-opus-5-5@high'],
  };
  return {
    state: 'unset',
    customized: false,
    eligible: true,
    usable_models: 6,
    families: 3,
    min_models: 4,
    min_families: 2,
    recommended: { table, sources: {}, ranking_as_of: rankingAsOf },
    table,
    adjustments: [],
    options: [
      {
        provider: 'codex_sub',
        model: 'gpt-6.2-sol',
        label: 'GPT-6.2 Sol',
        family: 'gpt',
        efforts: ['medium', 'high', 'max'],
        default_effort: 'high',
      },
      {
        provider: 'claude_sub',
        model: 'claude-opus-5-5',
        label: 'Claude Opus 5.5',
        family: 'claude',
        efforts: ['medium', 'high'],
        default_effort: 'high',
      },
    ],
  };
}

async function mountOffer({
  sceneMode = makeSceneMode(),
  locale = 'en',
  onChooseImpl = async () => {},
  focusBeforeMount = true,
}: {
  sceneMode?: SceneModeResponse;
  locale?: Locale;
  onChooseImpl?: (state: 'on' | 'off') => Promise<void>;
  focusBeforeMount?: boolean;
} = {}) {
  const onChoose = vi.fn(onChooseImpl);
  const onHide = vi.fn();

  function Host() {
    const [open, setOpen] = useState(true);
    return createElement('div', null,
      createElement('button', { type: 'button', 'data-trigger': 'true' }, 'Before offer'),
      open && createElement(SceneModeOffer, {
        locale,
        sceneMode,
        onChoose: async (next) => {
          await onChoose(next);
          setOpen(false);
        },
        onHide: () => {
          onHide();
          setOpen(false);
        },
      }),
    );
  }

  const { doc, container, root: mounted } = stubTestDom(createRoot, { locale, stubGlobal: vi.stubGlobal });
  const triggerProbe = doc.createElement('button');
  doc.body.appendChild(triggerProbe);
  if (focusBeforeMount) triggerProbe.focus();
  const testRoot = mounted as unknown as Root;
  root = testRoot;
  await act(async () => {
    testRoot.render(createElement(I18nProvider, null, createElement(Host)));
  });
  await act(async () => {
    await Promise.resolve();
  });
  return { doc, container, triggerProbe, onChoose, onHide };
}

describe('SceneModeOffer', () => {
  test('renders six scene rows, empty lineup labels, +fast effort, and keeps editing focus', async () => {
    const { doc, container, triggerProbe } = await mountOffer();
    const [offer] = collectElements(container, (el) => el.attributes['data-scene-offer'] === 'true');
    assert(offer);
    expect(offer.tagName).toBe('SECTION');
    expect(offer.attributes['data-confirm-open']).toBeUndefined();
    expect(collectElements(container, (el) => el.tagName === 'DIALOG')).toHaveLength(0);
    expect(doc.activeElement).toBe(triggerProbe);

    const [title] = collectElements(offer, (el) => el.tagName === 'H2');
    expect(title?.textContent).toBe('Turn on task routing?');
    expect(title?.attributes.id).toBe(offer.attributes['aria-labelledby']);

    const rows = collectElements(offer, (el) => Boolean(el.attributes['data-scene']));
    expect(rows.map((r) => r.attributes['data-scene'])).toEqual([
      'backend_core', 'backend_bulk', 'frontend_core', 'frontend_bulk', 'copy_core', 'copy_bulk',
    ]);
    const headers = collectElements(offer, (el) => el.tagName === 'TH').map((el) => el.textContent);
    expect(headers).toEqual(['Task type', 'Build', 'Review']);
    const firstRowSlots = collectElements(rows[0], (el) => Boolean(el.attributes['data-slot'])).map(
      (el) => el.attributes['data-slot'],
    );
    expect(firstRowSlots).toEqual(['execute', 'review']);

    expect(offer.textContent).toContain('GPT-6.2 Sol @ high+fast');
    expect(offer.textContent).toContain('Lineup default');
    expect(offer.textContent).not.toContain('Arena leaderboard');

    act(() => root?.unmount());
    root = undefined;
    const zhMount = await mountOffer({ locale: 'zh' });
    expect(zhMount.doc.activeElement).toBe(zhMount.triggerProbe);
    expect(zhMount.container.textContent).toContain('开启任务分工？');
    const zhHeaders = collectElements(zhMount.container, (el) => el.tagName === 'TH').map((el) => el.textContent);
    expect(zhHeaders).toEqual(['任务类型', '执行', '审核']);
  });

  test('exposes native action buttons in accessible order without a primary button', async () => {
    const { container } = await mountOffer();
    const [offer] = collectElements(container, (el) => el.attributes['data-scene-offer'] === 'true');
    assert(offer);
    const buttons = collectElements(offer, (el) => el.tagName === 'BUTTON');
    expect(buttons.map((el) => el.attributes['data-action'])).toEqual(['scene-hide', 'scene-off', 'scene-on']);
    expect(buttons.map((el) => el.attributes.type)).toEqual(['button', 'button', 'button']);
    expect(buttons.map((el) => el.textContent)).toEqual(['Hide', 'Keep off', 'Turn on']);
    expect(buttons.every((el) => !el.hasAttribute('tabindex'))).toBe(true);
    const [hideBtn] = buttons;
    expect(hideBtn.attributes['aria-label']).toBe('Hide: Turn on task routing?');
    expect(collectElements(offer, (el) => el.attributes['data-primary'] === 'true')).toHaveLength(0);
  });

  test('shows ranking line only when ranking_as_of is set', async () => {
    const { container } = await mountOffer({ sceneMode: makeSceneMode('2026-12-09') });
    expect(container.textContent).toContain('2026-12-09 Arena leaderboard');
  });

  test('Turn on calls onChoose("on") and Keep off calls onChoose("off"), with parent updating state', async () => {
    const first = await mountOffer();
    const [turnOnBtn] = collectElements(first.container, (el) => el.attributes['data-action'] === 'scene-on');
    assert(turnOnBtn);
    turnOnBtn.focus();
    await click(turnOnBtn);
    await flush();
    expect(first.onChoose).toHaveBeenCalledWith('on');
    expect(first.onHide).not.toHaveBeenCalled();
    expect(collectElements(first.container, (el) => el.attributes['data-scene-offer'] === 'true')).toHaveLength(0);
    expect(first.doc.activeElement).toBe(first.triggerProbe);

    act(() => root?.unmount());
    root = undefined;

    const second = await mountOffer();
    const [keepOffBtn] = collectElements(second.container, (el) => el.attributes['data-action'] === 'scene-off');
    assert(keepOffBtn);
    keepOffBtn.focus();
    await click(keepOffBtn);
    await flush();
    expect(second.onChoose).toHaveBeenCalledWith('off');
    expect(second.onHide).not.toHaveBeenCalled();
    expect(second.doc.activeElement).toBe(second.triggerProbe);
  });

  test('Escape hides the card without calling onChoose and returns focus to the previous element', async () => {
    const { doc, container, triggerProbe, onChoose, onHide } = await mountOffer();
    const [offer] = collectElements(container, (el) => el.attributes['data-scene-offer'] === 'true');
    const [turnOnBtn] = collectElements(container, (el) => el.attributes['data-action'] === 'scene-on');
    assert(offer && turnOnBtn);
    turnOnBtn.focus();
    const esc = Object.assign(new Event('keydown', { bubbles: true, cancelable: true }), { key: 'Escape' });
    await dispatch(turnOnBtn, esc);
    await flush();
    expect(esc.defaultPrevented).toBe(true);
    expect(onHide).toHaveBeenCalledTimes(1);
    expect(onChoose).not.toHaveBeenCalled();
    expect(collectElements(container, (el) => el.attributes['data-scene-offer'] === 'true')).toHaveLength(0);
    expect(doc.activeElement).toBe(triggerProbe);
  });

  test('Hide hides the card without calling onChoose, including keyboard activation', async () => {
    const first = await mountOffer();
    const [hideBtn] = collectElements(first.container, (el) => el.attributes['data-action'] === 'scene-hide');
    assert(hideBtn);
    hideBtn.focus();
    await click(hideBtn);
    await flush();
    expect(first.onHide).toHaveBeenCalledTimes(1);
    expect(first.onChoose).not.toHaveBeenCalled();
    expect(collectElements(first.container, (el) => el.attributes['data-scene-offer'] === 'true')).toHaveLength(0);
    expect(first.doc.activeElement).toBe(first.triggerProbe);

    act(() => root?.unmount());
    root = undefined;

    const second = await mountOffer();
    const [hideByKeyboard] = collectElements(second.container, (el) => el.attributes['data-action'] === 'scene-hide');
    assert(hideByKeyboard);
    hideByKeyboard.focus();
    const enter = Object.assign(new Event('keydown', { bubbles: true, cancelable: true }), { key: 'Enter' });
    await dispatch(hideByKeyboard, enter);
    await click(hideByKeyboard);
    await flush();
    expect(second.onHide).toHaveBeenCalledTimes(1);
    expect(second.onChoose).not.toHaveBeenCalled();
    expect(second.doc.activeElement).toBe(second.triggerProbe);
  });

  test('disables buttons and ignores duplicate attempts while saving; shows alert on failure and allows retry', async () => {
    let rejectFirst!: (reason?: unknown) => void;
    let resolveSecond!: () => void;
    const first = new Promise<void>((_, reject) => { rejectFirst = reject; });
    const second = new Promise<void>((resolve) => { resolveSecond = resolve; });
    let call = 0;
    const { doc, container, triggerProbe, onChoose, onHide } = await mountOffer({
      onChooseImpl: () => {
        call += 1;
        return call === 1 ? first : second;
      },
    });
    const [offer] = collectElements(container, (el) => el.attributes['data-scene-offer'] === 'true');
    const [turnOnBtn] = collectElements(container, (el) => el.attributes['data-action'] === 'scene-on');
    const [keepOffBtn] = collectElements(container, (el) => el.attributes['data-action'] === 'scene-off');
    const [hideBtn] = collectElements(container, (el) => el.attributes['data-action'] === 'scene-hide');
    assert(offer && turnOnBtn && keepOffBtn && hideBtn);

    await act(async () => {
      turnOnBtn.dispatchEvent(new Event('click', { bubbles: true, cancelable: true }));
      keepOffBtn.dispatchEvent(new Event('click', { bubbles: true, cancelable: true }));
    });
    expect(onChoose).toHaveBeenCalledTimes(1);
    expect(onChoose).toHaveBeenCalledWith('on');
    expect(isDisabled(turnOnBtn)).toBe(true);
    expect(isDisabled(keepOffBtn)).toBe(true);
    expect(isDisabled(hideBtn)).toBe(true);

    await click(hideBtn);
    expect(onHide).not.toHaveBeenCalled();

    // Escape while saving is ignored
    await dispatch(turnOnBtn, Object.assign(new Event('keydown', { bubbles: true, cancelable: true }), { key: 'Escape' }));
    expect(onHide).not.toHaveBeenCalled();

    await act(async () => {
      rejectFirst(new Error('disk error'));
      await Promise.resolve();
    });
    await flush();
    const [alert] = collectElements(container, (el) => el.attributes['data-scene-offer-error'] === 'true');
    assert(alert);
    expect(alert.attributes.role).toBe('alert');
    expect(alert.textContent).toContain('Could not save. Please try again.');
    expect(isDisabled(turnOnBtn)).toBe(false);
    expect(isDisabled(keepOffBtn)).toBe(false);
    expect(isDisabled(hideBtn)).toBe(false);

    await click(turnOnBtn);
    expect(onChoose).toHaveBeenCalledTimes(2);
    expect(onChoose).toHaveBeenLastCalledWith('on');
    expect(collectElements(container, (el) => el.attributes['data-scene-offer-error'] === 'true')).toHaveLength(0);
    expect(isDisabled(turnOnBtn)).toBe(true);
    expect(isDisabled(keepOffBtn)).toBe(true);
    expect(isDisabled(hideBtn)).toBe(true);

    turnOnBtn.focus();
    await act(async () => {
      resolveSecond();
      await Promise.resolve();
    });
    await flush();
    expect(collectElements(container, (el) => el.attributes['data-scene-offer'] === 'true')).toHaveLength(0);
    expect(onHide).not.toHaveBeenCalled();
    expect(doc.activeElement).toBe(triggerProbe);
  });

  test('does not restore focus on unmount when focus never entered the card and fell back to body', async () => {
    const { doc, triggerProbe } = await mountOffer();
    expect(doc.activeElement).toBe(triggerProbe);
    doc.activeElement = doc.body;
    await act(async () => { root?.unmount(); });
    root = undefined;
    expect(doc.activeElement).toBe(doc.body);
  });

  test('tracks an outside control focused from body and restores it after hiding', async () => {
    const { doc, container, triggerProbe, onChoose, onHide } = await mountOffer({ focusBeforeMount: false });
    expect(doc.activeElement).toBe(doc.body);
    expect(doc.activeElement).not.toBe(triggerProbe);
    const [outsideBtn] = collectElements(container, (el) => el.attributes['data-trigger'] === 'true');
    const [hideBtn] = collectElements(container, (el) => el.attributes['data-action'] === 'scene-hide');
    assert(outsideBtn && hideBtn);
    doc.activeElement = outsideBtn;
    hideBtn.focus();
    await dispatchFocus(hideBtn, 'focusin', outsideBtn);
    await click(hideBtn);
    await flush();
    expect(onHide).toHaveBeenCalledTimes(1);
    expect(onChoose).not.toHaveBeenCalled();
    expect(doc.activeElement).toBe(outsideBtn);
  });

  test('clears the in-card focus marker when focus moves to another connected control', async () => {
    const { doc, container } = await mountOffer({ focusBeforeMount: false });
    const [outsideBtn] = collectElements(container, (el) => el.attributes['data-trigger'] === 'true');
    const [hideBtn] = collectElements(container, (el) => el.attributes['data-action'] === 'scene-hide');
    assert(outsideBtn && hideBtn);
    hideBtn.focus();
    await dispatchFocus(hideBtn, 'focusin', outsideBtn);
    const other = doc.createElement('button');
    doc.body.appendChild(other);
    await dispatchFocus(hideBtn, 'focusout', other);
    other.focus();
    doc.activeElement = doc.body;
    await act(async () => { root?.unmount(); });
    root = undefined;
    expect(doc.activeElement).toBe(doc.body);
  });

  test('keeps normal-flow card styles and does not reference modal or overlay primitives', () => {
    const source = readFileSync(new URL('./SceneModeOffer.tsx', import.meta.url), 'utf8');
    const css = readFileSync(new URL('./SceneModeOffer.css', import.meta.url), 'utf8');
    expect(source).not.toMatch(/from ['"]\.\.\/ui\/Modal['"]/);
    expect(source).not.toContain('data-confirm-open');
    expect(source).not.toContain('data-primary');
    expect(css).toMatch(/\.scene-mode-offer\s*\{[^}]*background:\s*var\(--card\);/);
    expect(css).toMatch(/\.scene-mode-offer__header\s*\{[^}]*display:\s*flex;/);
    expect(css).toMatch(/\.scene-mode-offer__hide\s*\{[^}]*flex:\s*none;/);
    expect(css).toMatch(/@media\s*\(max-width:\s*480px\)/);
    expect(css).not.toMatch(/position\s*:\s*(?:fixed|absolute|sticky)/);
    expect(css).not.toMatch(/backdrop-filter|z-index/);
  });
});
