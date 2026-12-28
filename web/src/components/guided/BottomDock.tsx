import { receiptHistory, receiptDetail, receiptView, closesGate } from './gateReceipt';
import './BottomDock.css';
import {
  memo, useEffect, useId, useMemo, useRef, useState,
  type CSSProperties, type KeyboardEvent, type PointerEvent, type RefObject,
} from 'react';
import {
  ApiError, type GateLiveLog, type GateReceipt, type LiveOutputChunk, type RelayTimelineResponse, type RunArtifactResponse,
} from '../../api/client';
import { formatDurationSec, useLiveClock } from '../../engine/liveClock';
import { eventPayload, formatLiveEventMessage, translateEventKind } from '../../i18n/liveEvents';
import { MESSAGES, type Locale } from '../../i18n/messages';
import { formatProviderModel, translateRole } from '../../i18n/presets';
import { highlightElement, notifyLandingData, registerLanding, type LandingResult } from '../../lib/locationLanding';
import { LIVE_EVENT_LIMIT, type RunSyncStatus } from '../../state/runStore';
import type { LiveRunSnapshot } from '../../types/graph';
import { MarkdownInline, MarkdownView } from '../ui/MarkdownView';
import { toArtifactMarkdown } from '../ui/markdown/artifact';
import { browserStorage } from './ContextDrawer';
import { gateNowSec, LiveGate, runningGates, testSummary, type RunningGateItem } from './GateActivity';
import { localizeGuidedError } from './guidedErrors';
import { LiveCallOutput } from './LiveCallOutput';
import { RelaySwimlanes } from './RelaySwimlanes';

export type DockTab = 'timeline' | 'terminal' | 'gates' | 'relay';
const DOCK_TABS: readonly DockTab[] = ['timeline', 'terminal', 'gates', 'relay'];
export const DOCK_OPEN_KEY = 'vibebaton.dock.open';
export const DOCK_TAB_KEY = 'vibebaton.dock.tab';
export const DOCK_HEIGHT_KEY = 'vibebaton.dock.height';
export const DEFAULT_DOCK_HEIGHT_PX = 280;
export const MIN_DOCK_HEIGHT_PX = 120;
export const MAX_DOCK_HEIGHT_PX = 720;
const DOCK_KEYBOARD_STEP_PX = 24;

export function clampDockHeight(height: number, max = MAX_DOCK_HEIGHT_PX): number {
  if (!Number.isFinite(height)) return DEFAULT_DOCK_HEIGHT_PX;
  const upper = Math.max(MIN_DOCK_HEIGHT_PX, max);
  return Math.min(upper, Math.max(MIN_DOCK_HEIGHT_PX, Math.round(height)));
}

/** The dock tab of each page, in registry order. */
export const LANDING_IDS = (['build', 'signoff'] as const)
  .flatMap((stage) => DOCK_TABS.map((tab) => `run.${stage}.dock.${tab}` as const));

/** The tab buttons on screen; a landing can only highlight a button that is rendered. */
const tabButtons = new Map<DockTab, HTMLButtonElement>();

type ArtifactViewMode = 'markdown' | 'raw';
/** How close to the bottom of the timeline still counts as following the newest event. */
const TIMELINE_FOLLOW_PX = 40;

// Each snapshot re-renders the dock; reformat a prompt or output (up to 200 KB) only when its text changes.
const ArtifactMarkdown = memo(function ArtifactMarkdown({ text }: { text: string }) {
  return <MarkdownView markdown={toArtifactMarkdown(text)} />;
});

type DockState = { open: boolean; tab: DockTab };
const listeners = new Set<(dock: DockState) => void>();

function recall(key: string): string | null {
  try { return browserStorage()?.getItem(key) ?? null; } catch { return null; /* Storage may be unavailable. */ }
}

/** What the user last chose; collapsed on the Timeline when nothing is stored. */
function readDock(): DockState {
  const tab = recall(DOCK_TAB_KEY);
  return { open: recall(DOCK_OPEN_KEY) === 'open', tab: DOCK_TABS.find((item) => item === tab) ?? 'timeline' };
}

function readDockHeight(): number {
  return clampDockHeight(Number(recall(DOCK_HEIGHT_KEY)?.trim() || NaN));
}

function maxDockHeight(dockEl: HTMLElement | null): number {
  const available = dockEl?.closest?.('.guided-workbench__body')?.clientHeight ?? 0;
  if (available > 0) return clampDockHeight(Math.floor(available - 160));
  const viewport = typeof window === 'undefined' ? 0 : window.innerHeight;
  return viewport > 0 ? clampDockHeight(Math.floor(viewport * 0.7)) : MAX_DOCK_HEIGHT_PX;
}

function remember(key: string, value: string) {
  try { browserStorage()?.setItem(key, value); } catch { /* Storage may be unavailable. */ }
}

export function openDockTab(tab: DockTab): void {
  remember(DOCK_OPEN_KEY, 'open');
  remember(DOCK_TAB_KEY, tab);
  const next = { open: true, tab };
  listeners.forEach((listener) => listener(next));
}

export function isDockMounted(): boolean {
  return listeners.size > 0;
}

function landDockTab(tab: DockTab): LandingResult {
  // A landing can only touch the preferences and buttons of a dock that is actually on screen.
  if (!isDockMounted()) return 'pending';
  openDockTab(tab);
  // A collapsed dock has not rendered its tab buttons yet; the dock's open effect retries this landing.
  const button = tabButtons.get(tab);
  if (!button) return 'pending';
  highlightElement(button);
  return 'done';
}

function text(value: unknown): string {
  return typeof value === 'string' || typeof value === 'number' ? String(value) : '';
}

