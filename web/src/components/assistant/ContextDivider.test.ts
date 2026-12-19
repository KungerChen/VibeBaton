import { act, createElement } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, describe, expect, test, vi } from 'vitest';
import { TestDocument, collectElements, propsOf, type TestElement } from '../../testSupport/reactDom';
import { ContextDivider } from './ContextDivider';
import type { ContextDivider as ContextDividerData } from './types';

const DIVIDER: ContextDividerData = {
  kind: 'compacted',
  note: 'Kept the recent turns.',
  released_tokens: 1260,
  archived_messages: [
    { role: 'user', content: 'Old question', tool_calls: [], tool_call_id: null },
    { role: 'assistant', content: 'Old answer', tool_calls: [], tool_call_id: null },
  ],
};

let root: Root | undefined;

afterEach(() => {
  if (root) act(() => root!.unmount());
  root = undefined;
  vi.unstubAllGlobals();
});

describe('ContextDivider', () => {
  test('renders the tidied line as a details element with the archived messages and no buttons', () => {
    const html = renderToStaticMarkup(createElement(ContextDivider, { divider: DIVIDER, locale: 'en' }));

    expect(html).toContain('<details');
    expect(html).toContain('<summary');
    expect(html).toContain('Earlier conversation compacted');
    expect(html).toContain('Freed 1.3K');
    expect(html).toContain('Kept the recent turns.');
    expect(html).toContain('Old question');
    expect(html).toContain('Old answer');
    expect(html).not.toContain('<button');
    expect(html).not.toContain('data-toast');
  });

  test('expands to the archived messages when its summary is activated', async () => {
    const document = new TestDocument();
    vi.stubGlobal('document', document);
    vi.stubGlobal('window', { document, HTMLIFrameElement: class HTMLIFrameElement {} });
    vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
    const container = document.createElement('div');
    root = createRoot(container as unknown as HTMLElement);

    await act(async () => {
      root!.render(createElement(ContextDivider, { divider: DIVIDER, locale: 'en' }));
    });

    const details = collectElements(container, (element) => element.tagName === 'DETAILS')[0] as TestElement;
    const summary = collectElements(details, (element) => element.tagName === 'SUMMARY')[0] as TestElement;
    expect(details.attributes['data-context-divider']).toBe('compacted');
    expect(details.attributes['data-expanded']).toBe('false');

    await act(async () => {
      (propsOf(summary).onClick as (event: { preventDefault(): void }) => void)({ preventDefault: vi.fn() });
    });

    expect(details.attributes['data-expanded']).toBe('true');
    expect(details.open || details.hasAttribute('open')).toBe(true);
    expect(container.textContent).toContain('Old question');
    expect(container.textContent).toContain('Old answer');
    expect(collectElements(container, (element) => element.tagName === 'BUTTON')).toEqual([]);
  });

  test('renders assistant archived fenced code without copy buttons', () => {
    const withCode: ContextDividerData = {
      kind: 'compacted',
      note: 'Kept **recent** context.',
      archived_messages: [
        { role: 'assistant', content: 'Run:\n```sh\npytest\n```', tool_calls: [], tool_call_id: null },
      ],
    };
    const html = renderToStaticMarkup(createElement(ContextDivider, { divider: withCode, locale: 'en' }));
    expect(html).toContain('<strong>recent</strong>');
    expect(html).toContain('<pre data-command="true"><code>pytest</code></pre>');
    expect(html).not.toContain('<button');
  });
});
