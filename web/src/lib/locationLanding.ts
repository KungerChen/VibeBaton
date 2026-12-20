import { resolveDecisionLocator, routeToDecisionLocator, type DecisionContext, type StaleReason } from './decisionLocator';
import type { Locale } from '../i18n/messages';
import { locationOf, type Route, type useHashRoute } from './hashRoute';
import { STUDIO_LOCATIONS, type StudioLocation } from './locations.gen';

export type LandingResult = 'done' | 'unavailable' | 'pending';

export type ReasonCode = 'needs_local' | 'not_in_lab' | 'stage_mismatch' | 'no_decision'
  | 'section_missing' | 'item_missing' | 'timeout' | 'invalid_params' | 'only_latest_failure';

export type LandingContext = {
  route: Route;
  params: Record<string, string>;
  locationId: string;
  reason(code: ReasonCode | StaleReason): void;
};

type LandingHandler = (context: LandingContext) => LandingResult;
type LandingNavigator = ReturnType<typeof useHashRoute>['navigate'];
type LandingRoute = Parameters<LandingNavigator>[0];
type LandingEnvironment = { local: boolean; onLab: boolean };
export type LandingNotice = { route: LandingRoute; locationId?: string; reason: ReasonCode | StaleReason };

type ActiveLanding = {
  route: LandingRoute;
  env: LandingEnvironment;
  hash: string | undefined;
  remaining: Set<StudioLocation>;
  attempting: boolean;
  timer?: ReturnType<typeof setTimeout>;
};

export const LANDING_TIMEOUT_MS = 10_000;
const HIGHLIGHT_MS = 2_000;
const locations = new Map(STUDIO_LOCATIONS.map((location) => [location.id, location] as const));
const handlers = new Map<string, { handler: LandingHandler }>();
const highlightTimers = new WeakMap<Element, ReturnType<typeof setTimeout>>();
let activeLanding: ActiveLanding | undefined;
let navigator: LandingNavigator | undefined;
let notifyUnavailable: ((notice: LandingNotice) => void) | undefined;

export function setLandingNavigator(navigate?: LandingNavigator): void {
  navigator = navigate;
}

export function setLandingNotifier(notify?: (notice: LandingNotice) => void): void {
  notifyUnavailable = notify;
}

/** Register in an effect and return the unregister function from that effect. */
export function registerLanding(locationId: string, handler: LandingHandler): () => void {
  const registration = { handler };
  handlers.set(locationId, registration);
  return () => {
    if (handlers.get(locationId) === registration) handlers.delete(locationId);
  };
}

export function resolveDecisionLanding<T extends { decision_id: string }>(route: Route | null, context: DecisionContext<T>) {
  if (route?.view !== 'run' || !route.decisionId) return null;
  const locator = routeToDecisionLocator(route);
  if (!locator) return { status: 'stale', reason: route.workspaceKey ? 'policy_changed' : 'workspace_changed' } as const;
  return resolveDecisionLocator(locator, context);
}

export function hasLandingParams(route: Route): boolean {
  return (route.view === 'run' && !!route.decisionId) || route.location !== undefined || route.params !== undefined || route.invalidParams === true;
}

export function stripLocationParams(route: LandingRoute): LandingRoute {
  const { location: _location, params: _params, invalidParams: _invalidParams, ...page } = route;
  return page;
}

export function landingParentLabel(route: LandingRoute, locationId: string | undefined, locale: Locale): string {
  const label = locale === 'zh' ? 'label_zh' : 'label_en';
  let parentId = locationId ? locations.get(locationId)?.parent : null;
  while (parentId) {
    const parent = locations.get(parentId);
    if (parent?.route) return parent[label];
    parentId = parent?.parent;
  }
  const [pageId] = locationOf(route);
  return locations.get(pageId)?.[label] ?? '';
}

function currentHash(): string | undefined {
  return typeof window === 'undefined' ? undefined : window.location?.hash;
}

function cancelLanding(landing: ActiveLanding): void {
  if (activeLanding !== landing) return;
  clearTimeout(landing.timer);
  activeLanding = undefined;
}

