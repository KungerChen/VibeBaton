export const MOTION_STORAGE_KEY = 'vibebaton.motion';
export type MotionPreference = 'system' | 'reduced';

export function readMotionPreference(): MotionPreference {
  try {
    return window.localStorage.getItem(MOTION_STORAGE_KEY) === 'reduced' ? 'reduced' : 'system';
  } catch {
    return 'system';
  }
}

export function deviceReducesMotion() {
  return globalThis.document?.documentElement?.dataset?.motion === 'reduced' || readMotionPreference() === 'reduced';
}
