import type { NotificationSettings } from '../api/client';
import { ATTENTION_TITLE_KEYS, MESSAGES, type Locale } from '../i18n/messages';
import { DEFAULT_SOUND_VOLUME } from '../liquid-theme/liquidAudio';
import type { AttentionCategory, LiveRunSnapshot, RunAttentionState } from '../types/graph';

const LEGACY_RUN_ATTENTION = new Map<string, Pick<RunAttentionState, 'category' | 'severity' | 'action_hint'>>([
  ['WAITING_HUMAN', {
    category: 'waiting_human',
    severity: 'warning',
    action_hint: 'Review and resolve the blocker in Studio.',
  }],
  ['READY_FOR_FINAL_GATE', {
    category: 'ready_for_final_gate',
    severity: 'info',
    action_hint: 'Open the battle report and review the L0 final gate.',
  }],
  ['FAILED', {
    category: 'failed',
    severity: 'error',
    action_hint: 'Inspect the run events in Studio.',
  }],
  ['PAUSED', {
    category: 'paused',
    severity: 'warning',
    action_hint: 'Resume the run in Studio when ready.',
  }],
]);

const CHIME_FREQUENCIES: Record<AttentionCategory, readonly [number, number]> = {
  waiting_human: [523, 659],
  ready_for_final_gate: [659, 880],
  failed: [440, 330],
  paused: [523, 392],
  long_cooldown: [392, 523],
};

export function deriveAttentionAlert(snapshot: LiveRunSnapshot | null): RunAttentionState | null {
  const run = snapshot?.run;
  if (run && run.archived_at != null) return null;

  const attention = snapshot?.telemetry?.attention;
  if (attention) return attention;

  if (!run || typeof run.status !== 'string') return null;
  const legacy = LEGACY_RUN_ATTENTION.get(run.status);
  if (!legacy) return null;

  const copy = MESSAGES.en.attention;
  const prompt = legacy.category === 'waiting_human' && typeof run.human_prompt === 'string'
    ? run.human_prompt.trim()
    : '';
  const summary = typeof run.summary === 'string' ? run.summary.trim() : '';
  const timestamp = run.updated_at ?? run.created_at;
  return {
    ...legacy,
    title: copy[ATTENTION_TITLE_KEYS[legacy.category]],
    message: prompt || summary || copy.fallbackDetails[legacy.category],
    milestone_id: null,
    task_id: null,
    created_at: typeof timestamp === 'string' || typeof timestamp === 'number' ? timestamp : null,
  };
}

export const DISMISSED_FINGERPRINTS_STORAGE_KEY = 'vibebaton.dismissedAttentionFingerprints';
const MAX_DISMISSED_FINGERPRINTS = 50;

export function buildAlertFingerprint(
  runId: string | null | undefined,
  alert: RunAttentionState | null,
): string | null {
  if (!runId || !alert) return null;
  const { category, milestone_id, task_id, created_at } = alert;
  return `${runId}|${category}|${milestone_id ?? ''}|${task_id ?? ''}|${created_at ?? ''}`;
}

/** Read previously dismissed attention alert fingerprints from storage. */
export function readDismissedFingerprints(
  storage?: Pick<Storage, 'getItem'> | null,
): Set<string> {
  try {
    const target = storage === undefined ? (typeof window === 'undefined' ? null : window.localStorage) : storage;
    if (!target) return new Set();
    const raw = target.getItem(DISMISSED_FINGERPRINTS_STORAGE_KEY);
    if (!raw) return new Set();
    const parsed: unknown = JSON.parse(raw);
    if (!Array.isArray(parsed)) return new Set();
    return new Set(parsed.filter((item): item is string => typeof item === 'string' && item.length > 0));
  } catch {
    return new Set();
  }
}

