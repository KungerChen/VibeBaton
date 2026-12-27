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

/** What tells unsaved edits apart: the note's id, or for a new note (`id` null) its file, side and lines. */
export type EditTarget = Pick<LineAnnotation, 'path' | 'side' | 'start' | 'end'> & { id: string | null };
/** Text typed into a note field and not saved yet: untrimmed, never blank, possibly over 2,000 characters. */
export type PendingEdit = EditTarget & Pick<LineAnnotation, 'quote' | 'text'>;

export const MAX_ANNOTATIONS = 100;
export const MAX_ANNOTATION_CHARS = 2000;
/** The compiled notes longer than this cannot be sent with a revision. */
export const MAX_COMPILED_CHARS = 40000;
const QUOTE_LINES = 6;
const ANNOTATIONS_PREFIX = 'vibebaton.signoff.annotations.';
export const EDITS_PREFIX = 'vibebaton.signoff.edits.';
const DRAFT_UPDATED = 'vibebaton:signoff-draft-updated';

export type DraftStorage = Pick<Storage, 'getItem' | 'setItem' | 'removeItem'>;

/** The line's number in the result (`new`) or start (`old`) commit; null where that commit has no such line. */
export function lineNumber(line: RunDiffLine, side: AnnotationSide): number | null {
  return side === 'new' ? line.new : line.old;
}

export type LineRange = Pick<LineAnnotation, 'side' | 'start' | 'end'>;

export function inRange(line: RunDiffLine, { side, start, end }: LineRange): boolean {
  const number = lineNumber(line, side);
  return number !== null && number >= start && number <= end;
}

