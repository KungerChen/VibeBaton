import { useEffect, useRef, useState } from 'react';
import type { LiveOutputCall, LiveOutputChunk } from '../../api/client';
import { MESSAGES, type Locale } from '../../i18n/messages';
import { formatProviderModel, translateRole } from '../../i18n/presets';
import './LiveCallOutput.css';

/** `target` follows whichever call a task or milestone runs now; `call` follows one call until it ends. */
export type LiveOutputMode = 'target' | 'call';

export const LIVE_OUTPUT_POLL_MS = 2000;
/** The text kept on screen; older text is dropped from the start. */
export const LIVE_OUTPUT_MAX_CHARS = 400_000;
/** How close to the bottom still counts as following the newest output. */
const FOLLOW_PX = 40;

/**
 * - `none`: the target has not started a call.
 * - `unavailable`: the call had no live output when it was first read.
 * - `waiting`: the call runs and has printed nothing yet.
 * - `running`: the call runs and its output is shown.
 * - `ended`: the call is over, or its output went away while it was followed; what was shown stays.
 */
export type LiveOutputPhase = 'none' | 'unavailable' | 'waiting' | 'running' | 'ended';

export interface LiveOutputView {
  call: LiveOutputCall | null;
  text: string;
  /** Where the next read starts. */
  offset: number;
  /** Older text was dropped to stay within LIVE_OUTPUT_MAX_CHARS. */
  trimmed: boolean;
  capped: boolean;
  phase: LiveOutputPhase;
}

export const EMPTY_LIVE_OUTPUT: LiveOutputView = {
  call: null, text: '', offset: 0, trimmed: false, capped: false, phase: 'none',
};

/** What is shown after one more answer. The answer must have been read at `view.offset`. */
export function applyLiveChunk(view: LiveOutputView, chunk: LiveOutputChunk): LiveOutputView {
  if (!chunk.call) return EMPTY_LIVE_OUTPUT;
  const fresh = view.call?.id !== chunk.call.id || chunk.reset;
  let text = (fresh ? '' : view.text) + (chunk.available ? chunk.text : '');
  let trimmed = !fresh && view.trimmed;
  if (text.length > LIVE_OUTPUT_MAX_CHARS) {
    text = text.slice(text.length - LIVE_OUTPUT_MAX_CHARS);
    // Never start in the middle of a character outside the basic plane.
    const first = text.charCodeAt(0);
    if (first >= 0xdc00 && first <= 0xdfff) text = text.slice(1);
    trimmed = true;
  }
  // A file that went away after the call was followed belongs to a call that ended; its text stays.
  const followed = !fresh && (view.phase === 'waiting' || view.phase === 'ended');
  const phase: LiveOutputPhase = !chunk.available ? (text || followed ? 'ended' : 'unavailable')
    : !chunk.running ? 'ended' : text ? 'running' : 'waiting';
  return {
    call: chunk.call, text, offset: chunk.offset, trimmed, phase,
    capped: chunk.available ? chunk.capped : !fresh && view.capped,
  };
}

export interface LiveOutputPoller {
  /** Read from the beginning now, then every interval; an answer still on its way is dropped. */
  start(mode: LiveOutputMode, raw: boolean): void;
  /** Stop reading; an answer still on its way is dropped. */
  stop(): void;
}

/**
 * Reads a call's output part by part, never with two requests on their way at once: every interval
 * once it has reached the end, and without waiting while more is already written. A `call` poller
 * stops by itself once the call is over and fully read; a `target` poller keeps going, because the
 * same task or milestone starts its next call later. A failed read changes nothing and is tried again.
 */
export function createLiveOutputPoller(
  load: (offset: number, raw: boolean) => Promise<LiveOutputChunk>,
  onView: (view: LiveOutputView) => void,
  intervalMs = LIVE_OUTPUT_POLL_MS,
): LiveOutputPoller {
  let active: { mode: LiveOutputMode; raw: boolean } | null = null;
  // Each start and stop opens a new session; an answer asked for in an older one is dropped.
  let session = 0;
  let pending = false;
  let timer: ReturnType<typeof setTimeout> | undefined;
  let view = EMPTY_LIVE_OUTPUT;

  function read() {
    if (!active || pending) return;
    const { mode, raw } = active;
    const asked = session;
    const offset = view.offset;
    const settle = (chunk: LiveOutputChunk | null) => {
      pending = false;
      // Restarted while this request was on its way: the new session's first read goes out now.
      if (asked !== session) { read(); return; }
      if (!chunk) { timer = setTimeout(read, intervalMs); return; }
      if (chunk.call && view.call && chunk.call.id !== view.call.id && offset > 0) {
        // The target began another call, and this answer was read at the previous call's offset.
        view = EMPTY_LIVE_OUTPUT;
        read();
        return;
      }
      view = applyLiveChunk(view, chunk);
      onView(view);
      if (mode === 'call' && !chunk.running && (chunk.eof || !chunk.available)) return;
      // More output is already written: read on at once to catch up, still one request at a time.
      if (!chunk.eof && chunk.offset !== offset) { read(); return; }
      timer = setTimeout(read, intervalMs);
    };
    pending = true;
    load(offset, raw).then(settle, () => settle(null));
  }

  return {
    start(mode, raw) {
      session += 1;
      clearTimeout(timer);
      active = { mode, raw };
      view = EMPTY_LIVE_OUTPUT;
      read();
    },
    stop() {
      session += 1;
      clearTimeout(timer);
      active = null;
    },
  };
}

