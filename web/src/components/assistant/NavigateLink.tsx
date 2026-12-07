import './NavigateLink.css';
import type { Locale } from '../../i18n/messages';
import { formatRoute, type Route } from '../../lib/hashRoute';
import type { WorkspaceIdentity } from '../../lib/workspaceEvents';
import { ASSISTANT_STRINGS } from './strings';

export interface NavigateLinkProps {
  route: Route;
  label: string;
  locale: Locale;
  /** The project the answer came from; a run link only opens there. */
  sourceWorkspace?: WorkspaceIdentity | null;
  verifiedWorkspace?: WorkspaceIdentity | null;
}

/** A run route resolves in the verified project's store. */
export function runRouteHint(
  route: Route, source: WorkspaceIdentity | null | undefined, verified: WorkspaceIdentity | null | undefined, locale: Locale,
): string | null {
  if (route.view !== 'run' || verified && source?.path === verified.path) return null;
  const copy = ASSISTANT_STRINGS[locale];
  if (!source) return copy.navigateUnknownProject;
  return (verified ? copy.navigateOtherProject : copy.fromProject).replace('{project}', () => source.path);
}

export function NavigationEntry({ route, locale, sourceWorkspace, verifiedWorkspace, className, children }:
Omit<NavigateLinkProps, 'label'> & { className: string; children: string }) {
  if (route.view === 'none') return null;
  const hint = runRouteHint(route, sourceWorkspace, verifiedWorkspace, locale);
  if (hint) {
    return <p className={className} data-navigate-elsewhere="true">{hint}</p>;
  }
  // The hash carries the project even when a native link is copied or opened in another tab.
  const href = formatRoute(route.view === 'run' ? { ...route, workspacePath: sourceWorkspace?.path } : route);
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

export function NavigateLink({ label, ...props }: NavigateLinkProps) {
  return <NavigationEntry {...props} className="assistant-navigate-link">
    {`${ASSISTANT_STRINGS[props.locale].navigateOpen} ${label}`}
  </NavigationEntry>;
}
