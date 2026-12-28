import './SignoffDiffViewer.css';
import { Fragment, memo, useEffect, useMemo, useRef, useState, type CSSProperties, type KeyboardEvent, type ReactNode, type RefObject } from 'react';
import type { RunDiffFile, RunDiffHunk, RunDiffLine, RunDiffMilestone, RunDiffReason, RunDiffResponse } from '../../api/client';
import { MESSAGES, type Locale, type Messages } from '../../i18n/messages';
import { Chevron } from '../ui/Chevron';
import { Button } from '../ui/button';
import { Input, Textarea } from '../ui/input';
import { MarkdownAuto } from '../ui/MarkdownAuto';
import { MarkdownInline } from '../ui/MarkdownView';
import { Segmented } from '../ui/Segmented';
import { intraline } from './intraline';
import { SignOffFileActions, useOpenPath } from './SignOffFileActions';
import {
  MAX_ANNOTATION_CHARS,
  MAX_ANNOTATIONS,
  MAX_COMPILED_CHARS,
  NO_ANNOTATIONS,
  addTo,
  annotationQuote,
  compiledAnnotationsTooLong,
  groupAnnotations,
  inRange,
  lineNumber,
  sameEdit,
  sameItems,
  sortAnnotations,
  type AnnotationSide,
  type LineAnnotation,
  type LineRange,
  type PendingEdit,
  type SignoffAnnotationsController,
} from './signoffAnnotations';

type DiffCopy = Messages['guided']['signOff']['diff'];
type ViewMode = 'priority' | 'task';

export interface SignoffDiffViewerProps {
  diff: RunDiffResponse;
  locale: Locale;
  /** Reads one changed file in full, for a deferred file: `(path) => diffLoader(runId, path)`. */
  loadFile(path: string): Promise<RunDiffResponse>;
  /** The page's notes, from `useSignoffAnnotations`; the viewer shows and edits them but does not own them. */
  annotations: SignoffAnnotationsController;
  /** Only while the run can be revised: otherwise line numbers are plain text and no note or count shows. */
  canAnnotate: boolean;
  /** Opens a changed file, or reveals it in the file manager; without it the file headers offer neither. */
  onOpenPath?: (options: { path?: string; reveal?: boolean }) => Promise<unknown>;
  /** An unsaved or suggested note was put on screen by itself, so a folded page section has to open. */
  onEditShown?(): void;
  /** Incrementing this counter closes any open NoteEditor and discards its local unsaved input state. */
  discardEpoch?: number;
}

export interface TaskGroup { taskId: string; title: string; files: RunDiffFile[] }
export interface MilestoneGroup {
  milestoneId: string;
  title: string;
  tasks: TaskGroup[];
  /** Files of this milestone that none of its tasks changed: its fix rounds. */
  fixes: RunDiffFile[];
}

/**
 * Files by the plan's milestones, then their tasks, both in plan order; a file of several tasks shows
 * under each. A file of a milestone but of none of its tasks goes to that milestone's fixes. A file that
 * names no milestone or task of the plan is `other`. Milestones and tasks without files are left out.
 */
export function groupFilesByTask(
  files: readonly RunDiffFile[], milestones: readonly RunDiffMilestone[],
): { milestones: MilestoneGroup[]; other: RunDiffFile[] } {
  // Indexed first, so that the cost follows the links between files and tasks and not files times tasks.
  const byTask = new Map<string, RunDiffFile[]>();
  const byMilestone = new Map<string, RunDiffFile[]>();
  for (const file of files) {
    for (const id of new Set(file.task_ids)) addTo(byTask, id, file);
    for (const id of new Set(file.milestone_ids)) addTo(byMilestone, id, file);
  }
  const planTasks = new Set(milestones.flatMap(({ tasks }) => tasks.map(({ id }) => id)));
  const planMilestones = new Set(milestones.map(({ id }) => id));
  return {
    milestones: milestones.map(({ id, title, tasks }) => {
      const own = new Set(tasks.map((task) => task.id));
      return {
        milestoneId: id,
        title,
        tasks: tasks.map((task) => ({ taskId: task.id, title: task.title, files: byTask.get(task.id) ?? [] }))
          .filter((group) => group.files.length > 0),
        fixes: (byMilestone.get(id) ?? []).filter((file) => !file.task_ids.some((taskId) => own.has(taskId))),
      };
    }).filter((group) => group.tasks.length > 0 || group.fixes.length > 0),
    other: files.filter((file) => !file.task_ids.some((taskId) => planTasks.has(taskId))
      && !file.milestone_ids.some((milestoneId) => planMilestones.has(milestoneId))),
  };
}

interface PlanTitles { milestones: ReadonlyMap<string, string>; tasks: ReadonlyMap<string, string> }

export function planTitles(milestones: readonly RunDiffMilestone[]): PlanTitles {
  return {
    milestones: new Map(milestones.map(({ id, title }) => [id, title])),
    tasks: new Map(milestones.flatMap(({ tasks }) => tasks.map(({ id, title }) => [id, title] as const))),
  };
}

export function reasonLabel(reason: RunDiffReason, copy: DiffCopy['reasons'], titles: PlanTitles): string {
  const task = (id: string) => titles.tasks.get(id) ?? '';
  const milestone = (id: string) => titles.milestones.get(id) ?? '';
  switch (reason.kind) {
    case 'review_flagged':
      return reason.source === 'milestone'
        ? copy.reviewFlaggedMilestone(reason.id, milestone(reason.id)) : copy.reviewFlaggedTask(reason.id, task(reason.id));
    case 'reworked':
      return 'milestone_id' in reason
        ? copy.reworkedMilestone(reason.milestone_id, reason.round, milestone(reason.milestone_id))
        : copy.reworkedTask(reason.task_id, task(reason.task_id));
    case 'core_task':
      return copy.coreTask(reason.task_id, task(reason.task_id));
    case 'docs':
    case 'test':
    case 'routine':
      return copy[reason.kind];
    default: {
      // A newer server's risk kind still shows, as its code, rather than as a blank badge.
      const kind: unknown = (reason as { kind?: unknown }).kind;
      return typeof kind === 'string' ? kind.slice(0, 64) : '';
    }
  }
}

