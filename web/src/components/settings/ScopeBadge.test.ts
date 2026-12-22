/** 范围徽标：16px 图标、键盘可达的 Tooltip，以及与原文案一致的 textContent。 */
import { act, createElement } from 'react';
import { createRoot } from 'react-dom/client';
import { afterEach, expect, test, vi } from 'vitest';
import { I18nProvider } from '../../i18n';
import { MESSAGES } from '../../i18n/messages';
import { collectElements, propsOf, stubTestDom } from '../../testSupport/reactDom';
import { ScopeBadge } from './ScopeBadge';
import { SettingsGroup } from './SettingsLayout';

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

test.each([
  ['en', 'device', 'device', 'monitor'], ['zh', 'device', 'device', 'monitor'],
  ['en', 'project', 'projectDefault', 'folder-git'], ['zh', 'project', 'projectDefault', 'folder-git'],
] as const)('%s %s badge names its icon and explains it on focus', async (locale, scope, key, icon) => {
  vi.useFakeTimers();
  const name = MESSAGES[locale].settings[key];
  const { doc, container, root } = stubTestDom(createRoot, { locale, stubGlobal: vi.stubGlobal });
  try {
    await act(async () => root.render(createElement(I18nProvider, null, createElement(ScopeBadge, { scope, id: 'badge' }))));
    const [badge] = collectElements(container, (el) => el.getAttribute('data-scope') === scope);
    expect(badge.getAttribute('id')).toBe('badge');
    expect(badge.getAttribute('class')?.split(' ')).toContain('settings-scope-badge');
    expect(propsOf(badge).tabIndex).toBe(0);
    expect(badge.textContent).toBe(name);
    expect(collectElements(badge, (el) => el.getAttribute('class') === 'sr-only').map((el) => el.textContent)).toEqual([name]);
    const [svg] = collectElements(badge, (el) => el.tagName.toLowerCase() === 'svg');
    expect(['width', 'height', 'aria-hidden'].map((attr) => svg.getAttribute(attr))).toEqual(['16', '16', 'true']);
    expect(svg.getAttribute('class')).toContain(`lucide-${icon}`);

    const tooltips = () => collectElements(doc.body, (el) => el.getAttribute('role') === 'tooltip');
    expect(tooltips()).toHaveLength(0);
    act(() => (propsOf(container.querySelectorAll('.ui-tooltip-trigger')[0]).onFocus as () => void)());
    act(() => { vi.advanceTimersByTime(400); });
    expect(tooltips().map((el) => el.textContent)).toEqual([name]);
    expect(badge.getAttribute('aria-describedby')).toBe(tooltips()[0].getAttribute('id'));
    expect(badge.textContent).toBe(name);
  } finally {
    await act(async () => root.unmount());
  }
});

test('a settings group keeps the scope in its heading', async () => {
  const { container, root } = stubTestDom(createRoot, { locale: 'en', stubGlobal: vi.stubGlobal });
  await act(async () => root.render(createElement(I18nProvider, null,
    createElement(SettingsGroup, { title: 'Limits', scope: 'project', children: null }))));
  expect(collectElements(container, (el) => el.tagName === 'H3')[0].textContent)
    .toBe('Limits' + MESSAGES.en.settings.projectDefault);
  await act(async () => root.unmount());
});
