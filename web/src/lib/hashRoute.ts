import { useCallback, useEffect, useRef, useState } from 'react';
import { LOCATION_TERM_IDS, MOVED_ADDRESSES, STUDIO_LOCATIONS, type LocationParam, type StudioLocation } from './locations.gen';

/** This computer's sections first, then the current project's (see SETTINGS_SCOPES). */
export const SETTINGS_SECTIONS = ['preferences', 'providers', 'assistant', 'remote', 'data', 'project', 'roles', 'notifications'] as const;
export type SettingsSection = (typeof SETTINGS_SECTIONS)[number];

export type RouteMeta = {
  location?: string;
  params?: Record<string, string>;
  invalidParams?: true;
};

export type RunRoute = {
  view: 'run';
  runId: string;
  stage: 'build' | 'signoff';
  workspacePath?: string;
  workspaceKey?: string;
  decisionId?: string;
  policyVersion?: number | string;
} & RouteMeta;

export type Route =
  | ({ view: 'settings'; section: SettingsSection } & RouteMeta)
  | ({ view: 'none' } & RouteMeta)
  | ({ view: 'blueprint' } & RouteMeta)
  | RunRoute
  | ({ view: 'lab'; recipeHash?: string } & RouteMeta);

type Destination = Exclude<Route, { view: 'none' }>;

const LOCATION_BY_ID = new Map(STUDIO_LOCATIONS.map((entry) => [entry.id, entry] as const));
const TERM_IDS = new Set(LOCATION_TERM_IDS);
const SETTINGS_SECTION_IDS = new Set<string>(SETTINGS_SECTIONS);
const PRIMARY_PARAMS = new Set(['panel', 'task', 'milestone', 'section', 'group', 'dialog']);
const BAD_ESCAPE = /%(?![0-9a-fA-F]{2})/;
const SETTINGS_PAGE_BY_ID = new Map<string, SettingsSection>(
  SETTINGS_SECTIONS.map((section) => [`settings.${section}`, section] as const),
);
const RUN_STAGE_BY_ID = new Map<string, RunRoute['stage']>([
  ['run.build', 'build'],
  ['run.signoff', 'signoff'],
]);

type PageMatch = { entry: StudioLocation; params: Record<string, string> };
type SubRoute = NonNullable<StudioLocation['route']>;
type SubMatch = { entry: StudioLocation; params: Record<string, string> };

function preferencesPage(registry: readonly StudioLocation[]): PageMatch | undefined {
  const entry = registry.find((candidate) => candidate.id === 'settings.preferences');
  return entry ? { entry, params: {} } : undefined;
}

function escapeRegExp(value: string): string {
  return value.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
}

function findPage(raw: string, path: string, registry: readonly StudioLocation[]): PageMatch | undefined {
  const lookup = path === '/settings' ? '/settings/preferences' : path;
  for (const entry of registry) {
    const route = entry.route;
    if (entry.kind !== 'page' || route === null || route.path === null) continue;
    const template = route.path;
    if (template === 'recipe=') {
      if (raw.startsWith(template) && raw.length > template.length) {
        return { entry, params: { recipeHash: '#' + raw } };
      }
      continue;
    }
    const runIdIndex = template.indexOf('{runId}');
    if (runIdIndex === -1) {
      if (template === lookup) return { entry, params: {} };
      continue;
    }
    const prefix = template.slice(0, runIdIndex);
    const suffix = template.slice(runIdIndex + '{runId}'.length);
    const match = new RegExp(`^${escapeRegExp(prefix)}([^/]+)${escapeRegExp(suffix)}$`).exec(lookup);
    if (!match) continue;
    const encoded = match[1];
    if (BAD_ESCAPE.test(encoded)) return undefined;
    let runId: string;
    try {
      runId = decodeURIComponent(encoded);
    } catch {
      return undefined;
    }
    if (!runId.trim()) return undefined;
    return { entry, params: { runId } };
  }
  return undefined;
}