function LineCounts({ additions, deletions, copy }: { additions: number; deletions: number; copy: DiffCopy }) {
  return (
    <span className="signoff-diff__count">
      <span className="sr-only">{copy.lineCounts(additions, deletions)}</span>
      <span aria-hidden="true"><span data-kind="add">+{additions}</span> <span data-kind="del">-{deletions}</span></span>
    </span>
  );
}

/** The run's code changes with line notes, on the sign-off page. */
export function SignoffDiffViewer(props: SignoffDiffViewerProps) {
  // Another run, start commit or result commit starts with fresh view state.
  return <DiffViewer key={`${props.diff.run_id}\u0000${props.diff.base_sha}\u0000${props.diff.head_sha}`} {...props} />;
}

type FileLoad = { state: 'loading' } | { state: 'failed' } | { state: 'ready'; file: RunDiffFile };

/** The open note field: what it edits (`id` is null for a new note) and where it shows. */
interface Editor extends Omit<PendingEdit, 'text'> {
  /** The file instance the editor opened in; the task view can show one file several times. */
  instance: string;
  /** The line number on `side` whose button takes the focus back when the field closes. */
  returnLine: number;
  /** Set when the user opened the field; one that comes back by itself leaves the focus where it is. */
  takeFocus: boolean;
}

/** The note field. It owns what is typed, so typing renders the field alone and not the whole diff. */
function NoteEditor({ source, shared }: { source: Editor; shared: SharedProps }) {
  const { editorText, editorField, limitReached, actions } = shared;
  const { side, start, end, returnLine } = source;
  const copy = MESSAGES[shared.locale].guided.signOff.diff;
  // The viewer's copy of what is typed is read when the field mounts or `source` changes.
  const [text, setText] = useState(() => editorText.current);
  useEffect(() => setText(editorText.current), [source]);
  const box = useRef<HTMLDivElement>(null);
  const length = text.trim().length;
  const tooLong = length > MAX_ANNOTATION_CHARS;

  function close(done: () => void) {
    const selector = `button[data-line-side="${side}"][data-line-number="${returnLine}"]`;
    // The line may be in another block of the file than the field.
    const lineButton = box.current?.closest('[data-diff-file]')?.querySelectorAll<HTMLButtonElement>(selector)[0];
    done();
    lineButton?.focus();
  }

  return (
    <div className="signoff-diff__editor" ref={box}>
      <p className="signoff-diff__editor-title">{copy.range(side, start, end)}</p>
      <Textarea className="signoff-diff__editor-field" value={text} rows={3} ref={editorField} aria-label={copy.noteLabel}
        onChange={(event) => {
          const value = event.currentTarget.value;
          actions.type(value);
          setText(value);
        }}
        onKeyDown={(event) => {
          if (event.key !== 'Escape' || event.nativeEvent.isComposing || event.keyCode === 229) return;
          event.preventDefault();
          event.stopPropagation();
          close(actions.closeEditor);
        }} />
      {tooLong && <p className="signoff-diff__notice" data-tone="error" role="alert">{copy.limitText(MAX_ANNOTATION_CHARS)}</p>}
      <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
        <span className="signoff-diff__editor-count mr-auto text-xs text-muted-foreground tabular-nums" data-over={tooLong ? 'true' : undefined}>
          {copy.charCount(length, MAX_ANNOTATION_CHARS)}
        </span>
        <Button variant="secondary" size="xs" data-action="save" disabled={length === 0 || tooLong || (source.id === null && limitReached)}
          onClick={() => close(() => actions.save(text))}>
          {copy.save}
        </Button>
        <Button variant="ghost" size="xs" data-action="cancel" onClick={() => close(actions.closeEditor)}>{copy.cancel}</Button>
      </div>
    </div>
  );
}

/** What a file calls on the viewer. */
type FileActions = {
  setOpen(path: string, open: boolean): void;
  loadFull(path: string): void;
  openPath: ReturnType<typeof useOpenPath>['open'];
  selectLine(instance: string, path: string, hunkIndex: number, hunk: RunDiffHunk, side: AnnotationSide, line: number, shift: boolean): void;
  editNote(note: LineAnnotation, instance: string): void;
  remove(note: LineAnnotation): void;
  /** Called on each keystroke; it must not render the viewer. */
  type(text: string): void;
  save(text: string): void;
  closeEditor(): void;
};

/** The same object on every render, whose functions run the handlers of the latest one: a memoized file never calls an old handler. */
function useLatest(handlers: FileActions): FileActions {
  const latest = useRef<Record<string, (...args: never[]) => unknown>>(handlers);
  latest.current = handlers;
  return useState(() => Object.fromEntries(Object.keys(handlers).map((name) =>
    [name, (...args: never[]) => latest.current[name](...args)])) as FileActions)[0];
}

/** What all files share; a change here renders every one of them. */
interface SharedProps {
  locale: Locale;
  titles: PlanTitles;
  canAnnotate: boolean;
  limitReached: boolean;
  editorText: RefObject<string>;
  editorField: RefObject<HTMLTextAreaElement | null>;
  actions: FileActions;
}

interface FileProps {
  /** The group and path; the task view can show one file several times. */
  instance: string;
  /** This file's notes, the same array until one of them changes. */
  notes: readonly LineAnnotation[];
  /** The open note field, only when it is in this instance. */
  editor: Editor | null;
  shared: SharedProps;
}