export interface LiveCallOutputProps {
  /** Reads the output from `offset` on; the caller binds the run and the task, milestone or call. */
  load(offset: number, raw: boolean): Promise<LiveOutputChunk>;
  mode: LiveOutputMode;
  /** Reading runs only while enabled. */
  enabled: boolean;
  locale: Locale;
  /** Single-line header showing role · model, status, and raw toggle (for BottomDock). */
  compactHeader?: boolean;
}

/**
 * Follows the output of a running model call as plain text. Shows nothing until the first answer,
 * so a server without live output leaves the page as it was.
 */
export function LiveCallOutput({ load, mode, enabled, locale, compactHeader = false }: LiveCallOutputProps) {
  const [view, setView] = useState<LiveOutputView | null>(null);
  const [raw, setRaw] = useState(false);
  // The caller may pass a new function on every render; reading restarts only for the reasons below.
  const loadRef = useRef(load);
  loadRef.current = load;
  const poller = useRef<LiveOutputPoller | null>(null);
  poller.current ??= createLiveOutputPoller((offset, wantRaw) => loadRef.current(offset, wantRaw), setView);
  useEffect(() => {
    if (!enabled) return undefined;
    const current = poller.current;
    current?.start(mode, raw);
    return () => current?.stop();
  }, [enabled, mode, raw]);
  if (!view) return null;
  return (
    <LiveCallOutputView view={view} mode={mode} locale={locale} raw={raw} compactHeader={compactHeader}
      onRawChange={(next) => {
        setRaw(next);
        // The other form of the same output is read again from its beginning.
        setView((shown) => shown && { ...shown, text: '', trimmed: false, capped: false });
      }} />
  );
}

export function LiveCallOutputView({ view, mode, locale, raw, onRawChange, compactHeader = false }: {
  view: LiveOutputView; mode: LiveOutputMode; locale: Locale; raw: boolean; onRawChange(raw: boolean): void;
  compactHeader?: boolean;
}) {
  const copy = MESSAGES[locale].guided.liveOutput;
  const output = useRef<HTMLPreElement>(null);
  const [following, setFollowing] = useState(true);
  const { call, text, phase } = view;
  const callId = call?.id ?? null;
  // A new call on the same target starts back at the newest output even if the user scrolled up earlier.
  useEffect(() => {
    setFollowing(true);
  }, [callId]);
  // Keep the newest output in view unless the user scrolled up to read; cleared output is followed again.
  useEffect(() => {
    const el = output.current;
    if (!el) setFollowing(true);
    else if (following) el.scrollTop = el.scrollHeight;
  }, [text, following, callId]);
  // The drawer's sections sit one level above the dock's parts.
  const Heading = mode === 'target' ? 'h3' : 'h4';
  const state = phase === 'none' ? copy.noCall : phase === 'unavailable' ? copy.unavailable
    : phase === 'waiting' ? (view.offset > 0 ? copy.receiving : copy.waiting)
      : phase === 'ended' ? copy.ended : null;
  const identity = call ? (
    <>
      {translateRole(call.role, locale)}
      {call.model ? <> · <code>{formatProviderModel(null, call.model)}</code></> : null}
    </>
  ) : null;
  return (
    <section className="live-call-output" data-field="live-output" data-mode={mode} data-phase={phase}>
      {compactHeader ? (
        <div className="live-call-output__head live-call-output__head--compact">
          <div className="live-call-output__head-identity">
            {identity ? <span className="live-call-output__meta live-call-output__meta--inline">{identity}</span> : null}
            {state ? <span className="live-call-output__state-pill" role="status">{state}</span> : null}
          </div>
          <label className="live-call-output__raw">
            <input type="checkbox" checked={raw} onChange={(event) => onRawChange(event.currentTarget.checked)} />
            <span>{copy.raw}</span>
          </label>
        </div>
      ) : (
        <>
          <div className="live-call-output__head">
            <Heading>{copy.title}</Heading>
            <label className="live-call-output__raw">
              <input type="checkbox" checked={raw} onChange={(event) => onRawChange(event.currentTarget.checked)} />
              <span>{copy.raw}</span>
            </label>
          </div>
          {identity ? <p className="live-call-output__meta">{identity}</p> : null}
          {state ? <p className="live-call-output__state" role="status">{state}</p> : null}
        </>
      )}
      {view.trimmed ? <p className="live-call-output__note" data-field="live-output-trimmed">{copy.earlierOmitted}</p> : null}
      {text ? (
        <pre ref={output} className="live-call-output__text" data-field="live-output-text" tabIndex={0}
          role="region" aria-label={copy.regionAria}
          onScroll={(event) => {
            const el = event.currentTarget;
            setFollowing(el.scrollHeight - el.scrollTop - el.clientHeight <= FOLLOW_PX);
          }}>{text}</pre>
      ) : null}
      {view.capped ? <p className="live-call-output__note" data-field="live-output-capped">{copy.capped}</p> : null}
      {text && !following ? (
        <button type="button" className="live-call-output__latest" onClick={() => setFollowing(true)}>
          {copy.backToLatest}
        </button>
      ) : null}
    </section>
  );
}
