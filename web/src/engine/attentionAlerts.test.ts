import { describe, expect, test, vi } from 'vitest';
import {
  readStoredSoundEnabled,
  readStoredSoundVolume,
  SOUND_ENABLED_STORAGE_KEY,
  SOUND_VOLUME_STORAGE_KEY,
} from '../liquid-theme/liquidAudio';
import type { LiveRunSnapshot, RunAttentionState, RunTelemetry } from '../types/graph';
import {
  DISMISSED_FINGERPRINTS_STORAGE_KEY,
  buildAlertFingerprint,
  deriveAttentionAlert,
  dispatchBrowserNotification,
  readBrowserNotificationsEnabled,
  writeBrowserNotificationsEnabled,
  formatAttentionDocumentTitle,
  playAttentionChime,
  isQuietHours,
  isSilencedByQuietHours,
  readDismissedFingerprints,
  recordDismissedFingerprint,
  shouldAnnounceAttentionEpisode,
} from './attentionAlerts';
import quietHoursCases from '../../../tests/fixtures/quiet_hours_cases.json';

const runningSnapshot: LiveRunSnapshot = {
  run: { id: 'run-1', status: 'RUNNING' },
  milestones: [],
  tasks: [],
  events: [],
  quotas: [],
};
const telemetry: RunTelemetry = { elapsed_sec: 20, stages: [], models: [] };
const alert: RunAttentionState = {
  category: 'waiting_human',
  severity: 'warning',
  title: 'Resolve the merge blocker',
  message: 'Task M1-T1 exhausted its merge attempts.',
  action_hint: 'Review and resolve the blocker in Studio.',
  milestone_id: 'M1',
  task_id: 'M1-T1',
  created_at: 120.125,
};

describe('deriveAttentionAlert', () => {
  test('prefers attention from v1.0.2 telemetry over a legacy status', () => {
    const snapshot: LiveRunSnapshot = {
      ...runningSnapshot,
      run: { id: 'run-1', status: 'WAITING_HUMAN', human_prompt: 'Older prompt' },
      telemetry: { ...telemetry, attention: alert },
    };

    expect(deriveAttentionAlert(snapshot)).toBe(alert);
  });

  test('uses the human prompt before the summary for legacy WAITING_HUMAN', () => {
    const snapshot: LiveRunSnapshot = {
      ...runningSnapshot,
      run: {
        id: 'run-1',
        status: 'WAITING_HUMAN',
        human_prompt: ' Review the merge blocker. ',
        summary: 'Task M1-T1 stopped.',
        created_at: 0,
      },
      telemetry,
    };

    expect(deriveAttentionAlert(snapshot)).toEqual({
      category: 'waiting_human',
      severity: 'warning',
      title: 'Approval needed',
      message: 'Review the merge blocker.',
      action_hint: 'Review and resolve the blocker in Studio.',
      milestone_id: null,
      task_id: null,
      created_at: 0,
    });
  });

  test.each([
    ['READY_FOR_FINAL_GATE', 'ready_for_final_gate', 'info'],
    ['FAILED', 'failed', 'error'],
    ['PAUSED', 'paused', 'warning'],
  ])('uses the run summary for legacy %s', (status, category, severity) => {
    const snapshot: LiveRunSnapshot = {
      ...runningSnapshot,
      run: { status, summary: 'Recorded run summary.', created_at: 10, updated_at: 20 },
    };

    expect(deriveAttentionAlert(snapshot)).toMatchObject({
      category, severity, message: 'Recorded run summary.', created_at: 20,
    });
  });

  test('synthesizes a detail from the status when the legacy run has no text', () => {
    expect(deriveAttentionAlert({ ...runningSnapshot, run: { status: 'FAILED' } })).toMatchObject({
      title: 'Run failed', message: 'The run stopped because of an error.', created_at: null,
    });
  });

  test('returns null for active or missing runs without attention', () => {
    expect(deriveAttentionAlert(runningSnapshot)).toBeNull();
    expect(deriveAttentionAlert({ ...runningSnapshot, telemetry: { ...telemetry, attention: null } })).toBeNull();
    expect(deriveAttentionAlert({ ...runningSnapshot, run: null })).toBeNull();
    expect(deriveAttentionAlert(null)).toBeNull();
  });

  test.each([
    'WAITING_HUMAN',
    'PAUSED',
    'FAILED',
    'READY_FOR_FINAL_GATE',
  ])('returns null for archived %s runs with or without telemetry attention', (status) => {
    expect(deriveAttentionAlert({
      ...runningSnapshot,
      telemetry: { ...telemetry, attention: null },
      run: { status, archived_at: 1797050123, summary: 'Archived run summary.' },
    })).toBeNull();
    expect(deriveAttentionAlert({
      ...runningSnapshot,
      telemetry: { ...telemetry, attention: alert },
      run: { status, archived_at: 1797050123 },
    })).toBeNull();
  });
});

