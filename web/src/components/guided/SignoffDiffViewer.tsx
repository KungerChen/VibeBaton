import './SignoffDiffViewer.css';
import { Fragment, memo, useEffect, useMemo, useRef, useState, type KeyboardEvent, type ReactNode, type RefObject } from 'react';
import type { RunDiffFile, RunDiffHunk, RunDiffLine, RunDiffMilestone, RunDiffReason, RunDiffResponse } from '../../api/client';
import { MESSAGES, type Locale, type Messages } from '../../i18n/messages';
import { Chevron } from '../ui/Chevron';
import { Button } from '../ui/button';
import { Input, Textarea } from '../ui/input';
import { MarkdownAuto } from '../ui/MarkdownAuto';
import { MarkdownInline } from '../ui/MarkdownView';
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
  lineNumber,
  sameEdit,
  sortAnnotations,
  type AnnotationSide,
  type LineAnnotation,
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

function rangeLabel(copy: DiffCopy, side: AnnotationSide, start: number, end: number): string {
  return side === 'new' ? copy.rangeNew(start, end) : copy.rangeOld(start, end);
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

interface NoteEditorProps {
  copy: DiffCopy;
  title: string;
  /** The viewer's copy of what is typed, read when the field mounts or `source` changes. */
  draft: RefObject<string>;
  source: Editor | null;
  field: RefObject<HTMLTextAreaElement | null>;
  /** No more notes fit, so a new one cannot be saved. */
  full: boolean;
  returnTo: { side: AnnotationSide; line: number };
  /** Called on each keystroke; it must not render the viewer. */
  onType(text: string): void;
  onSave(text: string): void;
  onCancel(): void;
}

/** The note field. It owns what is typed, so typing renders the field alone and not the whole diff. */
function NoteEditor({ copy, title, source, draft, field, full, returnTo, onType, onSave, onCancel }: NoteEditorProps) {
  const [text, setText] = useState(() => draft.current);
  useEffect(() => setText(draft.current), [source]);
  const box = useRef<HTMLDivElement>(null);
  const length = text.trim().length;
  const tooLong = length > MAX_ANNOTATION_CHARS;

  function close(done: () => void) {
    const selector = `button[data-line-side="${returnTo.side}"][data-line-number="${returnTo.line}"]`;
    const lineButton = box.current?.closest('table')?.querySelectorAll<HTMLButtonElement>(selector)[0];
    done();
    lineButton?.focus();
  }

  return (
    <div className="signoff-diff__editor" ref={box}>
      <p className="signoff-diff__editor-title">{title}</p>
      <Textarea className="signoff-diff__editor-field" value={text} rows={3} ref={field} aria-label={copy.noteLabel}
        onChange={(event) => {
          const value = event.currentTarget.value;
          onType(value);
          setText(value);
        }}
        onKeyDown={(event) => {
          if (event.key !== 'Escape' || event.nativeEvent.isComposing || event.keyCode === 229) return;
          event.preventDefault();
          event.stopPropagation();
          close(onCancel);
        }} />
      {tooLong && <p className="signoff-diff__notice" data-tone="error" role="alert">{copy.limitText(MAX_ANNOTATION_CHARS)}</p>}
      <div className="signoff-diff__editor-foot">
        <span className="signoff-diff__editor-count" data-over={tooLong ? 'true' : undefined}>
          {copy.charCount(length, MAX_ANNOTATION_CHARS)}
        </span>
        <Button variant="secondary" size="xs" data-action="save" disabled={length === 0 || tooLong || full}
          onClick={() => close(() => onSave(text))}>
          {copy.save}
        </Button>
        <Button variant="ghost" size="xs" data-action="cancel" onClick={() => close(onCancel)}>{copy.cancel}</Button>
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

/** One file's lines, memoized apart from its header: opening a path in the system changes every header. */
const DiffTable = memo(function DiffTable({ path, hunks, instance, notes, editor, shared }: FileProps & { path: string; hunks: RunDiffHunk[] }) {
  const { locale, canAnnotate, limitReached, editorText, editorField, actions } = shared;
  const copy = MESSAGES[locale].guided.signOff.diff;

  function renderEditor(source: Editor) {
    const { id, side, start, end, returnLine } = source;
    return (
      <NoteEditor key={`${id}:${side}:${start}:${end}`} copy={copy} title={rangeLabel(copy, side, start, end)}
        source={source} draft={editorText} field={editorField} full={id === null && limitReached} returnTo={{ side, line: returnLine }}
        onType={actions.type} onSave={actions.save} onCancel={actions.closeEditor} />
    );
  }

  function renderNote(note: LineAnnotation) {
    if (editor?.id === note.id) return renderEditor(editor);
    return (
      <div className="signoff-diff__annotation" data-annotation={note.id}>
        <p className="signoff-diff__annotation-range">{rangeLabel(copy, note.side, note.start, note.end)}</p>
        <MarkdownAuto className="signoff-diff__annotation-text" text={note.text} locale={locale} />
        <div className="signoff-diff__annotation-actions">
          <Button variant="ghost" size="xs" data-action="edit" onClick={() => actions.editNote(note, instance)}>
            {copy.edit}
          </Button>
          <Button variant="ghost" size="xs" data-action="remove" onClick={() => actions.remove(note)}>{copy.remove}</Button>
        </div>
      </div>
    );
  }

  return (
    <div className="signoff-diff__scroll">
      <table className="signoff-diff__table">
        <tbody>
          {hunks.map((hunk, hunkIndex) => (
            <Fragment key={hunkIndex}>
              <tr className="signoff-diff__hunk"><td colSpan={3}>{hunk.header}</td></tr>
              {hunk.lines.map((line, index) => {
                const side: AnnotationSide = line.type === 'del' ? 'old' : 'new';
                const number = lineNumber(line, side);
                const covers = (start: number, end: number, onSide: AnnotationSide) => {
                  const value = lineNumber(line, onSide);
                  return value !== null && value >= start && value <= end;
                };
                const annotated = notes.some((note) => covers(note.start, note.end, note.side));
                const selected = editor !== null && editor.id === null && covers(editor.start, editor.end, editor.side);
                const anchored = notes.filter((note) => lineNumber(line, note.side) === note.end);
                const editorHere = editor !== null && editor.id === null && lineNumber(line, editor.side) === editor.end
                  // An edit restored from storage may name a line that now holds other code.
                  && annotationQuote(hunk.lines, editor.side, editor.start, editor.end) === editor.quote;
                const lineCell = number !== null && canAnnotate ? (
                  <button type="button" className="signoff-diff__line-button" data-line-side={side} data-line-number={number}
                    aria-label={side === 'new' ? copy.annotateLineNew(number) : copy.annotateLineOld(number)}
                    disabled={limitReached}
                    onClick={(event) => actions.selectLine(instance, path, hunkIndex, hunk, side, number, event.shiftKey)}>
                    {number}
                  </button>
                ) : number;
                return (
                  <Fragment key={index}>
                    <tr className="signoff-diff__line" data-line-type={line.type}
                      data-annotated={annotated ? 'true' : undefined} data-selected={selected ? 'true' : undefined}>
                      <td className="signoff-diff__num">
                        {side === 'old' ? lineCell : line.old}
                        {annotated && <span className="sr-only">{copy.lineAnnotated}</span>}
                      </td>
                      <td className="signoff-diff__num">{side === 'new' ? lineCell : line.new}</td>
                      <td className="signoff-diff__code">
                        <span className="signoff-diff__sign">{line.type === 'add' ? '+' : line.type === 'del' ? '-' : ' '}</span>
                        {intraline(hunk.lines, index)}
                        {line.clipped ? <span className="signoff-diff__clipped">{copy.lineClipped}</span> : null}
                      </td>
                    </tr>
                    {anchored.map((note) => (
                      <tr key={note.id} className="signoff-diff__note-row"><td colSpan={3}>{renderNote(note)}</td></tr>
                    ))}
                    {editorHere && (
                      <tr className="signoff-diff__note-row"><td colSpan={3}>{renderEditor(editor)}</td></tr>
                    )}
                  </Fragment>
                );
              })}
            </Fragment>
          ))}
        </tbody>
      </table>
    </div>
  );
});

/** One changed file. Opening another file or refreshing the page does not render it. */
const DiffFile = memo(function DiffFile({ file, open, load, opening, canOpen, instance, notes, editor, shared }: FileProps & {
  file: RunDiffFile; open: boolean; load?: FileLoad; opening: boolean; canOpen: boolean;
}) {
  const { locale, titles, actions } = shared;
  const copy = MESSAGES[locale].guided.signOff.diff;

  function renderBody() {
    const shown = load?.state === 'ready' ? load.file : file;
    let content: ReactNode;
    if (shown.binary) {
      content = <p className="signoff-diff__notice">{copy.binary}</p>;
    } else if (shown.hunks === null) {
      content = (
        <div className="signoff-diff__deferred">
          <p className="signoff-diff__notice">{copy.deferred}</p>
          {load?.state === 'failed' ? (
            <>
              <p className="signoff-diff__notice" data-tone="error" role="alert">{copy.loadFailed}</p>
              <Button variant="secondary" size="xs" data-action="retry" onClick={() => actions.loadFull(file.path)}>{copy.retry}</Button>
            </>
          ) : (
            <Button variant="secondary" size="xs" data-action="load" disabled={load?.state === 'loading'}
              onClick={() => actions.loadFull(file.path)}>
              {load?.state === 'loading' ? copy.loadingFull : copy.loadFull}
            </Button>
          )}
        </div>
      );
    } else if (shown.hunks.length === 0) {
      content = <p className="signoff-diff__notice">{copy.noHunks}</p>;
    } else {
      content = <DiffTable path={file.path} hunks={shown.hunks} instance={instance} notes={notes} editor={editor} shared={shared} />;
    }
    return (
      <div className="signoff-diff__file-body">
        {content}
        {shown.truncated && <p className="signoff-diff__notice">{copy.truncated}</p>}
      </div>
    );
  }

  return (
    <section className="signoff-diff__file" data-diff-file={file.path} data-open={open ? 'true' : 'false'}>
      <div className="signoff-diff__file-head">
        <button type="button" className="signoff-diff__toggle" data-action="toggle" aria-expanded={open}
          onClick={() => actions.setOpen(file.path, !open)}>
          <Chevron open={open} />
          <code className="signoff-diff__path">{file.path}</code>
        </button>
        <LineCounts additions={file.additions} deletions={file.deletions} copy={copy} />
        {file.reasons.length > 0 && (
          <ul className="signoff-diff__badges">
            {file.reasons.map((reason, index) => (
              <li key={index} className="signoff-diff__badge" data-reason={reason.kind}>{reasonLabel(reason, copy.reasons, titles)}</li>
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
  const field = useRef<HTMLInputElement>(null);
  const paths = useMemo(() => files.map(({ path }) => ({ path, comparable: comparablePath(path) })), [files]);
  const wanted = comparablePath(query.trim());
  const hits = useMemo(() => {
    const found = wanted ? paths.filter(({ comparable }) => comparable.includes(wanted)) : [];
    // A whole path goes first, or longer paths that contain it could push it off the list.
    return found.sort((a, b) => Number(b.comparable === wanted) - Number(a.comparable === wanted));
  }, [paths, wanted]);

  function clear() {
    setQuery('');
    field.current?.focus();
  }

  function handleKey(event: KeyboardEvent) {
    if (event.nativeEvent.isComposing || event.keyCode === 229) return;
    if (event.key === 'Escape' && query) {
      event.preventDefault();
      event.stopPropagation();
      clear();
    } else if (event.key === 'Enter' && event.target === field.current && hits.length > 0) {
      event.preventDefault();
      onLocate(hits[0].path);
    }
  }

  return (
    <div className="signoff-diff__locator basis-full" role="search" onKeyDown={handleKey}>
      <div className="signoff-diff__locator-row">
        <Input className="w-auto flex-1 basis-48" ref={field} value={query} placeholder={copy.locate} aria-label={copy.locate}
          autoComplete="off" spellCheck={false} onChange={(event) => setQuery(event.currentTarget.value)} />
        {query && <Button variant="ghost" size="xs" data-action="locate-clear" onClick={clear}>{copy.locateClear}</Button>}
      </div>
      <p className="signoff-diff__notice" role="status">{wanted && copy.locateCount(hits.length, LOCATOR_MAX_HITS)}</p>
      {hits.length > 0 && (
        <ul className="signoff-diff__note-list signoff-diff__hits">
          {hits.slice(0, LOCATOR_MAX_HITS).map(({ path }) => (
            <li key={path}>
              <button type="button" className="signoff-diff__note-link" data-action="locate-file" onClick={() => onLocate(path)}>
                <code className="signoff-diff__path">{path}</code>
              </button>
            </li>
          ))}
        </ul>
      )}
    </div>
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
  const viewButtons = useRef<Partial<Record<ViewMode, HTMLButtonElement | null>>>({});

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
    anchor.current = null;
    editorText.current = '';
    setEditor(null);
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

  function moveView(event: KeyboardEvent<HTMLButtonElement>) {
    if (!['ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown'].includes(event.key)) return;
    event.preventDefault();
    const next: ViewMode = view === 'priority' ? 'task' : 'priority';
    setView(next);
    viewButtons.current[next]?.focus();
  }

  // The first instance of each file, where a restored or suggested edit shows.
  const located = new Map<string, string>();
  function renderFile(file: RunDiffFile, group: string) {
    const instance = `${group}\u0000${file.path}`;
    if (!located.has(file.path)) located.set(file.path, instance);
    return (
      <DiffFile key={instance} instance={instance} file={file} open={openOverrides.get(file.path) ?? false} load={loads.get(file.path)}
        notes={notesByPath.current.get(file.path) ?? NO_ANNOTATIONS} editor={canAnnotate && editor?.instance === instance ? editor : null}
        opening={opener.opening} canOpen={Boolean(onOpenPath)} shared={shared} />
    );
  }

  function renderFiles(files: readonly RunDiffFile[], group: string) {
    return <div className="signoff-diff__files">{files.map((file) => renderFile(file, group))}</div>;
  }

  function renderGroup(level: 'group' | 'subgroup', id: string, title: ReactNode, content: ReactNode) {
    const Heading = level === 'group' ? 'h4' : 'h5';
    return (
      <section key={id} className={`signoff-diff__${level}`} data-group={id}>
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
      <div className="signoff-diff__bar">
        <p className="signoff-diff__totals">
          <span>{copy.fileCount(diff.totals.files)}</span>
          <LineCounts additions={diff.totals.additions} deletions={diff.totals.deletions} copy={copy} />
        </p>
        <div className="signoff-diff__views" role="radiogroup" aria-label={copy.viewLabel}>
          {(['priority', 'task'] as const).map((option) => (
            <button key={option} type="button" role="radio" className="signoff-diff__view" data-view={option}
              aria-checked={view === option} tabIndex={view === option ? 0 : -1}
              ref={(element) => { viewButtons.current[option] = element; }}
              onClick={() => setView(option)} onKeyDown={moveView}>
              {option === 'priority' ? copy.viewPriority : copy.viewTask}
            </button>
          ))}
        </div>
        {diff.files.length > LOCATOR_MIN_FILES && <FileLocator files={diff.files} copy={copy} onLocate={locate} />}
      </div>
      {opener.openFailed && <p className="signoff-diff__notice" data-tone="error" role="alert">{signOffCopy.openFailed}</p>}
      {groups ? renderTaskView(groups) : renderFiles(diff.files, 'priority')}
      {canAnnotate && (
        <section className="signoff-diff__notes" aria-label={copy.notesTitle(sorted.length)}>
          <h4 className="signoff-diff__notes-title">{copy.notesTitle(sorted.length)}</h4>
          {!annotations.storageAvailable && <p className="signoff-diff__notice">{copy.storageUnavailable}</p>}
          {limitReached && <p className="signoff-diff__notice" role="status">{copy.limitCount(MAX_ANNOTATIONS)}</p>}
          {compiledTooLong && (
            <p className="signoff-diff__notice" data-tone="error" role="alert">{copy.limitCompiled(MAX_COMPILED_CHARS)}</p>
          )}
          {sorted.length === 0 ? <p className="signoff-diff__notice">{copy.notesHint}</p> : (
            <ol className="signoff-diff__note-list">
              {sorted.map((note) => (
                <li key={note.id} className="signoff-diff__note-item" data-annotation-item={note.id}>
                  <button type="button" className="signoff-diff__note-link" data-action="locate" onClick={() => locate(note.path, note)}>
                    <code className="signoff-diff__path">{note.path}</code>
                    <span>{rangeLabel(copy, note.side, note.start, note.end)}</span>
                  </button>
                  <Button variant="ghost" size="xs" data-action="remove" onClick={() => remove(note)}>{copy.remove}</Button>
                  <MarkdownAuto className="signoff-diff__note-text" text={note.text} locale={locale} />
                </li>
              ))}
            </ol>
          )}
        </section>
      )}
    </section>
  );
}
