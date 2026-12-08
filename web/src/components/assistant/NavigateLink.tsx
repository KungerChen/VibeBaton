import './NavigateLink.css';
import { useEffect, useState } from 'react';
import type { Locale } from '../../i18n/messages';
import { formatRoute, locationOf, type Route } from '../../lib/hashRoute';
import { STUDIO_LOCATIONS } from '../../lib/locations.gen';
import type { WorkspaceIdentity } from '../../lib/workspaceEvents';
import { ASSISTANT_STRINGS } from './strings';
import type { NavigateView, StudioDestination } from './types';

export interface NavigateLinkProps {
  route: NavigateView['route'] | Extract<Route, { view: 'none' }>;
  label: string;
  locale: Locale;
  /** The project the answer came from; a run link only opens there. */
  sourceWorkspace?: WorkspaceIdentity | null;
  verifiedWorkspace?: WorkspaceIdentity | null;
}

const JUMP_SECONDS = 3;
const handledJumps = new WeakSet<NavigateView['route']>();
const dialogIds = new Set(STUDIO_LOCATIONS.filter((entry) => entry.kind === 'dialog').map((entry) => entry.id));

/** A run route resolves in the verified project's store. */
export function runRouteHint(
  route: Route, source: WorkspaceIdentity | null | undefined, verified: WorkspaceIdentity | null | undefined, locale: Locale,
): string | null {
  if (route.view !== 'run' || verified && source?.path === verified.path) return null;
  const copy = ASSISTANT_STRINGS[locale];
  if (!source) return copy.navigateUnknownProject;
  return (verified ? copy.navigateOtherProject : copy.fromProject).replace('{project}', () => source.path);
}

function linkHref(route: StudioDestination, sourceWorkspace: NavigateLinkProps['sourceWorkspace']): string {
  // The hash carries the project even when copied or opened in another tab.
  return formatRoute(route.view === 'run' ? { ...route, workspacePath: sourceWorkspace?.path } : route);
}

export function NavigationEntry({ route, locale, sourceWorkspace, verifiedWorkspace, className, children }:
Omit<NavigateLinkProps, 'label'> & { className: string; children: string }) {
  if (route.view === 'none') return null;
  const hint = runRouteHint(route, sourceWorkspace, verifiedWorkspace, locale);
  if (hint) {
    return <p className={className} data-navigate-elsewhere="true">{hint}</p>;
  }
  const href = linkHref(route, sourceWorkspace);
  return (
    <a className={className} href={href} onClick={(event) => {
      // Clicking the current hash does not fire a native hashchange.
      if (route.view === 'run' && window.location.hash === href && event.button === 0
        && !event.ctrlKey && !event.metaKey && !event.shiftKey && !event.altKey) {
        window.dispatchEvent(new Event('hashchange'));
      }
    }}>
      {children}
    </a>
  );
}

export function NavigateLink(props: NavigateLinkProps) {
  const { label, locale, route, sourceWorkspace, verifiedWorkspace } = props;
  const copy = ASSISTANT_STRINGS[locale];
  const href = route.view !== 'none' && !runRouteHint(route, sourceWorkspace, verifiedWorkspace, locale)
    ? linkHref(route, sourceWorkspace) : null;
  const [jump, setJump] = useState(() => {
    if (route.view === 'none' || !route.navigateNow || !href || route.invalidParams || handledJumps.has(route)
      || locationOf(route).some((id) => dialogIds.has(id))) return null;
    return { route, href, remaining: JUMP_SECONDS };
  });
  const active = jump?.route === route && jump.href === href;

  useEffect(() => {
    if (!jump) return;
    if (!active) {
      setJump(null);
      return;
    }
    // Consume the link when the countdown starts, including when it is cancelled or unmounted.
    handledJumps.add(jump.route);
    if (jump.remaining === 0) {
      window.location.hash = jump.href;
      setJump(null);
      return;
    }
    const timer = globalThis.setTimeout(() => {
      setJump((current) => current === jump ? { ...jump, remaining: jump.remaining - 1 } : current);
    }, 1000);
    return () => globalThis.clearTimeout(timer);
  }, [active, jump]);

  return <>
    <NavigationEntry {...props} className="assistant-navigate-link">
      {`${copy.navigateOpen} ${label}`}
    </NavigationEntry>
    {active && (
      <p className="assistant-navigate-countdown" role="status" data-navigate-countdown="true">
        {copy.navigateGoing.replace('{label}', () => label).replace('{seconds}', String(jump.remaining))}
        {' '}
        <button type="button" className="assistant-navigate-cancel" onClick={() => setJump(null)}>{copy.navigateCancel}</button>
      </p>
    )}
  </>;
}