describe('buildAlertFingerprint', () => {
  test('identifies the episode independently of detail text', () => {
    const fingerprint = 'run-1|waiting_human|M1|M1-T1|120.125';
    expect(buildAlertFingerprint('run-1', alert)).toBe(fingerprint);
    expect(buildAlertFingerprint('run-1', { ...alert, message: 'Updated detail.' })).toBe(fingerprint);
    expect(buildAlertFingerprint('run-1', { ...alert, created_at: 121 })).not.toBe(fingerprint);
  });

  test('uses empty slots for null metadata and preserves epoch zero', () => {
    const withoutIds = { ...alert, milestone_id: null, task_id: null };
    expect(buildAlertFingerprint('run-1', { ...withoutIds, created_at: 0 })).toBe('run-1|waiting_human|||0');
    expect(buildAlertFingerprint('run-1', { ...withoutIds, created_at: null })).toBe('run-1|waiting_human|||');
  });

  test('requires both a run ID and an alert', () => {
    expect(buildAlertFingerprint('run-1', null)).toBeNull();
    expect(buildAlertFingerprint(null, alert)).toBeNull();
    expect(buildAlertFingerprint(undefined, alert)).toBeNull();
  });
});

describe('formatAttentionDocumentTitle', () => {
  const base = 'VibeBaton Studio';

  test('alternates the full alert and the warning prefix', () => {
    expect(formatAttentionDocumentTitle(base, alert, 'en', true)).toBe('[! Resolve the merge blocker] · VibeBaton Studio');
    expect(formatAttentionDocumentTitle(base, alert, 'en', false)).toBe('[!] · VibeBaton Studio');
    expect(formatAttentionDocumentTitle(base, { ...alert, title: '' }, 'zh', true)).toBe('[⚠ 提醒 等待审批] · VibeBaton Studio');
    // The engine's English title never leaks into the Chinese tab title.
    expect(formatAttentionDocumentTitle(base, alert, 'zh', true)).toBe('[⚠ 提醒 等待审批] · VibeBaton Studio');
  });

  test.each([true, false])('restores the base title with no alert on tick %s', (tickOdd) => {
    expect(formatAttentionDocumentTitle(base, null, 'en', tickOdd)).toBe(base);
  });
});