export interface ModelCall {
  eventId: number;
  /** Names the saved prompt and output; null when the call recorded none. */
  artifactKey: string | null;
  role: string;
  model: string;
  /** The task or milestone of the call. */
  scopeId: string | null;
  at: number | null;
}

/** Each model call (`role_invoked`) among the snapshot's events, newest first. */
export function modelCalls(events: readonly Record<string, unknown>[]): ModelCall[] {
  return events.flatMap((event): ModelCall[] => {
    if (event.kind !== 'role_invoked' || typeof event.id !== 'number') return [];
    const actor = text(event.actor);
    const colon = actor.indexOf(':');
    const key = eventPayload(event).artifact_key;
    return [{
      eventId: event.id,
      artifactKey: typeof key === 'string' && key ? key : null,
      role: colon >= 0 ? actor.slice(0, colon) : actor,
      model: colon >= 0 ? actor.slice(colon + 1) : '',
      scopeId: text(event.task_id) || text(event.milestone_id) || null,
      at: typeof event.created_at === 'number' ? event.created_at : null,
    }];
  }).reverse();
}

/** Match live-output's actor and target. A retry supersedes an interrupted attempt. */
function runningCallIds(events: LiveRunSnapshot['events'], status: unknown): Set<number> {
  const open = new Map<string, number>();
  if (!['PLANNING', 'RUNNING', 'WAITING_HUMAN'].includes(String(status))) return new Set();
  for (const event of events) {
    if (event.kind !== 'role_invoked' && event.kind !== 'role_completed') continue;
    const key = JSON.stringify([text(event.actor), text(event.task_id), text(event.milestone_id)]);
    if (event.kind === 'role_completed') open.delete(key);
    else if (typeof event.id === 'number') open.set(key, event.id);
  }
  return new Set(open.values());
}

function clock(at: unknown, locale: Locale): string {
  return typeof at === 'number' && Number.isFinite(at)
    ? new Date(at * 1000).toLocaleTimeString(locale, { hour: '2-digit', minute: '2-digit', second: '2-digit' }) : '';
}

function describeEvent(event: Record<string, unknown>, locale: Locale) {
  const kind = text(event.kind) || 'event';
  return {
    time: clock(event.created_at, locale),
    kind: translateEventKind(kind, locale),
    taskId: text(event.task_id),
    ...formatLiveEventMessage(kind, text(event.message), locale, event.payload ?? event.payload_json),
  };
}

// Each 1s clock tick or resize drag re-renders the dock; skip formatting and inline Markdown for unchanged rows.
const TimelineRow = memo(function TimelineRow({ event, locale }: { event: Record<string, unknown>; locale: Locale }) {
  const item = describeEvent(event, locale);
  return (
    <li data-event-id={text(event.id)} className="bottom-dock__event">
      {item.time ? <time className="bottom-dock__time">{item.time}</time> : null}
      <strong className="bottom-dock__kind">{item.kind}</strong>
      {item.taskId ? <code>{item.taskId}</code> : null}
      <span><MarkdownInline text={item.summary} locale={locale} disableLinks /></span>
      {item.rawDetail ? (
        <details className="bottom-dock__raw basis-full">
          <summary>{MESSAGES[locale].inspector.originalNote}</summary>
          <pre className="bottom-dock__text">{item.rawDetail}</pre>
        </details>
      ) : null}
    </li>
  );
});

/** The first text of a row that contains `needle`: its kind, task, summary or original note, not its time or labels. */
function matchedText(row: Element, needle: string): Element | undefined {
  return [...row.querySelectorAll('strong, code, span, pre')].find((part) => part.textContent?.toLowerCase().includes(needle));
}

/** Lowercasing can expand a letter such as İ. DOM ranges count offsets in the original text. */
function matchOffset(text: string, needle: string) {
  const folded = text.toLowerCase();
  let remaining = folded.indexOf(needle);
  if (folded.length === text.length) return remaining;
  let offset = 0;
  for (const letter of text) {
    remaining -= letter.toLowerCase().length;
    if (remaining < 0) break;
    offset += letter.length;
  }
  return offset;
}

/** Finds text in the rows already on screen, so typing neither re-renders nor re-formats them. */
function TimelineFind({ list, events, locale, onLand, onClear, unread, onNewest }: {
  unread: number | null;
  onNewest(): void;
  list: RefObject<HTMLOListElement | null>;
  events: LiveRunSnapshot['events'];
  locale: Locale;
  onLand(row: Element, match: Element, needle: string): void;
  onClear(): void;
}) {
  const copy = MESSAGES[locale].guided.dock;
  const [query, setQuery] = useState('');
  const [{ at, total }, setPlace] = useState({ at: 0, total: 0 });
  const current = useRef<Element | null>(null);
  const needle = query.trim().toLowerCase();

  /** Counts the matches again; a `step` also lands on the next (1) or previous (-1) one, going around at the ends. */
  function search(step: -1 | 0 | 1) {
    const rows = needle ? [...list.current?.querySelectorAll('.bottom-dock__event') ?? []].filter((row) => matchedText(row, needle)) : [];
    let index = current.current ? rows.indexOf(current.current) : -1;
    if (step) index = index < 0 && step < 0 ? rows.length - 1 : (index + step + rows.length) % rows.length;
    const row = rows[index] ?? null;
    current.current?.removeAttribute('aria-current');
    row?.setAttribute('aria-current', 'true');
    current.current = row;
    setPlace({ at: index + 1, total: rows.length });
    if (!step || !row) return;
    const match = matchedText(row, needle)!;
    const note = match.closest('details');
    if (note) note.open = true;
    onLand(row, match, needle);
  }
  useEffect(() => search(0), [needle, events, locale]);

  function change(next: string) {
    setQuery(next);
    if (!next) onClear();
  }

  function handleKeyDown(event: KeyboardEvent<HTMLInputElement>) {
    if (event.nativeEvent.isComposing || event.keyCode === 229) return;
    if (event.key === 'Enter') {
      event.preventDefault();
      if (total) search(event.shiftKey ? -1 : 1);
    } else if (event.key === 'Escape' && query) {
      event.preventDefault();
      event.stopPropagation();
      change('');
    }
  }

  return (
    <div className="bottom-dock__find flex min-w-0 grow basis-80 items-center gap-1.5">
      <input type="search" className="min-w-0 basis-72" value={query} placeholder={copy.find} aria-label={copy.find}
        onChange={(event) => change(event.currentTarget.value)} onKeyDown={handleKeyDown} />
      <button type="button" aria-label={copy.findPrevious} title={copy.findPrevious} disabled={!total} onClick={() => search(-1)}>↑</button>
      <button type="button" aria-label={copy.findNext} title={copy.findNext} disabled={!total} onClick={() => search(1)}>↓</button>
      <span className="bottom-dock__muted whitespace-nowrap" role="status">{needle ? copy.findStatus(at, total) : ''}</span>
      {unread !== null && (
        <button type="button" className="bottom-dock__unread" aria-label={copy.newestEvent(unread)} onClick={onNewest}>
          ↓ {unread}
        </button>
      )}
    </div>
  );
}

