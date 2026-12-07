import { act, createElement } from 'react';
import { createRoot } from 'react-dom/client';
import { afterEach, describe, expect, test, vi } from 'vitest';
import { formatRoute, parseHash, useHashRoute, type Route } from './hashRoute';

describe('hashRoute parseHash and formatRoute', () => {
  test('round-trips workbench, Lab, and settings routes', () => {
    const cases: [string, Exclude<Route, { view: 'none' }>][] = [
      ['#/blueprint', { view: 'blueprint' }],
      ['#/run/run-20261129-abc123/build', { view: 'run', runId: 'run-20261129-abc123', stage: 'build' }],
      ['#/run/run-20261129-abc123/signoff', { view: 'run', runId: 'run-20261129-abc123', stage: 'signoff' }],
      ['#/lab', { view: 'lab' }],
      ['#/settings/providers', { view: 'settings', section: 'providers' }],
      ['#/settings/assistant', { view: 'settings', section: 'assistant' }],
    ];

    for (const [hash, route] of cases) {
      expect(parseHash(hash)).toEqual(route);
      expect(formatRoute(route)).toBe(hash);
    }
  });

  test('preserves #recipe= shared recipe links into Lab', () => {
    const recipeHash = '#recipe=eyJ2IjoxfQ';
    const parsed = parseHash(recipeHash);
    expect(parsed).toEqual({ view: 'lab', recipeHash });
    expect(formatRoute({ view: 'lab', recipeHash })).toBe(recipeHash);
  });

  test('preserves the source project in assistant run links', () => {
    const route = { view: 'run', runId: 'run-1', stage: 'signoff', workspacePath: 'D:\\projects\\甲 + 乙' } as const;
    expect(parseHash(formatRoute(route))).toEqual(route);
    expect(parseHash('#/run/run-1/signoff?workspace=')).toEqual({ view: 'none' });
    expect(parseHash('#/run/run-1/signoff?workspace=A&workspace=B')).toEqual({ view: 'none' });
  });

  test('URL-encodes and decodes runId and rejects invalid hashes', () => {
    const encoded = formatRoute({ view: 'run', runId: 'run/a b', stage: 'build' });
    expect(encoded).toBe('#/run/run%2Fa%20b/build');
    expect(parseHash(encoded)).toEqual({ view: 'run', runId: 'run/a b', stage: 'build' });

    const invalid = [
      '',
      '#',
      '#/',
      '#/unknown',
      '#/run/only-id',
      '#/run/id/invalid',
      '#/run//build',
      '#/run/%E0%A4%A/build',
    ];
    for (const hash of invalid) {
      expect(parseHash(hash), hash).toEqual({ view: 'none' });
    }
  });
});

describe('useHashRoute', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  test('reads initial hash, reacts to hashchange, and supports push vs replace navigation', async () => {
    let currentHash = '#/run/run-20261129-abc123/build';
    let pushCount = 0;
    const hashchangeListeners = new Set<() => void>();

    const locationStub = {
      get hash() {
        return currentHash;
      },
      set hash(next: string) {
        if (next === currentHash) return;
        currentHash = next;
        pushCount += 1;
      },
    };
    const replaceState = vi.fn((_data: unknown, _unused: string, url?: string | URL | null) => {
      if (typeof url === 'string' && url.startsWith('#')) {
        currentHash = url;
      }
    });
    const windowStub = {
      HTMLIFrameElement: class HTMLIFrameElement {},
      location: locationStub,
      history: { replaceState },
      addEventListener: vi.fn((type: string, cb: () => void) => {
        if (type === 'hashchange') hashchangeListeners.add(cb);
      }),
      removeEventListener: vi.fn((type: string, cb: () => void) => {
        if (type === 'hashchange') hashchangeListeners.delete(cb);
      }),
    };

    const documentObj = {
      createElement: (tag: string) => new TestNode(tag),
      createElementNS: (_ns: string, tag: string) => new TestNode(tag),
      createTextNode: (text: string) => new TestNode('#text', text),
      addEventListener() {},
      removeEventListener() {},
    };
    class TestNode {
      readonly nodeType: number;
      readonly ownerDocument = documentObj;
      readonly children: TestNode[] = [];
      readonly style = {};
      readonly attrs = new Map<string, string>();
      parentNode: TestNode | null = null;
      constructor(readonly tagName: string, public textContent = '') {
        this.nodeType = tagName === '#text' ? 3 : 1;
      }
      addEventListener() {}
      removeEventListener() {}
      setAttribute(k: string, v: string) { this.attrs.set(k, v); }
      removeAttribute(k: string) { this.attrs.delete(k); }
      appendChild(c: TestNode) { this.insertBefore(c, null); }
      insertBefore(c: TestNode, s: TestNode | null) {
        const idx = s ? this.children.indexOf(s) : this.children.length;
        this.children.splice(idx, 0, c);
        c.parentNode = this;
      }
      removeChild(c: TestNode) {
        this.children.splice(this.children.indexOf(c), 1);
        c.parentNode = null;
      }
    }

    vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
    vi.stubGlobal('document', documentObj);
    vi.stubGlobal('window', windowStub);

    let snapshot!: ReturnType<typeof useHashRoute>;
    function Harness() {
      snapshot = useHashRoute();
      return createElement('div', null, snapshot.route.view);
    }

    const container = new TestNode('DIV');
    const root = createRoot(container as unknown as HTMLElement);

    try {
      await act(async () => {
        root.render(createElement(Harness));
      });
      expect(snapshot?.route).toEqual({ view: 'run', runId: 'run-20261129-abc123', stage: 'build' });

      // Simulate browser Back/Forward changing location.hash and firing hashchange.
      currentHash = '#/run/run-20261129-abc123/signoff';
      await act(async () => {
        for (const listener of hashchangeListeners) listener();
      });
      expect(snapshot?.route).toEqual({ view: 'run', runId: 'run-20261129-abc123', stage: 'signoff' });

      // Push navigation assigns window.location.hash.
      const pushesBefore = pushCount;
      await act(async () => {
        snapshot?.navigate({ view: 'lab' });
      });
      expect(windowStub.location.hash).toBe('#/lab');
      expect(pushCount).toBe(pushesBefore + 1);
      expect(replaceState).not.toHaveBeenCalled();
      expect(snapshot?.route).toEqual({ view: 'lab' });

      // Replace navigation calls history.replaceState without pushing and updates route immediately.
      const pushesBeforeReplace = pushCount;
      await act(async () => {
        snapshot?.navigate({ view: 'blueprint' }, { replace: true });
      });
      expect(replaceState).toHaveBeenCalledTimes(1);
      expect(replaceState).toHaveBeenCalledWith(null, '', '#/blueprint');
      expect(pushCount).toBe(pushesBeforeReplace);
      expect(snapshot?.route).toEqual({ view: 'blueprint' });
      for (const hash of ['#/settings', '#/settings/', '#/settings/unknown']) {
        currentHash = hash;
        await act(async () => { for (const listener of hashchangeListeners) listener(); });
        expect(snapshot.route).toEqual({ view: 'settings', section: 'preferences' });
        expect(currentHash).toBe('#/settings/preferences');
        expect(pushCount).toBe(pushesBeforeReplace);
      }
    } finally {
      await act(async () => {
        root.unmount();
      });
      expect(windowStub.removeEventListener).toHaveBeenCalled();
    }
  });
});