describe('dispatchBrowserNotification', () => {
  function recordNotifications() {
    const calls: { title: string; options?: NotificationOptions }[] = [];
    class RecordingNotification {
      constructor(title: string, options?: NotificationOptions) {
        calls.push({ title, options });
      }
    }
    return { calls, NotificationCtor: RecordingNotification as unknown as typeof Notification };
  }

  test('uses the alert title and detail when permission is granted', () => {
    const { calls, NotificationCtor } = recordNotifications();

    expect(dispatchBrowserNotification(alert, 'en', 'granted', NotificationCtor)).toBe(true);
    expect(calls).toEqual([{ title: alert.title, options: { body: alert.message } }]);
  });

  test('uses localized fallback strings for blank notification copy', () => {
    const { calls, NotificationCtor } = recordNotifications();

    expect(dispatchBrowserNotification({ ...alert, title: '', message: '' }, 'zh', 'granted', NotificationCtor)).toBe(true);
    expect(calls).toEqual([{ title: '等待审批', options: { body: '运行正在等待人工裁决。' } }]);
  });

  test('an event turned off in Settings is not shown in the browser either', () => {
    const { calls, NotificationCtor } = recordNotifications();
    expect(dispatchBrowserNotification(alert, 'en', 'granted', NotificationCtor, { on_waiting_human: false })).toBe(false);
    expect(dispatchBrowserNotification(alert, 'en', 'granted', NotificationCtor, { on_failed: false })).toBe(true);
    expect(calls).toHaveLength(1);
  });

  test('skips the constructor when this device turned browser notifications off, and resumes when turned on', () => {
    const { calls, NotificationCtor } = recordNotifications();
    const store = new Map<string, string>();
    const storage = { getItem: (k: string) => store.get(k) ?? null, setItem: (k: string, v: string) => { store.set(k, v); } };
    const previous = Object.getOwnPropertyDescriptor(globalThis, 'localStorage');
    Object.defineProperty(globalThis, 'localStorage', { value: storage, configurable: true });
    try {
      expect(readBrowserNotificationsEnabled()).toBe(true);
      writeBrowserNotificationsEnabled(false);
      expect(dispatchBrowserNotification(alert, 'en', 'granted', NotificationCtor)).toBe(false);
      expect(calls).toEqual([]);
      writeBrowserNotificationsEnabled(true);
      expect(dispatchBrowserNotification(alert, 'en', 'granted', NotificationCtor)).toBe(true);
      expect(calls).toHaveLength(1);
    } finally {
      if (previous) Object.defineProperty(globalThis, 'localStorage', previous);
      else delete (globalThis as { localStorage?: unknown }).localStorage;
    }
  });

  test.each(['denied', 'default', 'unsupported'] as const)('skips the constructor with %s permission', (permission) => {
    const { calls, NotificationCtor } = recordNotifications();

    expect(dispatchBrowserNotification(alert, 'en', permission, NotificationCtor)).toBe(false);
    expect(calls).toEqual([]);
  });

  test('returns false when notifications are unavailable or the constructor rejects', () => {
    class BlockedNotification {
      constructor() {
        throw new Error('Notifications blocked');
      }
    }
    expect(dispatchBrowserNotification(alert, 'en', 'granted')).toBe(false);
    expect(dispatchBrowserNotification(alert, 'en', 'granted', BlockedNotification as unknown as typeof Notification)).toBe(false);
  });

  test('suppresses initial pre-existing alerts before SSE hydration and allows new episodes after', () => {
    const seen = new Set<string>(['run-old|ready_for_final_gate|||100']);
    expect(shouldAnnounceAttentionEpisode('run-old|ready_for_final_gate|||100', seen, false)).toBe(false);
    expect(shouldAnnounceAttentionEpisode('run-old|ready_for_final_gate|||100', seen, true)).toBe(false);
    expect(shouldAnnounceAttentionEpisode('run-new|waiting_human|M1|M1-T1|200', seen, false)).toBe(false);
    expect(shouldAnnounceAttentionEpisode('run-new|waiting_human|M1|M1-T1|200', seen, true)).toBe(true);
    expect(shouldAnnounceAttentionEpisode(null, seen, true)).toBe(false);
  });
});

