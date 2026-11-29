import { useCallback, useEffect, useState } from 'react';

export type Route =
  | { view: 'none' }
  | { view: 'blueprint' }
  | { view: 'run'; runId: string; stage: 'build' | 'signoff' }
  | { view: 'lab'; recipeHash?: string };

type Destination = Exclude<Route, { view: 'none' }>;

export function parseHash(hash: string): Route {
  const raw = hash.startsWith('#') ? hash : hash ? '#' + hash : '';
  if (raw.startsWith('#recipe=') && raw.length > '#recipe='.length) {
    return { view: 'lab', recipeHash: raw };
  }
  const path = raw.replace(/\/+$/, '');
  if (path === '#/blueprint') return { view: 'blueprint' };
  if (path === '#/lab') return { view: 'lab' };
  const match = /^#\/run\/([^/]+)\/(build|signoff)$/.exec(path);
  if (match) {
    try {
      const runId = decodeURIComponent(match[1]);
      if (runId.trim()) return { view: 'run', runId, stage: match[2] as 'build' | 'signoff' };
    } catch { /* Invalid percent encoding. */ }
  }
  return { view: 'none' };
}

export function formatRoute(route: Destination): string {
  switch (route.view) {
    case 'blueprint': return '#/blueprint';
    case 'lab': return route.recipeHash ? '#' + route.recipeHash.replace(/^#/, '') : '#/lab';
    case 'run': return `#/run/${encodeURIComponent(route.runId)}/${route.stage}`;
  }
}

function currentRoute(): Route {
  return parseHash(typeof window === 'undefined' ? '' : window.location?.hash ?? '');
}

export function useHashRoute() {
  const [route, setRoute] = useState(currentRoute);
  useEffect(() => {
    if (typeof window === 'undefined') return;
    const sync = () => setRoute(currentRoute());
    window.addEventListener?.('hashchange', sync);
    return () => window.removeEventListener?.('hashchange', sync);
  }, []);

  const navigate = useCallback((next: Destination, opts?: { replace?: boolean }) => {
    const nextHash = formatRoute(next);
    if (typeof window !== 'undefined') {
      if (opts?.replace && window.history?.replaceState) window.history.replaceState(null, '', nextHash);
      else if (window.location) window.location.hash = nextHash;
    }
    setRoute(parseHash(nextHash));
  }, []);
  return { route, navigate };
}
