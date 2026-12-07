import './NavigateLink.css';
import { useEffect, useState } from 'react';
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
  /** Present when the user asked to go there now; the same object never counts down twice. */
  autoGo?: object;
}

/** Jumps already started or cancelled; reopening the panel must not jump again. */
const handledJumps = new WeakSet<object>();
const JUMP_SECONDS = 3;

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

export function NavigateLink({ label, autoGo, ...props }: NavigateLinkProps) {
  const copy = ASSISTANT_STRINGS[props.locale];
  const elsewhere = runRouteHint(props.route, props.sourceWorkspace, props.verifiedWorkspace, props.locale) !== null;
  const [remaining, setRemaining] = useState<number | null>(() =>
    autoGo && !elsewhere && props.route.view !== 'none' && !handledJumps.has(autoGo) ? JUMP_SECONDS : null);

  useEffect(() => {
    if (remaining === null || !autoGo) return;
    handledJumps.add(autoGo);
    if (remaining <= 0) {
      setRemaining(null);
      if (props.route.view !== 'none') {
        const route = props.route.view === 'run' ? { ...props.route, workspacePath: props.sourceWorkspace?.path } : props.route;
        window.location.hash = formatRoute(route);
      }
      return;
    }
    const timer = globalThis.setTimeout(() => setRemaining((value) => value === null ? null : value - 1), 1000);
    return () => globalThis.clearTimeout(timer);
  }, [autoGo, props.route, props.sourceWorkspace, remaining]);

  return <>
    <NavigationEntry {...props} className="assistant-navigate-link">
      {`${copy.navigateOpen} ${label}`}
    </NavigationEntry>
    {remaining !== null && (
      <p className="assistant-navigate-countdown" role="status" data-navigate-countdown="true">
        {copy.navigateGoing.replace('{label}', () => label).replace('{seconds}', String(remaining))}
        {' '}
        <button type="button" className="assistant-navigate-cancel" onClick={() => setRemaining(null)}>{copy.navigateCancel}</button>
      </p>
    )}
  </>;
}