function baseRoute(page: StudioLocation, params: Record<string, string>): Destination | undefined {
  if (page.id === 'page.blueprint') return { view: 'blueprint' };
  if (page.id === 'page.lab') return { view: 'lab' };
  if (page.id === 'page.lab.recipe') return { view: 'lab', recipeHash: params.recipeHash };
  const section = SETTINGS_PAGE_BY_ID.get(page.id);
  if (section) return { view: 'settings', section };
  const stage = RUN_STAGE_BY_ID.get(page.id);
  if (stage) return { view: 'run', runId: params.runId, stage };
  return undefined;
}

function validParameter(spec: LocationParam, value: string): boolean {
  switch (spec.type) {
    case 'enum':
      return spec.values.includes(value);
    case 'term':
      return TERM_IDS.has(value);
    case 'int': {
      if (!/^[0-9]+$/.test(value)) return false;
      const digits = value.replace(/^0+/, '') || '0';
      if (digits.length > String(spec.max).length) return false;
      const number = Number(digits);
      return number >= spec.min && number <= spec.max;
    }
    default:
      return value.trim() !== '';
  }
}

function parseSubs(
  page: StudioLocation, query: Record<string, string>, registry: readonly StudioLocation[],
): SubMatch[] | null {
  if ([...PRIMARY_PARAMS].filter((name) => name in query).length > 1) return null;

  const pagePath = page.route?.path ?? null;
  const matches: { entry: StudioLocation; route: SubRoute }[] = [];
  for (const entry of registry) {
    const route = entry.route;
    if (route === null || entry.kind === 'page') continue;
    const applies = route.path === null
      ? (route.attach_to ?? []).includes(page.id)
      : route.path === pagePath;
    if (!applies) continue;
    if (!Object.keys(entry.params).every((name) => name in query)) continue;
    if (!Object.entries(route.query).every(([name, value]) => query[name] === value)) continue;
    matches.push({ entry, route });
  }

  const matchedParents = new Set(matches.map(({ entry }) => entry.parent));
  const used = new Set<string>();
  const subs: SubMatch[] = [];
  for (const { entry, route } of matches) {
    if (matchedParents.has(entry.id)) continue;
    const fixed = route.query;
    if (entry.kind === 'dialog' && 'overlay' in query && !('overlay' in fixed)) return null;
    const params: Record<string, string> = { ...fixed };
    for (const [name, spec] of Object.entries(entry.params)) {
      const value = query[name];
      if (!validParameter(spec, value)) return null;
      params[name] = value;
    }
    for (const name of Object.keys(fixed)) used.add(name);
    for (const name of Object.keys(entry.params)) used.add(name);
    subs.push({ entry, params });
  }
  for (const name of Object.keys(query)) {
    if (!used.has(name)) return null;
  }
  return subs;
}