/** A file of at most this many lines shows at once; a longer one is split into blocks that show a few per frame. */
const SYNC_LINES = 800;
const BLOCK_LINES = 128;
const BLOCKS_PER_FRAME = 4;

/** Consecutive lines of a file. Its parts point into the whole hunks, which quotes and in-line changes need. */
interface Block {
  lines: RunDiffLine[];
  parts: { hunk: RunDiffHunk; hunkIndex: number; from: number; to: number }[];
}

/** At least the columns a text takes: up to 4 for a tab or a symbol that may be an emoji, up to 2 for another character outside Latin. */
const columnsOf = (text: string) => text.replace(/[\t\u2300-\u23ff\u2600-\u2bff]/g, '    ').replace(/[\u0300-\uffff]/g, '  ').length;

function splitBlocks(hunks: readonly RunDiffHunk[], clippedMark: string) {
  const lines = hunks.flatMap((hunk) => hunk.lines);
  const limit = lines.length > SYNC_LINES ? BLOCK_LINES : Infinity;
  const blocks: Block[] = [];
  hunks.forEach((hunk, hunkIndex) => {
    let from = 0;
    do {
      let block = blocks.at(-1);
      if (!block || block.lines.length >= limit) blocks.push(block = { lines: [], parts: [] });
      const to = Math.min(hunk.lines.length, from + limit - block.lines.length);
      block.lines.push(...hunk.lines.slice(from, to));
      block.parts.push({ hunk, hunkIndex, from, to });
      from = to;
    } while (from < hunk.lines.length);
  });
  const longest = (size: (line: RunDiffLine) => number) => lines.reduce((most, line) => Math.max(most, size(line)), 0);
  const digits = String(longest((line) => Math.max(line.old ?? 0, line.new ?? 0))).length;
  // Four more columns hold the space and the border around the mark of a clipped line.
  const columns = longest((line) => columnsOf(line.text) + (line.clipped ? columnsOf(clippedMark) + 4 : 0));
  return { blocks, lines, style: { '--columns': columns, '--digits': digits } as CSSProperties };
}

const touches = (block: Block, range: LineRange) => block.lines.some((line) => inRange(line, range));

/** A search field with its result line. Enter in the field goes on, and Esc clears a query; both leave a word being composed alone. */
function SearchBox({ className, query, label, clearLabel, status, buttons, children, onQuery, onEnter }: {
  className: string; query: string; label: string; clearLabel: string; status: string; buttons?: ReactNode; children?: ReactNode;
  onQuery(query: string): void; onEnter?(back: boolean): void;
}) {
  const field = useRef<HTMLInputElement>(null);

  function clear() {
    onQuery('');
    field.current?.focus();
  }

  function handleKey(event: KeyboardEvent) {
    if (event.nativeEvent.isComposing || event.keyCode === 229) return;
    if (event.key === 'Escape' && query) {
      event.preventDefault();
      event.stopPropagation();
      clear();
    } else if (event.key === 'Enter' && event.target === field.current && onEnter) {
      event.preventDefault();
      onEnter(event.shiftKey);
    }
  }

  return (
    <div className={`grid min-w-0 gap-2 ${className}`} role="search" onKeyDown={handleKey}>
      <div className="flex flex-wrap items-center gap-2">
        <Input className="w-auto flex-1 basis-48" ref={field} value={query} placeholder={label} aria-label={label}
          autoComplete="off" spellCheck={false} onChange={(event) => onQuery(event.currentTarget.value)} />
        {buttons}
        {query && <Button variant="ghost" size="xs" data-action="locate-clear" onClick={clear}>{clearLabel}</Button>}
      </div>
      <p className="signoff-diff__notice" role="status">{status}</p>
      {children}
    </div>
  );
}

/** The line a search went to, by its place in the file; a new object each time, so the same line can be gone to again. */
type Found = { at: number; wanted: string } | null;

function reveal(row: HTMLTableRowElement, text: string, wanted: string) {
  row.scrollIntoView?.({ block: 'center' });
  const box = row.closest<HTMLElement>('.signoff-diff__scroll');
  if (!box?.clientWidth) return;
  if (!wanted) {
    box.scrollLeft = 0;
    return;
  }
  const range = row.ownerDocument.createRange?.();
  if (!range?.getBoundingClientRect) return;
  const folded = text.toLowerCase();
  const start = folded.indexOf(wanted);
  if (start < 0) return;
  // Lowercasing İ adds a combining dot. Range offsets count original UTF-16 units.
  function boundary(offset: number, end: boolean) {
    if (folded.length === text.length) return offset;
    let index = 0;
    for (const char of text) {
      if (!offset) break;
      offset -= char.toLowerCase().length;
      if (offset < 0) return end ? index + char.length : index;
      index += char.length;
    }
    return index;
  }
  let from = boundary(start, false), to = boundary(start + wanted.length, true);
  // Skip the sign. Each intraline part is plain text or a span with one text node.
  for (const part of Array.from(row.querySelectorAll('.signoff-diff__code')[0].childNodes).slice(1)) {
    const node = part.firstChild ?? part;
    const length = node.textContent!.length;
    if (from >= 0 && from < length) range.setStart(node, from);
    if (to <= length) {
      range.setEnd(node, to);
      const rect = range.getBoundingClientRect();
      const left = rect.left - box.getBoundingClientRect().left - box.clientLeft;
      if (left < 0 || left + rect.width > box.clientWidth) {
        box.scrollLeft += left - Math.max(0, (box.clientWidth - rect.width) / 2);
      }
      return;
    }
    from -= length;
    to -= length;
  }
}

