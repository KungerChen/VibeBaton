import { act, createElement } from 'react';
import { createRoot } from 'react-dom/client';
import { afterEach, describe, expect, test, vi } from 'vitest';
import links from '../../../tests/fixtures/deep_link_cases.json';
import fixture from '../../../tests/fixtures/studio_location_cases.json';
import { formatRoute, locationOf, parseHash, useHashRoute, type Route } from './hashRoute';
import { STUDIO_LOCATIONS } from './locations.gen';

type Destination = Exclude<Route, { view: 'none' }>;

function withRoutePath(id: string, next: string, run: () => void): void {
  const entry = STUDIO_LOCATIONS.find((candidate) => candidate.id === id);
  const route = entry?.route;
  if (!route) throw new Error(`${id} has no route`);
  const mutable = route as { path: string | null };
  const original = mutable.path;
  try {
    mutable.path = next;
    run();
  } finally {
    mutable.path = original;
  }
}

function parseLegal(hash: string): Destination {
  const route = parseHash(hash);
  if (route.view === 'none' || route.invalidParams) throw new Error(`Expected a legal route: ${hash}`);
  return route;
}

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

  test.each(links)('matches Python deep link $name', ({ args, expected }) => {
    const hash = expected.slice(expected.indexOf('#'));
    const route = parseLegal(hash);
    const query = new URLSearchParams(hash.split('?')[1]);
    expect(route).toEqual({ view: 'run', stage: 'build', runId: args.run_id,
      workspaceKey: query.get('ws') ?? undefined, decisionId: query.get('decision') ?? undefined,
      policyVersion: query.has('pv') ? args.policy_version : undefined });
    expect(formatRoute(route)).toBe(hash);
    expect(parseHash(formatRoute(route))).toEqual(route);
  });

  test('reads legacy paths without writing them', () => {
    const route = { view: 'run', runId: 'run-1', stage: 'signoff', workspacePath: 'D:\\projects\\甲 + 乙' } as const;
    expect(parseHash('#/run/run-1/signoff?workspace=' + encodeURIComponent(route.workspacePath))).toEqual(route);
    expect(decodeURIComponent(formatRoute({ ...route, workspaceKey: 'abc' }))).not.toMatch(/workspace=|[A-Z]:|\\|\/projects\//);
    expect(parseHash('#/run/run-1/signoff?workspace=')).toEqual({ view: 'none' });
    expect(parseHash('#/run/run-1/signoff?workspace=A&workspace=B')).toEqual({ view: 'none' });
  });

  test.each(['ws=', 'ws=a&ws=b', 'workspace=A&ws=b', 'ws=D%3A%5Cdemo'])('rejects unsafe scope %s', query => {
    expect(parseHash('#/run/r/build?' + query)).toEqual({ view: 'none' });
  });

  test.each(['decision=', 'decision=a&decision=b', 'pv=', 'pv=0&pv=1'])('rejects invalid locator %s', query => {
    expect(parseHash('#/run/r/build?ws=a&' + query)).toMatchObject({ workspaceKey: 'a', invalidParams: true });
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

  test('keeps a run page and workspace when another parameter is unregistered', () => {
    // RFC M1-T3: a run address with an unregistered parameter used to drop the
    // query (or the whole route when no workspace was present). It now keeps the
    // page and any legal workspace and reports invalidParams instead.
    expect(parseHash('#/run/run-1/signoff?workspace=A&unregistered=1')).toEqual({
      view: 'run', runId: 'run-1', stage: 'signoff', workspacePath: 'A', invalidParams: true,
    });
    // A second '?' is data, not a second query delimiter: URLSearchParams removes
    // only the first one, leaving an unregistered parameter named '?task'.
    expect(parseHash('#/run/r1/build??task=T1')).toEqual({
      view: 'run', runId: 'r1', stage: 'build', invalidParams: true,
    });
  });

  test('matches every shared Studio location fixture case', () => {
    for (const testCase of fixture.cases) {
      expect(parseHash(testCase.route), testCase.id).toEqual(testCase.ts);
    }
  });

  test('decodes query values with URLSearchParams semantics', () => {
    expect(parseHash('#/run/r1/build?workspace=a+b%2Bc')).toEqual({
      view: 'run', runId: 'r1', stage: 'build', workspacePath: 'a b+c',
    });
    expect(parseHash('#/run/r1/build?task=a+b%2Bc')).toEqual({
      view: 'run', runId: 'r1', stage: 'build', location: 'run.build.task', params: { task: 'a b+c' },
    });
  });

  test('treats prototype-named parameters as unregistered', () => {
    for (const name of ['__proto__', 'constructor', 'toString']) {
      expect(parseHash(`#/blueprint?${name}=1`), name).toEqual({ view: 'blueprint', invalidParams: true });
    }
  });

  test.each(STUDIO_LOCATIONS.filter(({ assistant, kind }) => assistant === 'allowed' && kind !== 'page'))(
    'rejects the example after removing $id from the registry',
    ({ id }) => {
      const example = fixture.cases.find(({ py }) => py.subs?.length === 1 && py.subs[0][0] === id);
      if (!example) throw new Error(`Missing shared route example for ${id}`);

      const { location, params, ...page } = parseLegal(example.route);
      expect(location).toBe(id);

      const registry = STUDIO_LOCATIONS.filter((entry) => entry.id !== id);
      expect(parseHash(example.route, registry)).toEqual({ ...page, invalidParams: true });
    },
  );

  test('rejects settings pages deleted from an injected registry', () => {
    const registry = STUDIO_LOCATIONS.filter((entry) => entry.id !== 'settings.assistant');
    // A known section missing from the registry is not an unknown section: it must
    // not silently fall back to Preferences.
    expect(parseHash('#/settings/assistant', registry)).toEqual({ view: 'none' });
    expect(parseHash('#/settings/assistant?group=expression', registry)).toEqual({ view: 'none' });
    // A section that was never registered still aliases to Preferences.
    expect(parseHash('#/settings/unknown', registry)).toEqual({ view: 'settings', section: 'preferences' });
  });

  test('formats addresses from the generated registry paths', () => {
    withRoutePath('page.blueprint', '/plan', () => {
      expect(parseHash('#/plan')).toEqual({ view: 'blueprint' });
      expect(formatRoute({ view: 'blueprint' })).toBe('#/plan');
    });
    withRoutePath('run.build', '/jobs/{runId}/build', () => {
      expect(parseHash('#/jobs/r1/build')).toEqual({ view: 'run', runId: 'r1', stage: 'build' });
      expect(formatRoute({ view: 'run', runId: 'r1', stage: 'build' })).toBe('#/jobs/r1/build');
    });
  });

  test('formatRoute places workspace first and follows registry order', () => {
    expect(formatRoute({
      view: 'run', runId: 'r1', stage: 'build', workspaceKey: 'abc',
      location: 'run.build.task', params: { task: 'M1-T2' },
    })).toBe('#/run/r1/build?ws=abc&task=M1-T2');
    expect(formatRoute({
      view: 'run', runId: 'r1', stage: 'signoff',
      location: 'run.signoff.criterion', params: { criterion: '3', section: 'evidence' },
    })).toBe('#/run/r1/signoff?section=evidence&criterion=3');
    expect(formatRoute({
      view: 'run', runId: 'r1', stage: 'build', workspacePath: 'a b~c*',
    })).toBe('#/run/r1/build');
    expect(formatRoute({
      view: 'run', runId: 'r1', stage: 'build', workspaceKey: 'a', invalidParams: true,
    })).toBe('#/run/r1/build?ws=a');
    expect(formatRoute(parseLegal('#/run/r1/build?dock=timeline&task=T1&workspace=w')))
      .toBe('#/run/r1/build?task=T1&dock=timeline');
  });

  test('round-trips legal fixture addresses without legacy paths', () => {
    for (const testCase of fixture.cases) {
      const route = parseHash(testCase.route);
      if (route.view === 'none' || route.invalidParams) continue;
      const formatted = formatRoute(route);
      const expected = { ...route };
      if (expected.view === 'run') delete expected.workspacePath;
      expect(parseHash(formatted), testCase.id).toEqual(expected);
      expect(formatRoute(parseLegal(formatted)), testCase.id).toBe(formatted);
      if (route.view === 'run' && route.workspacePath) {
        const query = formatted.includes('?') ? formatted.slice(formatted.indexOf('?') + 1) : '';
        expect(query, testCase.id).not.toContain('workspace=');
      }
    }
  });

  test('locationOf exposes the page and ordered sub-locations', () => {
    expect(locationOf(parseHash('#/blueprint'))).toEqual(['page.blueprint']);
    expect(locationOf(parseHash('#/run/r1/build?panel=setup'))).toEqual(['run.build', 'run.build.setup']);
    expect(locationOf(parseHash('#/run/r1/signoff?section=evidence&criterion=3')))
      .toEqual(['run.signoff', 'run.signoff.criterion']);
    expect(locationOf(parseHash('#/blueprint?overlay=glossary&term=rfc')))
      .toEqual(['page.blueprint', 'overlay.glossary.term']);
    expect(locationOf(parseHash('#/run/r1/build?task=T1&dock=timeline')))
      .toEqual(['run.build', 'run.build.task', 'run.build.dock.timeline']);
    expect(locationOf(parseHash('#recipe=eyJ2IjoxfQ'))).toEqual(['page.lab.recipe']);
    expect(locationOf(parseHash('#/unknown'))).toEqual([]);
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
