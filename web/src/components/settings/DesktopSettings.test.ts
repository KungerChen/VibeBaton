import { act, createElement } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, assert, describe, expect, test, vi } from 'vitest';
import { BatonApiClient, type StudioSettings } from '../../api/client';
import { I18nProvider } from '../../i18n';
import { MESSAGES } from '../../i18n/messages';
import { collectElements, TestDocument, type TestElement } from '../../testSupport/reactDom';
import { DesktopSettings } from './DesktopSettings';

let root: Root | undefined;

afterEach(async () => {
  await act(async () => root?.unmount());
  root = undefined;
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

async function mountDesktopSettings({
  initial = { cli_scan_cache_minutes: 10, show_console_on_launch: false },
  restartResponse = { ok: true, restarting: true, port: 7860 },
}: {
  initial?: StudioSettings;
  restartResponse?: { ok: boolean; restarting: boolean; port: number };
} = {}) {
  let settings = { ...initial };
  let healthCalls = 0;
  const fetchImpl = vi.fn(async (url: string, init?: RequestInit) => {
    if (url === '/api/studio-settings') {
      if (init?.method === 'PUT') {
        settings = { ...settings, ...JSON.parse(String(init.body)) };
      }
      return Response.json(settings);
    }
    if (url === '/api/studio/restart' && init?.method === 'POST') {
      return Response.json(restartResponse, { status: 202 });
    }
    if (url === '/api/health') {
      healthCalls += 1;
      return Response.json({ ok: healthCalls >= 2 }, { status: healthCalls >= 2 ? 200 : 503 });
    }
    return Response.json({ error: 'not stubbed' }, { status: 404 });
  });
  const client = new BatonApiClient('', fetchImpl as unknown as typeof fetch);
  client.mode = 'local';

  const reload = vi.fn();
  const doc = new TestDocument();
  const win = Object.assign(new EventTarget(), {
    document: doc,
    HTMLIFrameElement: class {},
    location: { reload },
    localStorage: { getItem: () => 'en' },
  });
  vi.stubGlobal('document', doc);
  vi.stubGlobal('window', win);
  vi.stubGlobal('fetch', fetchImpl);
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);

  const container = doc.createElement('div');
  doc.body.appendChild(container);
  const testRoot = createRoot(container as unknown as HTMLElement);
  root = testRoot;

  const onToast = vi.fn();
  await act(async () => {
    testRoot.render(createElement(
      I18nProvider,
      { children: createElement(DesktopSettings, { client, onToast }) },
    ));
  });
  await act(async () => { await Promise.resolve(); });

  const find = (attr: string, value = 'true') => collectElements(
    container,
    (node) => node.getAttribute(attr) === value,
  )[0];
  const click = async (node: TestElement) => {
    await act(async () => { node.dispatchEvent(new Event('click', { bubbles: true, cancelable: true })); });
  };
  return { container, fetchImpl, onToast, reload, find, click };
}

describe('DesktopSettings', () => {
  test('toggles show_console_on_launch and persists via /api/studio-settings', async () => {
    const mounted = await mountDesktopSettings();
    const toggle = mounted.find('data-pref-show-console');
    assert(toggle, 'Expected show-console switch');
    expect(toggle.getAttribute('aria-checked')).toBe('false');

    await mounted.click(toggle);
    expect(mounted.find('data-pref-show-console')?.getAttribute('aria-checked')).toBe('true');
    expect(mounted.onToast).toHaveBeenCalledWith(MESSAGES.en.settings.desktop.consoleSaved, 'ok');
    expect(mounted.fetchImpl.mock.calls.some(([u, i]) => u === '/api/studio-settings' && i?.method === 'PUT')).toBe(true);
  });

  test('restart button asks for confirmation, posts restart, and reloads once healthy', async () => {
    vi.useFakeTimers();
    const mounted = await mountDesktopSettings();
    const trigger = mounted.find('data-studio-restart-trigger');
    assert(trigger, 'Expected Restart Studio trigger button');

    await mounted.click(trigger);
    expect(mounted.find('data-studio-restart-confirm-dialog')).toBeDefined();
    expect(mounted.find('data-confirm-open')).toBeDefined();
    expect(mounted.fetchImpl.mock.calls.some(([u]) => u === '/api/studio/restart')).toBe(false);

    const confirmBtn = mounted.find('data-studio-restart-confirm');
    assert(confirmBtn, 'Expected confirm button in modal');
    await mounted.click(confirmBtn);
    await act(async () => { await Promise.resolve(); });
    expect(mounted.find('data-confirm-open')).toBeUndefined();

    expect(mounted.fetchImpl.mock.calls.some(([u, i]) => u === '/api/studio/restart' && i?.method === 'POST')).toBe(true);
    expect(mounted.find('data-studio-restarting')).toBeDefined();

    await act(async () => { await vi.advanceTimersByTimeAsync(1500); });
    expect(mounted.reload).toHaveBeenCalledTimes(1);
  });
});
