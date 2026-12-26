// 只测文字：滚动本身要真实浏览器，这里不加载 NumberFlow。
import { act, createElement } from 'react';
import { afterEach, expect, test, vi } from 'vitest';
import { MESSAGES } from '../../i18n/messages';
import { mount, unmountAll } from '../../testSupport/reactDom';
import { formatDollars, formatTokenCount } from '../assistant/strings';
import { formatReportedUsd } from '../inspector/billingFormat';
import { splitNumber } from './NumberFlow';
import { RollingNumber } from './RollingNumber';

vi.mock('@number-flow/react', () => ({ default: () => null }));

afterEach(() => { unmountAll(); vi.unstubAllGlobals(); });

test.each(['en', 'zh'] as const)('the rolling number reads exactly like the text it replaces (%s)', (locale) => {
  const { inspector, guided } = MESSAGES[locale];
  for (const text of [
    ...[0, 0.0125, 0.99996, 3.36, 1234.5].map((usd) => inspector.billingTotalCost(formatReportedUsd(usd, locale))),
    ...[0, 0.9464, 81.4, 0.000123].map((usd) => formatDollars(usd, locale)),
    ...[0, 754, 38_000, 999_950, 1_284_300, 12_345_678_900].map((tokens) => formatTokenCount(tokens, locale)),
    ...[2310, 1_000_000].map((calls) => calls.toLocaleString(locale)),
    guided.relay.overview.tasksDone(3, 8), guided.relay.overview.tasksDone(1200, 1300),
  ]) {
    const parts = splitNumber(text);
    if (!parts) throw new Error(`no number in ${text}`);
    const { value, locales, format, prefix, suffix } = parts.flow;
    const rolled = prefix + new Intl.NumberFormat(locales, format).format(value) + suffix;
    expect(parts.before + rolled + parts.after).toBe(text);
    expect(parts.shown).toBe(rolled);
  }
  expect(splitNumber(inspector.billingTotalCost(inspector.billingNotReported))).toBeNull();
});

test('the text shows at once, and stays when the page cannot load NumberFlow', async () => {
  const load = vi.fn(() => { throw new Error('offline'); });
  vi.doMock('./NumberFlow', load);
  const text = 'Total cost $0.43';
  const plain = await mount(createElement(RollingNumber, { children: text }));
  expect(plain.container.textContent).toBe(text);
  expect(load).not.toHaveBeenCalled();
  vi.stubGlobal('customElements', {});
  await plain.render(createElement(RollingNumber, { children: text }));
  await act(async () => { await vi.dynamicImportSettled(); });
  expect(load).toHaveBeenCalled();
  expect(plain.container.textContent).toBe(text);
});
