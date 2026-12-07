import { afterEach, expect, test, vi } from 'vitest';
import { dispatchWorkspaceChanged, subscribeWorkspaceChanged, WORKSPACE_CHANGED_EVENT } from './workspaceEvents';

afterEach(() => vi.unstubAllGlobals());

test('publishes the workspace identity on the Studio window', () => {
  const window = new EventTarget();
  vi.stubGlobal('window', window);
  const listener = vi.fn();
  window.addEventListener('studio:workspace-changed', listener);
  const detail = { path: '/projects/next', generation: 8 };

  dispatchWorkspaceChanged(detail);

  expect(WORKSPACE_CHANGED_EVENT).toBe('studio:workspace-changed');
  expect(listener).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ type: WORKSPACE_CHANGED_EVENT, detail }));
});

test('can be called during server-side rendering', () => {
  vi.stubGlobal('window', undefined);
  expect(() => dispatchWorkspaceChanged({ path: '/projects/next', generation: 8 })).not.toThrow();
});

test('delivers valid workspace identities until the subscriber unsubscribes', () => {
  const window = new EventTarget();
  vi.stubGlobal('window', window);
  const listener = vi.fn();
  const unsubscribe = subscribeWorkspaceChanged(listener);
  window.dispatchEvent(new Event(WORKSPACE_CHANGED_EVENT));
  const workspace = { path: '/beta', generation: 2 };
  dispatchWorkspaceChanged(workspace);
  unsubscribe();
  dispatchWorkspaceChanged({ path: '/alpha', generation: 3 });
  expect(listener).toHaveBeenCalledExactlyOnceWith(workspace);
});
