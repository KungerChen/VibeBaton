import { act, createElement } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, describe, expect, test, vi } from 'vitest';
import type { Locale } from '../../i18n/messages';
import { collectElements, propsOf, TestDocument } from '../../testSupport/reactDom';
import { ModeToggle } from './ModeToggle';
import { ASSISTANT_STRINGS } from './strings';
import type { ConversationMode } from './types';

let root: Root | undefined;

afterEach(() => {
  if (root) act(() => root!.unmount());
  root = undefined;
  vi.unstubAllGlobals();
});

async function mountToggle(mode: ConversationMode, disabled = false) {
  const document = new TestDocument();
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  vi.stubGlobal('document', document);
  vi.stubGlobal('window', {
    document, HTMLIFrameElement: class HTMLIFrameElement {}, addEventListener: vi.fn(), removeEventListener: vi.fn(),
  });
  const onChange = vi.fn();
  const container = document.createElement('div');
  root = createRoot(container as unknown as HTMLElement);
  await act(async () => {
    root!.render(createElement(ModeToggle, { mode, onChange, locale: 'en', disabled }));
  });
  const options = collectElements(container, (element) => element.tagName === 'BUTTON');
  return { options, onChange };
}

describe('ModeToggle', () => {
  test.each(['en', 'zh'] as const)('shows both scopes with the current one pressed (%s)', (locale: Locale) => {
    const copy = ASSISTANT_STRINGS[locale].conversationMode;
    const html = renderToStaticMarkup(createElement(ModeToggle, {
      mode: 'temporary', onChange: vi.fn(), locale,
    }));

    expect(html).toContain(`aria-label="${copy.label}"`);
    expect(html).toContain(`>${copy.labels.project}</button>`);
    expect(html).toContain(`>${copy.labels.temporary}</button>`);
    const pressed = [...html.matchAll(/<button[^>]*aria-pressed="true"[^>]*>([^<]*)<\/button>/g)]
      .map((match) => match[1]);
    const unpressed = [...html.matchAll(/<button[^>]*aria-pressed="false"[^>]*>([^<]*)<\/button>/g)]
      .map((match) => match[1]);
    expect(pressed).toEqual([copy.labels.temporary]);
    expect(unpressed).toEqual([copy.labels.project]);
  });

  test('reports a switch to the other scope once and ignores the active scope', async () => {
    const { options, onChange } = await mountToggle('project');
    const [project, temporary] = options;

    await act(async () => { (propsOf(temporary).onClick as () => void)(); });
    expect(onChange).toHaveBeenCalledExactlyOnceWith('temporary');

    await act(async () => { (propsOf(project).onClick as () => void)(); });
    expect(onChange).toHaveBeenCalledTimes(1);
  });

  test('disables both scopes while an answer is generating', async () => {
    const { options, onChange } = await mountToggle('project', true);

    expect(options.map((option) => option.hasAttribute('disabled'))).toEqual([true, true]);
    await act(async () => { (propsOf(options[1]).onClick as () => void)(); });
    expect(onChange).not.toHaveBeenCalled();
  });
});
