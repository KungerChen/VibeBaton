import { act, createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, describe, expect, test, vi } from 'vitest';
import type { Locale } from '../../i18n/messages';
import { collectElements, mount, propsOf, unmountAll } from '../../testSupport/reactDom';
import { ModeToggle } from './ModeToggle';
import { PANEL_COPY } from './panelCopy';
import type { ConversationMode } from './types';

afterEach(() => {
  unmountAll();
  vi.unstubAllGlobals();
});

async function mountToggle(mode: ConversationMode, disabled = false) {
  const onChange = vi.fn();
  const { container } = await mount(createElement(ModeToggle, { mode, onChange, locale: 'en', disabled }));
  const options = collectElements(container, (element) => element.tagName === 'BUTTON');
  return { options, onChange };
}

describe('ModeToggle', () => {
  test.each(['en', 'zh'] as const)('labels the pressed temporary scope transition (%s)', (locale: Locale) => {
    const html = renderToStaticMarkup(createElement(ModeToggle, {
      mode: 'temporary', onChange: vi.fn(), locale,
    }));

    expect(html).toContain(`aria-label="${PANEL_COPY[locale].disableTemporary}"`);
    expect(html).toContain('aria-pressed="true"');
    expect(html.match(/<button/g)).toHaveLength(1);
  });

  test.each([['project', 'temporary'], ['temporary', 'project']] as const)('switches from %s to %s', async (from, to) => {
    const { options, onChange } = await mountToggle(from);

    await act(async () => { (propsOf(options[0]).onClick as () => void)(); });
    expect(onChange).toHaveBeenCalledExactlyOnceWith(to);
  });

  test('disables the switch while an answer is generating', async () => {
    const { options, onChange } = await mountToggle('project', true);

    expect(options[0].hasAttribute('disabled')).toBe(true);
    await act(async () => { (propsOf(options[0]).onClick as () => void)(); });
    expect(onChange).not.toHaveBeenCalled();
  });
});
