import { useCallback, useEffect, useRef, useState } from 'react';
import type { RunDiffLine } from '../../api/client';

/** `new` numbers lines of the result commit (added and context lines); `old` those of the start commit. */
export type AnnotationSide = 'new' | 'old';

/** One note on a line or a run of lines of one changed file. */
export interface LineAnnotation {
  id: string;
  path: string;
  side: AnnotationSide;
  start: number;
  end: number;
  /** The note as typed, trimmed. */
  text: string;
  /** The covered lines, each with its `+`, `-` or space prefix; at most six, then a count of the rest. */
  quote: string;
}

export const MAX_ANNOTATIONS = 100;
export const MAX_ANNOTATION_CHARS = 2000;
/** The compiled notes longer than this cannot be sent with a revision. */
export const MAX_COMPILED_CHARS = 40000;
const QUOTE_LINES = 6;
const STORAGE_PREFIX = 'vibebaton.signoff.annotations.v1:';

export type DraftStorage = Pick<Storage, 'getItem' | 'setItem' | 'removeItem'>;

/** One audited `review_separation_waived` event: the node, round, model and person who waived it. */
export interface WaivedAnnotation {
  node: string;
  round: number;
  model: string;
  actor: string;
}

function eventPayload(value: unknown): Record<string, unknown> | null {
  if (typeof value === 'string') {
    try { return eventPayload(JSON.parse(value)); } catch { return null; }
  }
  return typeof value === 'object' && value !== null && !Array.isArray(value)
    ? value as Record<string, unknown> : null;
}

function nonEmptyString(value: unknown): string | null {
  return typeof value === 'string' && value.trim() ? value.trim() : null;
}

/**
 * The run's `review_separation_waived` events in event order. Events missing a node, non-negative
 * integer round, model or actor are skipped.
 */
export function waivedAnnotations(events: readonly Record<string, unknown>[]): WaivedAnnotation[] {
  const annotations: WaivedAnnotation[] = [];
  for (const event of events) {
    if (event.kind !== 'review_separation_waived') continue;
    const payload = eventPayload(event.payload) ?? eventPayload(event.payload_json) ?? {};
    const node = nonEmptyString(payload.node_id) ?? nonEmptyString(event.task_id) ?? nonEmptyString(event.milestone_id);
    const round = payload.round ?? event.round;
    const model = nonEmptyString(payload.model_key) ?? nonEmptyString(payload.model);
    const actor = nonEmptyString(payload.actor) ?? nonEmptyString(event.actor);
    if (!node || !model || !actor || typeof round !== 'number' || !Number.isSafeInteger(round) || round < 0) continue;
    annotations.push({ node, round, model, actor });
  }
  return annotations;
}

function lineNumber(line: RunDiffLine, side: AnnotationSide): number | null {
  return side === 'new' ? line.new : line.old;
}

/** The lines of one hunk whose number on `side` lies from `start` to `end`, as an annotation quotes them. */
export function annotationQuote(lines: readonly RunDiffLine[], side: AnnotationSide, start: number, end: number): string {
  const quoted = lines.flatMap((line) => {
    const number = lineNumber(line, side);
    if (number === null || number < start || number > end) return [];
    return [`${line.type === 'add' ? '+' : line.type === 'del' ? '-' : ' '}${line.text}`];
  });
  return quoted.length > QUOTE_LINES
    ? [...quoted.slice(0, QUOTE_LINES), `... (${quoted.length - QUOTE_LINES} more lines)`].join('\n')
    : quoted.join('\n');
}

/** Files in the given order (the priority view), unknown paths after them by name; then by line. */
export function sortAnnotations(annotations: readonly LineAnnotation[], fileOrder: readonly string[]): LineAnnotation[] {
  const rank = new Map<string, number>();
  fileOrder.forEach((path, index) => { if (!rank.has(path)) rank.set(path, index); });
  const position = (path: string) => rank.get(path) ?? fileOrder.length;
  const byName = (a: string, b: string) => (a < b ? -1 : a > b ? 1 : 0);
  return [...annotations].sort((a, b) => position(a.path) - position(b.path) || byName(a.path, b.path)
    || a.start - b.start || a.end - b.end || byName(a.side, b.side));
}

