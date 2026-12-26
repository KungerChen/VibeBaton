import { MOTION_STORAGE_KEY, readMotionPreference, type MotionPreference } from './motion';

export interface SplashMotionSyncOptions {
  initialDelayMs?: number;
  fetchImpl?: typeof fetch;
}

const LOOPBACK_HOSTS = new Set(['127.0.0.1', 'localhost', '::1', '[::1]']);

export function startSplashMotionSync(options: SplashMotionSyncOptions = {}): () => void {
  const win = globalThis.window;
  const doc = globalThis.document;
  if (!win || !doc) return () => {};

  const hostname = (win.location?.hostname || '').toLowerCase();
  if (!LOOPBACK_HOSTS.has(hostname)) return () => {};

  const fetchFn = options.fetchImpl ?? globalThis.fetch;
  const initialDelayMs = options.initialDelayMs ?? 800;
  let lastSent: MotionPreference | null = null;
  let disposed = false;

  // The choice itself. data-motion holds what the page makes of it, and only tells when to look again.
  const sync = () => {
    const value = readMotionPreference();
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

  const timer = win.setTimeout(sync, initialDelayMs);

  let observer: MutationObserver | null = null;
  if (typeof globalThis.MutationObserver === 'function' && doc.documentElement) {
    observer = new globalThis.MutationObserver(sync);
    observer.observe(doc.documentElement, {
      attributes: true,
      attributeFilter: ['data-motion'],
    });
  }

  const onStorage = (event: StorageEvent) => {
    if (event.key === null || event.key === MOTION_STORAGE_KEY) {
      sync();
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
