export interface WorkspaceIdentity {
  readonly path: string;
  readonly generation: number;
}

export const WORKSPACE_CHANGED_EVENT = 'studio:workspace-changed';
export const PROJECT_DEFAULTS_CHANGED_EVENT = 'studio:project-defaults-changed';
/** The workspace's own readiness (Git repository, first commit) changed without a switch. */
export const WORKSPACE_READINESS_CHANGED_EVENT = 'studio:workspace-readiness-changed';

export function isWorkspaceIdentity(value: unknown): value is WorkspaceIdentity {
  return typeof value === 'object' && value !== null && 'path' in value && typeof value.path === 'string'
    && 'generation' in value && typeof value.generation === 'number' && Number.isInteger(value.generation);
}

export function sameWorkspace(a: WorkspaceIdentity | null, b: WorkspaceIdentity | null): boolean {
  return a === b || (a !== null && b !== null && a.path === b.path && a.generation === b.generation);
}

function dispatchWorkspaceEvent(name: string, detail: WorkspaceIdentity): void {
  if (typeof window === 'undefined') return;
  window.dispatchEvent(new CustomEvent<WorkspaceIdentity>(name, { detail }));
}

function subscribeWorkspaceEvent(name: string, listener: (workspace: WorkspaceIdentity) => void): () => void {
  if (typeof window === 'undefined') return () => {};
  const target = window;
  const handle = (event: Event) => {
    const { detail } = event as CustomEvent<WorkspaceIdentity | undefined>;
    if (isWorkspaceIdentity(detail)) listener(detail);
  };
  target.addEventListener?.(name, handle);
  return () => target.removeEventListener?.(name, handle);
}

export function dispatchWorkspaceChanged(workspace: WorkspaceIdentity): void {
  dispatchWorkspaceEvent(WORKSPACE_CHANGED_EVENT, workspace);
}

export function subscribeWorkspaceChanged(listener: (workspace: WorkspaceIdentity) => void): () => void {
  return subscribeWorkspaceEvent(WORKSPACE_CHANGED_EVENT, listener);
}

export function dispatchProjectDefaultsChanged(workspace: WorkspaceIdentity): void {
  dispatchWorkspaceEvent(PROJECT_DEFAULTS_CHANGED_EVENT, workspace);
}

export function subscribeProjectDefaultsChanged(listener: (workspace: WorkspaceIdentity) => void): () => void {
  return subscribeWorkspaceEvent(PROJECT_DEFAULTS_CHANGED_EVENT, listener);
}

export function dispatchWorkspaceReadinessChanged(workspace: WorkspaceIdentity): void {
  dispatchWorkspaceEvent(WORKSPACE_READINESS_CHANGED_EVENT, workspace);
}

export function subscribeWorkspaceReadinessChanged(listener: (workspace: WorkspaceIdentity) => void): () => void {
  return subscribeWorkspaceEvent(WORKSPACE_READINESS_CHANGED_EVENT, listener);
}
