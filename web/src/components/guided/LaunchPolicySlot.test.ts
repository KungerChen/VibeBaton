import { act, createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, assert, describe, expect, test, vi } from 'vitest';
import type { ReviewSeparationPreview } from '../../api/client';
import { MESSAGES } from '../../i18n/messages';
import type { LaunchPolicySummary } from '../../lib/launchPolicy';
import { collectElements, mount, propsOf, unmountAll } from '../../testSupport/reactDom';
import type { OrderListProps } from '../ui/OrderList';
import { policyLabel, REVIEW_SEPARATION_DISMISSED_KEY } from './reviewSeparation';
import { LaunchPolicySlot, type LaunchPolicySlotProps } from './LaunchPolicySlot';

// 拖动库需要真实页面，这里只看交给它的内容。
vi.mock('../ui/OrderList', async () => {
  const { createElement } = await import('react');
  return { default: ({ children: _static, ...props }: OrderListProps) => createElement('ol', { 'data-order': props }, props.items.join(' > ')) };
});

const { readFileSync } = await vi.importActual<{ readFileSync(path: URL, encoding: 'utf8'): string }>('node:fs');

const SUMMARY: LaunchPolicySummary = {
  roles: [
    {
      role: 'critical_executor',
      primary: 'codex_sub:gpt-6.3-astra@medium',
      fallback: ['claude_sub:opus@high', 'openai_http:gpt-6.3-astra@medium'],
    },
    {
      role: 'bulk_worker',
      primary: 'dsh_opencode:deepseek-v4.1-flash@max',
      fallback: [],
    },
  ],
  meteredProviders: ['openai_http'],
  blocked: false,
};

const BLOCKED: LaunchPolicySummary = {
  ...SUMMARY,
  meteredProviders: ['openai_http', 'dsh_deepseek'],
  blocked: true,
};

const PREVIEW: ReviewSeparationPreview = {
  policy: 'strict',
  active: true,
  conflicts: [{ node_id: 't1', kind: 'self_review', detail: 'same model', suggestions: ['b'] }],
  alternatives: { t1: ['b'] },
  disabled_reasons: {},
};

function memoryStorage(initial: Record<string, string> = {}) {
  const entries = new Map<string, string>(Object.entries(initial));
  return {
    entries,
    getItem: (key: string) => entries.get(key) ?? null,
    setItem: vi.fn((key: string, value: string) => { entries.set(key, value); }),
  };
}

function baseProps(overrides: Partial<LaunchPolicySlotProps> = {}): LaunchPolicySlotProps {
  return {
    locale: 'en',
    summary: SUMMARY,
    subscriptionOnly: false,
    onToggle: vi.fn(),
    reviewSeparation: 'relaxed',
    onReviewSeparationChange: vi.fn(),
    legacyProject: false,
    onConverge: vi.fn(),
    convergeDisabledReason: null,
    preview: null,
    ...overrides,
  };
}

function renderSlot(props: Partial<LaunchPolicySlotProps> = {}): string {
  return renderToStaticMarkup(createElement(LaunchPolicySlot, baseProps(props)));
}

function visibleText(html: string): string {
  return html.replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ').trim();
}

afterEach(() => {
  unmountAll();
  vi.unstubAllGlobals();
});

async function mountSlot(
  props: Partial<LaunchPolicySlotProps> = {},
  storage?: ReturnType<typeof memoryStorage>,
) {
  const onToggle = vi.fn();
  const onReviewSeparationChange = vi.fn();
  const onConverge = vi.fn();
  const merged = baseProps({ ...props, onToggle, onReviewSeparationChange, onConverge });
  const { container, render } = await mount(createElement(LaunchPolicySlot, merged), {
    setup: storage ? ({ win }) => { (win as unknown as { localStorage: unknown }).localStorage = storage; } : undefined,
  });
  const switchOf = () => {
    const [toggle] = collectElements(container, (el) => el.getAttribute('role') === 'switch');
    assert(toggle, 'Missing subscription-only switch');
    return toggle;
  };
  const rerender = (next: Partial<LaunchPolicySlotProps>) =>
    render(createElement(LaunchPolicySlot, { ...merged, ...next }));
  return {
    container,
    onToggle,
    onReviewSeparationChange,
    onConverge,
    switchOf,
    rerender,
  };
}

