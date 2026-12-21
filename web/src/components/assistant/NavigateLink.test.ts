import { act, createElement } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, expect, test, vi } from 'vitest';
import type { Locale } from '../../i18n/messages';
import { formatRoute } from '../../lib/hashRoute';
import { collectElements, propsOf, stubTestDom } from '../../testSupport/reactDom';
import { AssistantApiClient } from './api';
import { NavigateLink, type NavigateLinkProps } from './NavigateLink';
import { ASSISTANT_STRINGS } from './strings';
import type { ChatEvent, NavigateView, StudioDestination } from './types';

let root: Root | undefined;

function unmountLink() {
  if (root) act(() => root!.unmount());
  root = undefined;
}

afterEach(() => {
  unmountLink();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

test.each<[Locale, StudioDestination, string]>([
  ['en', { view: 'settings', section: 'providers' }, 'Providers'],
  ['zh', { view: 'run', runId: 'run/one two', stage: 'signoff' }, '验收'],
])('renders the %s label as one native hash link', (locale, route, label) => {
  const workspace = { workspace_key: 'abc', path: '/project', generation: 1 };
  const html = renderToStaticMarkup(createElement(NavigateLink, {
    route, label, locale, sourceWorkspace: workspace, verifiedWorkspace: workspace,
  }));
  const copy = ASSISTANT_STRINGS[locale];

  expect(html.match(/<a\b/g) ?? []).toHaveLength(1);
  const link = html.match(/<a\b[^>]*>[\s\S]*?<\/a>/)?.[0] ?? '';
  const destination = route.view === 'run' ? { ...route, workspaceKey: workspace.workspace_key } : route;
  expect(link).toContain(`href="${formatRoute(destination)}"`);
  expect(link).toContain(copy.navigateOpen);
  expect(link).toContain(label);
  expect(link).not.toMatch(/tabindex|role=/i);
});

function testWindow() {
  const { doc: document, win } = stubTestDom(() => ({ render() {}, unmount() {} }), { stubGlobal: vi.stubGlobal });
  const location = { hash: '#/blueprint' };
  const pushState = vi.fn();
  const replaceState = vi.fn();
  Object.assign(win, { location, history: { pushState, replaceState } });
  return { document, location, pushState, replaceState };
}

function mountLink(document: ReturnType<typeof testWindow>['document'], props: NavigateLinkProps) {
  const container = document.createElement('div');
  root = createRoot(container as unknown as HTMLElement);
  act(() => root!.render(createElement(NavigateLink, props)));
  return container;
}

test('mounts without changing the location and leaves one focusable anchor', () => {
  const { document, location, pushState, replaceState } = testWindow();
  const container = mountLink(document, {
    route: { view: 'settings', section: 'assistant' },
    label: '助手',
    locale: 'zh',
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

async function streamedLink(fields: {
  route: string;
  label: string;
  navigate_now?: boolean;
  navigate_now_ignored?: 'dialog';
}): Promise<NavigateView> {
  const session_id = 'navigation-test';
  const stream = `event: navigate\ndata: ${JSON.stringify({ session_id, ...fields })}\n\n`
    + `event: done\ndata: ${JSON.stringify({ session_id })}\n\n`;
  const client = new AssistantApiClient(async () => new Response(stream, {
    headers: { 'Content-Type': 'text/event-stream' },
  }));
  const events: ChatEvent[] = [];
  await client.startChat({ message: 'Open the view', view: {} }, (event) => events.push(event)).finished;
  const [event] = events;
  if (event?.type !== 'navigate') throw new Error('Expected a navigation event');
  return event.navigate;
}

test('keeps workspace first in a parameterised run link and automatically opens it only once', async () => {
  const navigate = await streamedLink({
    route: '#/run/run%2Fone%20two/build?task=M2-T3&dock=gates', label: 'Build task', navigate_now: true,
  });
  const workspace = { workspace_key: 'abc', path: 'D:\\Studio & Work', generation: 1 };
  const props = { ...navigate, locale: 'en', sourceWorkspace: workspace, verifiedWorkspace: workspace } as const;
  const href = '#/run/run%2Fone%20two/build?ws=abc&task=M2-T3&dock=gates';
  vi.useFakeTimers();
  const { document, location } = testWindow();
  const container = mountLink(document, props);
  const [link] = collectElements(container, (element) => element.tagName === 'A');
  expect(link.attributes.href).toBe(href);
  expect(container.textContent).toContain('Opening Build task in 3s');
  act(() => { vi.advanceTimersByTime(1000); });
  expect(container.textContent).toContain('Opening Build task in 2s');
  act(() => { vi.advanceTimersByTime(1000); });
  expect(location.hash).toBe('#/blueprint');
  act(() => { vi.advanceTimersByTime(1000); });
  expect(location.hash).toBe(href);

  unmountLink();
  location.hash = '#/blueprint';
  const remounted = mountLink(document, props);
  expect(remounted.textContent).toBe('Open Build task');
  act(() => { vi.advanceTimersByTime(3000); });
  expect(location.hash).toBe('#/blueprint');
});

test('cancels the countdown and keeps the same link available after reopening', async () => {
  const navigate = await streamedLink({ route: '#/settings/assistant', label: '助手', navigate_now: true });
  const props = { ...navigate, locale: 'zh' } as const;
  vi.useFakeTimers();
  const { document, location } = testWindow();
  const container = mountLink(document, props);
  const [cancel] = collectElements(container, (element) => element.tagName === 'BUTTON');
  expect(cancel.textContent).toBe('取消');
  act(() => (propsOf(cancel).onClick as () => void)());
  expect(container.textContent).toBe('打开 助手');
  unmountLink();
  expect(mountLink(document, props).textContent).toBe('打开 助手');
  act(() => { vi.advanceTimersByTime(3000); });
  expect(location.hash).toBe('#/blueprint');
});

test.each([
  { route: '#/settings/data?dialog=pricing', label: 'Model pricing' },
  { route: '#/settings/data?dialog=pricing', label: 'Model pricing', navigate_now: true, navigate_now_ignored: 'dialog' as const },
  { route: '#/blueprint?overlay=briefing', label: 'Morning briefing', navigate_now: true },
])('renders dialog address $route as a link without a countdown', async (payload) => {
  const navigate = await streamedLink(payload);
  vi.useFakeTimers();
  const { document, location } = testWindow();
  const container = mountLink(document, { ...navigate, locale: 'en' });
  const [link] = collectElements(container, (element) => element.tagName === 'A');
  expect(link.attributes.href).toBe(payload.route);
  expect(container.textContent).toBe(`Open ${payload.label}`);
  act(() => { vi.advanceTimersByTime(3000); });
  expect(location.hash).toBe('#/blueprint');
});

test('styles the link as a compact pill in both themes, never as underlined text', async () => {
  const { readFileSync } = await vi.importActual<{ readFileSync(path: URL, encoding: 'utf8'): string }>('node:fs');
  const css = readFileSync(new URL('./NavigateLink.css', import.meta.url), 'utf8').replace(/\/\*[\s\S]*?\*\//g, '');
  const rule = (selector: string) => css.slice(css.indexOf(`${selector} {`)).split('}')[0];

  expect(css).not.toMatch(/text-decoration\s*:\s*underline/);
  expect(css).not.toMatch(/data-theme|#[0-9a-f]{3,8}\b|rgba?\(|--warning|--status-/i);
  const pill = rule('.assistant-navigate-link');
  expect(pill).toContain('border-radius: 999px');
  expect(pill).toContain('text-decoration: none');
  expect(pill).toContain('background: var(--secondary)');
  expect(pill).toContain('max-width: 100%');
  expect(rule('.assistant-navigate-link[data-navigate-elsewhere]')).toContain('background: transparent');
});