/** Finds code in the lines of one file, drawn or not. It owns the query, so typing renders this bar alone. */
const CodeFinder = memo(function CodeFinder({ lines, found, copy, onFind }: {
  lines: readonly RunDiffLine[]; found: Found; copy: DiffCopy; onFind(found: Found): void;
}) {
  const [query, setQuery] = useState('');
  const number = /^:(\d+)$/.exec(query)?.[1];
  const wanted = number ? '' : query.toLowerCase();
  const hits = useMemo(() => {
    const matches = (line: RunDiffLine) => number ? line.new === Number(number) : line.text.toLowerCase().includes(wanted);
    return query ? lines.flatMap((line, at) => matches(line) ? [at] : []) : [];
  }, [lines, query, number, wanted]);
  const position = found ? hits.indexOf(found.at) : -1;
  const go = (back: boolean) => onFind({ wanted, at: hits.at(back ? Math.max(position, 0) - 1 : (position + 1) % hits.length)! });

  return (
    <SearchBox className="sticky top-0 z-[1] bg-card py-1" query={query} label={copy.find} clearLabel={copy.locateClear}
      onQuery={(value) => { setQuery(value); onFind(null); }} onEnter={hits.length > 0 ? go : undefined}
      status={query && copy.findCount(position + 1, hits.length)}
      buttons={([['find-previous', copy.findPrevious, true], ['find-next', copy.findNext, false]] as const).map(([action, label, back]) => (
        <Button key={action} variant="secondary" size="xs" data-action={action} disabled={hits.length === 0} onClick={() => go(back)}>{label}</Button>
      ))} />
  );
});

const noteClass = 'text-text-strong text-[length:var(--fs-body)] leading-[1.5] [overflow-wrap:anywhere] whitespace-pre-wrap!';
const pathClass = 'signoff-diff__path min-w-0 [overflow-wrap:anywhere] font-mono text-[length:var(--fs-meta)]';
const noteCellClass = 'border-y bg-[var(--panel-subtle)] p-2';
const numberClass = 'signoff-diff__num w-[1%] min-w-10 select-none whitespace-nowrap px-2 text-right align-top font-mono tabular-nums text-muted-foreground';

/** The rows of one block. Once shown they stay, also when what asked for them early has gone. */
const DiffBlock = memo(function DiffBlock({ path, block, ready, found, instance, notes, editor, shared }: FileProps & {
  path: string; block: Block; ready: boolean; found: Found;
}) {
  const { locale, canAnnotate, limitReached, actions } = shared;
  const copy = MESSAGES[locale].guided.signOff.diff;
  const [shown, setShown] = useState(ready);
  if (ready && !shown) setShown(true);
  const foundRow = useRef<HTMLTableRowElement>(null);
  const foundLine = found && block.lines[found.at % BLOCK_LINES];
  useEffect(() => {
    if (found && foundRow.current && foundLine) reveal(foundRow.current, foundLine.text, found.wanted);
  }, [found]);
  if (!shown) return null;
  const noteEditor = editor && (
    <NoteEditor key={`${editor.id}:${editor.side}:${editor.start}:${editor.end}`} source={editor} shared={shared} />
  );

  function renderNote(note: LineAnnotation) {
    if (editor?.id === note.id) return noteEditor;
    return (
      <div className="signoff-diff__annotation rounded-sm border border-l-[3px] border-l-ring bg-card p-2" data-annotation={note.id}>
        <p className="text-xs text-muted-foreground">{copy.range(note.side, note.start, note.end)}</p>
        <MarkdownAuto className={`signoff-diff__annotation-text ${noteClass}`} text={note.text} locale={locale} />
        <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
          <Button variant="ghost" size="xs" data-action="edit" onClick={() => actions.editNote(note, instance)}>
            {copy.edit}
          </Button>
          <Button variant="ghost" size="xs" data-action="remove" onClick={() => actions.remove(note)}>{copy.remove}</Button>
        </div>
      </div>
    );
  }

  return (
    <table className="signoff-diff__table w-full text-[length:var(--fs-meta)] leading-[1.5]">
      <tbody>
        {block.parts.map(({ hunk, hunkIndex, from, to }) => (
          <Fragment key={hunkIndex}>
            {from === 0 && <tr className="signoff-diff__hunk"><td className="bg-[var(--panel-subtle)] px-2 py-1 font-mono whitespace-pre text-muted-foreground" colSpan={3}>{hunk.header}</td></tr>}
            {hunk.lines.slice(from, to).map((line, offset) => {
              const index = from + offset;
              const side: AnnotationSide = line.type === 'del' ? 'old' : 'new';
              const number = lineNumber(line, side);
              const annotated = notes.some((note) => inRange(line, note));
              const selected = editor !== null && editor.id === null && inRange(line, editor);
              const anchored = notes.filter((note) => lineNumber(line, note.side) === note.end);
              const editorHere = editor !== null && editor.id === null && lineNumber(line, editor.side) === editor.end
                // An edit restored from storage may name a line that now holds other code.
                && annotationQuote(hunk.lines, editor.side, editor.start, editor.end) === editor.quote;
              const lineCell = number !== null && canAnnotate ? (
                <button type="button" className="signoff-diff__line-button cursor-pointer px-1 disabled:cursor-not-allowed" data-line-side={side} data-line-number={number}
                  aria-label={copy.annotateLine(side, number)}
                  disabled={limitReached}
                  onClick={(event) => actions.selectLine(instance, path, hunkIndex, hunk, side, number, event.shiftKey)}>
                  {number}
                </button>
              ) : number;
              return (
                <Fragment key={index}>
                  <tr className="signoff-diff__line data-[line-type=add]:bg-[var(--accent-soft)] data-[line-type=del]:bg-[var(--status-failed-soft)]" data-line-type={line.type}
                    ref={line === foundLine ? foundRow : undefined} aria-current={line === foundLine || undefined}
                    data-annotated={annotated ? 'true' : undefined} data-selected={selected ? 'true' : undefined}>
                    <td className={numberClass}>
                      {side === 'old' ? lineCell : line.old}
                      {annotated && <span className="sr-only">{copy.lineAnnotated}</span>}
                    </td>
                    <td className={numberClass}>{side === 'new' ? lineCell : line.new}</td>
                    <td className="signoff-diff__code px-2 font-mono whitespace-pre text-text-strong">
                      <span className="signoff-diff__sign mr-2 inline-block w-[1ch] select-none text-muted-foreground">{line.type === 'add' ? '+' : line.type === 'del' ? '-' : ' '}</span>
                      {intraline(hunk.lines, index)}
                      {line.clipped ? <span className="ml-2 rounded-sm border border-dashed border-border-strong px-1 text-muted-foreground">{copy.lineClipped}</span> : null}
                    </td>
                  </tr>
                  {anchored.map((note) => (
                    <tr key={note.id} className="signoff-diff__note-row"><td className={noteCellClass} colSpan={3}>{renderNote(note)}</td></tr>
                  ))}
                  {editorHere && <tr className="signoff-diff__note-row"><td className={noteCellClass} colSpan={3}>{noteEditor}</td></tr>}
                </Fragment>
              );
            })}
          </Fragment>
        ))}
      </tbody>
    </table>
  );
}, (before, after) => before.block === after.block && before.ready === after.ready && before.found === after.found && before.editor === after.editor
  && before.shared === after.shared && sameItems(before.notes, after.notes));