export function parseHash(hash: string, registry: readonly StudioLocation[] = STUDIO_LOCATIONS): Route {
  const address = hash.startsWith('#') ? hash.slice(1) : hash;
  const raw = Object.hasOwn(MOVED_ADDRESSES, address) ? MOVED_ADDRESSES[address] : address;
  if (!raw) return { view: 'none' };

  const queryStart = raw.indexOf('?');
  const rawPath = queryStart === -1 ? raw : raw.slice(0, queryStart);
  // Keep the first '?': URLSearchParams removes exactly one leading delimiter, so a
  // second one stays part of the first name and is rejected, matching parse_qsl.
  const rawQuery = queryStart === -1 ? '' : raw.slice(queryStart);
  const path = rawPath.replace(/\/+$/, '');

  let page = findPage(raw, path, registry);
  if (!page && path === '/settings') {
    page = preferencesPage(registry);
  } else if (!page && path.startsWith('/settings/')) {
    // Only a never-registered section aliases to Preferences; a section deleted from
    // an injected registry must stay unknown instead of silently opening Preferences.
    if (!SETTINGS_SECTION_IDS.has(path.slice('/settings/'.length))) page = preferencesPage(registry);
  }
  if (!page) return { view: 'none' };

  const base = baseRoute(page.entry, page.params);
  if (!base) return { view: 'none' };
  if ('recipeHash' in page.params) return base;

  const search = new URLSearchParams(rawQuery);
  const query: Record<string, string> = Object.assign(Object.create(null), Object.fromEntries(search));
  const duplicate = Object.keys(query).length !== search.size;
  if (base.view === 'run') {
    const { workspace, ws, decision, pv } = query;
    if (search.getAll('workspace').length + search.getAll('ws').length > 1
      || workspace === '' || (ws !== undefined && !safeKey(ws))) return { view: 'none' };
    if (workspace) base.workspacePath = workspace;
    if (ws) base.workspaceKey = ws;
    for (const key of ['workspace', 'ws', 'decision', 'pv']) delete query[key];
    if ((decision !== undefined && !decision.trim()) || (pv !== undefined && !pv.trim())
      || (decision && (duplicate || Object.keys(query).length))) return { ...base, invalidParams: true };
    if (decision) base.decisionId = decision;
    if (pv) {
      const version = Number(pv);
      base.policyVersion = Number.isSafeInteger(version) && version >= 0 && String(version) === pv ? version : pv;
    }
  }
  const subs = duplicate ? null : parseSubs(page.entry, query, registry);
  if (!subs) return { ...base, invalidParams: true };
  if (!subs.length) return base;
  const params: Record<string, string> = {};
  for (const sub of subs) Object.assign(params, sub.params);
  return { ...base, location: subs[subs.length - 1].entry.id, params };
}

function safeKey(key: string): boolean {
  return /^[a-zA-Z0-9_-]+$/.test(key);
}

function pageLocationId(route: Route): string | null {
  switch (route.view) {
    case 'blueprint': return 'page.blueprint';
    case 'lab': return route.recipeHash ? 'page.lab.recipe' : 'page.lab';
    case 'settings': return `settings.${route.section}`;
    case 'run': return route.stage === 'build' ? 'run.build' : 'run.signoff';
    case 'none': return null;
  }
}

/** Page location id followed by its matched sub-location ids in registry order. */
export function locationOf(route: Route): string[] {
  const page = pageLocationId(route);
  if (page === null) return [];
  if (route.view === 'lab' && route.recipeHash) return [page];
  if (route.invalidParams) return [page];
  const fallback = route.location && route.location !== page ? [route.location] : [];
  const entry = LOCATION_BY_ID.get(page);
  if (!entry || !route.params || Object.keys(route.params).length === 0) return [page, ...fallback];
  const subs = parseSubs(entry, route.params, STUDIO_LOCATIONS);
  return subs === null ? [page, ...fallback] : [page, ...subs.map((sub) => sub.entry.id)];
}

function queryString(route: Destination): string {
  const pairs: [string, string][] = [];
  if (route.view === 'run') {
    if (route.workspaceKey && safeKey(route.workspaceKey)) pairs.push(['ws', route.workspaceKey]);
    if (!route.invalidParams && route.decisionId) pairs.push(['decision', route.decisionId]);
    if (!route.invalidParams && route.policyVersion !== undefined) pairs.push(['pv', String(route.policyVersion)]);
  }

  if (!route.invalidParams) {
    const params: Record<string, string> = route.params ?? {};
    const seen = new Set<string>();
    const subIds = locationOf(route).slice(1);
    const entries = subIds
      .map((id) => LOCATION_BY_ID.get(id))
      .filter((entry): entry is StudioLocation => entry !== undefined);
    if (entries.length === 0 && route.location) {
      const entry = LOCATION_BY_ID.get(route.location);
      if (entry) entries.push(entry);
    }
    for (const entry of entries) {
      const fixed: Readonly<Record<string, string>> = entry.route?.query ?? {};
      for (const [name, fallback] of Object.entries(fixed)) {
        pairs.push([name, params[name] ?? fallback]);
        seen.add(name);
      }
      for (const name of Object.keys(entry.params)) {
        if (name in params) {
          pairs.push([name, params[name]]);
          seen.add(name);
        }
      }
    }
    for (const [name, value] of Object.entries(params)) {
      if (!['workspace', 'ws', 'decision', 'pv'].includes(name) && !seen.has(name)) pairs.push([name, value]);
    }
  }

  const encoded = new URLSearchParams(pairs).toString();
  if (!encoded) return '';
  return '?' + (route.view === 'run' && (route.decisionId || route.policyVersion !== undefined)
    ? encoded.replace(/\+/g, '%20') : encoded);
}