type ArtifactState =
  | { phase: 'loading' }
  | { phase: 'ready'; response: RunArtifactResponse }
  | { phase: 'missing' }
  | { phase: 'error'; message: string };

type RelayState = { runId: string; timeline: RelayTimelineResponse | null };

type GateSelection = { kind: 'live' | 'receipt'; eventId: number } | null;

/** The one action beside the latest event. The workbench decides what it is; the dock only shows it. */
export interface DockAction {
  label: string;
  /** Whether it is the main button of the whole screen. */
  primary: boolean;
  /** Why it cannot be used now; it then stays focusable, says so and does nothing. */
  disabledReason?: string;
  onAct(): void;
}

export interface BottomDockProps {
  runId: string;
  snapshot: LiveRunSnapshot;
  /** Every gate receipt of the run, oldest first; null until read. */
  receipts: readonly GateReceipt[] | null;
  receiptsFailed?: boolean;
  locale: Locale;
  signOff?: boolean;
  syncStatus?: RunSyncStatus;
  reconnecting?: boolean;
  loadArtifact(artifactKey: string): Promise<RunArtifactResponse>;
  loadRelayTimeline?: () => Promise<RelayTimelineResponse>;
  /** Reads the live output of one model call by its event id. Without it, a call always opens its saved output. */
  loadLiveOutput?: (callId: number, offset: number, raw: boolean) => Promise<LiveOutputChunk>;
  /** Reads the live log of one running gate command. */
  loadGateLog?: (runId: string, logKey: string) => Promise<GateLiveLog>;
  nowSec?: number;
  action?: DockAction | null;
}

// Isolate the 1s running-gate clock so neither GuidedWorkbench nor BottomDock re-renders every second.
const DockLiveGate = memo(function DockLiveGate({
  runId, gate, locale, snapshot, nowSec, loadLog,
}: Pick<BottomDockProps, 'runId' | 'locale' | 'snapshot' | 'nowSec'> & {
  gate: RunningGateItem;
  loadLog: BottomDockProps['loadGateLog'];
}) {
  const active = nowSec === undefined
    && snapshot.run?.status !== 'PAUSED'
    && snapshot.run?.status !== 'WAITING_HUMAN';
  const localNowSec = useLiveClock(active, snapshot.telemetry?.server_now);
  const effectiveNowSec = nowSec ?? (active ? localNowSec : undefined);
  return (
    <LiveGate
      runId={runId}
      gate={gate}
      locale={locale}
      nowSec={gateNowSec(snapshot.run, snapshot.events, effectiveNowSec)}
      loadLog={loadLog}
      fillHeight
    />
  );
});

/**
 * The dock under Build and Sign-Off: one line with the latest event, or the Timeline, Terminal, Gates and Relay
 * tabs. Only the user's own expand and tab choice are remembered.
 */