/** One file's lines, memoized apart from its header: opening a path in the system changes every header. */
const DiffTable = memo(function DiffTable({ path, hunks, target, instance, notes, editor, shared }: FileProps & {
  path: string; hunks: RunDiffHunk[]; target?: LineAnnotation;
}) {
  const copy = MESSAGES[shared.locale].guided.signOff.diff;
  const { blocks, lines, style } = useMemo(() => splitBlocks(hunks, copy.lineClipped), [hunks, copy.lineClipped]);
  const blockNotes = useMemo(() => blocks.map((block) => notes.filter((note) => touches(block, note))), [blocks, notes]);
  const [count, setCount] = useState(1);
  const [found, setFound] = useState<Found>(null);
  const foundBlock = found && Math.floor(found.at / BLOCK_LINES);
  const large = blocks.length > 1;
  const loading = count < blocks.length;
  useEffect(() => {
    if (!loading) return;
    const frame = requestAnimationFrame(() => setCount(count + BLOCKS_PER_FRAME));
    return () => cancelAnimationFrame(frame);
  }, [loading, count]);

  return (
    // Not a grid: the search bar stays in view as long as the box it sits in, which would be its own grid row.
    <div className="min-w-0 space-y-2">
      {large && <p className="signoff-diff__notice" role="status">{loading ? copy.linesLoading(lines.length) : copy.linesShown(lines.length)}</p>}
      {large && <CodeFinder lines={lines} found={found} copy={copy} onFind={setFound} />}
      <div className="signoff-diff__scroll overflow-x-auto rounded-sm border [container-type:inline-size]">
        <div className={large ? 'signoff-diff__blocks' : undefined} style={large ? style : undefined}>
          {blocks.map((block, index) => (
            <div key={index} style={large ? { '--rows': block.lines.length + block.parts.filter(({ from }) => from === 0).length } as CSSProperties : undefined}>
              {/* The line found, the open field, the line it gives the focus back to and a followed note do not wait for their turn. */}
              <DiffBlock path={path} block={block} instance={instance} shared={shared} found={foundBlock === index ? found : null}
                ready={index < count || foundBlock === index || [editor, editor && { ...editor, end: editor.returnLine }, target].some((range) => range && touches(block, { ...range, start: range.end }))}
                notes={blockNotes[index]} editor={editor && touches(block, editor) ? editor : null} />
            </div>
          ))}
        </div>
      </div>
    </div>
  );
});

/** One changed file. Opening another file or refreshing the page does not render it. */
const DiffFile = memo(function DiffFile({ file, open, load, target, opening, canOpen, instance, notes, editor, shared }: FileProps & {
  file: RunDiffFile; open: boolean; load?: FileLoad; target?: LineAnnotation; opening: boolean; canOpen: boolean;
}) {
  const { locale, titles, actions } = shared;
  const copy = MESSAGES[locale].guided.signOff.diff;

  function renderBody() {
    const shown = load?.state === 'ready' ? load.file : file;
    const failed = load?.state === 'failed';
    let content: ReactNode;
    if (shown.binary) {
      content = <p className="signoff-diff__notice">{copy.binary}</p>;
    } else if (shown.hunks === null) {
      content = (
        <div className="flex flex-wrap items-center gap-2">
          <p className="signoff-diff__notice">{copy.deferred}</p>
          {failed && <p className="signoff-diff__notice" data-tone="error" role="alert">{copy.loadFailed}</p>}
          <Button variant="secondary" size="xs" data-action={failed ? 'retry' : 'load'} disabled={load?.state === 'loading'}
            onClick={() => actions.loadFull(file.path)}>
            {failed ? copy.retry : load?.state === 'loading' ? copy.loadingFull : copy.loadFull}
          </Button>
        </div>
      );
    } else if (shown.hunks.length === 0) {
      content = <p className="signoff-diff__notice">{copy.noHunks}</p>;
    } else {
      content = <DiffTable path={file.path} hunks={shown.hunks} target={target} instance={instance} notes={notes} editor={editor} shared={shared} />;
    }
    return (
      <div className="signoff-diff__file-body px-2 pb-2">
        {content}
        {shown.truncated && <p className="signoff-diff__notice">{copy.truncated}</p>}
      </div>
    );
  }

  return (
    <section className="min-w-0 rounded-md border bg-card" data-diff-file={file.path} data-open={open ? 'true' : 'false'}>
      <div className="flex flex-wrap items-center gap-x-2 gap-y-1.5 px-2 py-1.5">
        <button type="button" className="signoff-diff__toggle cursor-pointer inline-flex min-w-0 flex-[1_1_12rem] items-center gap-1 text-left text-text-strong" data-action="toggle" aria-expanded={open}
          onClick={() => actions.setOpen(file.path, !open)}>
          <Chevron open={open} />
          <code className={pathClass}>{file.path}</code>
        </button>
        <LineCounts additions={file.additions} deletions={file.deletions} copy={copy} />
        {file.reasons.length > 0 && (
          <ul className="flex flex-wrap gap-1">
            {file.reasons.map((reason, index) => (
              <li key={index} className="signoff-diff__badge rounded-sm border bg-[var(--panel-subtle)] px-1.5 text-2xs leading-[1.6] text-muted-foreground" data-reason={reason.kind}>{reasonLabel(reason, copy.reasons, titles)}</li>
            ))}
          </ul>
        )}
        {canOpen && file.status !== 'deleted' && (
          <SignOffFileActions className="signoff-diff__file-actions" path={file.path} locale={locale}
            opener={{ opening, open: actions.openPath }} />
        )}
      </div>
      {open && renderBody()}
    </section>
  );
});

