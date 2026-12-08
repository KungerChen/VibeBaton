import { act, createElement, useRef, useState } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, assert, describe, expect, test, vi } from 'vitest';
import type { CrossReviewSnapshot, PanelSpecialist } from '../../api/client';
import { I18nProvider } from '../../i18n';
import type { Locale } from '../../i18n/messages';
import { collectElements, TestDocument, type TestElement } from '../../testSupport/reactDom';
import { buildSnapshot } from './crossReview';
import { CrossReviewConfirmModal } from './CrossReviewConfirmModal';
import type { TeamRow } from './GuidedLaunchBar';

const { readFileSync } = await vi.importActual<{ readFileSync(path: URL, encoding: 'utf8'): string }>('node:fs');

const OPUS = { provider: 'claude_sub', model: 'opus@high' };
const OPUS_OTHER_CHANNEL = { provider: 'agy_sub', model: 'claude-opus-5-5@low' };
const NEON = { provider: 'gemini_http', model: 'gemini-4-neon-high' };
const SOL = { provider: 'codex_sub', model: 'gpt-6.2-sol@max' };
const SYNTHESIZER = { provider: 'claude_sub', model: 'sonnet@high' };
const LIMITS = '20 invocations | 40 model min | $12 reported cost';

function snapshotFor(third: Pick<PanelSpecialist, 'provider' | 'model'>): CrossReviewSnapshot {
  const snapshot = buildSnapshot({
    panelists: [OPUS, NEON, third].map((spec, index) => ({
      id: `seat_${index + 1}`,
      perspective: `Perspective ${index + 1}`,
      ...spec,
    })),
    panel_synthesizer: SYNTHESIZER,
  });
  assert(snapshot);
  return snapshot;
}

/** Stand-in display rows; the launch bar builds the real ones with `panelistRows`. */
function rowsFor(snapshot: CrossReviewSnapshot): TeamRow[] {
  return snapshot.seats.map((seat, index) => ({
    role: seat.id, roleLabel: `Perspective ${index + 1}`, tool: `Tool ${seat.provider}`, model: `Model ${seat.model}`, effort: seat.effort,
  }));
}
const SYNTHESIZER_LABEL = 'Claude Code · Sonnet';

const TWO_MODELS = snapshotFor(OPUS_OTHER_CHANNEL);
const THREE_MODELS = snapshotFor(SOL);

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

function button(dialog: TestElement, label: string): TestElement {
  const [element] = collectElements(dialog, (el) => el.tagName === 'BUTTON' && el.textContent === label);
  assert(element, `Missing ${label} button`);
  return element;
}

