import { MOTION_STORAGE_KEY } from './motion';

export type SplashMotionPreference = 'system' | 'full' | 'reduced';

export interface SplashMotionSyncOptions {
  initialDelayMs?: number;
  fetchImpl?: typeof fetch;
}

const LOOPBACK_HOSTS = new Set(['127.0.0.1', 'localhost', '::1', '[::1]']);

function isSplashMotionPreference(value: unknown): value is SplashMotionPreference {
  return value === 'system' || value === 'full' || value === 'reduced';
}

export function readCurrentMotion(): SplashMotionPreference {
  try {
    const attr = globalThis.document?.documentElement?.dataset?.motion;
    if (isSplashMotionPreference(attr)) return attr;
  } catch {
    // Ignore restricted DOM access.
  }
  try {
    const stored = globalThis.window?.localStorage?.getItem(MOTION_STORAGE_KEY);
    if (isSplashMotionPreference(stored)) return stored;
  } catch {
    // Ignore storage errors in restricted contexts.
  }
  return 'system';
}

export function startSplashMotionSync(options: SplashMotionSyncOptions = {}): () => void {
  const win = globalThis.window;
  const doc = globalThis.document;
  if (!win || !doc) return () => {};

  const hostname = (win.location?.hostname || '').toLowerCase();
  if (!LOOPBACK_HOSTS.has(hostname)) return () => {};

  const fetchFn = options.fetchImpl ?? globalThis.fetch;
  const initialDelayMs = options.initialDelayMs ?? 800;
  let lastSent: SplashMotionPreference | null = null;
  let disposed = false;

  const sync = (value: SplashMotionPreference) => {
    if (disposed || !fetchFn || value === lastSent) return;
    lastSent = value;
    Promise.resolve(
      fetchFn('/api/studio-settings', {
        method: 'PUT',
        credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ motion_preference: value }),
      }),
    ).catch(() => {});
  };

  const timer = win.setTimeout(() => {
    sync(readCurrentMotion());
  }, initialDelayMs);

  let observer: MutationObserver | null = null;
  if (typeof globalThis.MutationObserver === 'function' && doc.documentElement) {
    observer = new globalThis.MutationObserver(() => {
      sync(readCurrentMotion());
    });
    observer.observe(doc.documentElement, {
      attributes: true,
      attributeFilter: ['data-motion'],
    });
  }

  const onStorage = (event: StorageEvent) => {
    if (event.key === null || event.key === MOTION_STORAGE_KEY) {
      sync(readCurrentMotion());
    }
  };
  win.addEventListener?.('storage', onStorage);

  return () => {
    disposed = true;
    win.clearTimeout(timer);
    observer?.disconnect();
    win.removeEventListener?.('storage', onStorage);
  };
}