/** With no more files than this, the list is short enough to look through. */
const LOCATOR_MIN_FILES = 10;
const LOCATOR_MAX_HITS = 20;
const comparablePath = (path: string) => path.replaceAll('\\', '/').toLowerCase();

/** Finds a file by part of its path. It owns the query, so typing renders this box alone. */
function FileLocator({ files, copy, onLocate }: { files: readonly RunDiffFile[]; copy: DiffCopy; onLocate(path: string): void }) {
  const [query, setQuery] = useState('');
  const paths = useMemo(() => files.map(({ path }) => ({ path, comparable: comparablePath(path) })), [files]);
  const wanted = comparablePath(query.trim());
  const hits = useMemo(() => {
    const found = wanted ? paths.filter(({ comparable }) => comparable.includes(wanted)) : [];
    // A whole path goes first, or longer paths that contain it could push it off the list.
    return found.sort((a, b) => Number(b.comparable === wanted) - Number(a.comparable === wanted));
  }, [paths, wanted]);

  return (
    <SearchBox className="basis-full" query={query} label={copy.locate} clearLabel={copy.locateClear} onQuery={setQuery}
      onEnter={hits.length > 0 ? () => onLocate(hits[0].path) : undefined} status={wanted && copy.locateCount(hits.length, LOCATOR_MAX_HITS)}>
      {hits.length > 0 && (
        // The padding keeps the focus ring inside the scrolling list.
        <ul className="grid max-h-56 gap-1 overflow-y-auto p-[3px]">
          {hits.slice(0, LOCATOR_MAX_HITS).map(({ path }) => (
            <li key={path}>
              <button type="button" className="signoff-diff__note-link cursor-pointer flex min-w-0 text-left text-text-strong" data-action="locate-file" onClick={() => onLocate(path)}>
                <code className={pathClass}>{path}</code>
              </button>
            </li>
          ))}
        </ul>
      )}
    </SearchBox>
  );
}