function isCurrentLanding(landing: ActiveLanding): boolean {
  if (activeLanding !== landing) return false;
  // A data notification can arrive before React commits the new hash route.
  if (landing.hash === currentHash()) return true;
  cancelLanding(landing);
  return false;
}

function finishLanding(landing: ActiveLanding): void {
  if (!isCurrentLanding(landing)) return;
  cancelLanding(landing);
  replaceLandingRoute(landing.route);
}

function replaceLandingRoute(route: LandingRoute): void {
  // Keep an exact target pinned. Dropping it would activate the first remaining decision.
  if (route.view === 'run' && route.decisionId) return;
  navigator?.(stripLocationParams(route), {
    replace: true,
    state: typeof window === 'undefined' ? undefined : window.history?.state,
  });
}

function landingTargets(route: LandingRoute): StudioLocation[] {
  if (route.view === 'run' && route.decisionId) return [locations.get('run.build.decision')!];
  return locationOf(route).slice(1)
    .map((id) => locations.get(id))
    .filter((location): location is StudioLocation => !!location?.route && location.kind !== 'page');
}

function reportLandingTimeout(route: LandingRoute, targets: Iterable<StudioLocation>): void {
  for (const { id } of targets) notifyUnavailable?.({ route, locationId: id, reason: 'timeout' });
}

/** Consume an address whose run did not report its stage before the landing deadline. */
export function expireLanding(route: LandingRoute): void {
  reportLandingTimeout(route, landingTargets(route));
  replaceLandingRoute(route);
}

function requirementReason(location: StudioLocation, env: LandingEnvironment): ReasonCode | undefined {
  if (location.requires.includes('local') && !env.local) return 'needs_local';
  if (location.requires.includes('not_lab') && env.onLab) return 'not_in_lab';
}

function advanceLanding(landing: ActiveLanding): void {
  if (landing.attempting || !isCurrentLanding(landing)) return;
  landing.attempting = true;
  const { route, env, remaining } = landing;
  try {
    for (const location of remaining) {
      let reason: LandingNotice['reason'] | undefined = requirementReason(location, env);
      const result = reason ? 'unavailable' : handlers.get(location.id)?.handler({
        route,
        params: route.params ?? {},
        locationId: location.id,
        reason: (code) => { reason = code; },
      }) ?? 'pending';
      if (!isCurrentLanding(landing)) return;
      if (result === 'pending') continue;
      remaining.delete(location);
      if (result === 'unavailable') {
        notifyUnavailable?.({ route, locationId: location.id, reason: reason ?? 'section_missing' });
      }
    }
    if (remaining.size === 0) finishLanding(landing);
  } finally {
    landing.attempting = false;
  }
}

/** Signal after a page commits the data or UI needed by a pending handler. */
export function notifyLandingData(): void {
  if (activeLanding) advanceLanding(activeLanding);
}

/** Start a route's landing and return its cancellation for the route effect. */
export function dispatchLanding(route: Route, env: LandingEnvironment, timeoutMs = LANDING_TIMEOUT_MS): (() => void) | undefined {
  if (activeLanding) cancelLanding(activeLanding);
  if (route.view === 'none' || !hasLandingParams(route)) return;

  const remaining = new Set(landingTargets(route));
  const request: ActiveLanding = { route, env, hash: currentHash(), remaining, attempting: false };
  activeLanding = request;

  if (route.invalidParams) {
    notifyUnavailable?.({ route, reason: 'invalid_params' });
    finishLanding(request);
  } else {
    advanceLanding(request);
    if (activeLanding === request) {
      request.timer = setTimeout(() => {
        if (!isCurrentLanding(request)) return;
        reportLandingTimeout(route, remaining);
        finishLanding(request);
      }, timeoutMs);
    }
  }

  return () => cancelLanding(request);
}

export function highlightElement(el: Element): void {
  clearTimeout(highlightTimers.get(el));
  el.setAttribute('data-location-highlight', 'true');
  el.scrollIntoView?.({ block: 'nearest', inline: 'nearest' });
  highlightTimers.set(el, setTimeout(() => {
    el.removeAttribute('data-location-highlight');
    highlightTimers.delete(el);
  }, HIGHLIGHT_MS));
}
