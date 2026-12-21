import { act, createElement } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, assert, describe, expect, test, vi } from 'vitest';
import { MESSAGES } from '../../i18n/messages';
import type { LaunchPolicySummary } from '../../lib/launchPolicy';
import { collectElements, stubTestDom } from '../../testSupport/reactDom';
import { LaunchPolicySlot, type LaunchPolicySlotProps } from './LaunchPolicySlot';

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

function baseProps(overrides: Partial<LaunchPolicySlotProps> = {}): LaunchPolicySlotProps {
  return {
    locale: 'en',
    summary: SUMMARY,
    subscriptionOnly: false,
    onToggle: vi.fn(),
    ...overrides,
  };
}

function renderSlot(props: Partial<LaunchPolicySlotProps> = {}): string {
  return renderToStaticMarkup(createElement(LaunchPolicySlot, baseProps(props)));
}

function visibleText(html: string): string {
  return html.replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ').trim();
}

let root: Root | undefined;

afterEach(() => {
  act(() => root?.unmount());
  root = undefined;
  vi.unstubAllGlobals();
});

async function mountSlot(props: Partial<LaunchPolicySlotProps> = {}) {
  const onToggle = vi.fn();
  const merged = baseProps({ ...props, onToggle });
  const { container, root: mounted } = stubTestDom(createRoot, { stubGlobal: vi.stubGlobal });
  const testRoot = mounted as unknown as Root;
  root = testRoot;
  await act(async () => {
    testRoot.render(createElement(LaunchPolicySlot, merged));
  });
  const switchOf = () => {
    const [toggle] = collectElements(container, (el) => el.getAttribute('role') === 'switch');
    assert(toggle, 'Missing subscription-only switch');
    return toggle;
  };
  const rerender = (next: Partial<LaunchPolicySlotProps>) => act(async () => {
    testRoot.render(createElement(LaunchPolicySlot, { ...merged, ...next }));
  });
  return { container, onToggle, switchOf, rerender };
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

  test('uses tokenized type sizes and no decorative effects in its stylesheet', () => {
    const css = readFileSync(new URL('./LaunchPolicySlot.css', import.meta.url), 'utf8');
    expect(css).toContain('font-size: var(--fs-meta);');
    expect(css).toContain('font-size: var(--fs-body);');
    expect(css).not.toMatch(/font-size:\s+(?!var\(|inherit)/);
    expect(css).not.toMatch(/gradient\(|(?:box|text)-shadow\s*:|drop-shadow\(/i);
  });
});