/** The lines of one hunk whose number on `side` lies from `start` to `end`, as an annotation quotes them. */
export function annotationQuote(lines: readonly RunDiffLine[], side: AnnotationSide, start: number, end: number): string {
  const quoted = lines.filter((line) => inRange(line, { side, start, end }))
    .map((line) => `${line.type === 'add' ? '+' : line.type === 'del' ? '-' : ' '}${line.text}`);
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

/** Adds the item to the list kept under `key`. */
export function addTo<T>(groups: Map<string, T[]>, key: string, item: T): void {
  const group = groups.get(key);
  if (group) group.push(item);
  else groups.set(key, [item]);
}

export function sameItems<T>(a: readonly T[], b: readonly T[]): boolean {
  return a.length === b.length && a.every((item, index) => item === b[index]);
}

/** Notes by file. A file whose notes are the same as in `previous` keeps that array, so it need not render again. */
export function groupAnnotations(annotations: readonly LineAnnotation[], previous: ReadonlyMap<string, readonly LineAnnotation[]>) {
  const groups = new Map<string, LineAnnotation[]>();
  for (const annotation of annotations) addTo(groups, annotation.path, annotation);
  return new Map(Array.from(groups, ([path, group]) => {
    const known = previous.get(path);
    return [path, known && sameItems(known, group) ? known : group] as const;
  }));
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

export interface DraftScope {
  /** The run's project path, or '' while unknown; what is in memory moves along once it becomes known. */
  workspace: string;
  runId: string;
  /** The diff's `head_sha`; a draft saved against another result commit is dropped. */
  headSha: string;
}

/**
 * An encoded workspace holds no colon, so no two scopes share a key. While the workspace is unknown ('')
 * the older unscoped `v1` key is used; what it holds moves to the scoped key once the workspace is known.
 */
export function draftKey(workspace: string, runId: string, prefix = ANNOTATIONS_PREFIX): string {
  return workspace ? `${prefix}v2:${encodeURIComponent(workspace)}:${runId}` : `${prefix}v1:${runId}`;
}

function validText(text: string): boolean {
  return text.length > 0 && text.length <= MAX_ANNOTATION_CHARS;
}

function storedEdit(value: unknown): PendingEdit | null {
  if (typeof value !== 'object' || value === null) return null;
  const { id, path, side, start, end, text, quote } = value as Record<string, unknown>;
  if ((id !== null && typeof id !== 'string') || typeof path !== 'string' || (side !== 'new' && side !== 'old')
    || typeof start !== 'number' || typeof end !== 'number' || !Number.isSafeInteger(start)
    || !Number.isSafeInteger(end) || start < 1 || end < start
    || typeof text !== 'string' || !text.trim() || typeof quote !== 'string') return null;
  return { id, path, side, start, end, text, quote };
}

function storedAnnotation(value: unknown): LineAnnotation | null {
  const edit = storedEdit(value);
  const text = edit?.text.trim() ?? '';
  return edit && edit.id !== null && validText(text) ? { ...edit, id: edit.id, text } : null;
}

/** The browser's storage, or null where there is none or it refuses access. */
function browserStorage(): DraftStorage | null {
  try {
    return typeof window === 'undefined' ? null : window.localStorage ?? null;
  } catch {
    return null;
  }
}

/** The saved list, or null when it is absent, damaged or was saved for another result commit. */
function storedList(raw: string | null, headSha: string): unknown[] | null {
  try {
    const value = JSON.parse(raw ?? 'null') as Record<string, unknown> | null;
    return value?.head_sha === headSha && Array.isArray(value.annotations) ? value.annotations : null;
  } catch {
    return null;
  }
}

function readStored<T extends PendingEdit>(storage: DraftStorage | null, scope: DraftScope, parse: (value: unknown) => T | null, prefix: string): T[] | null {
  if (!storage) return null;
  if (prefix === EDITS_PREFIX && !scope.workspace) return [];
  try {
    const raw = storage.getItem(draftKey(scope.workspace, scope.runId, prefix));
    const own = storedList(raw, scope.headSha);
    // An unscoped list for another commit may belong to another project, so it is left where it is.
    const unscoped = own || prefix === EDITS_PREFIX ? null : storedList(storage.getItem(draftKey('', scope.runId, prefix)), scope.headSha);
    const items = (own ?? unscoped ?? []).flatMap((item) => parse(item) ?? []);
    if (unscoped || (raw !== null && !own)) writeDraft(storage, scope, items, prefix);
    return items;
  } catch {
    return null;
  }
}

/**
 * The run's saved notes. A draft saved for another result commit, or one that cannot be read, is
 * removed and gives an empty list. Null means the storage itself failed.
 */
export function readDraft(storage: DraftStorage | null, scope: DraftScope): LineAnnotation[] | null {
  return readStored(storage, scope, storedAnnotation, ANNOTATIONS_PREFIX)?.slice(0, MAX_ANNOTATIONS) ?? null;
}

/** Save the run's notes, or its unsaved edits, with the result commit they were written against; an empty list removes them. */
export function writeDraft(storage: DraftStorage | null, { workspace, runId, headSha }: DraftScope, items: readonly PendingEdit[],
  prefix = ANNOTATIONS_PREFIX): boolean {
  if (!storage) return false;
  if (prefix === EDITS_PREFIX && !workspace) return true;
  try {
    const key = draftKey(workspace, runId, prefix);
    if (items.length === 0) storage.removeItem(key);
    else storage.setItem(key, JSON.stringify({ head_sha: headSha, annotations: items }));
    // Only after the scoped write may the unscoped list go; left behind, it would come back.
    const unscoped = draftKey('', runId, prefix);
    if (key !== unscoped && storedList(storage.getItem(unscoped), headSha)) storage.removeItem(unscoped);
    return true;
  } catch {
    return false;
  }
}

const appended = (text: string, addition: string) => !text ? addition : text.includes(addition.trim()) ? text : `${text}\n\n${addition}`;

/** Stage a suggestion as an unsaved edit, after any text already there, and tell an open page. False when not stored. */
export function stageAssistantSignoffEdit(scope: DraftScope, edit: PendingEdit): boolean {
  const valid = storedEdit(edit);
  if (!valid || !scope.workspace || !scope.runId || !scope.headSha) return false;
  const stored = readStored(browserStorage(), scope, storedEdit, EDITS_PREFIX);
  const known = stored?.find((item) => sameEdit(item, valid));
  const next = { ...valid, text: appended(known?.text ?? '', valid.text) };
  if (!stored || !writeDraft(browserStorage(), scope, [...stored.filter((item) => item !== known), next], EDITS_PREFIX)) return false;
  window.dispatchEvent(new CustomEvent(DRAFT_UPDATED, { detail: { ...scope, edit: next } }));
  return true;
}

export interface SignoffAnnotationsOptions extends DraftScope {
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
   * Drop every note and unsaved edit and remove both from storage at once, also after the run stopped being revisable.
   * Storage is left alone when the notes were never loaded.
   */
  clear(): void;
  /** The unsaved edit at one place, or null. These four never render: call them from effects and event handlers. */
  readEdit(target: EditTarget): PendingEdit | null;
  /** The edit written last, or null: the one to reopen after a refresh. Its note may be gone by then. */
  latestEdit(): PendingEdit | null;
  /** Keep the text as typed, at any length; blank text removes the edit. Ignored while disabled. */
  writeEdit(edit: PendingEdit): void;
  /** Call it once a note is saved, cancelled or deleted: `add`, `update` and `remove` keep its edit. Ignored while disabled. */
  removeEdit(target: EditTarget): void;
  /** Drop all unsaved edits without touching saved annotations. */
  clearEdits(): void;
  /** Goes up when a suggestion was staged; `latestEdit` is then that edit. */
  stagedEdits: number;
  /** False when notes cannot be saved on this computer and live only in memory. */
  storageAvailable: boolean;
  limitReached: boolean;
}

interface DraftState extends DraftScope {
  annotations: readonly LineAnnotation[];
  /** Changes made since the draft was read; only a change is written back. */
  edits: number;
}

export const NO_ANNOTATIONS: readonly LineAnnotation[] = [];
let lastId = 0;

/** Content held in memory still counts when its workspace was unknown and has become known since. */
function covers(held: DraftScope, scope: DraftScope): boolean {
  return held.runId === scope.runId && held.headSha === scope.headSha && (!held.workspace || held.workspace === scope.workspace);
}

export function sameEdit(a: EditTarget, b: EditTarget): boolean {
  return a.id !== null || b.id !== null ? a.id === b.id
    : a.path === b.path && a.side === b.side && a.start === b.start && a.end === b.end;
}

/** The stored items with those from memory after them, which win where both have one. */
function merged<T extends EditTarget>(stored: readonly T[], held: readonly T[]): readonly T[] {
  return [...stored.filter((item) => !held.some((other) => sameEdit(item, other))), ...held];
}

function newAnnotationId(): string {
  lastId += 1;
  return `n${Date.now().toString(36)}${lastId.toString(36)}${Math.random().toString(36).slice(2, 6)}`;
}

/** The sign-off page's line notes for one run, kept as a browser-local draft. */
export function useSignoffAnnotations({ workspace, runId, headSha, enabled }: SignoffAnnotationsOptions): SignoffAnnotationsController {
  const [draft, setDraft] = useState<DraftState | null>(null);
  const [storageAvailable, setStorageAvailable] = useState(true);
  const [stagedEdits, setStagedEdits] = useState(0);
  const live = useRef({ workspace, runId, headSha, enabled });
  live.current = { workspace, runId, headSha, enabled };
  const latestDraft = useRef(draft);
  latestDraft.current = draft;
  const heldEdits = useRef<DraftScope & { items: readonly PendingEdit[] } | null>(null);
  const stagedWhileDisabled = useRef(false);
  /** The current run's edits, read from storage on first use; null when never loaded. */
  const loadEdits = useCallback(() => {
    const scope = live.current;
    const held = heldEdits.current && covers(heldEdits.current, scope) ? heldEdits.current : null;
    if (!scope.enabled || held?.workspace === scope.workspace) return held;
    const stored = readStored(browserStorage(), scope, storedEdit, EDITS_PREFIX) ?? [];
    heldEdits.current = { ...scope, items: merged(stored, held?.items ?? []) };
    if (held?.items.length) writeDraft(browserStorage(), scope, heldEdits.current.items, EDITS_PREFIX);
    return heldEdits.current;
  }, []);

  useEffect(() => {
    if (!enabled) return;
    const scope = { workspace, runId, headSha };
    loadEdits();
    if (stagedWhileDisabled.current) {
      stagedWhileDisabled.current = false;
      setStagedEdits((count) => count + 1);
    }
    const current = latestDraft.current;
    // Turned off and on again (the page was busy): keep what is in memory instead of reading again.
    if (current && covers(current, scope) && current.workspace === workspace) return;
    const stored = readDraft(browserStorage(), scope);
    setStorageAvailable(stored !== null);
    setDraft((previous) => {
      const held = previous && covers(previous, scope) ? previous.annotations : NO_ANNOTATIONS;
      return { ...scope, annotations: merged(stored ?? NO_ANNOTATIONS, held).slice(0, MAX_ANNOTATIONS), edits: held.length ? 1 : 0 };
    });
  }, [enabled, workspace, runId, headSha, loadEdits]);

  useEffect(() => {
    if (!draft || draft.edits === 0) return;
    if (!writeDraft(browserStorage(), draft, draft.annotations)) setStorageAvailable(false);
  }, [draft]);

  const change = useCallback((next: (annotations: readonly LineAnnotation[]) => readonly LineAnnotation[]) => {
    const target = live.current;
    if (!target.enabled) return;
    setDraft((previous) => {
      if (!previous || !covers(previous, target)) return previous;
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
    if (!current || !covers(current, target)) return;
    // Removed here rather than by the write effect, which never runs if the page unmounts in this update.
    writeDraft(browserStorage(), current, []);
    writeDraft(browserStorage(), current, [], EDITS_PREFIX);
    heldEdits.current = { ...current, items: [] };
    setDraft((previous) => previous && covers(previous, target)
      // Memory and storage agree again, so there is nothing to write back.
      ? { ...previous, annotations: NO_ANNOTATIONS, edits: 0 } : previous);
  }, []);
  const readEdit = useCallback((target: EditTarget) => loadEdits()?.items.find((item) => sameEdit(item, target)) ?? null, [loadEdits]);
  const latestEdit = useCallback(() => loadEdits()?.items.at(-1) ?? null, [loadEdits]);
  const replaceEdit = useCallback((target: EditTarget, next: readonly PendingEdit[]) => {
    const held = loadEdits();
    if (!held || !live.current.enabled) return;
    held.items = [...held.items.filter((item) => !sameEdit(item, target)), ...next];
    // A failed write leaves the edit in memory; reporting it would render on a keystroke.
    writeDraft(browserStorage(), held, held.items, EDITS_PREFIX);
  }, [loadEdits]);
  const writeEdit = useCallback((edit: PendingEdit) => replaceEdit(edit, edit.text.trim() ? [edit] : []), [replaceEdit]);
  const removeEdit = useCallback((target: EditTarget) => replaceEdit(target, []), [replaceEdit]);
  const clearEdits = useCallback(() => {
    const held = loadEdits();
    if (!held) return;
    held.items = [];
    writeDraft(browserStorage(), held, [], EDITS_PREFIX);
  }, [loadEdits]);
  useEffect(() => {
    const receive = (event: Event) => {
      const { edit, ...scope } = (event as CustomEvent<DraftScope & { edit: PendingEdit }>).detail;
      if (!covers(scope, live.current)) return;
      if (!live.current.enabled) {
        heldEdits.current = null;
        stagedWhileDisabled.current = true;
        return;
      }
      // Text whose own write failed is only in memory, so the stored draft may lack it.
      const held = readEdit(edit)?.text ?? '';
      replaceEdit(edit, [{ ...edit, text: edit.text.includes(held) ? edit.text : appended(held, edit.text) }]);
      setStagedEdits((count) => count + 1);
    };
    window.addEventListener(DRAFT_UPDATED, receive);
    return () => window.removeEventListener(DRAFT_UPDATED, receive);
  }, [readEdit, replaceEdit]);
  const annotations = draft && covers(draft, live.current) ? draft.annotations : NO_ANNOTATIONS;
  return { annotations, add, update, remove, clear, readEdit, latestEdit, writeEdit, removeEdit, clearEdits, stagedEdits, storageAvailable,
    limitReached: annotations.length >= MAX_ANNOTATIONS };
}
