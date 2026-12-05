import { act, createElement } from 'react';
import { createRoot } from 'react-dom/client';
import { expect, test, vi } from 'vitest';
import App from './App';
import type { HeaderBarProps } from './components/types';

vi.mock('./components/guided', () => ({
  DecisionInbox: () => null,
  GuidedWorkbench: () => null,
  GlossaryDrawer: () => null,
}));
vi.mock('./components/HeaderBar', () => ({ HeaderBar: vi.fn((_props: HeaderBarProps) => null) }));

const noop = () => {};

test('the inbox and briefing are not polled while the tab is hidden and are read again once it shows', async () => {
  const fetchImpl = vi.fn<typeof fetch>(async (path) => {
    switch (path) {
      case '/api/health': return Response.json({ status: 'ok' });
      case '/api/attention/dismissed': return Response.json({ fingerprints: [] });
      case '/api/runs': return Response.json({ runs: [] });
      case '/api/inbox': return Response.json({ window: 20, items: [] });
      case '/api/briefing': return Response.json({ window: 20, cursor: null, has_attention: false, runs: [] });
      case '/api/briefing/seen': return Response.json({ cursor: null, run_id: null });
      default: throw new Error(`Unexpected request ${path}`);
    }
  });
  const reads = (path: string) => fetchImpl.mock.calls.filter(([url]) => url === path).length;

  const visibility = new Set<() => void>();
  const documentObj = {
    visibilityState: 'visible' as DocumentVisibilityState,
    documentElement: { dataset: {} },
    addEventListener: (type: string, listener: () => void) => { if (type === 'visibilitychange') visibility.add(listener); },
    removeEventListener: (_type: string, listener: () => void) => { visibility.delete(listener); },
    createElement: (tag: string) => new AppNode(tag),
  };
  class AppNode {
    readonly nodeType = 1;
    readonly ownerDocument = documentObj;
    constructor(readonly tagName: string) {}
    addEventListener() {}
    appendChild() {}
    removeChild() {}
    setAttribute() {}
    removeAttribute() {}
  }
  const show = async (state: DocumentVisibilityState) => {
    documentObj.visibilityState = state;
    await act(async () => { visibility.forEach((listener) => listener()); });
  };

  vi.useFakeTimers();
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  vi.stubGlobal('fetch', fetchImpl);
  vi.stubGlobal('document', documentObj);
  vi.stubGlobal('window', {
    location: { hash: '#/blueprint' }, setInterval, clearInterval, HTMLIFrameElement: class HTMLIFrameElement {},
    addEventListener: noop, removeEventListener: noop, localStorage: { getItem: () => null },
  });
  vi.stubGlobal('EventSource', class {
    addEventListener() {}
    removeEventListener() {}
    close() {}
  });

  const root = createRoot(new AppNode('DIV') as unknown as HTMLElement);
  try {
    await act(async () => root.render(createElement(App)));
    const inbox = reads('/api/inbox');
    const briefing = reads('/api/briefing');
    expect(inbox).toBeGreaterThan(0);
    expect(briefing).toBeGreaterThan(0);

    await act(async () => { await vi.advanceTimersByTimeAsync(5000); });
    expect(reads('/api/inbox')).toBe(inbox + 1);
    expect(reads('/api/briefing')).toBe(briefing + 1);

    await show('hidden');
    // Hiding the tab still records the leave, once.
    expect(reads('/api/briefing/seen')).toBe(1);
    await act(async () => { await vi.advanceTimersByTimeAsync(20000); });
    expect(reads('/api/inbox')).toBe(inbox + 1);
    expect(reads('/api/briefing')).toBe(briefing + 1);

    await show('visible');
    expect(reads('/api/inbox')).toBe(inbox + 2);
    expect(reads('/api/briefing')).toBe(briefing + 2);
    await act(async () => { await vi.advanceTimersByTimeAsync(5000); });
    expect(reads('/api/inbox')).toBe(inbox + 3);
    expect(reads('/api/briefing')).toBe(briefing + 3);
    expect(reads('/api/briefing/seen')).toBe(1);
  } finally {
    await act(async () => root.unmount());
    vi.useRealTimers();
    vi.unstubAllGlobals();
  }
});