describe('playAttentionChime', () => {
  function recordAudio() {
    const contexts: RecordingAudioContext[] = [];
    class RecordingAudioContext {
      readonly currentTime = 2;
      readonly destination = {};
      createOscillator = vi.fn(() => ({
        type: 'sine' as OscillatorType,
        frequency: { setValueAtTime: vi.fn() },
        connect: vi.fn(),
        start: vi.fn(),
        stop: vi.fn(),
        onended: null as (() => void) | null,
      }));
      createGain = vi.fn(() => ({
        gain: { setValueAtTime: vi.fn(), linearRampToValueAtTime: vi.fn() },
        connect: vi.fn(),
      }));
      close = vi.fn(async () => {});

      constructor() {
        contexts.push(this);
      }
    }
    return { contexts, AudioCtor: RecordingAudioContext as unknown as typeof AudioContext };
  }

  test('schedules two sequential tones at the stored theme volume', () => {
    const { contexts, AudioCtor } = recordAudio();
    const stored = new Map([[SOUND_ENABLED_STORAGE_KEY, 'true'], [SOUND_VOLUME_STORAGE_KEY, '0.5']]);
    vi.stubGlobal('window', { localStorage: { getItem: (key: string) => stored.get(key) ?? null } });
    try {
      expect(playAttentionChime('waiting_human', readStoredSoundEnabled(), readStoredSoundVolume(), AudioCtor)).toBe(true);
    } finally {
      vi.unstubAllGlobals();
    }

    const [context] = contexts;
    expect(context.createOscillator).toHaveBeenCalledTimes(2);
    expect(context.createGain).toHaveBeenCalledTimes(2);

    const [first, second] = context.createOscillator.mock.results.map(({ value }) => value);
    expect(first.type).toBe('sine');
    expect(second.type).toBe('triangle');
    expect(first.start).toHaveBeenCalledWith(context.currentTime);
    expect(second.start.mock.calls[0][0]).toBeGreaterThan(first.stop.mock.calls[0][0]);

    for (const { value: gain } of context.createGain.mock.results) {
      const ramps = gain.gain.linearRampToValueAtTime.mock.calls;
      expect(ramps[0][0]).toBeCloseTo(0.08);
      expect(ramps[1][0]).toBe(0);
    }

    second.onended?.();
    expect(context.close).toHaveBeenCalledTimes(1);
  });

  test.each([
    [false, 0.5],
    [true, 0],
    [true, -0.5],
  ])('skips audio when enabled is %s and volume is %s', (enabled, volume) => {
    const { contexts, AudioCtor } = recordAudio();

    expect(playAttentionChime('waiting_human', enabled, volume, AudioCtor)).toBe(false);
    expect(contexts).toEqual([]);
  });

  test('closes a suspended AudioContext when resume never settles', () => {
    vi.useFakeTimers();
    try {
      const contexts: SuspendedAudioContext[] = [];
      class SuspendedAudioContext {
        readonly currentTime = 2;
        readonly destination = {};
        readonly state = 'suspended';
        resume = vi.fn(() => new Promise<void>(() => {}));
        createOscillator = vi.fn(() => ({
          type: 'sine' as OscillatorType,
          frequency: { setValueAtTime: vi.fn() },
          connect: vi.fn(),
          start: vi.fn(),
          stop: vi.fn(),
          onended: null as (() => void) | null,
        }));
        createGain = vi.fn(() => ({
          gain: { setValueAtTime: vi.fn(), linearRampToValueAtTime: vi.fn() },
          connect: vi.fn(),
        }));
        close = vi.fn(async () => {});

        constructor() {
          contexts.push(this);
        }
      }

      expect(playAttentionChime('waiting_human', true, 0.5, SuspendedAudioContext as unknown as typeof AudioContext)).toBe(true);
      const [context] = contexts;
      expect(context.close).not.toHaveBeenCalled();

      vi.advanceTimersByTime(1500);
      expect(context.close).toHaveBeenCalledTimes(1);

      // A late onended after the safety timer must not close the same context twice.
      const oscillators = context.createOscillator.mock.results.map((result) => result.value);
      oscillators.at(-1)?.onended?.();
      expect(context.close).toHaveBeenCalledTimes(1);
    } finally {
      vi.useRealTimers();
    }
  });

  test('returns false when audio is unavailable or the constructor fails', () => {
    class BlockedAudioContext {
      constructor() {
        throw new Error('Audio unavailable');
      }
    }
    expect(playAttentionChime('waiting_human', true, 0.5)).toBe(false);
    expect(playAttentionChime('waiting_human', true, 0.5, BlockedAudioContext as unknown as typeof AudioContext)).toBe(false);
  });
});

