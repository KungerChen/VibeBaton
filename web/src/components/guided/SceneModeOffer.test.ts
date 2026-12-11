import { act, createElement, useState } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, assert, describe, expect, test, vi } from 'vitest';
import { emptySceneTable, type SceneModeResponse } from '../../api/client';
import { I18nProvider } from '../../i18n';
import type { Locale } from '../../i18n/messages';
import { collectElements, propsOf, TestDocument, type TestElement } from '../../testSupport/reactDom';
import { SceneModeOffer } from './SceneModeOffer';

let root: Root | undefined;

afterEach(() => {
  act(() => root?.unmount());
  root = undefined;
  vi.unstubAllGlobals();
});

async function dispatch(target: TestElement, event: Event) {
  await act(async () => { target.dispatchEvent(event); });
}

function click(target: TestElement) {
  return dispatch(target, new Event('click', { bubbles: true, cancelable: true }));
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
}: {
  sceneMode?: SceneModeResponse;
  locale?: Locale;
  onChooseImpl?: (state: 'on' | 'off') => Promise<void>;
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

  const doc = new TestDocument();
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  vi.stubGlobal('document', doc);
  vi.stubGlobal('window', { ...doc.defaultView, localStorage: { getItem: () => locale } });
  const container = doc.createElement('div');
  doc.body.appendChild(container);
  const triggerProbe = doc.createElement('button');
  doc.body.appendChild(triggerProbe);
  triggerProbe.focus();

  const testRoot = createRoot(container as unknown as HTMLElement);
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
  test('renders six scene rows, empty lineup labels, +fast effort, data-confirm-open, and initial focus off buttons', async () => {
    const { doc, container } = await mountOffer();
    const [offer] = collectElements(container, (el) => el.attributes['data-scene-offer'] === 'true');
    assert(offer);
    expect(offer.attributes['data-confirm-open']).toBe('true');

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

    expect(doc.activeElement?.tagName).not.toBe('BUTTON');
    expect(doc.activeElement?.className).toContain('scene-mode-offer__intro');

    act(() => root?.unmount());
    root = undefined;
    const zhMount = await mountOffer({ locale: 'zh' });
    expect(zhMount.container.textContent).toContain('开启任务分工？');
    const zhHeaders = collectElements(zhMount.container, (el) => el.tagName === 'TH').map((el) => el.textContent);
    expect(zhHeaders).toEqual(['任务类型', '执行', '审核']);
  });

  test('shows ranking line only when ranking_as_of is set', async () => {
    const { container } = await mountOffer({ sceneMode: makeSceneMode('2026-12-09') });
    expect(container.textContent).toContain('2026-12-09 Arena leaderboard');
  });

  test('Turn on calls onChoose("on") and restores focus on close; Keep off calls onChoose("off")', async () => {
    const first = await mountOffer();
    const [turnOnBtn] = collectElements(first.container, (el) => el.attributes['data-action'] === 'scene-on');
    assert(turnOnBtn);
    await click(turnOnBtn);
    await act(async () => { await Promise.resolve(); });
    expect(first.onChoose).toHaveBeenCalledWith('on');
    expect(first.onHide).not.toHaveBeenCalled();
    expect(first.doc.activeElement).toBe(first.triggerProbe);

    act(() => root?.unmount());
    root = undefined;

    const second = await mountOffer();
    const [keepOffBtn] = collectElements(second.container, (el) => el.attributes['data-action'] === 'scene-off');
    assert(keepOffBtn);
    await click(keepOffBtn);
    expect(second.onChoose).toHaveBeenCalledWith('off');
  });

  test('Escape triggers onHide without calling onChoose', async () => {
    const { container, onChoose, onHide } = await mountOffer();
    const [dialog] = collectElements(container, (el) => el.tagName === 'DIALOG');
    assert(dialog);
    const esc = Object.assign(new Event('keydown', { bubbles: true, cancelable: true }), { key: 'Escape' });
    await dispatch(dialog, esc);
    expect(onHide).toHaveBeenCalledTimes(1);
    expect(onChoose).not.toHaveBeenCalled();
  });

  test('disables buttons while saving and keeps dialog open with alert on save failure', async () => {
    let rejectSave!: (reason?: unknown) => void;
    const pending = new Promise<void>((_, reject) => { rejectSave = reject; });
    const { container, onHide } = await mountOffer({ onChooseImpl: () => pending });
    const [turnOnBtn] = collectElements(container, (el) => el.attributes['data-action'] === 'scene-on');
    const [keepOffBtn] = collectElements(container, (el) => el.attributes['data-action'] === 'scene-off');
    assert(turnOnBtn && keepOffBtn);

    await click(turnOnBtn);
    expect(Boolean(propsOf(turnOnBtn).disabled || turnOnBtn.hasAttribute('disabled'))).toBe(true);
    expect(Boolean(propsOf(keepOffBtn).disabled || keepOffBtn.hasAttribute('disabled'))).toBe(true);

    // Esc while saving is ignored
    const [dialog] = collectElements(container, (el) => el.tagName === 'DIALOG');
    assert(dialog);
    await dispatch(dialog, Object.assign(new Event('keydown', { bubbles: true, cancelable: true }), { key: 'Escape' }));
    expect(onHide).not.toHaveBeenCalled();

    await act(async () => {
      rejectSave(new Error('disk error'));
      await Promise.resolve();
    });
    const [alert] = collectElements(container, (el) => el.attributes['data-scene-offer-error'] === 'true');
    assert(alert);
    expect(alert.attributes.role).toBe('alert');
    expect(Boolean(propsOf(turnOnBtn).disabled || turnOnBtn.hasAttribute('disabled'))).toBe(false);
    expect(Boolean(propsOf(keepOffBtn).disabled || keepOffBtn.hasAttribute('disabled'))).toBe(false);
  });
});
