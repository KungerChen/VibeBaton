import { act, createElement } from 'react';
import { createRoot } from 'react-dom/client';
import { afterEach, expect, test, vi } from 'vitest';
import { collectElements, propsOf, stubTestDom } from '../../testSupport/reactDom';
import { PageErrorBoundary } from './PageErrorBoundary';

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

test.each([
  ['zh', '页面加载失败，请刷新', '刷新页面', '返回工作台'],
  ['en', 'failed to load', 'Reload page', 'Back to Workbench'],
] as const)('a page that cannot load offers a reload and, where possible, a way back (%s)', async (locale, text, reload, back) => {
  vi.spyOn(console, 'error').mockImplementation(() => {});
  const { win, container, root } = stubTestDom(createRoot, { stubGlobal: vi.stubGlobal });
  const location = { reload: vi.fn() };
  Object.assign(win, { location });
  let broken = true;
  function Page() {
    if (broken) throw new Error('Failed to fetch dynamically imported module');
    return createElement('p', null, 'page body');
  }
  const onBack = vi.fn(() => { broken = false; });
  const button = (label: string) => collectElements(container, (el) => el.tagName === 'BUTTON' && el.textContent === label)[0];
  try {
    await act(async () => root.render(createElement(PageErrorBoundary, { locale, children: createElement(Page) })));
    expect(container.textContent).toContain(text);
    expect(button(back)).toBeUndefined();
    (propsOf(button(reload)).onClick as () => void)();
    expect(location.reload).toHaveBeenCalledOnce();

    await act(async () => root.render(createElement(PageErrorBoundary, { locale, onBack, children: createElement(Page) })));
    await act(async () => { (propsOf(button(back)).onClick as () => void)(); });
    expect(onBack).toHaveBeenCalledOnce();
    expect(container.textContent).toBe('page body');
  } finally {
    await act(async () => root.unmount());
  }
});