/** Record a dismissed alert fingerprint (bounded to 50 most recent) and persist to storage. */
export function recordDismissedFingerprint(
  fingerprint: string,
  current: ReadonlySet<string>,
  storage?: Pick<Storage, 'setItem'> | null,
): Set<string> {
  const next = new Set(current);
  if (fingerprint) {
    next.delete(fingerprint);
    next.add(fingerprint);
  }
  while (next.size > MAX_DISMISSED_FINGERPRINTS) {
    const oldest = next.values().next().value;
    if (oldest === undefined) break;
    next.delete(oldest);
  }
  try {
    const target = storage === undefined ? (typeof window === 'undefined' ? null : window.localStorage) : storage;
    target?.setItem(DISMISSED_FINGERPRINTS_STORAGE_KEY, JSON.stringify([...next]));
  } catch {
    // Ignore storage quota or restricted context errors.
  }
  return next;
}

/**
 * Only emit desktop/sound alerts after the initial SSE snapshot has hydrated (so opening Studio
 * with an existing historical alert does not replay stale notifications immediately).
 */
export function shouldAnnounceAttentionEpisode(
  fingerprint: string | null,
  announced: ReadonlySet<string>,
  hydrated: boolean,
): boolean {
  return hydrated && fingerprint !== null && !announced.has(fingerprint);
}

/** The engine writes alert titles in English, so other locales use their own title for the category. */
function resolveTitle(alert: RunAttentionState, locale: Locale): string {
  const localized = MESSAGES[locale].attention[ATTENTION_TITLE_KEYS[alert.category]];
  return locale === 'en' ? alert.title.trim() || localized : localized;
}

export function formatAttentionDocumentTitle(
  baseTitle: string,
  alert: RunAttentionState | null,
  locale: Locale,
  tickOdd: boolean,
): string {
  if (!alert) return baseTitle;
  const prefix = MESSAGES[locale].attention.docTitlePrefix;
  return tickOdd
    ? `${prefix}${resolveTitle(alert, locale)}] · ${baseTitle}`
    : `${prefix.trimEnd()}] · ${baseTitle}`;
}

const BROWSER_NOTIFICATIONS_STORAGE_KEY = 'vibebaton.browserNotifications';

/** The per-device switch in Settings > Notifications. On unless the user turned it off; browser permission is separate. */
export function readBrowserNotificationsEnabled(): boolean {
  try {
    return globalThis.localStorage?.getItem(BROWSER_NOTIFICATIONS_STORAGE_KEY) !== 'off';
  } catch {
    return true;
  }
}

export function writeBrowserNotificationsEnabled(enabled: boolean): void {
  try {
    globalThis.localStorage?.setItem(BROWSER_NOTIFICATIONS_STORAGE_KEY, enabled ? 'on' : 'off');
  } catch {
    // Restricted storage keeps the default (on) for this page.
  }
}

export const QUIET_HOURS_SILENCED = new Set<string>(['ready_for_final_gate', 'long_cooldown']);

/** Mirrors src/vibebaton/notifier.py:is_quiet_hours (half-open [start, end), invalid tz => false). */
export function isQuietHours(
  settings?: Partial<NotificationSettings> | null,
  now: Date = new Date(),
): boolean {
  try {
    if (!settings || settings.quiet_hours_enabled !== true) return false;
    const start = settings.quiet_hours_start ?? '';
    const end = settings.quiet_hours_end ?? '';
    if (!/^\d{2}:\d{2}$/.test(start) || !/^\d{2}:\d{2}$/.test(end) || start === end) return false;
    const tz = settings.quiet_hours_timezone ?? '';
    const fmt = new Intl.DateTimeFormat('en-GB', {
      hour: '2-digit',
      minute: '2-digit',
      hourCycle: 'h23',
      ...(tz ? { timeZone: tz } : {}),
    });
    const parts = fmt.formatToParts(now);
    const hh = parts.find((p) => p.type === 'hour')?.value ?? '';
    const mm = parts.find((p) => p.type === 'minute')?.value ?? '';
    const minute = `${hh === '24' ? '00' : hh}:${mm}`;
    return start < end ? minute >= start && minute < end : minute >= start || minute < end;
  } catch {
    return false;
  }
}

const EVENT_SWITCHES = {
  waiting_human: 'on_waiting_human', ready_for_final_gate: 'on_ready_for_final_gate', failed: 'on_failed', paused: 'on_paused',
} as const;