function click(target: ReturnType<typeof collectElements>[number]) {
  return act(async () => {
    target.dispatchEvent(new Event('click', { bubbles: true, cancelable: true }));
  });
}

describe('LaunchPolicySlot', () => {
  test.each(['en', 'zh'] as const)('renders the localized fallback summary and switch in %s', (locale) => {
    const copy = MESSAGES[locale].guided.m3.launchPolicy;
    const html = renderSlot({ locale });
    const text = visibleText(html);

    expect(html).toContain('data-launch-policy="subscription-only"');
    expect(html).toContain('role="switch"');
    expect(html).toContain('aria-checked="false"');
    expect(text).toContain(copy.title);
    expect(text).toContain(copy.description);
    expect(text).toContain(copy.fallbackTitle);
    expect(text).toContain('codex_sub:gpt-6.3-astra@medium');
    expect(text).toContain('claude_sub:opus@high');
    expect(text).toContain('openai_http:gpt-6.3-astra@medium');
    expect(text).toContain('dsh_opencode:deepseek-v4.1-flash@max');
    expect(text).not.toContain(copy.blockedTitle);
    expect(html).not.toContain('role="alert"');
  });

  test('marks the switch checked when subscriptionOnly is on', () => {
    const html = renderSlot({ subscriptionOnly: true });
    expect(html).toContain('aria-checked="true"');
  });

  test('forwards switch changes through onToggle and stays controlled', async () => {
    const { onToggle, switchOf, rerender } = await mountSlot({ subscriptionOnly: false });
    const toggle = switchOf();
    expect(toggle.getAttribute('aria-checked')).toBe('false');

    await click(toggle);
    expect(onToggle).toHaveBeenCalledExactlyOnceWith(true);
    expect(switchOf().getAttribute('aria-checked')).toBe('false');

    await rerender({ subscriptionOnly: true });
    expect(switchOf().getAttribute('aria-checked')).toBe('true');
    await click(switchOf());
    expect(onToggle).toHaveBeenLastCalledWith(false);
  });

  test('disables the switch when disabled is set', async () => {
    const { onToggle, switchOf } = await mountSlot({ disabled: true });
    const toggle = switchOf();
    expect(toggle.hasAttribute('disabled')).toBe(true);
    await click(toggle);
    expect(onToggle).not.toHaveBeenCalled();
  });

  test.each(['en', 'zh'] as const)('shows the blocked hint and lists metered providers in %s', (locale) => {
    const copy = MESSAGES[locale].guided.m3.launchPolicy;
    const html = renderSlot({ locale, summary: BLOCKED, subscriptionOnly: true });
    const text = visibleText(html);
    const alertStart = html.indexOf('role="alert"');
    expect(alertStart).toBeGreaterThan(-1);
    expect(text).toContain(copy.blockedTitle);
    expect(text).toContain(copy.blockedBody);
    expect(html).toContain('<code>openai_http</code>');
    expect(html).toContain('<code>dsh_deepseek</code>');
    expect(html).toContain('data-blocked="true"');
  });

  test('renders the empty lineup note when there are no roles', () => {
    const html = renderSlot({
      summary: { roles: [], meteredProviders: [], blocked: false },
    });
    expect(visibleText(html)).toContain(MESSAGES.en.guided.m3.launchPolicy.empty);
  });

  test('switches between relaxed, default and strict policies through Segmented', async () => {
    const { container, onReviewSeparationChange, rerender } = await mountSlot({
      locale: 'en',
      reviewSeparation: 'relaxed',
    });
    const radios = () => collectElements(container, (el) => el.getAttribute('role') === 'radio');
    expect(radios().map((radio) => radio.textContent)).toEqual(
      (['relaxed', 'default', 'strict'] as const).map((policy) => policyLabel('en', policy)),
    );
    expect(radios().map((radio) => radio.getAttribute('aria-checked'))).toEqual(['true', 'false', 'false']);

    await click(radios()[1]);
    expect(onReviewSeparationChange).toHaveBeenCalledExactlyOnceWith('default');
    expect(radios()[0].getAttribute('aria-checked')).toBe('true');

    await rerender({ reviewSeparation: 'default' });
    expect(radios().map((radio) => radio.getAttribute('aria-checked'))).toEqual(['false', 'true', 'false']);
    await click(radios()[2]);
    expect(onReviewSeparationChange).toHaveBeenLastCalledWith('strict');
  });

  test('offers default separation once to a legacy relaxed project', async () => {
    const storage = memoryStorage();
    const copy = MESSAGES.en.launch.reviewSeparation;
    const { container, onReviewSeparationChange } = await mountSlot(
      { locale: 'en', reviewSeparation: 'relaxed', legacyProject: true },
      storage,
    );
    expect(container.textContent).toContain(copy.upgrade);
    const useDefault = collectElements(
      container,
      (el) => el.tagName === 'BUTTON' && el.textContent === copy.useDefault,
    )[0];
    assert(useDefault);
    await click(useDefault);
    expect(onReviewSeparationChange).toHaveBeenCalledExactlyOnceWith('default');
    expect(storage.setItem).toHaveBeenCalledWith(REVIEW_SEPARATION_DISMISSED_KEY, '1');
    expect(container.textContent).not.toContain(copy.upgrade);

    const again = renderToStaticMarkup(createElement(LaunchPolicySlot, baseProps({
      locale: 'en',
      reviewSeparation: 'relaxed',
      legacyProject: true,
    })));
    expect(again).not.toContain(copy.upgrade);
  });

  test('dismissing the legacy offer persists the dismissal key', async () => {
    const storage = memoryStorage();
    const copy = MESSAGES.zh.launch.reviewSeparation;
    const { container } = await mountSlot(
      { locale: 'zh', reviewSeparation: 'relaxed', legacyProject: true },
      storage,
    );
    expect(container.textContent).toContain(copy.upgrade);
    const dismiss = collectElements(
      container,
      (el) => el.tagName === 'BUTTON' && el.textContent === copy.dismiss,
    )[0];
    assert(dismiss);
    await click(dismiss);
    expect(storage.setItem).toHaveBeenCalledExactlyOnceWith(REVIEW_SEPARATION_DISMISSED_KEY, '1');
    expect(container.textContent).not.toContain(copy.upgrade);
  });

  test('only offers the legacy upgrade for a legacy project on relaxed policy', () => {
    const copy = MESSAGES.en.launch.reviewSeparation;
    expect(renderSlot({ legacyProject: false })).not.toContain(copy.upgrade);
    expect(renderSlot({ legacyProject: true, reviewSeparation: 'default' })).not.toContain(copy.upgrade);
    expect(renderSlot({ legacyProject: true, reviewSeparation: 'strict' })).not.toContain(copy.upgrade);
  });

  test('renders the converge action only when the preview has conflicts', async () => {
    const copy = MESSAGES.en.launch.reviewSeparation;
    expect(visibleText(renderSlot({
      reviewSeparation: 'strict',
      preview: { ...PREVIEW, conflicts: [] },
    }))).not.toContain(copy.converge);
    expect(visibleText(renderSlot({ reviewSeparation: 'strict', preview: null }))).not.toContain(copy.converge);

    const { container, onConverge } = await mountSlot({
      locale: 'en',
      reviewSeparation: 'strict',
      preview: PREVIEW,
    });
    const converge = collectElements(
      container,
      (el) => el.tagName === 'BUTTON' && el.textContent === copy.converge,
    )[0];
    assert(converge);
    expect(converge.hasAttribute('disabled')).toBe(false);
    await click(converge);
    expect(onConverge).toHaveBeenCalledOnce();
  });

  test('disables the converge action with the supplied reason', async () => {
    const copy = MESSAGES.en.launch.reviewSeparation;
    const { container, onConverge } = await mountSlot({
      locale: 'en',
      reviewSeparation: 'strict',
      preview: PREVIEW,
      convergeDisabledReason: 'Choose a manual reviewer first.',
    });
    const converge = collectElements(
      container,
      (el) => el.tagName === 'BUTTON' && el.textContent === copy.converge,
    )[0];
    assert(converge);
    expect(converge.hasAttribute('disabled')).toBe(true);
    expect(container.textContent).toContain('Choose a manual reviewer first.');
    await click(converge);
    expect(onConverge).not.toHaveBeenCalled();
  });

  test.each(['en', 'zh'] as const)('renders all review separation copy in %s', (locale) => {
    const copy = MESSAGES[locale].launch.reviewSeparation;
    const html = renderSlot({
      locale,
      reviewSeparation: 'relaxed',
      legacyProject: true,
      preview: PREVIEW,
    });
    const text = visibleText(html);
    expect(html).toContain('data-location-id="blueprint.launch-confirm.review-separation"');
    expect(text).toContain(copy.title);
    for (const policy of ['relaxed', 'default', 'strict'] as const) {
      expect(text).toContain(policyLabel(locale, policy));
      const hint = { relaxed: copy.relaxedHint, default: copy.defaultHint, strict: copy.strictHint }[policy];
      expect(visibleText(renderSlot({ locale, reviewSeparation: policy, preview: null }))).toContain(hint);
    }
    expect(text).toContain(copy.upgrade);
    expect(text).toContain(copy.useDefault);
    expect(text).toContain(copy.dismiss);
    expect(text).toContain(copy.converge);
    expect(text).toContain(copy.unresolved);
    expect(visibleText(renderSlot({
      locale,
      reviewSeparation: 'default',
      preview: { ...PREVIEW, active: false, conflicts: [] },
    }))).toContain(copy.inactive);
  });

  describe('reordering fallbacks', () => {
    const summary: LaunchPolicySummary = {
      ...SUMMARY,
      roles: [
        SUMMARY.roles[0],
        { role: 'bulk_worker', primary: 'dsh_opencode:flash', fallback: ['codex_sub:sol'] },
        { role: '1 · UX & Copy', primary: 'claude_sub:fable', fallback: ['codex_sub:sol', 'claude_sub:opus'] },
      ],
    };
    const order = { onChange: vi.fn(), onToast: vi.fn() };
    const reorder = vi.fn((role: string) => role !== '1 · UX & Copy' && order);
    const lists = (container: Awaited<ReturnType<typeof mountSlot>>['container']) =>
      collectElements(container, (el) => el.tagName === 'OL').map((el) => propsOf(el)['data-order'] as OrderListProps);
    const text = (container: Awaited<ReturnType<typeof mountSlot>>['container']) =>
      collectElements(container, (el) => el.hasAttribute('data-launch-policy-role')).map((el) => el.textContent);
    const FIXED = [
      'L2 Critical Executorcodex_sub:gpt-6.3-astra@medium → claude_sub:opus@high → openai_http:gpt-6.3-astra@medium',
      'L3 Bulk Workerdsh_opencode:flash → codex_sub:sol',
      '1 · UX & Copyclaude_sub:fable → codex_sub:sol → claude_sub:opus',
    ];

    test('makes a list only of two or more fallbacks of a role that can be saved', async () => {
      vi.stubGlobal('PointerEvent', class {});
      const { container } = await mountSlot({ summary, reorder });
      await vi.waitFor(async () => {
        await act(async () => {});
        expect(lists(container)).toHaveLength(1);
      });
      expect(lists(container)).toEqual([{
        ...order, items: SUMMARY.roles[0].fallback, label: 'L2 Critical Executor Channel fallback order',
      }]);
      expect(text(container)).toEqual([
        'L2 Critical Executorcodex_sub:gpt-6.3-astra@mediumclaude_sub:opus@high > openai_http:gpt-6.3-astra@medium', FIXED[1], FIXED[2],
      ]);
      // 只有 1 个备用的角色连问都不问。
      expect(reorder.mock.calls.map(([role]) => role)).not.toContain('bulk_worker');
    });

    test.each([
      ['the page cannot save an order', true, undefined],
      ['every role is refused', true, () => false as const],
      ['the browser has no pointer events', false, reorder],
    ])('stays the read-only text when %s', async (_reason, pointer, save) => {
      if (pointer) vi.stubGlobal('PointerEvent', class {});
      const { container } = await mountSlot({ summary, reorder: save });
      expect(lists(container)).toEqual([]);
      expect(text(container)).toEqual(FIXED);
    });
  });

  test('uses tokenized type sizes and no decorative effects in its stylesheet', () => {
    const css = readFileSync(new URL('./LaunchPolicySlot.css', import.meta.url), 'utf8');
    expect(css).toContain('font-size: var(--fs-meta);');
    expect(css).toContain('font-size: var(--fs-body);');
    expect(css).not.toMatch(/font-size:\s+(?!var\(|inherit)/);
    expect(css).not.toMatch(/gradient\(|(?:box|text)-shadow\s*:|drop-shadow\(/i);
  });
});
