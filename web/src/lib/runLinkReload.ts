/**
 * Leaving a source-bound run link (for example by picking another run from history) rebuilds the run store,
 * and a fresh store follows the latest run. Returns the run the route shows when that rebuild should load it.
 */
export function runToReloadAfterLink(leftLink: boolean, routedRunId: string | null): string | null {
  return leftLink && routedRunId ? routedRunId : null;
}

/** Whether the run-link binding just went from a linked run to the plain workspace view. */
export function leftRunLink<T>(previous: T | null, next: T | null): boolean {
  return previous !== null && next === null;
}
