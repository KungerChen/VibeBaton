import { useCallback, useEffect, useState } from 'react';

export const SETTINGS_SECTIONS = ['preferences', 'notifications', 'providers', 'assistant', 'project', 'data'] as const;
export type SettingsSection = (typeof SETTINGS_SECTIONS)[number];

export type RunRoute = { view: 'run'; runId: string; stage: 'build' | 'signoff'; workspacePath?: string };

export type Route =
  | { view: 'settings'; section: SettingsSection }
  | { view: 'none' }
  | { view: 'blueprint' }
  | RunRoute
  | { view: 'lab'; recipeHash?: string };

type Destination = Exclude<Route, { view: 'none' }>;

export function parseHash(hash: string): Route {
  const raw = hash.startsWith('#') ? hash : hash ? '#' + hash : '';
  if (raw.startsWith('#recipe=') && raw.length > '#recipe='.length) {
    return { view: 'lab', recipeHash: raw };
  }
  const path = raw.replace(/\/+$/, '');
  if (path === '#/settings' || path.startsWith('#/settings/')) {
    const section = SETTINGS_SECTIONS.find((value) => path === '#/settings/' + value) ?? 'preferences';
    return { view: 'settings', section };
  }
  if (path === '#/blueprint') return { view: 'blueprint' };
  if (path === '#/lab') return { view: 'lab' };
  const match = /^#\/run\/([^/]+)\/(build|signoff)(?:\?(.*))?$/.exec(path);
  if (match) {
    try {
      const runId = decodeURIComponent(match[1]);
      const stage = match[2] as RunRoute['stage'];
      if (runId.trim()) {
        if (match[3] === undefined) return { view: 'run', runId, stage };
        const [workspacePath, duplicate] = new URLSearchParams(match[3]).getAll('workspace');
        if (workspacePath && duplicate === undefined) return { view: 'run', runId, stage, workspacePath };
      }
    } catch { /* Invalid percent encoding. */ }
  }
  return { view: 'none' };
}

export function formatRoute(route: Destination): string {
  switch (route.view) {
    case 'settings': return `#/settings/${route.section}`;
    case 'blueprint': return '#/blueprint';
    case 'lab': return route.recipeHash ? '#' + route.recipeHash.replace(/^#/, '') : '#/lab';
    case 'run': {
      const query = route.workspacePath ? `?${new URLSearchParams({ workspace: route.workspacePath })}` : '';
      return `#/run/${encodeURIComponent(route.runId)}/${route.stage}${query}`;
    }
  }
}

function currentRoute(): Route {
  return parseHash(typeof window === 'undefined' ? '' : window.location?.hash ?? '');
}

export function useHashRoute() {
  const [route, setRoute] = useState(currentRoute);
  useEffect(() => {
    if (typeof window === 'undefined') return;
    const sync = () => {
      const next = currentRoute();
      if (next.view === 'settings' && window.location.hash !== formatRoute(next)) {
        window.history.replaceState(window.history.state, '', formatRoute(next));
      }
      setRoute(next);
    };
    sync();
    window.addEventListener?.('hashchange', sync);
    window.addEventListener?.('popstate', sync);
    return () => {
      window.removeEventListener?.('hashchange', sync);
      window.removeEventListener?.('popstate', sync);
    };
  }, []);

  const navigate = useCallback((next: Destination, opts?: { replace?: boolean; state?: unknown }) => {
    const nextHash = formatRoute(next);
    if (typeof window !== 'undefined') {
      if (opts?.replace && window.history?.replaceState) window.history.replaceState(opts.state ?? null, '', nextHash);
      else if (opts?.state && window.history?.pushState) window.history.pushState(opts.state, '', nextHash);
      else if (window.location) window.location.hash = nextHash;
    }
    setRoute(parseHash(nextHash));
  }, []);
  return { route, navigate };
}