describe('dismissed alert persistence', () => {
  test('persists, reloads, caps at 50 entries, and ignores corrupted storage', () => {
    const store = new Map<string, string>();
    const storage = {
      getItem: (key: string) => store.get(key) ?? null,
      setItem: (key: string, value: string) => { store.set(key, value); },
    };

    expect(readDismissedFingerprints(storage)).toEqual(new Set());

    let set = recordDismissedFingerprint('run-1|ready_for_final_gate|||10', new Set(), storage);
    expect(readDismissedFingerprints(storage)).toEqual(set);

    for (let i = 0; i < 60; i += 1) {
      set = recordDismissedFingerprint(`run-${i}|failed|||${i}`, set, storage);
    }
    const restored = readDismissedFingerprints(storage);
    expect(restored.size).toBe(50);
    expect(restored.has('run-1|ready_for_final_gate|||10')).toBe(false);
    expect(restored.has('run-59|failed|||59')).toBe(true);

    store.set(DISMISSED_FINGERPRINTS_STORAGE_KEY, '{broken-json');
    expect(readDismissedFingerprints(storage)).toEqual(new Set());
  });

  test('catches SecurityError from a throwing window.localStorage getter and respects explicit null storage', () => {
    const getter = vi.fn(() => {
      throw new DOMException('Access is denied', 'SecurityError');
    });
    const fakeWindow = {};
    Object.defineProperty(fakeWindow, 'localStorage', { get: getter, configurable: true });
    vi.stubGlobal('window', fakeWindow);
    try {
      expect(readDismissedFingerprints()).toEqual(new Set());
      expect(recordDismissedFingerprint('run-1|failed|||10', new Set())).toEqual(new Set(['run-1|failed|||10']));
      expect(getter).toHaveBeenCalledTimes(2);

      getter.mockClear();
      expect(readDismissedFingerprints(null)).toEqual(new Set());
      expect(recordDismissedFingerprint('run-2|failed|||20', new Set(), null)).toEqual(new Set(['run-2|failed|||20']));
      expect(getter).not.toHaveBeenCalled();
    } finally {
      vi.unstubAllGlobals();
    }
  });
});

describe('quiet hours parity with Python', () => {
  test.each(quietHoursCases)('$name', (c) => {
    const settings = {
      quiet_hours_enabled: c.enabled,
      quiet_hours_start: c.start,
      quiet_hours_end: c.end,
      quiet_hours_timezone: c.timezone,
    };
    expect(isSilencedByQuietHours(c.category, settings, new Date(c.now_utc))).toBe(c.expect_silenced);
  });

  test('invalid timezone fails open and never silences alerts', () => {
    const settings = {
      quiet_hours_enabled: true,
      quiet_hours_start: '00:00',
      quiet_hours_end: '23:59',
      quiet_hours_timezone: 'Not/A_Real_Zone',
    };
    expect(isQuietHours(settings, new Date('2026-01-15T12:00:00Z'))).toBe(false);
  });

  test('dispatchBrowserNotification and playAttentionChime respect quiet hours for non-urgent alerts only', () => {
    const settings = {
      quiet_hours_enabled: true,
      quiet_hours_start: '22:00',
      quiet_hours_end: '08:00',
      quiet_hours_timezone: 'Asia/Shanghai',
    };
    const now = new Date('2026-01-15T15:00:00Z');
    const Notif = vi.fn();
    expect(dispatchBrowserNotification(
      { ...alert, category: 'ready_for_final_gate' }, 'en', 'granted', Notif as unknown as typeof Notification, settings, now,
    )).toBe(false);
    expect(dispatchBrowserNotification(
      { ...alert, category: 'waiting_human' }, 'en', 'granted', Notif as unknown as typeof Notification, settings, now,
    )).toBe(true);
    expect(Notif).toHaveBeenCalledTimes(1);
    expect(playAttentionChime('long_cooldown', true, 0.5, undefined, settings, now)).toBe(false);
  });
});