function pagePath(locationId: string, fallback: string): string {
  const path = LOCATION_BY_ID.get(locationId)?.route?.path;
  return path === null || path === undefined || path === 'recipe=' ? fallback : path;
}

export function formatRoute(route: Destination): string {
  switch (route.view) {
    case 'settings': {
      const path = pagePath(`settings.${route.section}`, `/settings/${route.section}`);
      return `#${path}${queryString(route)}`;
    }
    case 'blueprint':
      return `#${pagePath('page.blueprint', '/blueprint')}${queryString(route)}`;
    case 'lab':
      return route.recipeHash
        ? '#' + route.recipeHash.replace(/^#/, '')
        : `#${pagePath('page.lab', '/lab')}${queryString(route)}`;
    case 'run': {
      const template = pagePath(
        route.stage === 'build' ? 'run.build' : 'run.signoff',
        `/run/{runId}/${route.stage}`,
      );
      return `#${template.replace('{runId}', encodeURIComponent(route.runId))}${queryString(route)}`;
    }
  }
}

function currentRoute(): Route {
  return parseHash(typeof window === 'undefined' ? '' : window.location?.hash ?? '');
}

/** Asked before the address changes. Returning true holds the change; `proceed` carries it out later. */
export type LeaveGuard = (next: Route, proceed: () => void) => boolean;
let leaveGuard: LeaveGuard | null = null;

export function setLeaveGuard(guard: LeaveGuard | null): void {
  leaveGuard = guard;
}

export function useHashRoute() {
  const [route, setRoute] = useState(currentRoute);
  const remember = useRef(() => {});
  useEffect(() => {
    if (typeof window === 'undefined') return;
    let shown = { hash: window.location?.hash, state: window.history?.state as unknown };
    const sync = () => {
      const next = currentRoute();
      const asked = window.location.hash;
      // Back, Forward and typed addresses have already changed the URL: put it back while the user decides.
      if (leaveGuard?.(next, () => { window.location.hash = asked; })) {
        window.history.pushState(shown.state, '', shown.hash);
        return;
      }
      if (next.view !== 'none' && (next.view === 'settings' || Object.hasOwn(MOVED_ADDRESSES, asked.slice(1)))
        && asked !== formatRoute(next)) {
        window.history.replaceState(window.history.state, '', formatRoute(next));
      }
      shown = { hash: window.location.hash, state: window.history?.state };
      setRoute(next);
    };
    remember.current = () => { shown = { hash: window.location?.hash, state: window.history?.state }; };
    sync();
    window.addEventListener?.('hashchange', sync);
    window.addEventListener?.('popstate', sync);
    return () => {
      window.removeEventListener?.('hashchange', sync);
      window.removeEventListener?.('popstate', sync);
    };
  }, []);

  const navigate = useCallback((next: Destination, opts?: { replace?: boolean; state?: unknown }): void => {
    if (leaveGuard?.(next, () => navigate(next, opts))) return;
    const nextHash = formatRoute(next);
    if (typeof window !== 'undefined') {
      if (opts?.replace && window.history?.replaceState) window.history.replaceState(opts.state ?? null, '', nextHash);
      else if (opts?.state && window.history?.pushState) window.history.pushState(opts.state, '', nextHash);
      else if (window.location) window.location.hash = nextHash;
      remember.current();
    }
    setRoute(parseHash(nextHash));
  }, []);
  return { route, navigate };
}