/** The events chosen in Settings > Notifications apply to every way of notifying, this browser included. */
function isTurnedOff(category: AttentionCategory, settings?: Partial<NotificationSettings> | null): boolean {
  return category in EVENT_SWITCHES && settings?.[EVENT_SWITCHES[category as keyof typeof EVENT_SWITCHES]] === false;
}

export function isSilencedByQuietHours(
  category: string,
  settings?: Partial<NotificationSettings> | null,
  now: Date = new Date(),
): boolean {
  return QUIET_HOURS_SILENCED.has(category) && isQuietHours(settings, now);
}

export function dispatchBrowserNotification(
  alert: RunAttentionState,
  locale: Locale,
  permission: NotificationPermission | 'unsupported',
  NotificationCtor?: typeof Notification,
  settings?: Partial<NotificationSettings> | null,
  now?: Date,
): boolean {
  if (permission !== 'granted' || !readBrowserNotificationsEnabled()) return false;
  if (isSilencedByQuietHours(alert.category, settings, now) || isTurnedOff(alert.category, settings)) return false;
  try {
    const Ctor = NotificationCtor ?? globalThis.Notification;
    if (!Ctor) return false;
    new Ctor(resolveTitle(alert, locale), {
      body: alert.message.trim() || MESSAGES[locale].attention.fallbackDetails[alert.category],
    });
    return true;
  } catch {
    return false;
  }
}

async function closeAudioContext(context: AudioContext): Promise<void> {
  try {
    await context.close();
  } catch {
    // The host may have already closed the context.
  }
}

/** Autoplay can leave resume() pending forever, so onended never fires; close the context on a timer. */
const SUSPENDED_AUDIO_CLEANUP_MS = 1500;

/** Pass the theme sound preferences or the values from readStoredSoundEnabled/readStoredSoundVolume. */
export function playAttentionChime(
  category: AttentionCategory,
  enabled: boolean,
  volume: number,
  audioCtor?: typeof AudioContext,
  settings?: Partial<NotificationSettings> | null,
  now?: Date,
): boolean {
  if (!enabled || volume <= 0) return false;
  if (isSilencedByQuietHours(category, settings, now)) return false;

  let context: AudioContext | undefined;
  try {
    const Ctor = audioCtor ?? globalThis.AudioContext;
    if (!Ctor) return false;
    const audio = new Ctor();
    context = audio;
    const now = audio.currentTime;
    const duration = 0.14;
    const gap = 0.03;
    const peak = 0.16 * Math.min(1, Number.isFinite(volume) ? volume : DEFAULT_SOUND_VOLUME);
    const frequencies = CHIME_FREQUENCIES[category];
    let closed = false;
    let cleanupTimer: ReturnType<typeof setTimeout> | undefined;
    const closeAudio = () => {
      if (closed) return;
      closed = true;
      if (cleanupTimer !== undefined) {
        clearTimeout(cleanupTimer);
        cleanupTimer = undefined;
      }
      void closeAudioContext(audio);
    };

    for (const [index, frequency] of frequencies.entries()) {
      const start = now + index * (duration + gap);
      const end = start + duration;
      const oscillator = audio.createOscillator();
      const gain = audio.createGain();
      oscillator.type = index === 0 ? 'sine' : 'triangle';
      oscillator.frequency.setValueAtTime(frequency, start);
      gain.gain.setValueAtTime(0, start);
      gain.gain.linearRampToValueAtTime(peak, start + 0.015);
      gain.gain.linearRampToValueAtTime(0, end);
      oscillator.connect(gain);
      gain.connect(audio.destination);
      if (index === frequencies.length - 1) {
        oscillator.onended = closeAudio;
      }
      oscillator.start(start);
      oscillator.stop(end);
    }

    if (audio.state === 'suspended') {
      cleanupTimer = setTimeout(closeAudio, SUSPENDED_AUDIO_CLEANUP_MS);
      (cleanupTimer as unknown as { unref?: () => void }).unref?.();
      void audio.resume().catch(closeAudio);
    }
    return true;
  } catch {
    if (context) void closeAudioContext(context);
    return false;
  }
}