function DiffViewer({ diff, locale, loadFile, annotations, canAnnotate, onOpenPath, onEditShown, discardEpoch = 0 }: SignoffDiffViewerProps) {
  const signOffCopy = MESSAGES[locale].guided.signOff;
  const copy = signOffCopy.diff;
  const [view, setView] = useState<ViewMode>('priority');
  const [openOverrides, setOpenOverrides] = useState<ReadonlyMap<string, boolean>>(() => new Map());
  const [loads, setLoads] = useState<ReadonlyMap<string, FileLoad>>(() => new Map());
  // Kept while notes are not allowed, and shown again with what was typed once they are.
  const [editor, setEditor] = useState<Editor | null>(null);
  const editorText = useRef('');
  const editorField = useRef<HTMLTextAreaElement>(null);
  /** The `stagedEdits` count when a field last opened: no other edit opens by itself until it goes up. */
  const restored = useRef(-1);
  const opener = useOpenPath(onOpenPath);
  const [jump, setJump] = useState<{ path: string; note?: LineAnnotation } | null>(null);
  const root = useRef<HTMLElement>(null);
  const anchor = useRef<{ instance: string; hunk: number; side: AnnotationSide; line: number } | null>(null);
  const requested = useRef(new Set<string>());

  const notes = canAnnotate ? annotations.annotations : NO_ANNOTATIONS;
  const limitReached = canAnnotate && annotations.limitReached;
  const { sorted, compiledTooLong } = useMemo(() => {
    const fileOrder = diff.files.map((file) => file.path);
    return { sorted: sortAnnotations(notes, fileOrder), compiledTooLong: compiledAnnotationsTooLong(notes, fileOrder) };
  }, [diff.files, notes]);
  const notesByPath = useRef<ReadonlyMap<string, readonly LineAnnotation[]>>(new Map());
  notesByPath.current = useMemo(() => groupAnnotations(notes, notesByPath.current), [notes]);
  const groups = useMemo(() => view === 'task' ? groupFilesByTask(diff.files, diff.milestones) : null, [view, diff.files, diff.milestones]);
  const titles = useMemo(() => planTitles(diff.milestones), [diff.milestones]);
  const actions = useLatest({ setOpen, loadFull, openPath: opener.open, selectLine, editNote, remove, type, save, closeEditor });
  const shared = useMemo(() => ({ locale, titles, canAnnotate, limitReached, editorText, editorField, actions }),
    [locale, titles, canAnnotate, limitReached, actions]);

  async function loadFull(path: string) {
    if (loads.get(path)?.state === 'loading') return;
    requested.current.add(path);
    setLoads((current) => new Map(current).set(path, { state: 'loading' }));
    try {
      const response = await loadFile(path);
      if (response.run_id !== diff.run_id || response.head_sha !== diff.head_sha || response.base_sha !== diff.base_sha) {
        throw new Error('File does not belong to the displayed diff.');
      }
      const full = response.files.find((file) => file.path === path);
      if (!full) throw new Error(`The response does not contain ${path}.`);
      setLoads((current) => new Map(current).set(path, { state: 'ready', file: full }));
    } catch {
      setLoads((current) => new Map(current).set(path, { state: 'failed' }));
    }
  }

  // After a refresh the last unsaved edit shows again. `notes` changes once the page's drafts are loaded.
  // A staged suggestion shows at once, unless the user is typing in a field elsewhere.
  useEffect(() => {
    const edit = canAnnotate && restored.current !== annotations.stagedEdits ? annotations.latestEdit() : null;
    if (!edit) return;
    const { text, ...target } = edit;
    const shown = editorField.current ? editor : null;
    const same = shown && sameEdit(shown, edit);
    if (shown && !same && editorText.current.trim()) return;
    anchor.current = null;
    showEditor({ ...target, takeFocus: false, instance: same ? shown.instance : located.get(edit.path) ?? '',
      returnLine: same ? shown.returnLine : edit.end }, text);
    setOpen(edit.path, true);
    onEditShown?.();
  }, [canAnnotate, notes, annotations.stagedEdits]);

  const lastDiscardEpoch = useRef(discardEpoch);

  // Sync with external "discard unsaved edits" actions by closing any open editor and clearing local draft state.
  useEffect(() => {
    if (discardEpoch === lastDiscardEpoch.current) return;
    lastDiscardEpoch.current = discardEpoch;
    closeEditor();
  }, [discardEpoch]);

  // Not on mount of the field: it also mounts when its view, its file or the right to annotate comes back.
  useEffect(() => {
    if (editor?.takeFocus) editorField.current?.focus();
  }, [editor]);

  // A deferred file with notes or an unsaved edit loads by itself, so they can sit on their lines.
  useEffect(() => {
    for (const file of diff.files) {
      if (file.deferred && !requested.current.has(file.path)
        && (editor?.path === file.path || notesByPath.current.has(file.path))) {
        void loadFull(file.path);
      }
    }
    // `loadFull` reads only refs and setters that do not change between renders.
  }, [diff.files, notes, editor]);

  // The file's header takes the focus; a followed note then scrolls to its line, when that line is on the page.
  useEffect(() => {
    // Compared as text: a path or a stored note id may hold characters that a selector would read.
    const first = (scope: HTMLElement | null, name: string, value: string) =>
      Array.from(scope?.querySelectorAll<HTMLElement>(`[${name}]`) ?? []).find((element) => element.getAttribute(name) === value);
    const file = jump && first(root.current, 'data-diff-file', jump.path);
    if (!file) return;
    const { note } = jump;
    const line = note && (first(file, 'data-annotation', note.id)
      ?? file.querySelectorAll<HTMLElement>(`[data-line-side="${note.side}"][data-line-number="${note.end}"]`)[0]);
    const toggle = first(file, 'data-action', 'toggle');
    toggle?.focus({ preventScroll: true });
    (line ?? toggle)?.scrollIntoView?.({ block: line ? 'center' : 'start' });
  }, [jump]);

  function setOpen(path: string, open: boolean) {
    setOpenOverrides((current) => new Map(current).set(path, open));
  }

  function locate(path: string, note?: LineAnnotation) {
    setOpen(path, true);
    setJump({ path, note });
  }

  function showEditor(next: Editor, text: string) {
    restored.current = annotations.stagedEdits;
    editorText.current = text;
    setEditor(next);
  }

  function selectLine(instance: string, path: string, hunkIndex: number, hunk: RunDiffHunk, side: AnnotationSide,
    line: number, shift: boolean) {
    if (!canAnnotate || limitReached) return;
    const from = anchor.current;
    const extend = shift && from !== null && from.instance === instance && from.hunk === hunkIndex && from.side === side;
    const start = extend ? Math.min(from.line, line) : line;
    const end = extend ? Math.max(from.line, line) : line;
    if (!extend) anchor.current = { instance, hunk: hunkIndex, side, line };
    const target = { id: null, path, side, start, end, quote: annotationQuote(hunk.lines, side, start, end) };
    let text = annotations.readEdit(target)?.text;
    // A widened range takes its text along; any other line leaves the text where it was typed.
    if (text === undefined && extend && editor) {
      text = editorText.current;
      annotations.removeEdit(editor);
      annotations.writeEdit({ ...target, text });
    }
    showEditor({ ...target, instance, returnLine: line, takeFocus: true }, text ?? '');
  }

  function editNote({ text, ...target }: LineAnnotation, instance: string) {
    anchor.current = null;
    showEditor({ ...target, instance, returnLine: target.end, takeFocus: true }, annotations.readEdit(target)?.text ?? text);
  }

  /** Closes the field for good: its unsaved text goes too. */
  function closeEditor() {
    if (editor) annotations.removeEdit(editor);
    anchor.current = null;
    editorText.current = '';
    setEditor(null);
  }

  function type(text: string) {
    editorText.current = text;
    if (!editor) return;
    const { id, path, side, start, end, quote } = editor;
    annotations.writeEdit({ id, path, side, start, end, quote, text });
  }

  function save(value: string) {
    if (!editor) return;
    const text = value.trim();
    if (!text || text.length > MAX_ANNOTATION_CHARS) return;
    if (editor.id) annotations.update(editor.id, text);
    else annotations.add({ path: editor.path, side: editor.side, start: editor.start, end: editor.end, text, quote: editor.quote });
    closeEditor();
  }

  function remove(note: LineAnnotation) {
    annotations.remove(note.id);
    annotations.removeEdit(note);
    if (editor?.id === note.id) closeEditor();
  }

  // The first instance of each file, where a restored or suggested edit shows.
  const located = new Map<string, string>();
  function renderFile(file: RunDiffFile, group: string) {
    const instance = `${group}\u0000${file.path}`;
    if (!located.has(file.path)) located.set(file.path, instance);
    return (
      <DiffFile key={instance} instance={instance} file={file} open={openOverrides.get(file.path) ?? false} load={loads.get(file.path)}
        notes={notesByPath.current.get(file.path) ?? NO_ANNOTATIONS} editor={canAnnotate && editor?.instance === instance ? editor : null}
        target={jump?.path === file.path ? jump.note : undefined} opening={opener.opening} canOpen={Boolean(onOpenPath)} shared={shared} />
    );
  }

  function renderFiles(files: readonly RunDiffFile[], group: string) {
    return <div className="signoff-diff__files">{files.map((file) => renderFile(file, group))}</div>;
  }

  function renderGroup(level: 'group' | 'subgroup', id: string, title: ReactNode, content: ReactNode) {
    const Heading = level === 'group' ? 'h4' : 'h5';
    return (
      <section key={id} className={`signoff-diff__group ${level === 'subgroup' ? 'border-l-2 pl-3' : ''}`} data-group={id}>
        <Heading className={`signoff-diff__${level}-title`}>{title}</Heading>
        {content}
      </section>
    );
  }

  function renderTaskView({ milestones, other }: ReturnType<typeof groupFilesByTask>) {
    return (
      <>
        {milestones.map(({ milestoneId, title, tasks, fixes }) => renderGroup('group', `milestone:${milestoneId}`,
          <MarkdownInline text={copy.milestoneHeading(milestoneId, title)} locale={locale} />, <>
            {tasks.map((task) => renderGroup('subgroup', `task:${task.taskId}`,
              <MarkdownInline text={copy.taskHeading(task.taskId, task.title)} locale={locale} />,
              renderFiles(task.files, `task:${milestoneId}:${task.taskId}`)))}
            {fixes.length > 0 && renderGroup('subgroup', `fixes:${milestoneId}`, copy.milestoneFixes, renderFiles(fixes, `fixes:${milestoneId}`))}
          </>))}
        {other.length > 0 && renderGroup('group', 'other', copy.otherChanges, renderFiles(other, 'other'))}
      </>
    );
  }

  if (diff.files.length === 0) {
    return (
      <section className="signoff-diff" aria-label={copy.title} data-term-skip="true">
        <p className="signoff-diff__notice">{copy.noChanges}</p>
      </section>
    );
  }

  return (
    <section ref={root} className="signoff-diff" aria-label={copy.title} data-term-skip="true">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="signoff-diff__totals flex flex-wrap items-baseline gap-2">
          <span>{copy.fileCount(diff.totals.files)}</span>
          <LineCounts additions={diff.totals.additions} deletions={diff.totals.deletions} copy={copy} />
        </p>
        <Segmented aria-label={copy.viewLabel} value={view} onChange={setView}
          options={[{ value: 'priority', label: copy.viewPriority }, { value: 'task', label: copy.viewTask }]} />
        {diff.files.length > LOCATOR_MIN_FILES && <FileLocator files={diff.files} copy={copy} onLocate={locate} />}
      </div>
      {opener.openFailed && <p className="signoff-diff__notice" data-tone="error" role="alert">{signOffCopy.openFailed}</p>}
      {groups ? renderTaskView(groups) : renderFiles(diff.files, 'priority')}
      {canAnnotate && (
        <section className="signoff-diff__notes border-t pt-2" aria-label={copy.notesTitle(sorted.length)}>
          <h4 className="signoff-diff__notes-title">{copy.notesTitle(sorted.length)}</h4>
          {!annotations.storageAvailable && <p className="signoff-diff__notice">{copy.storageUnavailable}</p>}
          {limitReached && <p className="signoff-diff__notice" role="status">{copy.limitCount(MAX_ANNOTATIONS)}</p>}
          {compiledTooLong && (
            <p className="signoff-diff__notice" data-tone="error" role="alert">{copy.limitCompiled(MAX_COMPILED_CHARS)}</p>
          )}
          {sorted.length === 0 ? <p className="signoff-diff__notice">{copy.notesHint}</p> : (
            <ol className="grid gap-1">
              {sorted.map((note) => (
                <li key={note.id} className="grid grid-cols-[minmax(0,1fr)_auto] items-start gap-x-2 gap-y-1 rounded-sm border px-2 py-1.5" data-annotation-item={note.id}>
                  <button type="button" className="signoff-diff__note-link cursor-pointer flex min-w-0 flex-wrap gap-x-2 gap-y-1 text-left text-xs text-text-strong" data-action="locate" onClick={() => locate(note.path, note)}>
                    <code className={pathClass}>{note.path}</code>
                    <span>{copy.range(note.side, note.start, note.end)}</span>
                  </button>
                  <Button variant="ghost" size="xs" data-action="remove" onClick={() => remove(note)}>{copy.remove}</Button>
                  <MarkdownAuto className={`signoff-diff__note-text col-span-full ${noteClass}`} text={note.text} locale={locale} />
                </li>
              ))}
            </ol>
          )}
        </section>
      )}
    </section>
  );
}
