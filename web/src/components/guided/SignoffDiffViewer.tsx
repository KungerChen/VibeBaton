import './SignoffDiffViewer.css';
import { Fragment, useEffect, useRef, useState, type KeyboardEvent, type ReactNode, type RefObject } from 'react';
import type { RunDiffFile, RunDiffHunk, RunDiffLine, RunDiffMilestone, RunDiffReason, RunDiffResponse } from '../../api/client';
import { MESSAGES, type Locale, type Messages } from '../../i18n/messages';
import { Chevron } from '../ui/Chevron';
import { Button } from '../ui/button';
import { Textarea } from '../ui/input';
import { MarkdownAuto } from '../ui/MarkdownAuto';
import { MarkdownInline } from '../ui/MarkdownView';
import { intraline } from './intraline';
import { SignOffFileActions, useOpenPath } from './SignOffFileActions';
import {
  MAX_ANNOTATION_CHARS,
  MAX_ANNOTATIONS,
  MAX_COMPILED_CHARS,
  NO_ANNOTATIONS,
  annotationQuote,
  compiledAnnotationsTooLong,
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
  const planMilestones = new Set(milestones.map(({ id }) => id));
  const planTasks = new Set(milestones.flatMap(({ tasks }) => tasks.map(({ id }) => id)));
  return {
    milestones: milestones.map(({ id, title, tasks }) => {
      const own = new Set(tasks.map((task) => task.id));
      return {
        milestoneId: id,
        title,
        tasks: tasks.map((task) => ({ taskId: task.id, title: task.title, files: files.filter((file) => file.task_ids.includes(task.id)) }))
          .filter((group) => group.files.length > 0),
        fixes: files.filter((file) => file.milestone_ids.includes(id) && !file.task_ids.some((taskId) => own.has(taskId))),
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
  // Another run or result commit starts with fresh view state.
  return <DiffViewer key={`${props.diff.run_id}\u0000${props.diff.head_sha}`} {...props} />;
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

function DiffViewer({ diff, locale, loadFile, annotations, canAnnotate, onOpenPath, onEditShown, discardEpoch }: SignoffDiffViewerProps) {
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
  const [focusRequest, setFocusRequest] = useState<{ path: string } | null>(null);
  const anchor = useRef<{ instance: string; hunk: number; side: AnnotationSide; line: number } | null>(null);
  const requested = useRef(new Set<string>());
  const toggles = useRef(new Map<string, HTMLButtonElement>());
  const viewButtons = useRef<Partial<Record<ViewMode, HTMLButtonElement | null>>>({});

  const notes = canAnnotate ? annotations.annotations : NO_ANNOTATIONS;
  const limitReached = canAnnotate && annotations.limitReached;
  const fileOrder = diff.files.map((file) => file.path);
  const compiledTooLong = compiledAnnotationsTooLong(notes, fileOrder);
  const titles = planTitles(diff.milestones);
  const isOpen = (path: string) => openOverrides.get(path) ?? false;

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

  const lastDiscardEpoch = useRef(discardEpoch ?? 0);

  // Sync with external "discard unsaved edits" actions by closing any open editor and clearing local draft state.
  useEffect(() => {
    const current = discardEpoch ?? 0;
    if (current === lastDiscardEpoch.current) return;
    lastDiscardEpoch.current = current;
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
        && (editor?.path === file.path || notes.some((note) => note.path === file.path))) {
        void loadFull(file.path);
      }
    }
    // `loadFull` reads only refs and setters that do not change between renders.
  }, [diff.files, notes, editor]);

  useEffect(() => {
    if (!focusRequest) return;
    const toggle = toggles.current.get(focusRequest.path);
    toggle?.scrollIntoView?.({ block: 'start' });
    toggle?.focus();
  }, [focusRequest]);

  function setOpen(path: string, open: boolean) {
    setOpenOverrides((current) => new Map(current).set(path, open));
  }

  function locate(path: string) {
    setOpen(path, true);
    setFocusRequest({ path });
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

  function renderEditor({ id, path, side, start, end, quote, returnLine }: Editor) {
    return (
      <NoteEditor key={`${id}:${side}:${start}:${end}`} copy={copy} title={rangeLabel(copy, side, start, end)}
        source={editor} draft={editorText} field={editorField} full={id === null && limitReached} returnTo={{ side, line: returnLine }}
        onType={(text) => {
          editorText.current = text;
          annotations.writeEdit({ id, path, side, start, end, quote, text });
        }}
        onSave={save} onCancel={closeEditor} />
    );
  }

  function renderNote(note: LineAnnotation, instance: string) {
    if (editor?.id === note.id && editor.instance === instance) return renderEditor(editor);
    return (
      <div className="signoff-diff__annotation" data-annotation={note.id}>
        <p className="signoff-diff__annotation-range">{rangeLabel(copy, note.side, note.start, note.end)}</p>
        <MarkdownAuto className="signoff-diff__annotation-text" text={note.text} locale={locale} />
        <div className="signoff-diff__annotation-actions">
          <Button variant="ghost" size="xs" data-action="edit" onClick={() => editNote(note, instance)}>
            {copy.edit}
          </Button>
          <Button variant="ghost" size="xs" data-action="remove" onClick={() => remove(note)}>{copy.remove}</Button>
        </div>
      </div>
    );
  }

  function renderHunks(file: RunDiffFile, hunks: RunDiffHunk[], instance: string) {
    const fileNotes = notes.filter((note) => note.path === file.path);
    const editing = canAnnotate && editor?.instance === instance ? editor : null;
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
                  const annotated = fileNotes.some((note) => covers(note.start, note.end, note.side));
                  const selected = editing !== null && editing.id === null && covers(editing.start, editing.end, editing.side);
                  const anchored = fileNotes.filter((note) => lineNumber(line, note.side) === note.end);
                  const editorHere = editing !== null && editing.id === null && lineNumber(line, editing.side) === editing.end
                    // An edit restored from storage may name a line that now holds other code.
                    && annotationQuote(hunk.lines, editing.side, editing.start, editing.end) === editing.quote;
                  const lineCell = number !== null && canAnnotate ? (
                    <button type="button" className="signoff-diff__line-button" data-line-side={side} data-line-number={number}
                      aria-label={side === 'new' ? copy.annotateLineNew(number) : copy.annotateLineOld(number)}
                      disabled={limitReached}
                      onClick={(event) => selectLine(instance, file.path, hunkIndex, hunk, side, number, event.shiftKey)}>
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
                        <tr key={note.id} className="signoff-diff__note-row"><td colSpan={3}>{renderNote(note, instance)}</td></tr>
                      ))}
                      {editorHere && (
                        <tr className="signoff-diff__note-row"><td colSpan={3}>{renderEditor(editing)}</td></tr>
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
  }

  function renderBody(file: RunDiffFile, instance: string): ReactNode {
    const load = loads.get(file.path);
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
              <Button variant="secondary" size="xs" data-action="retry" onClick={() => void loadFull(file.path)}>{copy.retry}</Button>
            </>
          ) : (
            <Button variant="secondary" size="xs" data-action="load" disabled={load?.state === 'loading'}
              onClick={() => void loadFull(file.path)}>
              {load?.state === 'loading' ? copy.loadingFull : copy.loadFull}
            </Button>
          )}
        </div>
      );
    } else if (shown.hunks.length === 0) {
      content = <p className="signoff-diff__notice">{copy.noHunks}</p>;
    } else {
      content = renderHunks(file, shown.hunks, instance);
    }
    return (
      <div className="signoff-diff__file-body">
        {content}
        {shown.truncated && <p className="signoff-diff__notice">{copy.truncated}</p>}
      </div>
    );
  }

  // The first instance of each file takes the focus when a note in the list is followed to it.
  const located = new Map<string, string>();
  function renderFile(file: RunDiffFile, group: string) {
    const instance = `${group}\u0000${file.path}`;
    const open = isOpen(file.path);
    const first = !located.has(file.path);
    if (first) located.set(file.path, instance);
    return (
      <section key={instance} className="signoff-diff__file" data-diff-file={file.path} data-open={open ? 'true' : 'false'}>
        <div className="signoff-diff__file-head">
          <button type="button" className="signoff-diff__toggle" data-action="toggle" aria-expanded={open}
            onClick={() => setOpen(file.path, !open)}
            ref={first ? (element) => {
              if (element) toggles.current.set(file.path, element);
              else toggles.current.delete(file.path);
            } : undefined}>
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
          {onOpenPath && file.status !== 'deleted' && (
            <SignOffFileActions className="signoff-diff__file-actions" path={file.path} locale={locale} opener={opener} />
          )}
        </div>
        {open && renderBody(file, instance)}
      </section>
    );
  }

  function renderFiles(files: readonly RunDiffFile[], group: string) {
    return <div className="signoff-diff__files">{files.map((file) => renderFile(file, group))}</div>;
  }

  function renderTaskView() {
    const { milestones, other } = groupFilesByTask(diff.files, diff.milestones);
    return (
      <>
        {milestones.map(({ milestoneId, title, tasks, fixes }) => (
          <section key={milestoneId} className="signoff-diff__group" data-group={`milestone:${milestoneId}`}>
            <h4 className="signoff-diff__group-title">
              <MarkdownInline text={copy.milestoneHeading(milestoneId, title)} locale={locale} />
            </h4>
            {tasks.map(({ taskId, title: taskTitle, files }) => (
              <section key={taskId} className="signoff-diff__subgroup" data-group={`task:${taskId}`}>
                <h5 className="signoff-diff__subgroup-title">
                  <MarkdownInline text={copy.taskHeading(taskId, taskTitle)} locale={locale} />
                </h5>
                {renderFiles(files, `task:${milestoneId}:${taskId}`)}
              </section>
            ))}
            {fixes.length > 0 && (
              <section className="signoff-diff__subgroup" data-group={`fixes:${milestoneId}`}>
                <h5 className="signoff-diff__subgroup-title">{copy.milestoneFixes}</h5>
                {renderFiles(fixes, `fixes:${milestoneId}`)}
              </section>
            )}
          </section>
        ))}
        {other.length > 0 && (
          <section className="signoff-diff__group" data-group="other">
            <h4 className="signoff-diff__group-title">{copy.otherChanges}</h4>
            {renderFiles(other, 'other')}
          </section>
        )}
      </>
    );
  }

  if (diff.files.length === 0) {
    return (
      <section className="signoff-diff" aria-label={copy.title} data-term-skip="true">
        <p className="signoff-diff__empty">{copy.noChanges}</p>
      </section>
    );
  }

  const sorted = sortAnnotations(notes, fileOrder);
  return (
    <section className="signoff-diff" aria-label={copy.title} data-term-skip="true">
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
      </div>
      {opener.openFailed && <p className="signoff-diff__notice" data-tone="error" role="alert">{signOffCopy.openFailed}</p>}
      {view === 'priority' ? renderFiles(diff.files, 'priority') : renderTaskView()}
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
                  <button type="button" className="signoff-diff__note-link" data-action="locate" onClick={() => locate(note.path)}>
                    <code>{note.path}</code>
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
