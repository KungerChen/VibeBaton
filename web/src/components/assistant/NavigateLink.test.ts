import { act, createElement } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, expect, test, vi } from 'vitest';
import type { Locale } from '../../i18n/messages';
import { formatRoute } from '../../lib/hashRoute';
import { collectElements, propsOf, TestDocument } from '../../testSupport/reactDom';
import { NavigateLink } from './NavigateLink';
import { ASSISTANT_STRINGS } from './strings';
import type { StudioDestination } from './types';

let root: Root | undefined;

afterEach(() => {
  if (root) act(() => root!.unmount());
  root = undefined;
  vi.unstubAllGlobals();
});

test.each<[Locale, StudioDestination, string]>([
  ['en', { view: 'settings', section: 'providers' }, 'Providers'],
  ['zh', { view: 'run', runId: 'run/one two', stage: 'signoff' }, '验收'],
])('renders the %s label as one native hash link', (locale, route, label) => {
  const workspace = { path: '/project', generation: 1 };
  const html = renderToStaticMarkup(createElement(NavigateLink, {
    route, label, locale, sourceWorkspace: workspace, verifiedWorkspace: workspace,
  }));
  const copy = ASSISTANT_STRINGS[locale];

  expect(html.match(/<a\b/g) ?? []).toHaveLength(1);
  const link = html.match(/<a\b[^>]*>[\s\S]*?<\/a>/)?.[0] ?? '';
  const destination = route.view === 'run' ? { ...route, workspacePath: workspace.path } : route;
  expect(link).toContain(`href="${formatRoute(destination)}"`);
  expect(link).toContain(copy.navigateOpen);
  expect(link).toContain(label);
  expect(link).not.toMatch(/tabindex|role=/i);
});

test('mounts without changing the location and leaves one focusable anchor', async () => {
  const document = new TestDocument();
  const location = { hash: '#/blueprint' };
  const pushState = vi.fn();
  const replaceState = vi.fn();
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  vi.stubGlobal('document', document);
  vi.stubGlobal('window', {
    document,
    HTMLIFrameElement: class HTMLIFrameElement {},
    location,
    history: { pushState, replaceState },
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
  });
  const container = document.createElement('div');
  root = createRoot(container as unknown as HTMLElement);

  await act(async () => {
    root!.render(createElement(NavigateLink, {
      route: { view: 'settings', section: 'assistant' },
      label: '助手',
      locale: 'zh',
    }));
  });

  expect(location.hash).toBe('#/blueprint');
  expect(pushState).not.toHaveBeenCalled();
  expect(replaceState).not.toHaveBeenCalled();

  const anchors = collectElements(container, (element) => element.tagName === 'A');
  expect(anchors).toHaveLength(1);
  const [link] = anchors;
  expect(link.attributes.href).toBe('#/settings/assistant');
  expect(link.attributes.tabindex).toBeUndefined();
  expect(link.attributes.role).toBeUndefined();
  expect(link.textContent).toBe('打开 助手');
  link.focus();
  expect(document.activeElement).toBe(link);
});

test('an explicit jump counts down, can be cancelled, and never repeats after a remount', async () => {
  vi.useFakeTimers();
  try {
    const document = new TestDocument();
    const location = { hash: '#/blueprint' };
    vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
    vi.stubGlobal('document', document);
    vi.stubGlobal('window', {
      document, HTMLIFrameElement: class HTMLIFrameElement {}, location,
      history: { pushState: vi.fn(), replaceState: vi.fn() }, addEventListener: vi.fn(), removeEventListener: vi.fn(),
    });
    const workspace = { path: '/project', generation: 1 };
    const route: StudioDestination = { view: 'run', runId: 'run-1', stage: 'build' };
    const mount = async (autoGo: object) => {
      const container = document.createElement('div');
      root = createRoot(container as unknown as HTMLElement);
      await act(async () => {
        root!.render(createElement(NavigateLink, {
          route, label: 'Build', locale: 'en', sourceWorkspace: workspace, verifiedWorkspace: workspace, autoGo,
        }));
      });
      return container;
    };

    const jump = {};
    const container = await mount(jump);
    expect(container.textContent).toContain('Opening Build in 3s');
    for (let second = 0; second < 3; second += 1) await act(async () => { vi.advanceTimersByTime(1000); });
    expect(location.hash).toBe(formatRoute({ ...route, workspacePath: workspace.path }));
    act(() => root!.unmount());

    location.hash = '#/blueprint';
    await mount(jump);
    for (let second = 0; second < 5; second += 1) await act(async () => { vi.advanceTimersByTime(1000); });
    expect(location.hash).toBe('#/blueprint');
    act(() => root!.unmount());

    const cancelled = await mount({});
    const cancel = collectElements(cancelled, (element) => element.tagName === 'BUTTON')[0];
    await act(async () => { (propsOf(cancel).onClick as () => void)(); });
    for (let second = 0; second < 5; second += 1) await act(async () => { vi.advanceTimersByTime(1000); });
    expect(location.hash).toBe('#/blueprint');
    expect(cancelled.textContent).not.toContain('Opening');
  } finally {
    vi.useRealTimers();
  }
});
