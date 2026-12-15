import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest';
import { MOTION_STORAGE_KEY } from './motion';
import { readCurrentMotion, startSplashMotionSync } from './syncSplashMotion';

function setupEnv(hostname = '127.0.0.1') {
  const dataset: Record<string, string> = {};
  const storage = new Map<string, string>();
  const storageListeners = new Set<(event: StorageEvent) => void>();
  let mutationCallback: MutationCallback | null = null;
  const disconnect = vi.fn();
  const observe = vi.fn();

  class MockMutationObserver {
    constructor(cb: MutationCallback) {
      mutationCallback = cb;
    }
    observe = observe;
    disconnect = disconnect;
    takeRecords = () => [];
  }

  vi.stubGlobal('MutationObserver', MockMutationObserver);
  vi.stubGlobal('document', {
    documentElement: { dataset },
  });
  vi.stubGlobal('window', {
    location: { hostname },
    localStorage: {
      getItem: (key: string) => storage.get(key) ?? null,
      setItem: (key: string, value: string) => storage.set(key, value),
    },
    setTimeout: globalThis.setTimeout.bind(globalThis),
    clearTimeout: globalThis.clearTimeout.bind(globalThis),
    addEventListener: (type: string, fn: (event: StorageEvent) => void) => {
      if (type === 'storage') storageListeners.add(fn);
    },
    removeEventListener: (type: string, fn: (event: StorageEvent) => void) => {
      if (type === 'storage') storageListeners.delete(fn);
    },
  });

  return {
    dataset,
    storage,
    observe,
    disconnect,
    storageListeners,
    triggerMutation: () => mutationCallback?.([], {} as MutationObserver),
    triggerStorage: (key: string | null) => {
      for (const fn of storageListeners) {
        fn({ key } as StorageEvent);
      }
    },
  };
}

describe('syncSplashMotion', () => {
  beforeEach(() => {
    vi.useFakeTimers();
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  test('reads dataset.motion then localStorage fallback', () => {
    const env = setupEnv();
    expect(readCurrentMotion()).toBe('system');
    env.storage.set(MOTION_STORAGE_KEY, 'reduced');
    expect(readCurrentMotion()).toBe('reduced');
    env.dataset.motion = 'full';
    expect(readCurrentMotion()).toBe('full');
  });

  test('syncs initial value, deduplicates, reacts to data-motion mutation and storage events, and cleans up', () => {
    const env = setupEnv('localhost');
    env.dataset.motion = 'system';
    const fetchMock = vi.fn().mockResolvedValue({ ok: true });

    const stop = startSplashMotionSync({ initialDelayMs: 800, fetchImpl: fetchMock as unknown as typeof fetch });
    expect(fetchMock).not.toHaveBeenCalled();

    vi.advanceTimersByTime(800);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(fetchMock).toHaveBeenLastCalledWith('/api/studio-settings', {
      method: 'PUT',
      credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ motion_preference: 'system' }),
    });

    // Duplicate triggers do not re-send.
    env.triggerMutation();
    expect(fetchMock).toHaveBeenCalledTimes(1);

    // Changing data-motion to reduced sends a PUT.
    env.dataset.motion = 'reduced';
    env.triggerMutation();
    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(fetchMock).toHaveBeenLastCalledWith(
      '/api/studio-settings',
      expect.objectContaining({
        body: JSON.stringify({ motion_preference: 'reduced' }),
      }),
    );

    // Unrelated storage key does not trigger sync; matching key does when value changed.
    env.triggerStorage('other.key');
    expect(fetchMock).toHaveBeenCalledTimes(2);

    env.dataset.motion = 'full';
    env.triggerStorage(MOTION_STORAGE_KEY);
    expect(fetchMock).toHaveBeenCalledTimes(3);
    expect(fetchMock).toHaveBeenLastCalledWith(
      '/api/studio-settings',
      expect.objectContaining({
        body: JSON.stringify({ motion_preference: 'full' }),
      }),
    );

    // Cleanup disconnects observer and stops further syncs.
    stop();
    expect(env.disconnect).toHaveBeenCalledOnce();
    expect(env.storageListeners.size).toBe(0);
    env.dataset.motion = 'system';
    env.triggerMutation();
    expect(fetchMock).toHaveBeenCalledTimes(3);
  });

  test('skips syncing when not on a loopback hostname', () => {
    setupEnv('studio.example.com');
    const fetchMock = vi.fn();
    const stop = startSplashMotionSync({ initialDelayMs: 100, fetchImpl: fetchMock as unknown as typeof fetch });
    vi.advanceTimersByTime(500);
    expect(fetchMock).not.toHaveBeenCalled();
    stop();
  });
});
