import { useEffect, useState } from 'react';
import type { Locale } from '../i18n/messages';

// The backend counts PLANNING and RUNNING runs. The Studio RFC also accepts stage-level statuses.
export const ACTIVE_RUN_STATUSES = ['PLANNING', 'RUNNING', 'IN_PROGRESS', 'REVIEWING', 'GATE_CHECKING'] as const;

export function isRunStatusActive(status: unknown): boolean {
  return ACTIVE_RUN_STATUSES.some((activeStatus) => activeStatus === status);
}

export function computeLiveSeconds(
  baseSec: number,
  startedAt: number | null | undefined,
  isActive: boolean | undefined,
  nowEpochSec: number,
): number {
  if (!isActive || startedAt == null || !Number.isFinite(startedAt)) return baseSec;
  return baseSec + Math.max(0, nowEpochSec - startedAt);
}

export function computeClockSkewSec(
  serverNow: number | null | undefined,
  clientNowSec = Date.now() / 1000,
): number {
  if (serverNow == null || !Number.isFinite(serverNow)) return 0;
  return serverNow - clientNowSec;
}

function safeDurationSec(sec: number): number {
  return Number.isFinite(sec) && sec > 0 ? sec : 0;
}

function splitMinutes(totalMinutes: number) {
  return { hours: Math.floor(totalMinutes / 60), minutes: totalMinutes % 60 };
}

export function formatLiveDuration(sec: number, locale: Locale): string {
  const totalSeconds = Math.floor(safeDurationSec(sec));
  if (totalSeconds < 60) return locale === 'en' ? `${totalSeconds}s` : `${totalSeconds}秒`;

  const { hours, minutes } = splitMinutes(Math.floor(totalSeconds / 60));
  const seconds = String(totalSeconds % 60).padStart(2, '0');
  if (hours === 0) {
    return locale === 'en' ? `${minutes}m ${seconds}s` : `${minutes}分${seconds}秒`;
  }
  const paddedMinutes = String(minutes).padStart(2, '0');
  return locale === 'en'
    ? `${hours}h ${paddedMinutes}m ${seconds}s`
    : `${hours}小时${paddedMinutes}分${seconds}秒`;
}

/** Format a snapshot duration, with seconds shown throughout for live timings. */
export function formatDurationSec(sec: number, locale: Locale, live = false): string {
  if (live) return formatLiveDuration(sec, locale);

  const safe = safeDurationSec(sec);
  if (safe === 0) return locale === 'en' ? '0s' : '0秒';
  if (safe < 60) return locale === 'en' ? `${safe.toFixed(1)}s` : `${safe.toFixed(1)}秒`;

  if (safe < 3600) {
    const roundedSeconds = Math.round(safe);
    const minutes = Math.floor(roundedSeconds / 60);
    const seconds = roundedSeconds % 60;
    if (minutes < 60) {
      return locale === 'en' ? `${minutes}m ${seconds}s` : `${minutes}分${seconds}秒`;
    }
  }

  const { hours, minutes } = splitMinutes(Math.round(safe / 60));
  return locale === 'en' ? `${hours}h ${minutes}m` : `${hours}时${minutes}分`;
}

const TICK_INTERVAL_MS = 1000;

type ClockListener = (nowSec: number) => void;

const clockListeners = new Set<ClockListener>();
let clockTimer: ReturnType<typeof setInterval> | null = null;
let clockSetInterval: typeof setInterval | null = null;
let clockClearInterval: typeof clearInterval | null = null;
let sharedNowSec = Date.now() / 1000;

function readClientNowSec(): number {
  return Date.now() / 1000;
}

function tickSharedClock() {
  const next = readClientNowSec();
  if (next !== sharedNowSec) {
    sharedNowSec = next;
    clockListeners.forEach((listener) => listener(next));
  }
}

function ensureClockTimer() {
  if (clockTimer !== null && clockSetInterval === globalThis.setInterval) return;
  if (clockTimer !== null && clockClearInterval !== null) {
    clockClearInterval(clockTimer);
  }
  clockSetInterval = globalThis.setInterval;
  clockClearInterval = globalThis.clearInterval;
  sharedNowSec = readClientNowSec();
  clockTimer = clockSetInterval(tickSharedClock, TICK_INTERVAL_MS);
}

function subscribeLiveClock(listener: ClockListener): () => void {
  ensureClockTimer();
  clockListeners.add(listener);
  return () => {
    clockListeners.delete(listener);
    if (clockListeners.size === 0 && clockTimer !== null) {
      (clockClearInterval ?? clearInterval)(clockTimer);
      clockTimer = null;
      clockSetInterval = null;
      clockClearInterval = null;
    }
  };
}

function sampleClock(serverNow: number | null | undefined) {
  const clientNowSec = readClientNowSec();
  return { clientNowSec, skewSec: computeClockSkewSec(serverNow, clientNowSec) };
}

export function useLiveClock(active: boolean, serverNow?: number | null): number {
  const [clock, setClock] = useState(() => sampleClock(serverNow));

  useEffect(() => {
    setClock(sampleClock(serverNow));
  }, [serverNow]);

  useEffect(() => {
    if (active !== true) return;

    function tick(clientNowSec: number) {
      setClock((previous) => (
        previous.clientNowSec === clientNowSec ? previous : { ...previous, clientNowSec }
      ));
    }

    tick(readClientNowSec());
    return subscribeLiveClock(tick);
  }, [active]);

  return clock.clientNowSec + clock.skewSec;
}