export const BottomDock = memo(function BottomDock({
  runId, snapshot, receipts, receiptsFailed = false, locale, signOff = false, syncStatus, reconnecting, loadArtifact, loadRelayTimeline,
  loadLiveOutput, loadGateLog, nowSec, action,
}: BottomDockProps) {
  const messages = MESSAGES[locale];
  const copy = messages.guided.dock;
  const relay = messages.guided.relay;
  const id = useId();
  const [{ open, tab }, setDock] = useState(readDock);
  const [bodyHeight, setBodyHeight] = useState(readDockHeight);
  const [dragging, setDragging] = useState(false);
  const dockRef = useRef<HTMLElement>(null);
  const dragRef = useRef<{ pointerId: number; startY: number; startHeight: number } | null>(null);
  const [shownCall, setShownCall] = useState<number | null>(null);
  const [artifactViewMode, setArtifactViewMode] = useState<ArtifactViewMode>('markdown');
  const [artifacts, setArtifacts] = useState<ReadonlyMap<string, ArtifactState>>(new Map());
  const [relayState, setRelayState] = useState<RelayState | null>(null);
  // The call whose live output is asked for (`live` false) or followed (`live` true).
  const [liveCall, setLiveCall] = useState<{ id: number; live: boolean } | null>(null);
  const [gateSelection, setGateSelection] = useState<GateSelection>(null);
  const [gateSelectionLocked, setGateSelectionLocked] = useState(false);
  const [gateDetailOpen, setGateDetailOpen] = useState(false);
  const [gateAnnouncement, setGateAnnouncement] = useState('');
  const prevRunningRef = useRef<ReturnType<typeof runningGates>>([]);
  const prevRunningCallIdsRef = useRef<Set<number>>(new Set());
  const liveAsk = useRef(0);
  const timeline = useRef<HTMLOListElement>(null);
  // Events that arrived since the user scrolled up; null while the timeline follows the newest one.
  const [unread, setUnread] = useState<number | null>(null);
  // The newest event already counted. IDs, not the list length: a full list drops its oldest events.
  const countedTo = useRef<number | null>(null);
  // Where a found match is being read. Only scrolling down from there to the bottom follows the newest event again.
  const readingFrom = useRef<number | null>(null);
  const events = snapshot.events;
  const latest = events.at(-1);
  const latestId = latest?.id;
  const runStatus = snapshot.run?.status;
  const runningIds = useMemo(() => runningCallIds(events, runStatus), [events, runStatus]);
  const calls = useMemo(() => {
    const list = modelCalls(events);
    if (runningIds.size) {
      list.sort((a, b) => Number(runningIds.has(b.eventId)) - Number(runningIds.has(a.eventId)));
    }
    return list;
  }, [events, runningIds]);
  const activeGates = useMemo(() => runningGates(snapshot, receipts), [snapshot, receipts]);
  const sortedReceipts = useMemo(
    () => (receipts ? [...receipts].sort((a, b) => b.event_id - a.event_id) : []),
    [receipts],
  );

  useEffect(() => {
    listeners.add(setDock);
    return () => { listeners.delete(setDock); };
  }, []);

  useEffect(() => {
    const docStyle = dockRef.current?.ownerDocument?.documentElement?.style;
    if (!docStyle) return;
    docStyle.setProperty?.('--bottom-dock-body-height', `${bodyHeight}px`);
    return () => { docStyle.removeProperty?.('--bottom-dock-body-height'); };
  }, [bodyHeight]);

  // Register only while this run's dock is on screen. A landing for another run stays pending
  // until that run mounts its dock, and does not change this run's expand/tab choices.
  useEffect(() => {
    const unregister = LANDING_IDS.map((locationId) => registerLanding(locationId, ({ route }) =>
      route.view === 'run' && route.runId === runId
        ? landDockTab(locationId.split('.').at(-1) as DockTab)
        : 'pending'));
    notifyLandingData();
    return () => { for (const remove of unregister) remove(); };
  }, [runId]);

  // The timeline opens at the newest event. This also retries a landing that waited for the dock
  // to mount or for its collapsed tabs to render.
  useEffect(() => { followTimeline(); notifyLandingData(); }, [open, tab, runId]);

  // Keep the newest event in view while the timeline is open, unless the user scrolled up to read.
  useEffect(() => {
    if (!open || tab !== 'timeline' || !timeline.current) return;
    const counted = countedTo.current;
    if (counted === null) {
      timeline.current.scrollTop = timeline.current.scrollHeight;
      return;
    }
    const added = events.filter((event) => Number(event.id) > counted).length;
    if (!added) return;
    countedTo.current = newestEventId();
    setUnread((count) => (count ?? 0) + added);
  }, [open, tab, runId, events]);

  useEffect(() => {
    if (!open || tab !== 'relay' || !loadRelayTimeline) return;
    let active = true;
    setRelayState((current) => current?.timeline && current.runId === runId ? current : null);
    void loadRelayTimeline().then(
      (response) => { if (active) setRelayState({ runId, timeline: response }); },
      () => { if (active) setRelayState({ runId, timeline: null }); },
    );
    return () => { active = false; };
  }, [open, tab, runId, latestId, runStatus, loadRelayTimeline]);

  // Keep gate selection in place when a running gate completes and its receipt lands, and announce transitions.
  useEffect(() => {
    const prevRunning = prevRunningRef.current;
    prevRunningRef.current = activeGates;
    for (const prev of prevRunning) {
      if (activeGates.some((g) => g.event_id === prev.event_id)) continue;
      const completed = sortedReceipts.find(r => closesGate(r, prev));
      if (completed) {
        const verdict = receiptView(completed, locale).label;
        setGateAnnouncement(`${relay.handoff.scopes[completed.scope]} ${completed.target_id}${locale === 'en' ? ': ' : '：'}${verdict}`);
      }
    }
    if (gateSelection?.kind === 'live') {
      if (!activeGates.some((g) => g.event_id === gateSelection.eventId)) {
        const start = prevRunning.find(g => g.event_id === gateSelection.eventId);
        const match = start && sortedReceipts.find(r => closesGate(r, start));
        setGateSelection(match ? { kind: 'receipt', eventId: match.event_id } : null);
      }
    } else if (!gateSelectionLocked && activeGates.length > 0) {
      setGateSelection({ kind: 'live', eventId: activeGates[0].event_id });
    }
  }, [activeGates, sortedReceipts, gateSelection, gateSelectionLocked, locale, relay.handoff.scopes]);

  // A live view ends with the Terminal tab. Its call is deselected, so opening it again asks afresh
  // whether it still runs instead of following a call that ended meanwhile.
  const terminalShown = open && tab === 'terminal';
  useEffect(() => {
    if (terminalShown || !liveCall) return;
    liveAsk.current += 1;
    setLiveCall(null);
    setShownCall((shown) => (shown === liveCall.id ? null : shown));
  }, [terminalShown, liveCall]);
  useEffect(() => {
    const prev = prevRunningCallIdsRef.current;
    prevRunningCallIdsRef.current = runningIds;
    if (!terminalShown || !liveCall?.live || !prev.has(liveCall.id) || runningIds.has(liveCall.id)) return;
    const finished = calls.find((item) => item.eventId === liveCall.id);
    if (finished?.artifactKey) finishLiveCall(finished);
  });
  useEffect(() => () => { liveAsk.current += 1; }, []);

  function newestEventId() {
    return events.reduce((newest, event) => Math.max(newest, Number(event.id) || 0), 0);
  }

  function followTimeline() {
    countedTo.current = null;
    readingFrom.current = null;
    setUnread(null);
  }

  function atTimelineEnd(list: HTMLOListElement) {
    return list.scrollHeight - list.scrollTop - list.clientHeight <= TIMELINE_FOLLOW_PX;
  }

  function holdTimeline() {
    if (countedTo.current !== null) return;
    countedTo.current = newestEventId();
    setUnread(0);
  }

  function handleTimelineScroll(list: HTMLOListElement) {
    if (atTimelineEnd(list) && (readingFrom.current === null || list.scrollTop > readingFrom.current)) return followTimeline();
    if (readingFrom.current !== null) readingFrom.current = list.scrollTop;
    holdTimeline();
  }

  /** Move only the list, centring the matched part if the expanded row no longer fits. */
  function showFoundEvent(row: Element, match: Element, needle: string) {
    const list = timeline.current;
    if (!list) return;
    let rect = row.getBoundingClientRect();
    if (rect.height > list.clientHeight) rect = match.getBoundingClientRect();
    if (rect.height > list.clientHeight) {
      // A long original note or Markdown summary can span several screens. Locate its first matching line.
      const walker = document.createTreeWalker(match, NodeFilter.SHOW_TEXT);
      let offset = matchOffset(match.textContent!, needle);
      for (let node = walker.nextNode(); node; node = walker.nextNode()) {
        const size = node.textContent!.length;
        if (offset < size) {
          const cursor = document.createRange();
          cursor.setStart(node, offset);
          rect = cursor.getBoundingClientRect();
          break;
        }
        offset -= size;
      }
    }
    list.scrollTop += rect.top - list.getBoundingClientRect().top - Math.max(0, (list.clientHeight - rect.height) / 2);
    readingFrom.current = list.scrollTop;
    holdTimeline();
  }

  function endFind() {
    readingFrom.current = null;
    if (timeline.current && atTimelineEnd(timeline.current)) followTimeline();
  }

  function showNewestEvent() {
    followTimeline();
    const list = timeline.current;
    if (!list) return;
    list.scrollTop = list.scrollHeight;
    // The pressed button goes away; keep the keyboard in the list it belonged to.
    list.focus({ preventScroll: true });
  }

  function pickGate(kind: 'live' | 'receipt', eventId: number) {
    setGateSelection({ kind, eventId });
    setGateSelectionLocked(true);
    setGateDetailOpen(true);
  }

  function toggle() {
    setDock({ open: !open, tab });
    remember(DOCK_OPEN_KEY, open ? 'closed' : 'open');
  }

  function choose(next: DockTab) {
    setDock({ open, tab: next });
    remember(DOCK_TAB_KEY, next);
  }

  function updateBodyHeight(next: number) {
    const clamped = clampDockHeight(next, maxDockHeight(dockRef.current));
    setBodyHeight(clamped);
    remember(DOCK_HEIGHT_KEY, String(clamped));
  }

  function handleResizePointerDown(event: PointerEvent<HTMLDivElement>) {
    if (event.button !== 0) return;
    event.currentTarget.setPointerCapture?.(event.pointerId);
    dragRef.current = { pointerId: event.pointerId, startY: event.clientY, startHeight: bodyHeight };
    setDragging(true);
  }

  function handleResizePointerMove(event: PointerEvent<HTMLDivElement>) {
    const active = dragRef.current;
    if (!active || active.pointerId !== event.pointerId) return;
    const delta = active.startY - event.clientY;
    updateBodyHeight(active.startHeight + delta);
  }

  function handleResizePointerEnd(event: PointerEvent<HTMLDivElement>) {
    const active = dragRef.current;
    if (!active || active.pointerId !== event.pointerId) return;
    dragRef.current = null;
    setDragging(false);
    if (event.currentTarget.hasPointerCapture?.(event.pointerId)) {
      event.currentTarget.releasePointerCapture(event.pointerId);
    }
  }

  function handleResizeKeyDown(event: KeyboardEvent<HTMLDivElement>) {
    const next = ({
      ArrowUp: bodyHeight + DOCK_KEYBOARD_STEP_PX, ArrowDown: bodyHeight - DOCK_KEYBOARD_STEP_PX,
      Home: MIN_DOCK_HEIGHT_PX, End: maxDockHeight(dockRef.current),
    } as Partial<Record<string, number>>)[event.key];
    if (next === undefined) return;
    event.preventDefault();
    updateBodyHeight(next);
  }

  function openCall(call: ModelCall) {
    setShownCall(call.eventId);
    const key = call.artifactKey;
    const existing = key ? artifacts.get(key) : undefined;
    // A call still running has no output yet, so read it again on the next open.
    const settled = existing && existing.phase !== 'error' && !(existing.phase === 'ready' && !existing.response.output);
    if (!key || settled) return;
    const record = (state: ArtifactState) => setArtifacts((all) => new Map(all).set(key, state));
    record({ phase: 'loading' });
    loadArtifact(key).then(
      (response) => record({ phase: 'ready', response }),
      (failure: unknown) => record(failure instanceof ApiError && failure.status === 404
        ? { phase: 'missing' } : { phase: 'error', message: localizeGuidedError(failure, locale) }),
    );
  }

  function finishLiveCall(call: ModelCall) {
    if (!call.artifactKey) return;
    setLiveCall((cur) => (cur?.id === call.eventId ? null : cur));
    openCall(call);
  }

  /** Follow the call's live output while it runs; a call that does not run opens its saved output. */
  function openLiveOrSavedCall(call: ModelCall, load: NonNullable<BottomDockProps['loadLiveOutput']>) {
    setShownCall(call.eventId);
    // A call already followed stays on screen while it is asked again.
    setLiveCall((live) => (live?.id === call.eventId ? live : { id: call.eventId, live: false }));
    const ask = ++liveAsk.current;
    load(call.eventId, 0, false).then((chunk) => chunk.running, () => false).then((running) => {
      if (ask !== liveAsk.current) return;
      setLiveCall(running ? { id: call.eventId, live: true } : null);
      if (!running) openCall(call);
    });
  }

  function artifactView() {
    const call = calls.find((item) => item.eventId === shownCall);
    if (!call) return null;
    if (loadLiveOutput && liveCall?.id === call.eventId) {
      if (!liveCall.live) return <p className="bottom-dock__muted">{relay.handoff.loading}</p>;
      const ask = liveAsk.current;
      return (
        <LiveCallOutput key={call.eventId} mode="call" enabled locale={locale} compactHeader
          load={(offset, raw) => loadLiveOutput(call.eventId, offset, raw).then((chunk) => {
            if (!chunk.running && call.artifactKey && ask === liveAsk.current) finishLiveCall(call);
            return chunk;
          })} />
      );
    }
    const state = call.artifactKey ? artifacts.get(call.artifactKey) : { phase: 'missing' as const };
    if (!state || state.phase === 'loading') return <p className="bottom-dock__muted">{relay.handoff.loading}</p>;
    if (state.phase === 'error') return <p className="bottom-dock__error" role="alert">{state.message}</p>;
    if (state.phase === 'missing') return <p className="bottom-dock__muted">{relay.notRecorded}</p>;
    return (['output', 'prompt'] as const).map((part) => {
      const value = state.response[part];
      return (
        <section key={part} className="bottom-dock__part">
          <div className="bottom-dock__part-head">
            <h4>{part === 'output' ? copy.output : copy.prompt}</h4>
            {value && (
              <div className="bottom-dock__view-mode" role="group" aria-label={copy.viewModeAria}>
                <button type="button" aria-pressed={artifactViewMode === 'markdown'}
                  onClick={() => setArtifactViewMode('markdown')}>{copy.viewMarkdown}</button>
                <button type="button" aria-pressed={artifactViewMode === 'raw'}
                  onClick={() => setArtifactViewMode('raw')}>{copy.viewRaw}</button>
              </div>
            )}
          </div>
          {value ? (
            <>
              {value.truncated ? <p className="bottom-dock__muted">{relay.handoff.truncated}</p> : null}
              {artifactViewMode === 'markdown' ? (
                <div className="bottom-dock__markdown" data-artifact-view="markdown">
                  <ArtifactMarkdown text={value.text} />
                </div>
              ) : <pre className="bottom-dock__text" data-artifact-view="raw">{value.text}</pre>}
            </>
          ) : <p className="bottom-dock__muted">{relay.notRecorded}</p>}
        </section>
      );
    });
  }

  function timelinePanel() {
    if (!events.length) return <p className="bottom-dock__muted">{copy.noEvents}</p>;
    return (
      <ol key={runId} ref={timeline} tabIndex={-1} className="bottom-dock__scroll bottom-dock__timeline"
        aria-label={messages.inspector.eventLogAria} onScroll={(event) => handleTimelineScroll(event.currentTarget)}>
        {events.map((event, index) => <TimelineRow key={text(event.id) || `event-${index}`} event={event} locale={locale} />)}
      </ol>
    );
  }

  function terminalPanel() {
    if (!calls.length) return <p className="bottom-dock__muted">{copy.noCalls}</p>;
    return (
      <div className="bottom-dock__terminal">
        <ul className="bottom-dock__scroll bottom-dock__calls">
          {calls.map((call) => (
            <li key={call.eventId}>
              <button type="button" className="bottom-dock__call" data-call={call.eventId}
                data-running={runningIds.has(call.eventId) || undefined}
                aria-pressed={shownCall === call.eventId}
                onClick={() => (loadLiveOutput ? openLiveOrSavedCall(call, loadLiveOutput) : openCall(call))}>
                {call.at !== null ? <time className="bottom-dock__time">{clock(call.at, locale)}</time> : null}
                <strong>{translateRole(call.role, locale)}</strong>
                {runningIds.has(call.eventId) && (
                  <span className="bottom-dock__running-status">
                    <span className="gate-activity__pulse" aria-hidden="true" />
                    {copy.running}
                  </span>
                )}
                <code>{formatProviderModel(null, call.model) || relay.unknown}</code>
                {call.scopeId ? <code>{call.scopeId}</code> : null}
              </button>
            </li>
          ))}
        </ul>
        <div className="bottom-dock__scroll bottom-dock__artifact" data-field="artifact">{artifactView()}</div>
      </div>
    );
  }

  function gatesPanel() {
    const resolvedLive = activeGates.find((g) => gateSelection?.kind === 'live' && g.event_id === gateSelection.eventId)
      ?? (gateSelectionLocked ? undefined : activeGates[0]);
    const resolvedReceipt = resolvedLive
      ? undefined
      : gateSelectionLocked && gateSelection?.kind === 'receipt'
        ? sortedReceipts.find((r) => r.event_id === gateSelection.eventId) ?? sortedReceipts[0]
        : sortedReceipts[0];

    const hasItems = activeGates.length > 0 || sortedReceipts.length > 0;
    const history = receiptHistory(sortedReceipts, locale);
    const detail = history.find(row => row.receipt === resolvedReceipt);
    const detailSummary = detail ? testSummary(detail.receipt.output_tail ?? '', detail.flag === true) : null;

    return (
      <>
        <span className="sr-only" role="status" aria-live="polite">{gateAnnouncement}</span>
        {hasItems ? (
          <div className="bottom-dock__terminal bottom-dock__gates" data-detail-open={gateDetailOpen ? 'true' : 'false'}>
            <ul className="bottom-dock__scroll bottom-dock__calls bottom-dock__gate-list">
              {activeGates.map((gate) => (
                <li key={`live-${gate.scope}-${gate.target_id}-${gate.event_id}`} data-field="gate-live-row">
                  <button type="button" className="bottom-dock__call bottom-dock__gate-row"
                    aria-pressed={resolvedLive?.event_id === gate.event_id} onClick={() => pickGate('live', gate.event_id)}>
                    <span className="bottom-dock__gate-live-dot" aria-hidden="true" />
                    <strong className="bottom-dock__gate-live-label">{copy.running}</strong>
                    <span>{relay.handoff.scopes[gate.scope]}</span>
                    <code>{gate.target_id}</code>
                    <span>{`${gate.index}/${gate.total}`}</span>
                    <code className="bottom-dock__gate-cmd">{gate.command}</code>
                  </button>
                </li>
              ))}
              {history.map(({ receipt, flag, label, suffix }) => (
                <li data-field="receipt" data-passed={flag} key={receipt.event_id}
                  data-gate-environment-error={receipt.environment_error ? 'true' : undefined}>
                  <button type="button" className="bottom-dock__call bottom-dock__gate-row"
                    aria-pressed={resolvedReceipt?.event_id === receipt.event_id}
                    onClick={() => pickGate('receipt', receipt.event_id)}>
                    <strong className={'bottom-dock__' + suffix}>
                      {label}
                    </strong>
                    <span>{relay.handoff.scopes[receipt.scope]}</span>
                    <code>{receipt.target_id}</code>
                    <span>{receiptDetail(receipt, relay.handoff)}</span>
                    <span>{formatDurationSec(receipt.duration_sec, locale)}</span>
                    <code className="bottom-dock__gate-cmd">{receipt.command}</code>
                  </button>
                </li>
              ))}
            </ul>
            <div className="bottom-dock__scroll bottom-dock__artifact bottom-dock__gate-detail" data-field="gate-detail">
              <button type="button" className="bottom-dock__gate-back" onClick={() => setGateDetailOpen(false)}>
                {copy.backToList}
              </button>
              {resolvedLive ? (
                <div className="bottom-dock__gate-live-wrap">
                  <p className="bottom-dock__gate-detail-meta">
                    <span>{relay.handoff.scopes[resolvedLive.scope]}</span>{' '}
                    <code>{resolvedLive.target_id}</code>
                  </p>
                  <DockLiveGate runId={runId} gate={resolvedLive} locale={locale}
                    snapshot={snapshot} nowSec={nowSec} loadLog={loadGateLog} />
                </div>
              ) : resolvedReceipt && detail ? (
                <div className="bottom-dock__gate-receipt-detail">
                  <p className="bottom-dock__gate-detail-meta">
                    <strong className={'bottom-dock__' + detail.suffix}>
                      {detail.label}
                    </strong>
                    {` · ${relay.handoff.scopes[resolvedReceipt.scope]} `}<code>{resolvedReceipt.target_id}</code>
                    {` · ${receiptDetail(resolvedReceipt, relay.handoff)} · ${formatDurationSec(resolvedReceipt.duration_sec, locale)}`}
                  </p>
                  <code className="bottom-dock__command">{resolvedReceipt.command}</code>
                  {detailSummary ? <p className="bottom-dock__gate-summary">{detailSummary}</p> : null}
                  {resolvedReceipt.output_tail ? (
                    <pre className="bottom-dock__text bottom-dock__gate-tail" tabIndex={0} role="region"
                      aria-label={relay.handoff.outputTail}>{resolvedReceipt.output_tail}</pre>
                  ) : <p className="bottom-dock__muted">{copy.noOutput}</p>}
                </div>
              ) : null}
            </div>
          </div>
        ) : receiptsFailed ? <p className="bottom-dock__muted">{copy.gatesFailed}</p>
          : receipts === null ? <p className="bottom-dock__muted">{relay.handoff.loading}</p>
            : <p className="bottom-dock__muted" data-field="receipts">{relay.handoff.noReceipts}</p>}
      </>
    );
  }

  function relayPanel() {
    const current = relayState?.runId === runId ? relayState : null;
    if (current?.timeline) return <RelaySwimlanes locale={locale} timeline={current.timeline} />;
    return !loadRelayTimeline || current ? <p className="bottom-dock__error" role="alert">{copy.relayFailed}</p>
      : <p className="bottom-dock__muted" role="status">{relay.handoff.loading}</p>;
  }

  const activeNote = {
    timeline: copy.timelineLimit(LIVE_EVENT_LIMIT), terminal: copy.terminalNote(LIVE_EVENT_LIMIT),
    gates: copy.gatesNote, relay: copy.relayNote,
  }[tab];
  const runningCount: Partial<Record<DockTab, number>> = { terminal: runningIds.size, gates: activeGates.length };
  const progress = [reconnecting && messages.inspector.reconnecting, syncStatus === 'loading' && messages.inspector.runSyncing];

  const latestItem = useMemo(() => latest ? describeEvent(latest, locale) : null, [latest, locale]);
  const latestSummary = !signOff && latest?.kind !== 'gate_receipt' && latestItem?.rawDetail && latestItem.rawDetail !== latestItem.summary
    ? `${latestItem.summary} · ${latestItem.rawDetail}` : latestItem?.summary;
  const maxHeight = maxDockHeight(dockRef.current);
  const dockStyle = open ? ({ '--bottom-dock-body-height': `${bodyHeight}px` } as CSSProperties) : undefined;
  return (
    <section ref={dockRef} className="bottom-dock" style={dockStyle} data-term-skip="true" data-dock-open={open} data-run={runId}
      aria-label={copy.aria}>
      {open ? (
        <div
          role="separator"
          aria-orientation="horizontal"
          aria-valuenow={bodyHeight}
          aria-valuemin={MIN_DOCK_HEIGHT_PX}
          aria-valuemax={maxHeight}
          aria-label={copy.resizeLabel}
          title={copy.resizeHint}
          tabIndex={0}
          className="bottom-dock__resize"
          data-dragging={dragging}
          onPointerDown={handleResizePointerDown}
          onPointerMove={handleResizePointerMove}
          onPointerUp={handleResizePointerEnd}
          onPointerCancel={handleResizePointerEnd}
          onKeyDown={handleResizeKeyDown}
          onDoubleClick={() => updateBodyHeight(DEFAULT_DOCK_HEIGHT_PX)}
        />
      ) : null}
      <div className="bottom-dock__bar">
        <p className="bottom-dock__latest" data-field="latest"
          title={latestItem ? [latestItem.time, latestItem.kind, latestItem.taskId, latestSummary].filter(Boolean).join(' · ') : undefined}>
          {latestItem ? (
            <>
              {latestItem.time ? <time className="bottom-dock__time">{latestItem.time}</time> : null}
              <strong className="bottom-dock__kind">{latestItem.kind}</strong>
              {latestItem.taskId ? <code>{latestItem.taskId}</code> : null}
              {latestSummary !== latestItem.kind && (
                <span className="bottom-dock__summary">
                  {latestSummary === latestItem.summary
                    ? <MarkdownInline text={latestSummary} locale={locale} disableLinks />
                    : latestSummary}
                </span>
              )}
            </>
          ) : <span className="bottom-dock__muted">{copy.noEvents}</span>}
        </p>
        <span className="bottom-dock__status">
          {progress.map((label) => label && (
            <span key={label} className="bottom-dock__badge bottom-dock__badge--progress" role="status">{label}</span>
          ))}
          {syncStatus === 'error' ? (
            <span className="bottom-dock__badge bottom-dock__badge--error" role="status" title={messages.inspector.runSyncFailed}>
              {messages.inspector.runSyncFailed}
            </span>
          ) : null}
        </span>
        {action ? (
          <>
            <button key={`${action.label}:${action.primary ? '1' : '0'}:${action.disabledReason ?? ''}`}
              type="button" className="bottom-dock__action" data-primary={action.primary ? 'true' : undefined}
              aria-disabled={action.disabledReason ? true : undefined} title={action.disabledReason}
              aria-describedby={action.disabledReason ? `${id}-action-reason` : undefined}
              onClick={() => { if (!action.disabledReason) action.onAct(); }}>
              {action.label}
            </button>
            {action.disabledReason
              ? <span id={`${id}-action-reason`} className="sr-only">{action.disabledReason}</span> : null}
          </>
        ) : null}
        <button type="button" className="bottom-dock__toggle" aria-expanded={open} aria-controls={`${id}-body`} onClick={toggle}>
          {open ? copy.collapse : copy.expand}
        </button>
      </div>
      {open ? (
        <div id={`${id}-body`} className="bottom-dock__body">
          <div className="bottom-dock__tabs-bar flex min-w-0 flex-none flex-wrap items-center justify-between gap-x-3 gap-y-1.5 px-3 pt-1.5">
            <div className="bottom-dock__tabs flex flex-none gap-1.5" role="tablist" aria-label={copy.tabsAria}>
              {DOCK_TABS.map((item) => (
                <button key={item} type="button" role="tab" id={`${id}-tab-${item}`} aria-selected={item === tab}
                  ref={(button: HTMLButtonElement | null) => {
                    if (button) tabButtons.set(item, button);
                    else tabButtons.delete(item);
                  }}
                  aria-controls={`${id}-panel`} data-tab={item} className="bottom-dock__tab" onClick={() => choose(item)}>
                  {copy.tabs[item]}
                  {runningCount[item] ? (
                    <span className="bottom-dock__tab-count" aria-label={copy.runningBadge(runningCount[item])}>
                      {runningCount[item]}
                    </span>
                  ) : null}
                </button>
              ))}
            </div>
            <p id={`${id}-note`} className="bottom-dock__note" title={activeNote}>{activeNote}</p>
            {tab === 'timeline' && events.length > 0 && (
              <TimelineFind key={runId} list={timeline} events={events} locale={locale} unread={unread}
                onLand={showFoundEvent} onClear={endFind} onNewest={showNewestEvent} />
            )}
          </div>
          <div id={`${id}-panel`} role="tabpanel" aria-labelledby={`${id}-tab-${tab}`} aria-describedby={`${id}-note`}
            data-tab={tab} className="bottom-dock__panel relative flex min-h-0 flex-1 flex-col gap-1.5 px-3 py-2">
            {tab === 'timeline' ? timelinePanel() : tab === 'terminal' ? terminalPanel()
              : tab === 'gates' ? gatesPanel() : relayPanel()}
          </div>
        </div>
      ) : null}
    </section>
  );
});