async function mountModal({
  snapshot = TWO_MODELS,
  locale = 'en',
  unmountOnClose = false,
}: {
  snapshot?: CrossReviewSnapshot;
  locale?: Locale;
  unmountOnClose?: boolean;
} = {}) {
  const onConfirm = vi.fn<(snapshot: CrossReviewSnapshot) => void>();
  const onCancel = vi.fn();

  function LaunchCard() {
    const triggerRef = useRef<HTMLButtonElement>(null);
    const [enabled, setEnabled] = useState(false);
    const [open, setOpen] = useState(false);
    return createElement('div', null,
      createElement('button', {
        type: 'button',
        role: 'switch',
        'aria-checked': enabled,
        ref: triggerRef,
        onClick: () => setOpen(true),
      }, 'Cross-review'),
      (open || !unmountOnClose) && createElement(CrossReviewConfirmModal, {
        open,
        snapshot,
        seatRows: rowsFor(snapshot),
        synthesizerLabel: SYNTHESIZER_LABEL,
        limits: LIMITS,
        returnFocusTo: triggerRef,
        onConfirm: (offered) => {
          onConfirm(offered);
          setEnabled(true);
          setOpen(false);
        },
        onCancel: () => {
          onCancel();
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
  const testRoot = createRoot(container as unknown as HTMLElement);
  root = testRoot;
  await act(async () => {
    testRoot.render(createElement(I18nProvider, null, createElement(LaunchCard)));
  });

  const [trigger] = collectElements(container, (el) => el.getAttribute('role') === 'switch');
  const dialogs = () => collectElements(container, (el) => el.tagName === 'DIALOG');
  expect(dialogs()).toHaveLength(0);
  assert(trigger);
  trigger.focus();
  await click(trigger);
  const [dialog] = dialogs();
  assert(dialog?.open);
  expect(trigger.getAttribute('aria-checked')).toBe('false');
  return { doc, dialog, dialogs, trigger, onCancel, onConfirm };
}

describe('CrossReviewConfirmModal', () => {
  test.each([
    { snapshot: TWO_MODELS, calls: '4 -> 6', thirdSpec: 'agy_sub:claude-opus-5-5@low' },
    { snapshot: THREE_MODELS, calls: '4 -> 7', thirdSpec: 'codex_sub:gpt-6.2-sol@max' },
  ])('shows the $calls plan with the lineup, synthesizer, and limits', async ({ snapshot, calls, thirdSpec }) => {
    const { dialog } = await mountModal({ snapshot });

    expect(collectElements(dialog, (el) => el.tagName === 'H2')[0]?.textContent).toBe('Enable cross-review');
    expect(dialog.textContent).toContain('Specialists');
    const seats = collectElements(dialog, (el) => el.tagName === 'LI');
    const [, , third] = snapshot.seats;
    expect(seats.map((seat) => seat.textContent)).toEqual([
      'Perspective 1: Tool claude_sub · Model claude-opus-5-5 · high',
      'Perspective 2: Tool gemini_http · Model gemini-4-neon · high',
      `Perspective 3: Tool ${third.provider} · Model ${third.model} · ${third.effort}`,
    ]);
    // The raw spec stays available on hover.
    expect(seats.map((seat) => seat.getAttribute('title'))).toEqual([
      'claude_sub:claude-opus-5-5@high',
      'gemini_http:gemini-4-neon@high',
      thirdSpec,
    ]);
    const synthesizer = collectElements(dialog, (el) => el.getAttribute('data-cross-review-synthesizer') === 'true')[0];
    expect(synthesizer?.textContent).toBe(SYNTHESIZER_LABEL);
    expect(synthesizer?.getAttribute('title')).toBe('claude_sub:sonnet@high');
    expect(dialog.textContent).toContain('Planned calls ' + calls);
    expect(dialog.textContent).toContain('Run limits');
    expect(dialog.textContent).toContain(LIMITS);
    expect(dialog.textContent).toContain("Each model reads the other specialists' reports once more, which uses more tokens or subscription quota.");
    expect(dialog.textContent).not.toMatch(/estimat|\b\d[\d,.]*\s+tokens\b/i);
  });

  test('uses a qualified synthesizer spec as-is and localizes the title and actions', async () => {
    const snapshot = { ...TWO_MODELS, synthesizer: { ...SYNTHESIZER, model: 'claude_sub:sonnet@high' } };
    const { dialog } = await mountModal({ snapshot, locale: 'zh' });
    expect(collectElements(dialog, (el) => el.tagName === 'H2')[0]?.textContent).toBe('开启交叉复核');
    expect(dialog.textContent).toContain('计划调用 4 -> 6 次');
    expect(collectElements(dialog, (el) => el.getAttribute('data-cross-review-synthesizer') === 'true')[0]?.getAttribute('title'))
      .toBe('claude_sub:sonnet@high');
    expect(collectElements(dialog, (el) => el.tagName === 'LI')[0]?.textContent).toMatch(/^Perspective 1：/);
    expect(button(dialog, '确认开启').getAttribute('data-primary')).toBe('true');
    expect(button(dialog, '取消').hasAttribute('data-primary')).toBe(false);
  });

  test.each([
    ['Cancel', (dialog: TestElement) => click(button(dialog, 'Cancel'))],
    ['Escape', (dialog: TestElement) => dispatch(dialog, Object.assign(
      new Event('keydown', { bubbles: true, cancelable: true }), { key: 'Escape' },
    ))],
    ['overlay', click],
  ] as const)('%s closes without enabling cross-review and restores focus', async (_route, dismiss) => {
    const { doc, dialog, dialogs, trigger, onCancel, onConfirm } = await mountModal();
    const cancel = button(dialog, 'Cancel');
    cancel.focus();
    expect(doc.activeElement === cancel, 'Focus starts inside the dialog').toBe(true);

    await dismiss(dialog);

    expect(onCancel).toHaveBeenCalledOnce();
    expect(onConfirm).not.toHaveBeenCalled();
    expect(dialogs()).toHaveLength(0);
    expect(trigger.getAttribute('aria-checked')).toBe('false');
    expect(doc.activeElement === trigger, 'Focus returns to the switch').toBe(true);
  });

  test('restores the trigger when the caller unmounts the modal', async () => {
    const { doc, dialog, dialogs, trigger } = await mountModal({ unmountOnClose: true });
    const cancel = button(dialog, 'Cancel');
    cancel.focus();
    await click(cancel);
    expect(dialogs()).toHaveLength(0);
    expect(doc.activeElement === trigger, 'Focus returns to the switch').toBe(true);
  });

  test('only the primary Confirm enable button returns the exact offered snapshot', async () => {
    const { dialog, trigger, onConfirm, onCancel } = await mountModal({ snapshot: THREE_MODELS });
    const confirm = button(dialog, 'Confirm enable');
    const primary = collectElements(dialog, (el) => el.getAttribute('data-primary') === 'true');
    expect(primary.map((el) => el.textContent)).toEqual(['Confirm enable']);
    expect(button(dialog, 'Cancel').hasAttribute('data-primary')).toBe(false);

    await click(confirm);

    expect(onConfirm).toHaveBeenCalledOnce();
    expect(onConfirm.mock.calls[0][0]).toBe(THREE_MODELS);
    expect(onCancel).not.toHaveBeenCalled();
    expect(trigger.getAttribute('aria-checked')).toBe('true');
  });
});

test('uses tabular numerals and a stacked 375px layout', () => {
  const css = readFileSync(new URL('./CrossReviewConfirmModal.css', import.meta.url), 'utf8');
  expect(css).toContain('font-variant-numeric: tabular-nums;');
  expect(css).toMatch(/@media \(max-width: 375px\)\s*\{[\s\S]*flex-direction: column;/);
  expect(css).not.toMatch(/gradient\(|(?:box|text)-shadow\s*:|drop-shadow\(/i);
});