function codeFence(quote: string): string {
  const longest = Math.max(0, ...Array.from(quote.matchAll(/`+/g), (match) => match[0].length));
  return '`'.repeat(Math.max(3, longest + 1));
}

/**
 * The notes as the Markdown block appended to a revision note. Headings stay in English because a
 * model reads them; each note's own words are kept as written. Empty without notes; no final newline.
 * A note's words sit in a `text` fence: the revision RFC is read for its acceptance criteria and
 * verification commands, and a heading, list or shell fence the user typed must not count as either.
 * Each heading starts with `Note on` so that no path (`tests/...`, `test-utils/...`, `验收-...`) makes it
 * read as an acceptance heading.
 */
export function compileLineAnnotations(annotations: readonly LineAnnotation[], fileOrder: readonly string[]): string {
  if (annotations.length === 0) return '';
  const blocks = sortAnnotations(annotations, fileOrder).map((annotation) => {
    const range = annotation.start === annotation.end ? `${annotation.start}` : `${annotation.start}-${annotation.end}`;
    const fence = codeFence(annotation.quote);
    const text = annotation.text.trim();
    const textFence = codeFence(text);
    return `### Note on ${annotation.path}:${range} (${annotation.side})\n\n${fence}diff\n${annotation.quote}\n${fence}\n\n`
      + `${textFence}text\n${text}\n${textFence}`;
  });
  return ['## Line annotations', ...blocks].join('\n\n');
}

/** True when the compiled notes pass `MAX_COMPILED_CHARS` and so cannot be sent with a revision. */
export function compiledAnnotationsTooLong(annotations: readonly LineAnnotation[], fileOrder: readonly string[]): boolean {
  return annotations.length > 0 && compileLineAnnotations(annotations, fileOrder).length > MAX_COMPILED_CHARS;
}

export function draftKey(runId: string): string {
  return STORAGE_PREFIX + runId;
}

function validText(text: string): boolean {
  return text.length > 0 && text.length <= MAX_ANNOTATION_CHARS;
}

function storedAnnotation(value: unknown): LineAnnotation | null {
  if (typeof value !== 'object' || value === null) return null;
  const { id, path, side, start, end, text, quote } = value as Record<string, unknown>;
  if (typeof id !== 'string' || typeof path !== 'string' || (side !== 'new' && side !== 'old')
    || typeof start !== 'number' || typeof end !== 'number' || !Number.isSafeInteger(start)
    || !Number.isSafeInteger(end) || start < 1 || end < start
    || typeof text !== 'string' || !validText(text.trim()) || typeof quote !== 'string') return null;
  return { id, path, side, start, end, text: text.trim(), quote };
}

/** The browser's storage, or null where there is none or it refuses access. */
function browserStorage(): DraftStorage | null {
  try {
    return typeof window === 'undefined' ? null : window.localStorage ?? null;
  } catch {
    return null;
  }
}

/**
 * The run's saved notes. A draft saved for another result commit, or one that cannot be read, is
 * removed and gives an empty list. Null means the storage itself failed.
 */
export function readDraft(storage: DraftStorage | null, runId: string, headSha: string): LineAnnotation[] | null {
  if (!storage) return null;
  let raw: string | null;
  try {
    raw = storage.getItem(draftKey(runId));
  } catch {
    return null;
  }
  if (raw === null) return [];
  try {
    const value: unknown = JSON.parse(raw);
    const draft = typeof value === 'object' && value !== null ? value as Record<string, unknown> : null;
    if (draft?.head_sha === headSha && Array.isArray(draft.annotations)) {
      return draft.annotations.flatMap((item) => storedAnnotation(item) ?? []).slice(0, MAX_ANNOTATIONS);
    }
  } catch { /* A damaged draft is dropped below. */ }
  try { storage.removeItem(draftKey(runId)); } catch { /* Nothing more to do. */ }
  return [];
}

/** Save the run's notes with the result commit they were written against; an empty list removes them. */
export function writeDraft(
  storage: DraftStorage | null, runId: string, headSha: string, annotations: readonly LineAnnotation[],
): boolean {
  if (!storage) return false;
  try {
    if (annotations.length === 0) storage.removeItem(draftKey(runId));
    else storage.setItem(draftKey(runId), JSON.stringify({ head_sha: headSha, annotations }));
    return true;
  } catch {
    return false;
  }
}

export interface SignoffAnnotationsOptions {
  runId: string;
  /** The diff's `head_sha`; a draft saved against another result commit is dropped. */
  headSha: string;
  /**
   * True while the run can be revised and its diff is loaded. Only then is storage read or written, and
   * only then do `add`, `update` and `remove` take effect. Turning it off keeps the notes in memory.
   */
  enabled: boolean;
}

export interface SignoffAnnotationsController {
  /**
   * The notes in memory for this run and result commit, in the order they were written, also while
   * `enabled` is off; empty until the hook has been enabled once. Whether to show them is the caller's call.
   */
  annotations: readonly LineAnnotation[];
  /** Ignored while disabled, at the 100-note limit, or when the trimmed text is empty or over 2,000 characters. */
  add(annotation: Omit<LineAnnotation, 'id'>): void;
  /** Ignored while disabled, or when the trimmed text is empty or over 2,000 characters. */
  update(id: string, text: string): void;
  /** Ignored while disabled. */
  remove(id: string): void;
  /**
   * Drop every note and remove the saved draft at once, also after the run stopped being revisable.
   * Storage is left alone when the notes were never loaded.
   */
  clear(): void;
  /** False when notes cannot be saved on this computer and live only in memory. */
  storageAvailable: boolean;
  limitReached: boolean;
}

interface DraftState {
  runId: string;
  headSha: string;
  annotations: readonly LineAnnotation[];
  /** Changes made since the draft was read; only a change is written back. */
  edits: number;
}

const NO_ANNOTATIONS: readonly LineAnnotation[] = [];
let lastId = 0;

function newAnnotationId(): string {
  lastId += 1;
  return `n${Date.now().toString(36)}${lastId.toString(36)}${Math.random().toString(36).slice(2, 6)}`;
}

/** The sign-off page's line notes for one run, kept as a browser-local draft. */
export function useSignoffAnnotations({ runId, headSha, enabled }: SignoffAnnotationsOptions): SignoffAnnotationsController {
  const [draft, setDraft] = useState<DraftState | null>(null);
  const [storageAvailable, setStorageAvailable] = useState(true);
  const live = useRef({ runId, headSha, enabled });
  live.current = { runId, headSha, enabled };
  const latestDraft = useRef(draft);
  latestDraft.current = draft;

  useEffect(() => {
    if (!enabled) return;
    const current = latestDraft.current;
    // Turned off and on again (the page was busy): keep what is in memory instead of reading again.
    if (current?.runId === runId && current.headSha === headSha) return;
    const stored = readDraft(browserStorage(), runId, headSha);
    setStorageAvailable(stored !== null);
    setDraft({ runId, headSha, annotations: stored ?? NO_ANNOTATIONS, edits: 0 });
  }, [enabled, runId, headSha]);

  useEffect(() => {
    if (!draft || draft.edits === 0) return;
    if (!writeDraft(browserStorage(), draft.runId, draft.headSha, draft.annotations)) setStorageAvailable(false);
  }, [draft]);

  const change = useCallback((next: (annotations: readonly LineAnnotation[]) => readonly LineAnnotation[]) => {
    const target = live.current;
    if (!target.enabled) return;
    setDraft((previous) => {
      if (!previous || previous.runId !== target.runId || previous.headSha !== target.headSha) return previous;
      const annotations = next(previous.annotations);
      return annotations === previous.annotations ? previous : { ...previous, annotations, edits: previous.edits + 1 };
    });
  }, []);

  const add = useCallback((annotation: Omit<LineAnnotation, 'id'>) => {
    const text = annotation.text.trim();
    if (!validText(text)) return;
    change((list) => list.length >= MAX_ANNOTATIONS ? list : [...list, { ...annotation, text, id: newAnnotationId() }]);
  }, [change]);

  const update = useCallback((id: string, value: string) => {
    const text = value.trim();
    if (!validText(text)) return;
    change((list) => list.some((item) => item.id === id && item.text !== text)
      ? list.map((item) => item.id === id ? { ...item, text } : item) : list);
  }, [change]);

  const remove = useCallback((id: string) => {
    change((list) => list.some((item) => item.id === id) ? list.filter((item) => item.id !== id) : list);
  }, [change]);

  const clear = useCallback(() => {
    const target = live.current;
    const current = latestDraft.current;
    if (!current || current.runId !== target.runId || current.headSha !== target.headSha) return;
    // Removed here rather than by the write effect, which never runs if the page unmounts in this update.
    try { browserStorage()?.removeItem(draftKey(target.runId)); } catch { /* Nothing more to do. */ }
    setDraft((previous) => previous && previous.runId === target.runId && previous.headSha === target.headSha
      // Memory and storage agree again, so there is nothing to write back.
      ? { ...previous, annotations: NO_ANNOTATIONS, edits: 0 } : previous);
  }, []);

  const annotations = draft?.runId === runId && draft.headSha === headSha ? draft.annotations : NO_ANNOTATIONS;
  return { annotations, add, update, remove, clear, storageAvailable, limitReached: annotations.length >= MAX_ANNOTATIONS };
}
